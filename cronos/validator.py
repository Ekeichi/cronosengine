"""Validateur — contraintes dures du plan (spec §4).

"Le validateur prend un plan et retourne la liste des violations. Il s'ecrit avant
le generateur et se teste sur des plans ecrits a la main."

Il ne corrige rien, ne trie rien, ne pondere rien : il constate. Une contrainte
dure n'est jamais assouplie (§0.4), donc aucune regle ici n'a de mode "avertissement".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations

from .catalogue import Catalogue
from .contexte import Contexte
from .params import Params, params_defaut
from .plan import Plan, SeancePrevue, SemainePlan
from .types import Intention, SlotType, Zone


class Regle:
    """Identifiants des contraintes de §4. Un test par identifiant."""

    Z2_Z3_MAX = "R01_max_3_seances_z2_z3"
    ESPACEMENT_QUALITE = "R02a_48h_entre_qualite"
    ESPACEMENT_ECC = "R02b_72h_entre_ecc_fort"
    QUALITE_APRES_SL = "R03_pas_de_qualite_le_lendemain_de_la_sl"
    PROGRESSION_VOLUME = "R04a_progression_volume_max_10pct"
    VOLUME_ET_INTENSITE = "R04b_jamais_volume_et_intensite"
    DECHARGE_CADENCE = "R05a_decharge_toutes_les_3_a_4_semaines"
    DECHARGE_AMPLEUR = "R05b_decharge_reduction_30_a_40pct"
    DECHARGE_INTENSITE = "R05c_decharge_intensite_partiellement_maintenue"
    SORTIE_LONGUE_PART = "R06_sortie_longue_max_35pct_du_volume"
    JOUR_REPOS = "R07_un_jour_de_repos_complet"
    ZONE_1_SEMAINE = "R08a_zone_1_min_70pct_semaine"
    ZONE_1_BLOC = "R08b_zone_1_min_75pct_bloc_4_semaines"
    NOUVEAUTE_AVANT_COURSE = "R09_aucune_nouveaute_dans_les_10_derniers_jours"
    DESCENTE_SLOT_DEDIE = "R10_la_descente_est_un_slot_dedie"


#: Regles MONOTONES sous ajout de seance : une fois violees, ajouter une seance
#: de plus ne peut pas les reparer. Ce sont les seules evaluables sur une semaine
#: en cours de remplissage. Les autres (part de la sortie longue, plancher Z1,
#: jour de repos) ne se jugent que sur une semaine complete — les evaluer trop tot
#: ferait rejeter des plans corrects.
REGLES_MONOTONES: frozenset[str] = frozenset(
    {
        "R01_max_3_seances_z2_z3",
        "R02a_48h_entre_qualite",
        "R02b_72h_entre_ecc_fort",
        "R03_pas_de_qualite_le_lendemain_de_la_sl",
        "R09_aucune_nouveaute_dans_les_10_derniers_jours",
        "R10_la_descente_est_un_slot_dedie",
    }
)


@dataclass(frozen=True)
class Violation:
    regle: str
    message: str
    semaine: int | None = None
    date: date | None = None
    seance_ids: tuple[str, ...] = ()

    def __str__(self) -> str:
        ou = f" [S{self.semaine}]" if self.semaine is not None else ""
        return f"{self.regle}{ou} : {self.message}"


def _heures_entre(a: SeancePrevue, b: SeancePrevue) -> float:
    """Ecart en heures entre deux seances.

    Le plan est journalier : deux seances le meme jour sont a 0 h, deux seances a
    un jour d'ecart a 24 h. Approximation assumee — CRONOS ne place pas d'horaire.
    """
    return abs((b.date - a.date).days) * 24.0


def _valider_espacements(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R02 : >= 48 h entre qualites, >= 72 h entre charges excentriques fortes.

    Evalue sur la suite continue des seances du plan, pas semaine par semaine :
    sinon la contrainte se percerait a chaque frontiere de semaine.
    """
    violations: list[Violation] = []
    toutes = sorted(
        ((s, w.numero) for w in semaines for s in w.seances),
        key=lambda t: (t[0].date, t[0].seance_prevue_id),
    )
    min_qualite = params.f("validateur.heures_min_entre_qualite")
    min_ecc = params.f("validateur.heures_min_entre_ecc_fort")
    seuil_ecc = params.i("validateur.cout_ecc_fort_seuil")

    qualites = [(s, n) for s, n in toutes if s.est_qualite]
    for (a, na), (b, _) in combinations(qualites, 2):
        ecart = _heures_entre(a, b)
        if ecart < min_qualite:
            violations.append(
                Violation(
                    regle=Regle.ESPACEMENT_QUALITE,
                    message=(
                        f"{a.archetype_id} ({a.date}) et {b.archetype_id} ({b.date}) "
                        f"espacees de {ecart:.0f} h < {min_qualite:.0f} h"
                    ),
                    semaine=na,
                    date=b.date,
                    seance_ids=(a.seance_prevue_id, b.seance_prevue_id),
                )
            )

    ecc_forts = [(s, n) for s, n in toutes if s.cout_ecc_points >= seuil_ecc]
    for (a, na), (b, _) in combinations(ecc_forts, 2):
        ecart = _heures_entre(a, b)
        if ecart < min_ecc:
            violations.append(
                Violation(
                    regle=Regle.ESPACEMENT_ECC,
                    message=(
                        f"charge excentrique forte : {a.archetype_id} ({a.date}) et "
                        f"{b.archetype_id} ({b.date}) espacees de {ecart:.0f} h "
                        f"< {min_ecc:.0f} h"
                    ),
                    semaine=na,
                    date=b.date,
                    seance_ids=(a.seance_prevue_id, b.seance_prevue_id),
                )
            )
    return violations


def _valider_qualite_apres_sl(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R03 : jamais de seance de qualite le lendemain d'une sortie longue."""
    if not params.b("validateur.qualite_interdite_lendemain_sl"):
        return []
    violations: list[Violation] = []
    toutes = [(s, w.numero) for w in semaines for s in w.seances]
    longues = {
        s.date: (s, n) for s, n in toutes if s.slot_type is SlotType.SORTIE_LONGUE
    }
    for s, numero in toutes:
        veille = s.date - timedelta(days=1)
        if s.est_qualite and veille in longues:
            sl = longues[veille][0]
            violations.append(
                Violation(
                    regle=Regle.QUALITE_APRES_SL,
                    message=(
                        f"{s.archetype_id} ({s.date}) est une qualite le lendemain "
                        f"de la sortie longue {sl.archetype_id} ({sl.date})"
                    ),
                    semaine=numero,
                    date=s.date,
                    seance_ids=(sl.seance_prevue_id, s.seance_prevue_id),
                )
            )
    return violations


def _valider_progression(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R04 : progression de volume <= +10 %, et jamais volume ET intensite.

    Une semaine de decharge est exemptee de la borne de progression : elle
    descend, elle ne progresse pas. La semaine qui suit une decharge est comparee
    a la derniere semaine NON de decharge, sinon le retour au nominal apres -35 %
    serait mecaniquement compte comme un bond de +50 %.
    """
    violations: list[Violation] = []
    max_pct = params.f("validateur.progression_volume_max_pct")
    reference: SemainePlan | None = None

    for semaine in semaines:
        if semaine.est_decharge:
            continue
        if reference is not None and reference.volume > 0:
            hausse = (semaine.volume - reference.volume) / reference.volume
            if hausse > max_pct + 1e-9:
                violations.append(
                    Violation(
                        regle=Regle.PROGRESSION_VOLUME,
                        message=(
                            f"volume {semaine.volume:.0f} min vs "
                            f"{reference.volume:.0f} min (S{reference.numero}) "
                            f"= +{hausse:.1%} > +{max_pct:.0%}"
                        ),
                        semaine=semaine.numero,
                    )
                )
            intensite_en_hausse = semaine.temps_intensite > reference.temps_intensite + 1e-9
            volume_en_hausse = semaine.volume > reference.volume + 1e-9
            if volume_en_hausse and intensite_en_hausse:
                violations.append(
                    Violation(
                        regle=Regle.VOLUME_ET_INTENSITE,
                        message=(
                            f"volume ({reference.volume:.0f} -> {semaine.volume:.0f} min) "
                            f"et intensite ({reference.temps_intensite:.0f} -> "
                            f"{semaine.temps_intensite:.0f} min) en hausse la meme semaine"
                        ),
                        semaine=semaine.numero,
                    )
                )
        reference = semaine
    return violations


def _valider_decharges(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R05 : une decharge toutes les 3 a 4 semaines, -30 a -40 %, intensite
    partiellement maintenue."""
    violations: list[Violation] = []
    cadence_min = params.i("validateur.decharge_cadence_min_semaines")
    cadence_max = params.i("validateur.decharge_cadence_max_semaines")
    reduction_min = params.f("validateur.decharge_reduction_min_pct")
    reduction_max = params.f("validateur.decharge_reduction_max_pct")
    ratio_intensite = params.f("validateur.decharge_intensite_min_ratio")

    par_numero = {w.numero: w for w in semaines}
    indices_decharge = [w.numero for w in semaines if w.est_decharge]

    # --- cadence : jamais plus de `cadence_max` semaines de charge d'affilee ---
    consecutives = 0
    for semaine in semaines:
        if semaine.est_decharge:
            consecutives = 0
            continue
        consecutives += 1
        if consecutives > cadence_max:
            violations.append(
                Violation(
                    regle=Regle.DECHARGE_CADENCE,
                    message=(
                        f"{consecutives} semaines de charge consecutives sans "
                        f"decharge (max {cadence_max})"
                    ),
                    semaine=semaine.numero,
                )
            )
    # --- cadence : ni deux decharges trop rapprochees -------------------------
    for precedent, suivant in zip(indices_decharge, indices_decharge[1:]):
        ecart = suivant - precedent
        if ecart < cadence_min:
            violations.append(
                Violation(
                    regle=Regle.DECHARGE_CADENCE,
                    message=(
                        f"decharges S{precedent} et S{suivant} espacees de {ecart} "
                        f"semaine(s) < {cadence_min}"
                    ),
                    semaine=suivant,
                )
            )

    # --- ampleur et intensite -------------------------------------------------
    for numero in indices_decharge:
        semaine = par_numero[numero]
        precedente = par_numero.get(numero - 1)
        if precedente is None or precedente.volume <= 0:
            continue
        reduction = (precedente.volume - semaine.volume) / precedente.volume
        if not (reduction_min - 1e-9 <= reduction <= reduction_max + 1e-9):
            violations.append(
                Violation(
                    regle=Regle.DECHARGE_AMPLEUR,
                    message=(
                        f"reduction de volume {reduction:.1%} hors "
                        f"[{reduction_min:.0%}, {reduction_max:.0%}] "
                        f"({precedente.volume:.0f} -> {semaine.volume:.0f} min)"
                    ),
                    semaine=numero,
                )
            )
        if precedente.temps_intensite > 0:
            garde = semaine.temps_intensite / precedente.temps_intensite
            if garde < ratio_intensite - 1e-9:
                violations.append(
                    Violation(
                        regle=Regle.DECHARGE_INTENSITE,
                        message=(
                            f"intensite maintenue a {garde:.0%} de la semaine "
                            f"precedente < {ratio_intensite:.0%} : la decharge "
                            f"coupe le volume ET l'intensite"
                        ),
                        semaine=numero,
                    )
                )
    return violations


def _valider_zone_1_bloc(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R08b : temps en Z1 >= 75 % sur un bloc glissant de 4 semaines."""
    violations: list[Violation] = []
    taille = params.i("validateur.bloc_zone_1_semaines")
    plancher = params.f("validateur.plancher_zone_1_bloc")
    for debut in range(0, max(0, len(semaines) - taille + 1)):
        bloc = semaines[debut : debut + taille]
        volume = sum(w.volume for w in bloc)
        if volume <= 0:
            continue
        z1 = sum(w.temps_par_zone.get(Zone.Z1, 0.0) for w in bloc)
        part = z1 / volume
        if part < plancher - 1e-9:
            violations.append(
                Violation(
                    regle=Regle.ZONE_1_BLOC,
                    message=(
                        f"bloc S{bloc[0].numero}-S{bloc[-1].numero} : "
                        f"{part:.1%} de Z1 < {plancher:.0%}"
                    ),
                    semaine=bloc[0].numero,
                )
            )
    return violations


def _valider_nouveaute(
    plan: Plan,
    semaines: tuple[SemainePlan, ...],
    connus: frozenset[str],
    params: Params,
) -> list[Violation]:
    """R09 : aucune nouveaute dans les 10 derniers jours avant la course.

    "Nouveaute" = archetype qui n'apparait nulle part avant l'entree dans la
    fenetre, ni plus tot dans le plan, ni dans `a_deja_fait`. Le plan seul ne sait
    pas ce que l'athlete a deja pratique : `connus` transporte cette information.
    """
    jours = params.i("validateur.nouveaute_interdite_jours_avant_course")
    debut_fenetre = plan.date_course - timedelta(days=jours)
    violations: list[Violation] = []

    vus_avant: set[str] = set()
    for semaine in semaines:
        for s in sorted(semaine.seances, key=lambda x: (x.date, x.seance_prevue_id)):
            if s.date < debut_fenetre:
                vus_avant.add(s.archetype_id)
                continue
            if s.date > plan.date_course:
                continue
            if s.archetype_id not in vus_avant and s.archetype_id not in connus:
                violations.append(
                    Violation(
                        regle=Regle.NOUVEAUTE_AVANT_COURSE,
                        message=(
                            f"{s.archetype_id} apparait pour la premiere fois le "
                            f"{s.date}, a moins de {jours} jours de la course"
                        ),
                        semaine=semaine.numero,
                        date=s.date,
                        seance_ids=(s.seance_prevue_id,),
                    )
                )
    return violations


def _valider_semaine(
    semaine: SemainePlan,
    contexte: Contexte | None,
    catalogue: Catalogue | None,
    params: Params,
) -> list[Violation]:
    violations: list[Violation] = []

    # --- R01 : max 3 seances en Z2 ou Z3 --------------------------------------
    plafond = params.i("validateur.max_seances_z2_z3_semaine")
    n = semaine.n_seances_z2_z3
    if n > plafond:
        violations.append(
            Violation(
                regle=Regle.Z2_Z3_MAX,
                message=f"{n} seances en Z2/Z3 > {plafond}",
                semaine=semaine.numero,
            )
        )

    # --- R06 : sortie longue <= 35 % du volume --------------------------------
    part_max = params.f("validateur.sortie_longue_max_pct_volume")
    sl = semaine.sortie_longue
    if sl is not None and semaine.volume > 0:
        part = sl.duree / semaine.volume
        if part > part_max + 1e-9:
            violations.append(
                Violation(
                    regle=Regle.SORTIE_LONGUE_PART,
                    message=(
                        f"sortie longue {sl.duree:.0f} min = {part:.1%} du volume "
                        f"hebdomadaire > {part_max:.0%}"
                    ),
                    semaine=semaine.numero,
                    date=sl.date,
                    seance_ids=(sl.seance_prevue_id,),
                )
            )

    # --- R07 : un jour de repos complet, sauf demande explicite ---------------
    exempte = contexte is not None and contexte.demande_explicite_sans_repos
    minimum = params.i("validateur.jours_repos_complet_min")
    if not exempte and semaine.n_jours_repos < minimum:
        violations.append(
            Violation(
                regle=Regle.JOUR_REPOS,
                message=(
                    f"{semaine.n_jours_repos} jour(s) de repos complet < {minimum} "
                    "et aucune demande explicite de l'athlete"
                ),
                semaine=semaine.numero,
            )
        )

    # --- R08a : Z1 >= 70 % sur la semaine -------------------------------------
    plancher = params.f("validateur.plancher_zone_1_semaine")
    if semaine.volume > 0 and semaine.part_zone_1 < plancher - 1e-9:
        violations.append(
            Violation(
                regle=Regle.ZONE_1_SEMAINE,
                message=f"{semaine.part_zone_1:.1%} de Z1 < {plancher:.0%}",
                semaine=semaine.numero,
            )
        )

    # --- R10 : la descente est un slot dedie ----------------------------------
    # Lecture retenue : c'est le TRAVAIL de descente qui doit etre dans un slot
    # dedie, pas le denivele negatif brut. Toute seance de trail descend ce
    # qu'elle monte ; plafonner le D- brut ferait echouer n'importe quelle sortie
    # en montagne sans rien dire d'utile. Voir HYPOTHESES.md (H-03).
    if catalogue is not None:
        for s in semaine.seances:
            archetype = catalogue.get(s.archetype_id)
            if archetype is None or archetype.intention is not Intention.DESCENTE:
                continue
            if s.slot_type is not SlotType.DESCENTE:
                violations.append(
                    Violation(
                        regle=Regle.DESCENTE_SLOT_DEDIE,
                        message=(
                            f"{s.archetype_id} est un travail de descente place "
                            f"dans un slot {s.slot_type.value} : la descente "
                            "devient un effet de bord du parcours"
                        ),
                        semaine=semaine.numero,
                        date=s.date,
                        seance_ids=(s.seance_prevue_id,),
                    )
                )
    return violations


def valider(
    plan: Plan,
    contexte: Contexte | None = None,
    archetypes_connus: frozenset[str] | None = None,
    catalogue: Catalogue | None = None,
    params: Params | None = None,
) -> list[Violation]:
    """Retourne la liste des violations de §4. Liste vide = plan conforme.

    `archetypes_connus` : archetypes deja pratiques par l'athlete (typiquement
    `set(etat.a_deja_fait)`). Sans lui, R09 considere que tout archetype non vu
    plus tot dans le plan est une nouveaute.
    """
    params = params or params_defaut()
    semaines = tuple(sorted(plan.semaines, key=lambda w: w.numero))
    connus = frozenset(archetypes_connus or frozenset())

    violations: list[Violation] = []
    for semaine in semaines:
        violations.extend(_valider_semaine(semaine, contexte, catalogue, params))
    violations.extend(_valider_espacements(semaines, params))
    violations.extend(_valider_qualite_apres_sl(semaines, params))
    violations.extend(_valider_progression(semaines, params))
    violations.extend(_valider_decharges(semaines, params))
    violations.extend(_valider_zone_1_bloc(semaines, params))
    violations.extend(_valider_nouveaute(plan, semaines, connus, params))

    violations.sort(
        key=lambda v: (v.semaine if v.semaine is not None else -1, v.regle, v.message)
    )
    return violations


def est_valide(plan: Plan, **kwargs) -> bool:
    return not valider(plan, **kwargs)


def valider_monotone(plan: Plan, **kwargs) -> list[Violation]:
    """Sous-ensemble des regles evaluables sur un plan en cours de construction."""
    return [v for v in valider(plan, **kwargs) if v.regle in REGLES_MONOTONES]
