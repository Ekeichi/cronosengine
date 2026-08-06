"""Rendu lisible (`cronos.rendu`).

Cette couche met en phrase ce que la seance porte deja. Elle ne DECIDE rien et
ne calcule aucune charge — c'est ce que ces tests verrouillent.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

import fixtures as fx
from cronos import rendu
from cronos.engine import generer_plan
from cronos.plan import seance_depuis_archetype
from cronos.rendu import consigne, decrire, texte
from cronos.types import SlotType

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
    """
    descente = consigne(_seance("descente_habituation", 70.0, 3), CATALOGUE)
    renfo = consigne(_seance("renfo_general", 45.0, 3), CATALOGUE)
    assert "en descente" in descente
    assert "de travail de force" in renfo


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


def test_le_rendu_ne_lit_ni_l_etat_ni_les_politiques():
    """Changer la formulation d'une consigne ne doit pas pouvoir changer un
    plan : le module ne connait que la seance et le catalogue."""
    arbre = ast.parse(Path(inspect.getfile(rendu)).read_text(encoding="utf-8"))
    importes = {
        n.module.lstrip(".")
        for n in ast.walk(arbre)
        if isinstance(n, ast.ImportFrom) and n.module
    }
    assert importes <= {"__future__", "dataclasses", "catalogue", "plan", "types"}
    for interdit in ("etat", "l0", "l1", "l2", "l3", "engine", "params", "validator"):
        assert interdit not in importes, interdit
