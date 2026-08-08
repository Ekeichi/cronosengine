"""State builder : `execution` -> `etat` (spec §1.3, §7.2).

Rejouable et backfillable. INV-09 exige que rejouer le log reconstruise `etat` a
l'identique : ce module est donc une fonction pure du triplet
(journal, catalogue, date de reference). Aucun etat interne, aucune horloge, et
surtout aucune lecture de `readiness` (INV-01).
"""

from __future__ import annotations

import statistics
from datetime import date, timedelta

from .catalogue import Archetype, Catalogue
from .etat import Acquis, DouleurSignalee, Etat
from .execution import Execution, JournalExecutions
from .params import Params, params_defaut
from .types import Intention, Statut, Zone


def charge_execution(
    execution: Execution, catalogue: Catalogue, params: Params
) -> float:
    """Charge d'entrainement d'une execution.

    Deux chemins, dans cet ordre :
      1. archetype connu -> duree * tss_par_min (PLACEHOLDER non recalibre, §8)
      2. sinon (non_prevue, backfill) -> duree * rpe * k

    Une seance `sautee` ne produit aucune charge, mais existe dans le journal.
    """
    if not execution.realisee or execution.duree <= 0:
        return 0.0
    archetype = _archetype_de(execution, catalogue)
    if archetype is not None:
        return execution.duree * archetype.tss_par_min
    rpe = execution.rpe if execution.rpe is not None else 5.0
    return execution.duree * rpe * params.f("etat.charge_par_min_par_rpe")


def _archetype_de(execution: Execution, catalogue: Catalogue) -> Archetype | None:
    if execution.archetype_id is None:
        return None
    return catalogue.get(execution.archetype_id)


def _ewma(
    charges_par_jour: dict[date, float],
    jusqu_a: date,
    lissage: float,
    depart: date | None,
) -> float:
    """Moyenne mobile exponentielle a pas journalier :

        v_j = v_{j-1} + lambda * (charge_j - v_{j-1})

    `lissage` est le facteur lambda, un PARAMETRE NOMME et non `1 / fenetre`.
    La distinction n'est pas cosmetique : avec `1 / 42`, une seance vieille de
    quinze jours pese encore 0,70 dans la charge chronique ; avec la convention
    EWMA `2 / (N + 1)` elle pese 0,49. La premiere forme decroit environ deux
    fois trop lentement, et surestime donc la charge accumulee.

    Iterer jour par jour, et non seance par seance, rend la valeur independante
    de la granularite du journal — c'est la condition de INV-09.
    """
    if depart is None or depart > jusqu_a:
        return 0.0
    valeur = 0.0
    jour = depart
    while jour <= jusqu_a:
        valeur += lissage * (charges_par_jour.get(jour, 0.0) - valeur)
        jour += timedelta(days=1)
    return valeur


def _mediane_srpe(executions: list[Execution], catalogue: Catalogue) -> float:
    """Mediane de rpe_reel / rpe_attendu.

    Une execution sans rpe declare vaut le rpe attendu de son archetype (§1.2),
    donc un ratio de 1 : l'absence de mesure n'est pas un signal.
    """
    ratios: list[float] = []
    for e in executions:
        archetype = _archetype_de(e, catalogue)
        if archetype is None or archetype.rpe_attendu <= 0:
            continue
        rpe = e.rpe if e.rpe is not None else archetype.rpe_attendu
        ratios.append(rpe / archetype.rpe_attendu)
    if not ratios:
        return 1.0
    return statistics.median(ratios)


def construire_etat(
    journal: JournalExecutions,
    catalogue: Catalogue,
    date_reference: date,
    athlete_id: str,
    params: Params | None = None,
) -> Etat:
    """Rejoue le journal jusqu'a `date_reference` et retourne l'etat derive.

    Fonction pure : memes entrees -> meme sortie (INV-09).
    """
    params = params or params_defaut()
    executions = [
        e
        for e in journal.jusqu_a(date_reference)
        if e.athlete_id == athlete_id
    ]

    # --- ctl / atl : ewma sur la charge journaliere ---------------------------
    charges: dict[date, float] = {}
    for e in executions:
        charges[e.date] = charges.get(e.date, 0.0) + charge_execution(
            e, catalogue, params
        )
    depart = min(charges) if charges else None
    ctl = _ewma(charges, date_reference, params.f("etat.ctl_lissage"), depart)
    atl = _ewma(charges, date_reference, params.f("etat.atl_lissage"), depart)

    # --- fenetres glissantes -------------------------------------------------
    def fenetre(jours: int) -> list[Execution]:
        debut = date_reference - timedelta(days=jours)
        return [e for e in executions if debut < e.date <= date_reference]

    fen_volume = fenetre(params.i("etat.fenetre_volume_jours"))
    volume_7j = sum(e.duree for e in fen_volume if e.realisee)

    # `volume_max_12sem` : plus grosse semaine glissante de la periode.
    # C'est LUI, et non `volume_7j`, qui sert de reference aux prerequis du
    # catalogue : une semaine de decharge ne doit pas retirer a l'athlete l'acces
    # aux seances qu'il encaisse depuis des mois. inputs.yaml le nomme deja :
    # `plus_grosse_semaine_12m -> remplace_par: etat.max_volume_12sem`.
    n_jours = params.i("etat.fenetre_volume_max_jours")
    largeur = params.i("etat.fenetre_volume_jours")
    volume_max_12sem = 0.0
    for decalage in range(n_jours):
        fin = date_reference - timedelta(days=decalage)
        debut = fin - timedelta(days=largeur)
        total = sum(
            e.duree for e in executions if e.realisee and debut < e.date <= fin
        )
        volume_max_12sem = max(volume_max_12sem, total)

    temps_zone_7j: dict[Zone, float] = {}
    for e in fenetre(params.i("etat.fenetre_zone_jours")):
        if not e.realisee:
            continue
        for zone, minutes in e.temps_par_zone.items():
            temps_zone_7j[zone] = temps_zone_7j.get(zone, 0.0) + minutes

    table_ecc = params.d("budgets.cout_ecc")
    charge_ecc_7j = 0.0
    for e in fenetre(params.i("etat.fenetre_ecc_jours")):
        archetype = _archetype_de(e, catalogue)
        if archetype is not None and e.realisee:
            charge_ecc_7j += archetype.cout_ecc_points(table_ecc)

    # --- jours_depuis_ecc ----------------------------------------------------
    seuil_ecc = params.i("etat.cout_ecc_eleve_seuil")
    dates_ecc = [
        e.date
        for e in executions
        if e.realisee
        and (a := _archetype_de(e, catalogue)) is not None
        and a.cout_ecc_points(table_ecc) >= seuil_ecc
    ]
    jours_depuis_ecc = (
        (date_reference - max(dates_ecc)).days
        if dates_ecc
        else params.i("etat.jours_depuis_ecc_sans_historique")
    )

    # --- a_deja_fait : statut "faite" uniquement (§1.3) -----------------------
    a_deja_fait: dict[str, Acquis] = {}
    for e in executions:
        if not e.compte_pour_a_deja_fait or e.archetype_id is None:
            continue
        precedent = a_deja_fait.get(e.archetype_id)
        n = (precedent.n if precedent else 0) + 1
        derniere = e.date
        if precedent and precedent.derniere_date and precedent.derniere_date > derniere:
            derniere = precedent.derniere_date
        a_deja_fait[e.archetype_id] = Acquis(n=n, derniere_date=derniere)

    # --- srpe ----------------------------------------------------------------
    notables = [e for e in executions if e.realisee]
    n_dernieres = params.i("etat.srpe_n_dernieres_seances")
    srpe_ratio = _mediane_srpe(notables[-n_dernieres:], catalogue)
    srpe_ratio_7j = _mediane_srpe(
        [e for e in fenetre(params.i("etat.srpe_fenetre_jours")) if e.realisee],
        catalogue,
    )

    # --- exposition par intention (support du terme `besoin`, §3.4) ----------
    fen_expo = [
        e for e in fenetre(params.i("etat.fenetre_exposition_jours")) if e.realisee
    ]
    minutes_par_intention: dict[Intention, float] = {}
    total_minutes = 0.0
    for e in fen_expo:
        archetype = _archetype_de(e, catalogue)
        if archetype is None:
            continue
        minutes_par_intention[archetype.intention] = (
            minutes_par_intention.get(archetype.intention, 0.0) + e.duree
        )
        total_minutes += e.duree
    exposition_21j = (
        {i: m / total_minutes for i, m in minutes_par_intention.items()}
        if total_minutes > 0
        else {}
    )

    # --- adherence : hors `non_prevue` (§1.2) --------------------------------
    fen_adherence = [
        e
        for e in fenetre(params.i("etat.fenetre_adherence_jours"))
        if e.compte_pour_adherence
    ]
    # Meme principe que §1.4 pour la readiness : pas de declenchement sur un
    # point isole. Deux seances prevues en debut de plan, dont une sautee, ne
    # font pas une adherence de 50 % — elles ne font pas une adherence du tout.
    n_minimum = params.i("etat.n_seances_minimum_adherence")
    if len(fen_adherence) >= n_minimum:
        tenues = sum(
            1
            for e in fen_adherence
            if e.statut in (Statut.FAITE, Statut.FAITE_MODIFIEE)
        )
        adherence_14j = tenues / len(fen_adherence)
    else:
        adherence_14j = 1.0

    douleurs = tuple(
        DouleurSignalee(zone=e.douleur.zone, niveau=e.douleur.niveau, date=e.date)
        for e in fenetre(params.i("etat.fenetre_douleur_jours"))
        if e.douleur is not None
    )

    premiere = min((e.date for e in executions), default=None)
    semaines_historique = (
        (date_reference - premiere).days / 7.0 if premiere is not None else 0.0
    )

    return Etat(
        athlete_id=athlete_id,
        date_reference=date_reference,
        semaines_historique=semaines_historique,
        ctl=ctl,
        atl=atl,
        volume_7j=volume_7j,
        volume_max_12sem=volume_max_12sem,
        temps_zone_7j=temps_zone_7j,
        charge_ecc_7j=charge_ecc_7j,
        jours_depuis_ecc=jours_depuis_ecc,
        a_deja_fait=a_deja_fait,
        srpe_ratio=srpe_ratio,
        srpe_ratio_7j=srpe_ratio_7j,
        exposition_21j=exposition_21j,
        adherence_14j=adherence_14j,
        douleurs_recentes=douleurs,
    )
