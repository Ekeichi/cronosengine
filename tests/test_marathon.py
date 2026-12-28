"""Le plan prepare-t-il vraiment un marathon ?

Les autres tests verifient que les regles tiennent. Tous passaient alors que le
volume culminait en semaine 0 et qu'une sortie longue tombait la veille de la
course : un plan peut etre conforme et mauvais. Ceux-ci jugent le resultat.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

import fixtures as fx
from cronos.contexte import Blessure
from cronos.engine import generer_plan, replanifier
from cronos.l1 import DecisionBloc
from cronos.l2 import Raison, filtrer
from cronos.l3 import degrader
from cronos.rendu import allures_de, consigne
from cronos.types import Famille, Jour, Phase, SlotType, Terrain, Zone
from cronos.validator import REGLES_HORS_SPEC, Regle

PARAMS = fx.params()
CATALOGUE = fx.catalogue()


def _generer(debut: date = fx.LUNDI, decisions=None, **surcharges):
    return generer_plan(
        fx.contexte(**surcharges), CATALOGUE, debut,
        decisions_bloc=decisions, params=PARAMS,
    )


def _debut(n_semaines: int) -> date:
    return fx.LUNDI + timedelta(weeks=28 - n_semaines)


def _volumes(resultat) -> list[float]:
    return [w.volume for w in resultat.plan.semaines]


def _sorties_longues(resultat) -> list[float]:
    return [
        s.duree for s in resultat.plan.seances if s.slot_type is SlotType.SORTIE_LONGUE
    ]


# --- progression ---------------------------------------------------------------


def test_le_volume_et_la_sortie_longue_progressent():
    resultat = _generer()
    volumes = _volumes(resultat)
    assert volumes.index(max(volumes)) >= len(volumes) // 2
    assert max(volumes) > 1.15 * volumes[0]
    assert max(_sorties_longues(resultat)) >= 150


def test_un_petit_volume_ne_reste_pas_bloque():
    """Sans qualite dans la semaine de reference, le gel du volume empechait le
    creneau de qualite de s'ouvrir, et le plan ne bougeait plus."""
    resultat = _generer(volume_actuel_hebdo=150.0)
    assert _volumes(resultat)[22] > 1.5 * _volumes(resultat)[4]
    assert any(s.contient_z2_z3 for s in resultat.plan.seances)


@pytest.mark.parametrize("duree, admise", [(70.0, False), (40.0, True)])
def test_une_seance_trop_courte_ne_prend_pas_un_creneau_facile(duree, admise):
    candidats, rejets = filtrer(
        CATALOGUE, fx.slot(type_=SlotType.FACILE, duree=duree), Phase.BASE_2,
        fx.contexte(), fx.etat(), fx.budgets(), PARAMS,
    )
    assert ("recup_active" in {a.id for a in candidats}) is admise
    if not admise:
        assert Raison.TROP_COURTE in {r.raison for r in rejets}


def test_une_regression_est_une_marche_pas_une_pente():
    volumes = _volumes(_generer(decisions={2: DecisionBloc.REGRESSE}))
    avant, bloc = volumes[6], volumes[8:11]
    assert bloc[0] == pytest.approx(0.85 * avant, rel=0.03)
    assert min(bloc) >= 0.80 * avant


def test_replanifier_repart_de_la_derniere_charge_pas_du_volume_declare():
    """Apres un bloc allege, le volume declare en debut de saison ne doit pas
    faire remonter la charge d'un coup."""
    initial = _generer(decisions={1: DecisionBloc.REGRESSE})
    charge = initial.plan.semaines[6].volume
    assert charge < fx.contexte().volume_actuel_hebdo
    reprise = initial.plan.semaines[8].debut
    refait = replanifier(
        initial.plan, fx.contexte(), CATALOGUE, reprise,
        etat=fx.etat(jour=reprise, volume_7j=60.0), params=PARAMS,
    )
    assert refait.plan.semaines[8].volume <= 1.10 * charge


def test_une_decharge_ne_retire_pas_les_prerequis_de_volume():
    apres_decharge = fx.etat(
        volume_7j=200.0, volume_max_12sem=500.0, semaines_historique=20.0,
        acquis={"seuil_continu": 3},
    )
    candidats, _ = filtrer(
        CATALOGUE, fx.slot(), Phase.SPECIFIQUE, fx.contexte(), apres_decharge,
        fx.budgets(), PARAMS,
    )
    assert "seuil_long_plat" in {a.id for a in candidats}


# --- derniers jours ------------------------------------------------------------


@pytest.mark.parametrize("decalage", range(7))
@pytest.mark.parametrize("jour_sl", [Jour.SAMEDI, Jour.DIMANCHE])
def test_rien_de_dur_la_derniere_semaine(decalage, jour_sl):
    """Quel que soit le jour de la course."""
    course = fx.COURSE + timedelta(days=decalage)
    resultat = _generer(objectif=fx.objectif(course), jour_sortie_longue=jour_sl)
    derniers = [s for s in resultat.plan.seances if (course - s.date).days < 7]
    assert derniers
    for s in derniers:
        assert s.slot_type is SlotType.FACILE and s.duree <= 60, (s.date, s.archetype_id)
        assert (course - s.date).days >= 2, "la veille est un jour de repos"
    assert resultat.violations == [], [str(v) for v in resultat.violations]


def test_le_validateur_refuse_une_sortie_longue_la_veille():
    from dataclasses import replace

    from cronos.validator import valider

    plan = fx.plan_conforme()
    sl = plan.semaines[-1].sortie_longue
    plan = replace(plan, date_course=sl.date + timedelta(days=1))
    fautes = [v for v in valider(plan) if v.regle == Regle.AVANT_COURSE]
    assert any(sl.seance_prevue_id in v.seance_ids for v in fautes)


# --- ce que l'athlete declare est pris en compte ---------------------------------


@pytest.mark.parametrize("maximum", [2, 3, 4])
def test_seances_max_semaine_est_respecte_sans_effondrer_le_volume(maximum):
    resultat = _generer(seances_max_semaine=maximum)
    assert max(len(w.seances) for w in resultat.plan.semaines) <= maximum
    volumes = _volumes(resultat)
    assert volumes[24] >= 0.80 * volumes[0]


def test_la_premiere_sortie_longue_part_de_la_plus_longue_declaree():
    sorties = _sorties_longues(_generer(plus_longue_sortie_12m=80.0))
    assert sorties[0] <= 88.0
    for i, duree in enumerate(sorties[1:], start=1):
        assert duree <= 1.10 * max(80.0, *sorties[:i]) + 1e-6
    assert max(sorties) >= 150


@pytest.mark.parametrize(
    "champ, valeur", [("seances_max_semaine", 1), ("plus_longue_sortie_12m", 0.0)]
)
def test_une_declaration_absurde_leve(champ, valeur):
    with pytest.raises(ValueError, match=champ):
        fx.contexte(**{champ: valeur})


def test_sans_piste_l_athlete_recoit_quand_meme_de_la_qualite():
    resultat = _generer(terrain_accessible=frozenset({Terrain.PLAT}))
    assert resultat.fallbacks == []
    assert sum(s.est_qualite for s in resultat.plan.seances) >= 10


def test_un_depart_en_milieu_de_semaine_ne_planifie_rien_dans_le_passe():
    jeudi = fx.LUNDI + timedelta(days=3)
    seances = _generer(debut=jeudi).plan.seances
    assert min(s.date for s in seances) >= jeudi


# --- blessures ---------------------------------------------------------------------


@pytest.mark.parametrize("zone", sorted(PARAMS.d("zones_a_familles_interdites")))
def test_chaque_zone_blessee_bloque_quelque_chose_dans_le_catalogue_reel(zone):
    """Une zone qui n'interdit que des familles absentes du catalogue ne protege
    de rien, sans le dire."""
    interdites = {Famille(f) for f in PARAMS.d("zones_a_familles_interdites")[zone]}
    assert interdites & {a.famille for a in CATALOGUE}


def test_un_genou_blesse_ne_recoit_ni_seuil_ni_allure_de_course():
    blessure = Blessure(zone="genou", depuis=fx.LUNDI)
    resultat = _generer(blessures_en_cours=(blessure,))
    assert not any(s.est_qualite for s in resultat.plan.seances)


def test_une_zone_de_blessure_inconnue_leve():
    with pytest.raises(ValueError, match="mollets"):
        _generer(blessures_en_cours=(Blessure(zone="mollets", depuis=fx.LUNDI),))


# --- seances -----------------------------------------------------------------------


def test_l_allure_de_course_est_celle_de_l_objectif():
    """190 min sur 42,195 km = 4:30/km, pas la fourchette de seuil."""
    contexte = fx.contexte()
    allures = allures_de(contexte, PARAMS)
    vues = {
        s.archetype_id: consigne(s, CATALOGUE, allures)
        for s in _generer().plan.seances
        if CATALOGUE[s.archetype_id].allure_course
    }
    assert set(vues) == {"allure_specifique", "sl_blocs_allure"}
    for ligne in vues.values():
        assert "a allure de course (4:30/km)" in ligne and "seuil" not in ligne


@pytest.mark.parametrize("volume", [250.0, 420.0, 600.0])
def test_chaque_seance_a_blocs_garde_son_echauffement(volume):
    minimum = PARAMS.f("parametrisation.hors_bloc_min")
    for s in _generer(volume_actuel_hebdo=volume).plan.seances:
        bornes = CATALOGUE[s.archetype_id].bornes
        n = s.parametres.get("n_reps", 0)
        duree_rep = s.parametres.get("duree_rep", 0.0)
        if n > bornes.n_reps_min or duree_rep > bornes.duree_rep:
            bloc = n * (duree_rep + bornes.duree_recup) - bornes.duree_recup
            assert s.duree - bloc >= minimum - 1e-6, (s.date, s.archetype_id)


def test_le_besoin_departage_les_seances_de_qualite():
    """Une cible depassee par la premiere seance mettait a zero, pour tous les
    candidats, le terme qui pese 45 % du score."""
    choix = [
        {c.termes["besoin"] for c in e.candidats}
        for e in _generer().journal.evenements
        if e.contexte.slot == "qualite" and len(e.candidats) > 1
    ]
    assert sum(len(besoins) > 1 for besoins in choix) >= len(choix) / 3


def _travail_a_allure_course(semaines) -> dict[str, list[float]]:
    travail: dict[str, list[float]] = {"allure_specifique": [], "sl_blocs_allure": []}
    for semaine in semaines:
        for s in semaine.seances:
            if s.archetype_id in travail:
                travail[s.archetype_id].append(
                    s.parametres["n_reps"] * s.parametres["duree_rep"]
                )
    return travail


def test_le_travail_a_allure_de_course_progresse():
    """La seance cle revenait neuf fois a l'identique : 3 x 15 min."""
    avant = [w for w in _generer().plan.semaines if w.phase is not Phase.AFFUTAGE]
    for archetype_id, travail in _travail_a_allure_course(avant).items():
        assert len(travail) >= 3, archetype_id
        assert travail == sorted(travail), (archetype_id, travail)
        assert travail[-1] >= max(45.0, 1.5 * travail[0]), (archetype_id, travail)
        assert all(travail.count(t) <= 3 for t in travail), (archetype_id, travail)


@pytest.mark.parametrize("n_semaines", [12, 16, 20, 28])
def test_l_affutage_ne_bat_pas_le_record_d_allure_de_course(n_semaines):
    """La plus longue seance a allure de course tombait dix jours avant la course."""
    semaines = _generer(_debut(n_semaines)).plan.semaines
    affutage, avant = (
        max(max(t, default=0.0) for t in _travail_a_allure_course(groupe).values())
        for groupe in (
            [w for w in semaines if w.phase is Phase.AFFUTAGE],
            [w for w in semaines if w.phase is not Phase.AFFUTAGE],
        )
    )
    assert 0 < affutage <= avant


def test_degrader_raccourcit_les_blocs_quand_les_repetitions_sont_au_plancher():
    prevue = next(
        s for s in reversed(_generer().plan.seances)
        if s.archetype_id == "allure_specifique"
    )
    allegee = degrader(prevue, CATALOGUE, PARAMS)
    assert allegee.duree < prevue.duree
    assert allegee.parametres["duree_rep"] < prevue.parametres["duree_rep"]
    travail = allegee.parametres["n_reps"] * allegee.parametres["duree_rep"]
    assert allegee.duree - allegee.temps_par_zone[Zone.Z1] == pytest.approx(travail)


@pytest.mark.parametrize("volume", [150.0, 420.0, 600.0])
@pytest.mark.parametrize("n_semaines", [12, 16, 20, 28])
def test_l_intensite_ne_se_cumule_pas_sur_une_semaine(volume, n_semaines):
    """Seuil, allure de course et sortie longue a blocs montaient a 138 min."""
    resultat = _generer(_debut(n_semaines), volume_actuel_hebdo=volume)
    for semaine in resultat.plan.semaines:
        assert semaine.part_zone_1 >= 0.80 - 1e-9, semaine.numero


_SEMAINE_DIMANCHE = {
    Jour.MARDI: 75.0, Jour.MERCREDI: 75.0, Jour.JEUDI: 75.0,
    Jour.SAMEDI: 75.0, Jour.DIMANCHE: 210.0,
}


@pytest.mark.parametrize(
    ("n_semaines", "profil"),
    [
        (28, {}),
        (16, {}),
        (16, {"seances_max_semaine": 4}),
        (16, {
            "jours_disponibles": tuple(_SEMAINE_DIMANCHE),
            "duree_max_par_jour": _SEMAINE_DIMANCHE,
            "jour_sortie_longue": Jour.DIMANCHE,
        }),
    ],
)
def test_la_phase_specifique_garde_son_allure_de_course(n_semaines, profil):
    """Ramener le cumul sous sa limite ne doit pas couter la seance cle."""
    avec = [
        any(CATALOGUE[s.archetype_id].allure_course for s in w.seances)
        for w in _generer(_debut(n_semaines), **profil).plan.semaines
        if w.phase is Phase.SPECIFIQUE
    ]
    assert sum(avec) > len(avec) / 2, avec


def test_une_regle_hors_spec_ne_cree_pas_de_violation_de_la_spec():
    """En decharge, retirer une qualite pour R15 faisait tomber R05c."""
    jours = {
        Jour.MERCREDI: 60.0, Jour.JEUDI: 75.0, Jour.VENDREDI: 60.0,
        Jour.DIMANCHE: 240.0,
    }
    resultat = _generer(
        _debut(17), jours_disponibles=tuple(jours), duree_max_par_jour=jours,
        jour_sortie_longue=Jour.DIMANCHE, volume_actuel_hebdo=580.0,
    )
    assert {v.regle for v in resultat.violations} <= REGLES_HORS_SPEC
