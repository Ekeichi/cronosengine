"""Fixtures partagees. Aucune donnee aleatoire : INV-10 exige le determinisme."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from cronos.catalogue import Catalogue, charger_catalogue
from cronos.contexte import Contexte, Descente, Montee, Objectif, ProfilObjectif
from cronos.etat import Acquis, Etat
from cronos.execution import Execution, JournalExecutions
from cronos.params import Params, params_defaut
from cronos.plan import Budgets, Plan, SeancePrevue, SemainePlan, Slot
from cronos.types import (
    Jour,
    Phase,
    SlotType,
    SourceProfil,
    Statut,
    Terrain,
    Zone,
)

LUNDI = date(2026, 3, 2)  # un lundi
COURSE = date(2026, 9, 12)


def catalogue() -> Catalogue:
    return charger_catalogue()


#: Catalogue SYNTHETIQUE, uniquement pour les tests.
#:
#: Le catalogue de production est marathon route : plus aucun archetype n'a de
#: cout excentrique, d'intention de descente ni de terrain en relief. Les
#: mecanismes correspondants existent toujours dans le moteur — budget
#: excentrique, delai de recuperation, slot dedie, chaine de progression — et ne
#: doivent pas devenir du code mort non teste. Ils sont donc exerces ici, sur un
#: catalogue fabrique pour l'occasion.
#:
#: C'est aussi ce qui rend le retour du trail bon marche : les mecanismes sont
#: vivants, il ne manquerait que les archetypes.
_RELIEF = """
version: "test"
archetypes:
  - id: t_facile
    version: "1"
    libelle: "Endurance test"
    famille: endurance
    intention: aerobie_base
    slots_compatibles: [facile]
    phases: [base_1, base_2, specifique, affutage]
    distances_cibles: [court, moyen, long, ultra]
    duree_min: 30
    duree_max: 90
    terrain: []
    cout_ecc: nul
    delai_ecc: 0
    rpe_attendu: 3
    tss_par_min: 0.5
    distribution_zones: {1: 1.0}
  - id: t_cote
    version: "1"
    libelle: "Cote test"
    famille: cote
    intention: force_specifique
    slots_compatibles: [qualite]
    phases: [base_1, base_2, specifique]
    distances_cibles: [moyen, long, ultra]
    duree_min: 45
    duree_max: 90
    terrain: [montee]
    cout_ecc: faible
    delai_ecc: 0
    rpe_attendu: 6
    tss_par_min: 0.9
    distribution_zones: {1: 0.6, 2: 0.4}
    d_plus_par_min: 10
    d_moins_par_min: 10
    profil: {plus_longue_montee: 400, plus_longue_descente: 400, pente_descente_pct: 12}
    bornes: {n_reps_min: 4, n_reps_max: 10, duree_rep: 2, duree_recup: 3}
    chaine: cote
    rang_chaine: 0
  - id: t_descente_1
    version: "1"
    libelle: "Descente d'habituation test"
    famille: descente
    intention: descente
    slots_compatibles: [descente]
    phases: [base_1, base_2, specifique]
    distances_cibles: [court, moyen, long, ultra]
    duree_min: 40
    duree_max: 80
    terrain: [descente_longue]
    cout_ecc: modere
    delai_ecc: 2
    rpe_attendu: 5
    tss_par_min: 0.65
    distribution_zones: {1: 1.0}
    d_plus_par_min: 8
    d_moins_par_min: 8
    profil: {plus_longue_montee: 250, plus_longue_descente: 250, pente_descente_pct: 8}
    bornes: {n_reps_min: 2, n_reps_max: 5, duree_rep: 6, duree_recup: 8}
    chaine: descente
    rang_chaine: 0
  - id: t_descente_2
    version: "1"
    libelle: "Descente technique test"
    famille: descente
    intention: descente
    slots_compatibles: [descente]
    phases: [base_2, specifique]
    distances_cibles: [moyen, long, ultra]
    duree_min: 50
    duree_max: 90
    terrain: [descente_longue, technique]
    cout_ecc: eleve
    delai_ecc: 3
    rpe_attendu: 6
    tss_par_min: 0.75
    distribution_zones: {1: 0.85, 2: 0.15}
    d_plus_par_min: 9
    d_moins_par_min: 9
    profil: {plus_longue_montee: 800, plus_longue_descente: 800, pente_descente_pct: 15,
             pct_distance_pente_sup_20: 0.2, technicite: 4}
    bornes: {n_reps_min: 3, n_reps_max: 6, duree_rep: 7, duree_recup: 9}
    prerequis: {a_deja_fait: {t_descente_1: 3}, volume_7j_min: 260}
    chaine: descente
    rang_chaine: 1
    predecesseur: t_descente_1
"""


def catalogue_relief() -> Catalogue:
    """Catalogue de test portant du relief. Voir `_RELIEF`."""
    import tempfile

    chemin = Path(tempfile.gettempdir()) / "cronos_test_relief.yaml"
    chemin.write_text(_RELIEF, encoding="utf-8")
    return charger_catalogue(chemin)


def params() -> Params:
    return params_defaut()


def objectif(jour: date = COURSE) -> Objectif:
    """Marathon route. Le catalogue de production est marathon seulement."""
    return Objectif(
        date=jour,
        distance_km=42.195,
        d_plus=140.0,
        technicite=1,
        profil=ProfilObjectif(
            source=SourceProfil.ESTIME,
            d_moins=140.0,
            plus_longue_montee=Montee(d_plus=35.0),
            plus_longue_descente=Descente(d_moins=35.0, pente_moyenne_pct=1.5),
            pct_distance_pente_sup_20=0.0,
            temps_estime=190.0,
        ),
    )


def contexte(**surcharges) -> Contexte:
    base = dict(
        athlete_id="ath-001",
        objectif=objectif(),
        jours_disponibles=(
            Jour.MARDI,
            Jour.MERCREDI,
            Jour.JEUDI,
            Jour.SAMEDI,
            Jour.DIMANCHE,
        ),
        duree_max_par_jour={
            Jour.MARDI: 75.0,
            Jour.MERCREDI: 90.0,
            Jour.JEUDI: 75.0,
            Jour.SAMEDI: 240.0,
            Jour.DIMANCHE: 120.0,
        },
        jour_sortie_longue=Jour.SAMEDI,
        terrain_accessible=frozenset({Terrain.PLAT, Terrain.PISTE}),
        anciennete_course=5.0,
        volume_actuel_hebdo=420.0,
        vma=17.0,
    )
    base.update(surcharges)
    return Contexte(**base)


def contexte_relief(**surcharges) -> Contexte:
    """Contexte montagne, pendant de `catalogue_relief`.

    Le contexte de reference est un marathon route : les tests qui exercent les
    mecanismes de relief ont besoin d'un athlete qui y a acces.
    """
    base = dict(
        objectif=Objectif(
            date=COURSE, distance_km=65.0, d_plus=3800.0, technicite=4,
            profil=ProfilObjectif(
                source=SourceProfil.GPX, d_moins=3800.0,
                plus_longue_montee=Montee(d_plus=900.0),
                plus_longue_descente=Descente(d_moins=850.0, pente_moyenne_pct=14.0),
                pct_distance_pente_sup_20=0.22, temps_estime=600.0,
            ),
        ),
        terrain_accessible=frozenset(
            {Terrain.PLAT, Terrain.PISTE, Terrain.MONTEE,
             Terrain.DESCENTE_LONGUE, Terrain.TECHNIQUE}
        ),
        d_plus_accessible=900.0,
    )
    base.update(surcharges)
    return contexte(**base)


def etat(
    jour: date = LUNDI,
    volume_7j: float = 420.0,
    ctl: float = 45.0,
    atl: float = 45.0,
    acquis: dict[str, int] | None = None,
    **surcharges,
) -> Etat:
    a_deja_fait = {
        nom: Acquis(n=n, derniere_date=jour - timedelta(days=30))
        for nom, n in (acquis or {}).items()
    }
    base = dict(
        athlete_id="ath-001",
        date_reference=jour,
        ctl=ctl,
        atl=atl,
        volume_7j=volume_7j,
        jours_depuis_ecc=30,
        a_deja_fait=a_deja_fait,
    )
    base.update(surcharges)
    return Etat(**base)


def budgets(
    duree: float = 480.0, n_qualite: int = 2, d_plus: float = 2200.0, ecc: int = 6
) -> Budgets:
    return Budgets(
        duree_totale=duree, n_qualite=n_qualite, d_plus=d_plus, ecc=ecc
    )


def slot(
    jour: date = LUNDI,
    type_: SlotType = SlotType.QUALITE,
    duree: float = 75.0,
    slot_id: str = "s0",
) -> Slot:
    return Slot(slot_id=slot_id, date=jour, type=type_, duree_dispo=duree)


# ---------------------------------------------------------------------------
# Plans ecrits a la main : le validateur se teste dessus (§4)
# ---------------------------------------------------------------------------


def seance(
    jour: date,
    slot_type: SlotType = SlotType.FACILE,
    duree: float = 60.0,
    zones: dict[Zone, float] | None = None,
    archetype_id: str = "ef_moyenne",
    ecc: int = 1,
    est_qualite: bool = False,
    d_moins: float = 0.0,
    seance_id: str | None = None,
    parametres: dict[str, float] | None = None,
) -> SeancePrevue:
    return SeancePrevue(
        seance_prevue_id=seance_id or f"{archetype_id}-{jour.isoformat()}",
        date=jour,
        slot_type=slot_type,
        archetype_id=archetype_id,
        archetype_version="1",
        duree=duree,
        temps_par_zone=zones or {Zone.Z1: duree},
        d_plus=0.0,
        d_moins=d_moins,
        cout_ecc_points=ecc,
        rpe_attendu=4.0,
        est_qualite=est_qualite,
        parametres=dict(parametres or {}),
    )


def semaine_nominale(
    numero: int = 0,
    debut: date = LUNDI,
    phase: Phase = Phase.BASE_2,
    est_decharge: bool = False,
    facteur: float = 1.0,
) -> SemainePlan:
    """Semaine conforme a §4, ecrite a la main.

    Mardi qualite, jeudi qualite, samedi sortie longue, dimanche facile,
    mercredi et vendredi faciles, lundi repos.
    Volume 420 min, Z1 = 76 %, sortie longue = 33 %.
    """
    d = debut
    seances = (
        seance(
            d + timedelta(days=1),
            SlotType.QUALITE,
            60 * facteur,
            {Zone.Z1: 36 * facteur, Zone.Z3: 24 * facteur},
            "seuil_continu",
            ecc=1,
            est_qualite=True,
        ),
        seance(d + timedelta(days=2), SlotType.FACILE, 50 * facteur, archetype_id="ef_courte"),
        seance(
            d + timedelta(days=3),
            SlotType.QUALITE,
            60 * facteur,
            {Zone.Z1: 42 * facteur, Zone.Z2: 18 * facteur},
            "cote_force_lente",
            ecc=1,
            est_qualite=True,
        ),
        seance(d + timedelta(days=4), SlotType.FACILE, 50 * facteur, archetype_id="ef_courte"),
        seance(
            d + timedelta(days=5),
            SlotType.SORTIE_LONGUE,
            140 * facteur,
            {Zone.Z1: 140 * facteur},
            "sl_plate",
            ecc=1,
        ),
        seance(d + timedelta(days=6), SlotType.FACILE, 60 * facteur, archetype_id="ef_moyenne"),
    )
    return SemainePlan(
        numero=numero,
        debut=debut,
        phase=phase,
        est_decharge=est_decharge,
        budgets=budgets(),
        seances=seances,
        semaine_bloc=(numero % 4) + 1,
    )


def plan_conforme(n_semaines: int = 4) -> Plan:
    """Plan ecrit a la main qui doit passer toutes les regles de §4."""
    semaines = []
    for i in range(n_semaines):
        est_decharge = (i + 1) % 4 == 0
        # -35 % de volume en decharge, intensite proportionnellement maintenue
        # au-dessus du plancher `decharge_intensite_min_ratio`.
        facteur = 0.65 if est_decharge else 1.0
        semaines.append(
            semaine_nominale(
                numero=i,
                debut=LUNDI + timedelta(weeks=i),
                est_decharge=est_decharge,
                facteur=facteur,
            )
        )
    return Plan(
        athlete_id="ath-001",
        date_course=LUNDI + timedelta(weeks=n_semaines + 20),
        semaines=tuple(semaines),
        policy_version="test",
        catalogue_version="test",
    )


def journal(executions: list[Execution]) -> JournalExecutions:
    return JournalExecutions(executions)


def execution(
    jour: date,
    archetype_id: str = "ef_moyenne",
    duree: float = 60.0,
    statut: Statut = Statut.FAITE,
    rpe: float | None = None,
    zones: dict[Zone, float] | None = None,
    prevue_id: str | None = None,
    exec_id: str | None = None,
    **surcharges,
) -> Execution:
    if statut is Statut.NON_PREVUE:
        prevue_id = None
    elif prevue_id is None:
        prevue_id = f"prev-{jour.isoformat()}-{archetype_id}"
    return Execution(
        execution_id=exec_id or f"exec-{jour.isoformat()}-{archetype_id}",
        athlete_id="ath-001",
        date=jour,
        statut=statut,
        duree=duree,
        seance_prevue_id=prevue_id,
        temps_par_zone=zones or {Zone.Z1: duree},
        rpe=rpe,
        archetype_id=archetype_id,
        **surcharges,
    )
