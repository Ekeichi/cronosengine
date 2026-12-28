"""DecisionEvent (spec §5).

"C'est la seule piece du systeme qui ne peut pas etre reconstituee
retroactivement. Elle doit etre correcte des le premier jour."
"""

from __future__ import annotations

import json
from collections import Counter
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


def test_la_generation_emet_une_selection_par_seance():
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    selections = [
        e for e in resultat.journal.evenements if e.action is ActionEvent.SELECTION
    ]
    assert len(selections) == len(resultat.plan.seances)
    assert all(e.niveau is Niveau.L2 for e in resultat.journal.evenements)


def test_la_selection_logue_l_argmax_meme_quand_le_plan_retient_autre_chose():
    """La passe de reconciliation slot/plan (H-01) peut ecarter l'argmax.
    L'evenement de selection ne doit PAS etre amende : sans lui on ignorerait ce
    que le score voulait, et la piste d'audit serait fausse la ou elle sert."""
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    reparations = [
        e for e in resultat.journal.evenements if e.action is ActionEvent.REPARATION
    ]
    assert reparations, "aucune reparation : le test ne prouve rien"

    par_id = {e.decision_id: e for e in resultat.journal.evenements}
    final = {s.seance_prevue_id: s.archetype_id for s in resultat.plan.seances}
    for reparation in reparations:
        origine = par_id[reparation.remplace]
        assert origine.action is ActionEvent.SELECTION
        # L'origine porte le classement et l'argmax, la reparation le plan reel.
        assert origine.candidats
        assert origine.choisi.archetype_id != reparation.choisi.archetype_id
        assert final[reparation.seance_prevue_id] == reparation.choisi.archetype_id
        assert reparation.raison


def test_les_reparations_sont_denombrables_par_regle():
    """C'est l'interet de conserver les deux evenements : une contrainte
    systematiquement en conflit avec le score est une contrainte mal calibree."""
    import re

    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    regles = [
        m
        for e in resultat.journal.evenements
        if e.action is ActionEvent.REPARATION
        for m in re.findall(r"R\d+\w*", e.raison)
    ]
    assert regles, "les raisons de reparation ne citent aucune regle"


def test_chaque_seance_est_retrouvable_par_son_identifiant():
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    for seance in resultat.plan.seances:
        lies = resultat.journal.pour_seance(seance.seance_prevue_id)
        assert lies
        # Le dernier evenement du slot decrit toujours le plan reel.
        assert lies[-1].choisi.archetype_id == seance.archetype_id


def test_le_journal_se_serialise_en_jsonl():
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    lignes = resultat.journal.to_jsonl().splitlines()
    assert len(lignes) == len(resultat.journal.evenements)
    assert all(json.loads(ligne)["niveau"] == "L2" for ligne in lignes)


def test_diversification_et_reparation_ne_sont_pas_le_meme_evenement():
    """Deux causes distinctes de s'ecarter de l'argmax, deux actions distinctes.

    `reparation` : le choix cassait une contrainte de §4 — c'est un CONFLIT
    entre le score et les regles, et son taux est un signal de calibration.
    `diversification` : deux creneaux contraints de la meme semaine auraient
    recu le meme archetype. A l'interieur d'une semaine l'etat ne bouge pas,
    donc les deux creneaux scorent a l'identique et l'argmax est le meme — il
    n'y a aucun conflit, seulement une redondance a eviter.

    Les confondre faisait passer un taux de diversification pour un taux de
    conflit : 21,8 % annonces contre 6,4 % reels.
    """
    import re

    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    actions = Counter(e.action for e in resultat.journal.evenements)
    assert actions[ActionEvent.DIVERSIFICATION] > 0, "le test ne prouve rien"

    for e in resultat.journal.evenements:
        if e.action is ActionEvent.DIVERSIFICATION:
            assert e.raison.startswith("doublon")
            assert not re.findall(r"R\d\d", e.raison)
        elif e.action is ActionEvent.REPARATION:
            # Une reparation cite toujours la regle qu'elle a levee.
            assert re.findall(r"R\d\d", e.raison), e.raison


def test_une_reparation_cite_le_choix_du_score():
    """Un creneau peut etre echange deux fois : l'argmax cite est le premier choix."""
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    choix = {
        e.seance_prevue_id: e.choisi.archetype_id
        for e in resultat.journal.evenements
        if e.action is ActionEvent.SELECTION and e.choisi
    }
    raisons = {
        e.seance_prevue_id: e.raison
        for e in resultat.journal.evenements
        if e.action is ActionEvent.REPARATION
    }
    assert raisons, "le test ne prouve rien"
    for seance_id, raison in raisons.items():
        assert f"(argmax {choix[seance_id]} ->" in raison


def test_le_taux_de_conflit_reste_faible_sur_le_profil_de_reference():
    """Le taux de REPARATION mesure les conflits entre le score et §4. Un taux
    eleve voudrait dire que le score et les regles se contredisent en
    permanence — c'est ce chiffre qu'il faut surveiller avant calibration, pas
    celui des diversifications."""
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    n_reparations = sum(
        1
        for e in resultat.journal.evenements
        if e.action is ActionEvent.REPARATION
    )
    taux = n_reparations / len(resultat.plan.seances)
    assert taux < 0.10, f"{taux:.1%} de conflits score/regles"
