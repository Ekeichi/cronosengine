"""DecisionEvent (spec §5).

"C'est la seule piece du systeme qui ne peut pas etre reconstituee
retroactivement. Elle doit etre correcte des le premier jour."
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

import fixtures as fx
from cronos.decision_event import (
    EtatSnapshot,
    JournalDecisions,
    Outcome,
    evenement_l2,
    evenement_l3,
)
from cronos.engine import generer_plan
from cronos.etat import Acquis, Etat
from cronos.l2 import selectionner
from cronos.l3 import decider
from cronos.readiness import CANAL_VIDE
from cronos.types import ActionEvent, Niveau, Phase, SlotType, Statut

PARAMS = fx.params()
CATALOGUE = fx.catalogue()
T0 = datetime(2026, 3, 2, 6, 0, tzinfo=timezone.utc)


def _evenement_l2():
    resultat = selectionner(
        CATALOGUE, fx.slot(type_=SlotType.QUALITE, duree=90.0), Phase.SPECIFIQUE,
        fx.contexte(), fx.etat(), fx.budgets(), 0, "s1", PARAMS,
    )
    return resultat, evenement_l2(
        athlete_id="ath-001",
        timestamp=T0,
        resultat=resultat,
        etat=fx.etat(),
        budgets=fx.budgets(),
        phase=Phase.SPECIFIQUE,
        slot_type=SlotType.QUALITE,
        semaine_bloc=2,
        policy_version="0.1.0",
        catalogue_version=CATALOGUE.version,
    )


def test_le_snapshot_est_une_copie_pas_une_reference():
    """§5 : "COPIE, jamais une reference". Sans elle, impossible de reconstituer
    pourquoi une decision a ete prise."""
    a_deja_fait = {"seuil_continu": Acquis(n=2, derniere_date=date(2026, 2, 1))}
    etat = Etat(
        athlete_id="ath-001", date_reference=fx.LUNDI, ctl=40.0,
        a_deja_fait=a_deja_fait,
    )
    snapshot = EtatSnapshot.depuis(etat, fx.budgets())
    assert snapshot.a_deja_fait == {"seuil_continu": 2}

    # On mute l'etat APRES l'emission : le snapshot ne doit pas bouger.
    a_deja_fait["seuil_continu"] = Acquis(n=99, derniere_date=date(2026, 3, 1))
    a_deja_fait["descente_rapide"] = Acquis(n=1, derniere_date=date(2026, 3, 1))
    assert snapshot.a_deja_fait == {"seuil_continu": 2}


def test_l_evenement_l2_porte_les_versions():
    """§8 : les plans deja generes restent interpretables apres modification du
    catalogue."""
    _, evenement = _evenement_l2()
    assert evenement.policy_version == "0.1.0"
    assert evenement.catalogue_version == CATALOGUE.version
    assert evenement.choisi.version == CATALOGUE[evenement.choisi.archetype_id].version


def test_l_evenement_l2_logue_les_candidats_et_les_rejets():
    """§5 : "logger les rejets autant que les retenus"."""
    resultat, evenement = _evenement_l2()
    assert 0 < len(evenement.candidats) <= 5  # top 5
    assert len(evenement.rejetes_par_filtre) == len(resultat.rejets) > 0
    assert all(r.raison for r in evenement.rejetes_par_filtre)
    # Les quatre termes du score sont traces, pas seulement le total.
    assert set(evenement.candidats[0].termes) == {
        "besoin", "specificite", "fraicheur", "progression"
    }


def test_les_rejets_permettent_de_reperer_une_contrainte_mal_calibree():
    """§5 : "une contrainte qui rejette 90 % des candidats en permanence est mal
    calibree" — le comptage doit etre possible depuis les seuls evenements."""
    _, evenement = _evenement_l2()
    from collections import Counter

    comptes = Counter(r.raison for r in evenement.rejetes_par_filtre)
    assert sum(comptes.values()) == len(evenement.rejetes_par_filtre)
    assert len(comptes) >= 1


def test_l_evenement_l3_porte_l_action_et_les_drapeaux():
    resultat = decider(
        jour=date(2026, 4, 15),
        seance=fx.seance(date(2026, 4, 15), SlotType.QUALITE, duree=90.0),
        etat=fx.etat(srpe_ratio=1.5),
        contexte=fx.contexte(),
        canal=CANAL_VIDE,
        catalogue=CATALOGUE,
        params=PARAMS,
    )
    evenement = evenement_l3(
        athlete_id="ath-001",
        jour=date(2026, 4, 15),
        timestamp=T0,
        resultat=resultat,
        etat=fx.etat(srpe_ratio=1.5),
        budgets=fx.budgets(),
        phase=Phase.SPECIFIQUE,
        semaine_bloc=1,
        policy_version="0.1.0",
        catalogue_version=CATALOGUE.version,
    )
    assert evenement.niveau is Niveau.L3
    assert evenement.action is ActionEvent.MAINTENIR
    assert "flag_srpe" in evenement.etat_snapshot.drapeaux
    # L3 ne selectionne pas : aucun candidat n'est logue.
    assert evenement.candidats == ()


def test_outcome_relie_la_decision_a_sa_consequence():
    """§5 : "le seul lien entre une decision et sa consequence"."""
    journal = JournalDecisions()
    _, evenement = _evenement_l2()
    journal.emettre(evenement)

    assert journal.evenements[0].outcome is None
    n = journal.reconcilier(
        "s1",
        Outcome(statut=Statut.FAITE, adherence=1.0, rpe=8.0, srpe_ratio=8.0 / 7.0),
    )
    assert n == 1
    assert journal.evenements[0].outcome.statut is Statut.FAITE


def test_la_reconciliation_ne_mute_pas_l_evenement_d_origine():
    """Le journal reste append-only : `avec_outcome` retourne une copie."""
    _, evenement = _evenement_l2()
    enrichi = evenement.avec_outcome(
        Outcome(statut=Statut.SAUTEE, adherence=0.0, rpe=None, srpe_ratio=None)
    )
    assert evenement.outcome is None
    assert enrichi.outcome is not None
    assert enrichi.decision_id == evenement.decision_id


def test_serialisation_json_complete():
    _, evenement = _evenement_l2()
    charge = json.loads(evenement.to_json())
    for champ in (
        "decision_id", "athlete_id", "timestamp", "niveau", "policy_version",
        "catalogue_version", "contexte", "etat_snapshot", "candidats",
        "rejetes_par_filtre", "choisi", "action", "raison", "outcome",
    ):
        assert champ in charge, champ
    assert charge["etat_snapshot"]["budget_restant"]["ecc"] == fx.budgets().ecc


def test_les_decision_id_sont_deterministes():
    """INV-10 : deux generations identiques doivent produire des journaux
    comparables. Un uuid4 le rendrait impossible."""
    _, a = _evenement_l2()
    _, b = _evenement_l2()
    assert a.decision_id == b.decision_id


def test_la_generation_emet_un_evenement_par_seance():
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    evenements = resultat.journal.evenements
    assert len(evenements) == len(resultat.plan.seances)
    assert all(e.niveau is Niveau.L2 for e in evenements)
    # Chaque seance est retrouvable par son identifiant.
    for seance in resultat.plan.seances:
        lies = resultat.journal.pour_seance(seance.seance_prevue_id)
        assert len(lies) == 1
        assert lies[0].choisi.archetype_id == seance.archetype_id


def test_le_journal_se_serialise_en_jsonl():
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    lignes = resultat.journal.to_jsonl().splitlines()
    assert len(lignes) == len(resultat.journal.evenements)
    assert all(json.loads(ligne)["niveau"] == "L2" for ligne in lignes)
