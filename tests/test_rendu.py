"""Rendu lisible (`cronos.rendu`).

Cette couche met en phrase ce que la seance porte deja. Elle ne DECIDE rien et
ne calcule aucune charge — c'est ce que ces tests verrouillent.
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import replace
from pathlib import Path

import pytest

import fixtures as fx
from cronos import rendu
from cronos.engine import generer_plan
from cronos.plan import seance_depuis_archetype
from cronos.rendu import (
    allure_prescriptible,
    allures_de,
    consigne,
    decrire,
    texte,
)
from cronos.types import SlotType, Zone

PARAMS = fx.params()
CATALOGUE = fx.catalogue()


def _seance(archetype_id: str, duree: float, n_reps: float | None = None):
    archetype = CATALOGUE[archetype_id]
    parametres = {}
    if n_reps is not None:
        parametres = {
            "n_reps": n_reps,
            "duree_rep": archetype.bornes.duree_rep,
            "duree_recup": archetype.bornes.duree_recup,
        }
    return seance_depuis_archetype(
        "s1",
        fx.slot(type_=SlotType.QUALITE, duree=duree),
        archetype,
        duree,
        0,
        parametres,
    )


def test_une_seance_a_intervalles_annonce_ses_repetitions():
    assert consigne(_seance("seuil_continu", 75.0, 4), CATALOGUE) == (
        "4 x 8 min en seuil, recup 3 min"
    )


def test_la_consigne_suit_les_repetitions_reellement_calculees():
    """Le rendu lit la seance, il ne recalcule rien : deux fois moins de
    repetitions, deux fois moins de blocs annonces."""
    court = consigne(_seance("seuil_continu", 75.0, 2), CATALOGUE)
    long = consigne(_seance("seuil_continu", 75.0, 4), CATALOGUE)
    assert court.startswith("2 x 8 min")
    assert long.startswith("4 x 8 min")


def test_une_seance_continue_annonce_son_temps_intense():
    """Sans structure de repetitions, on annonce le temps hors zone 1."""
    seance = seance_depuis_archetype(
        "s1",
        fx.slot(type_=SlotType.SORTIE_LONGUE, duree=120.0),
        CATALOGUE["sl_progressive"],
        120.0,
        2,
        {},
    )
    assert consigne(seance, CATALOGUE) == "18 min en tempo sur la seance"


def test_une_seance_sans_intensite_le_dit_simplement():
    assert consigne(_seance("ef_moyenne", 70.0), CATALOGUE) == (
        "continu en endurance"
    )


def test_des_series_sans_intensite_sont_nommees_par_leur_intention():
    """Une descente d'habituation est a 100 % de zone 1 mais ce n'est pas du
    renforcement : le rendu doit dire "en descente", pas "de travail de force".

    Teste sur le catalogue synthetique — le catalogue de production est marathon
    route et ne contient plus ni descente ni renforcement.
    """
    relief = fx.catalogue_relief()
    archetype = relief["t_descente_1"]
    seance = seance_depuis_archetype(
        "s1", fx.slot(type_=SlotType.DESCENTE, duree=70.0), archetype, 70.0, 2,
        {"n_reps": 3.0, "duree_rep": archetype.bornes.duree_rep,
         "duree_recup": archetype.bornes.duree_recup},
    )
    assert "en descente" in consigne(seance, relief)


def test_la_description_reprend_les_valeurs_de_la_seance_sans_les_recalculer():
    seance = _seance("seuil_continu", 75.0, 3)
    lisible = decrire(seance, CATALOGUE)
    assert lisible.duree_min == round(seance.duree)
    assert lisible.d_plus == round(seance.d_plus)
    assert lisible.rpe == seance.rpe_attendu
    assert lisible.cout_ecc == seance.cout_ecc_points
    assert sum(lisible.zones.values()) == pytest.approx(seance.duree, abs=1.5)


def test_une_seance_pilotee_par_l3_le_signale():
    from dataclasses import replace

    seance = _seance("seuil_continu", 75.0, 3)
    assert "allegee" in decrire(replace(seance, degradee=True), CATALOGUE).detail
    assert "remplacee" in decrire(replace(seance, remplacee=True), CATALOGUE).detail


def test_toutes_les_seances_d_un_plan_se_rendent():
    """Aucun archetype du catalogue ne doit produire un rendu vide ou brut."""
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    for seance in resultat.plan.seances:
        ligne = texte(seance, CATALOGUE)
        lisible = decrire(seance, CATALOGUE)
        assert lisible.titre != seance.archetype_id, "libelle du catalogue manquant"
        assert lisible.consigne and lisible.duree_min > 0
        assert "None" not in ligne and "{" not in ligne


def test_le_rendu_ne_touche_a_aucune_politique():
    """Changer la formulation d'une consigne ne doit pas pouvoir changer un plan.

    Formule en interdiction et non en liste blanche : le module a le droit de
    lire des donnees declaratives (le contexte, les parametres) — ce qu'il ne
    doit jamais toucher, ce sont les politiques et l'etat derive.
    """
    arbre = ast.parse(Path(inspect.getfile(rendu)).read_text(encoding="utf-8"))
    importes = {
        n.module.lstrip(".")
        for n in ast.walk(arbre)
        if isinstance(n, ast.ImportFrom) and n.module
    }
    for interdit in (
        "etat", "state_builder", "l0", "l1", "l2", "l3", "engine",
        "validator", "readiness", "execution",
    ):
        assert interdit not in importes, interdit


# ---------------------------------------------------------------------------
# Allures — uniquement la ou elles ont un sens
# ---------------------------------------------------------------------------


def _allures(vma: float = 16.0):
    return allures_de(replace(fx.contexte(), vma=vma), PARAMS)


def test_sans_vma_aucune_allure_n_est_prescrite():
    """Meme principe que la readiness absente : on ne fabrique pas une
    precision qu'on n'a pas."""
    assert allures_de(replace(fx.contexte(), vma=None), PARAMS) is None
    seance = _seance("seuil_continu", 75.0, 2)
    assert "km" not in consigne(seance, CATALOGUE, None)
    assert decrire(seance, CATALOGUE, None).allure is None


def test_une_seance_de_piste_recoit_son_allure():
    seance = _seance("seuil_continu", 75.0, 2)
    ligne = consigne(seance, CATALOGUE, _allures())
    assert "en seuil a 4:16–4:41/km" in ligne


def test_une_seance_en_relief_ne_recoit_aucune_allure():
    """Sur 2 min de montee raide, la vitesse depend de la pente et pas de
    l'intensite : prescrire une allure y serait faussement precis."""
    relief = fx.catalogue_relief()
    for archetype_id in ("t_cote", "t_descente_1", "t_descente_2"):
        archetype = relief[archetype_id]
        seance = seance_depuis_archetype(
            "s1", fx.slot(type_=SlotType.QUALITE, duree=70.0), archetype, 70.0, 1,
            {"n_reps": 3.0, "duree_rep": archetype.bornes.duree_rep,
             "duree_recup": archetype.bornes.duree_recup},
        )
        assert "km" not in consigne(seance, relief, _allures()), archetype_id
        assert decrire(seance, relief, _allures()).allure is None


def test_un_terrain_vide_recoit_une_allure_seulement_sans_denivele():
    """Le terrain vide signifie "court partout" : c'est le denivele declare qui
    dit si une allure a un sens."""
    footing = CATALOGUE["ef_moyenne"]
    assert footing.terrain == frozenset()
    assert allure_prescriptible(footing)
    assert not allure_prescriptible(replace(footing, d_plus_par_min=4.0))
    assert consigne(_seance("ef_moyenne", 90.0), CATALOGUE, _allures()).endswith("/km")


def test_les_intervalles_vo2_ne_sont_pas_des_sprints():
    """1 min a 100-110 % de VMA, repetee dix fois, n'est pas un sprint."""
    ligne = consigne(_seance("vo2_intervalles", 75.0, 10), CATALOGUE, _allures())
    assert "en VMA a" in ligne and "sprint" not in ligne


def test_une_vma_plus_haute_donne_des_allures_plus_rapides():
    lent = _allures(14.0).fourchette(Zone.Z3)
    rapide = _allures(18.0).fourchette(Zone.Z3)
    assert lent != rapide
    # "4:16" < "5:00" en comparaison lexicale sur mm:ss a une seule minute
    assert rapide < lent


def test_les_allures_s_ordonnent_de_l_endurance_a_la_vma():
    """Plus la zone monte, plus l'allure est rapide — donc le nombre de minutes
    par kilometre descend."""
    allures = _allures()
    bornes = [allures.par_zone[Zone(z)][0] for z in (1, 2, 3, 4, 5)]
    assert bornes == sorted(bornes, reverse=True)


def test_les_allures_ne_changent_pas_le_plan():
    """La couche de rendu est une couche de rendu : deux plans generes pour le
    meme athlete avec et sans VMA sont identiques."""
    from cronos.engine import generer_plan

    sans = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    avec = generer_plan(
        replace(fx.contexte(), vma=16.0), CATALOGUE, fx.LUNDI, params=PARAMS
    )
    assert sans.plan == avec.plan
