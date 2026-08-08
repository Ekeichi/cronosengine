"""State builder (spec §1.3) — `execution` -> `etat`."""

from __future__ import annotations

import random
from datetime import timedelta

import fixtures as fx
from cronos.etat import CHAMPS_INTERDITS, DERIVATIONS, Etat, champs_etat
from cronos.execution import Douleur, JournalExecutions
from cronos.state_builder import construire_etat
from cronos.types import Intention, Statut, Zone

REF = fx.LUNDI + timedelta(days=30)


def _etat(executions, jour=REF, catalogue=None):
    return construire_etat(
        journal=fx.journal(executions),
        catalogue=catalogue or fx.catalogue(),
        date_reference=jour,
        athlete_id="ath-001",
    )


def test_chaque_champ_declare_sa_derivation():
    """§1.3 : "un champ sans derivation explicite est une observation deguisee
    et n'a rien a faire ici"."""
    manquants = set(champs_etat()) - set(DERIVATIONS)
    assert manquants == set(), f"champs sans derivation declaree : {manquants}"


def test_aucun_champ_interdit_dans_l_etat():
    """§1.3 : "pas de rpe_derniere_seance". §1.4 : le sommeil et la HRV ne
    remontent jamais dans l'etat."""
    presents = set(champs_etat()) & CHAMPS_INTERDITS
    assert presents == set()


def test_tsb_est_calcule_pas_stocke():
    assert "tsb" not in champs_etat()
    etat = Etat(athlete_id="a", date_reference=REF, ctl=50.0, atl=42.0)
    assert etat.tsb == 8.0


def test_volume_7j_ne_compte_que_la_fenetre():
    executions = [
        fx.execution(REF - timedelta(days=3), duree=60.0),
        fx.execution(REF - timedelta(days=20), duree=90.0),  # hors fenetre
    ]
    assert _etat(executions).volume_7j == 60.0


def test_une_seance_sautee_est_enregistree_mais_ne_produit_pas_de_charge():
    """§1.2 : "une seance manquee est une donnee"."""
    faite = fx.execution(REF - timedelta(days=2), duree=60.0)
    sautee = fx.execution(
        REF - timedelta(days=1), duree=60.0, statut=Statut.SAUTEE, exec_id="e-sautee"
    )
    journal = fx.journal([faite, sautee])
    assert len(journal) == 2
    assert _etat([faite, sautee]).volume_7j == 60.0


def test_a_deja_fait_ne_compte_que_le_statut_faite():
    """§1.3 : statut "faite" uniquement. §1.2 : `non_prevue` compte dans la
    charge mais n'incremente pas `a_deja_fait`."""
    executions = [
        fx.execution(REF - timedelta(days=5), "seuil_continu", exec_id="e1"),
        fx.execution(
            REF - timedelta(days=4),
            "seuil_continu",
            statut=Statut.FAITE_MODIFIEE,
            exec_id="e2",
        ),
        fx.execution(
            REF - timedelta(days=3),
            "seuil_continu",
            statut=Statut.NON_PREVUE,
            exec_id="e3",
        ),
        fx.execution(
            REF - timedelta(days=2),
            "seuil_continu",
            statut=Statut.SAUTEE,
            exec_id="e4",
        ),
    ]
    etat = _etat(executions)
    assert etat.n_fois("seuil_continu") == 1
    assert etat.derniere_fois("seuil_continu") == REF - timedelta(days=5)


def test_non_prevue_compte_dans_la_charge():
    executions = [
        fx.execution(
            REF - timedelta(days=2), duree=60.0, statut=Statut.NON_PREVUE
        )
    ]
    etat = _etat(executions)
    assert etat.volume_7j == 60.0
    assert etat.ctl > 0


def test_non_prevue_n_entre_pas_dans_l_adherence():
    """§1.2. Sans cette exclusion, courir en plus ferait baisser l'adherence."""
    prevue_tenue = fx.execution(REF - timedelta(days=3), exec_id="e1")
    hors_plan = fx.execution(
        REF - timedelta(days=2), statut=Statut.NON_PREVUE, exec_id="e2"
    )
    assert _etat([prevue_tenue, hors_plan]).adherence_14j == 1.0


def test_adherence_compte_les_sautees():
    # 6 seances prevues, 3 sautees : au-dessus du minimum interpretable.
    executions = [
        fx.execution(
            REF - timedelta(days=i),
            statut=Statut.SAUTEE if i % 2 else Statut.FAITE,
            exec_id=f"e{i}",
        )
        for i in range(1, 7)
    ]
    assert _etat(executions).adherence_14j == 0.5


def test_l_adherence_n_est_pas_interpretable_sur_une_fenetre_quasi_vide():
    """Meme principe que §1.4 : pas de declenchement sur un point isole. Deux
    seances prevues en debut de plan, dont une sautee, ne font pas une adherence
    de 50 % — elles ne font pas une adherence du tout, et escalader dessus
    declenchait une revision des budgets des la premiere semaine."""
    executions = [
        fx.execution(REF - timedelta(days=4), exec_id="e1"),
        fx.execution(REF - timedelta(days=3), statut=Statut.SAUTEE, exec_id="e2"),
    ]
    assert _etat(executions).adherence_14j == 1.0


def test_jours_depuis_ecc_pointe_la_derniere_seance_a_cout_eleve():
    """Sur le catalogue synthetique : le catalogue de production est marathon
    route, plus aucun archetype n'y porte de cout excentrique."""
    relief = fx.catalogue_relief()
    executions = [
        # t_descente_2 : cout_ecc eleve (4 points)
        fx.execution(REF - timedelta(days=6), "t_descente_2", exec_id="e1"),
        # t_facile : cout_ecc nul, ne doit pas remettre le compteur a zero
        fx.execution(REF - timedelta(days=1), "t_facile", exec_id="e2"),
    ]
    assert _etat(executions, catalogue=relief).jours_depuis_ecc == 6


def test_jours_depuis_ecc_sans_historique_est_une_sentinelle_haute():
    """Sans historique, aucun archetype ne doit etre bloque par `delai_ecc`."""
    assert _etat([]).jours_depuis_ecc >= 999


def test_charge_ecc_7j_somme_les_couts_de_la_fenetre():
    relief = fx.catalogue_relief()
    executions = [
        fx.execution(REF - timedelta(days=2), "t_descente_2", exec_id="e1"),
        fx.execution(REF - timedelta(days=1), "t_descente_1", exec_id="e2"),
    ]
    assert _etat(executions, catalogue=relief).charge_ecc_7j == 4 + 2


def test_srpe_ratio_vaut_1_quand_le_rpe_n_est_pas_declare():
    """§1.2 : "rpe, defaut = rpe attendu de l'archetype". L'absence de mesure
    n'est pas un signal."""
    executions = [fx.execution(REF - timedelta(days=1), "seuil_continu", rpe=None)]
    assert _etat(executions).srpe_ratio == 1.0


def test_srpe_ratio_est_une_mediane_sur_les_dernieres_seances():
    # seuil_continu : rpe_attendu = 7. Deux seances a 9 -> ratio 9/7.
    executions = [
        fx.execution(REF - timedelta(days=3), "seuil_continu", rpe=7.0, exec_id="e1"),
        fx.execution(REF - timedelta(days=2), "seuil_continu", rpe=9.0, exec_id="e2"),
        fx.execution(REF - timedelta(days=1), "seuil_continu", rpe=9.0, exec_id="e3"),
    ]
    assert _etat(executions).srpe_ratio == 9.0 / 7.0


def test_exposition_21j_est_une_part_du_temps_par_intention():
    executions = [
        fx.execution(REF - timedelta(days=5), "ef_moyenne", duree=180.0, exec_id="e1"),
        fx.execution(REF - timedelta(days=4), "seuil_continu", duree=60.0, exec_id="e2"),
    ]
    expo = _etat(executions).exposition_21j
    assert expo[Intention.AEROBIE_BASE] == 0.75
    assert expo[Intention.SEUIL] == 0.25


def test_temps_par_zone_est_quantifie_en_temps():
    """§1.3 : "quantification en TEMPS"."""
    executions = [
        fx.execution(
            REF - timedelta(days=1),
            duree=60.0,
            zones={Zone.Z1: 40.0, Zone.Z3: 20.0},
        )
    ]
    assert _etat(executions).temps_zone_7j == {Zone.Z1: 40.0, Zone.Z3: 20.0}


def test_douleurs_remontent_pour_l_escalade():
    executions = [
        fx.execution(
            REF - timedelta(days=2), douleur=Douleur(zone="genou", niveau=4)
        )
    ]
    douleurs = _etat(executions).douleurs_recentes
    assert len(douleurs) == 1 and douleurs[0].zone == "genou"


def test_ctl_reagit_plus_lentement_que_atl():
    """ewma_42j vs ewma_7j : apres une charge recente, atl > ctl."""
    executions = [
        fx.execution(REF - timedelta(days=i), duree=90.0, exec_id=f"e{i}")
        for i in range(1, 6)
    ]
    etat = _etat(executions)
    assert etat.atl > etat.ctl > 0
    assert etat.tsb < 0


def test_inv09_rejouer_le_log_reconstruit_l_etat_a_l_identique():
    """INV-09, y compris si le journal arrive dans le desordre."""
    executions = [
        fx.execution(
            REF - timedelta(days=i),
            "seuil_continu" if i % 3 else "ef_moyenne",
            duree=45.0 + i,
            rpe=6.0,
            exec_id=f"e{i}",
        )
        for i in range(1, 25)
    ]
    attendu = _etat(executions)

    melange = list(executions)
    random.Random(12345).shuffle(melange)
    assert _etat(melange) == attendu

    # Et une reconstruction par ajouts successifs donne le meme resultat.
    journal = JournalExecutions()
    for e in melange:
        journal = journal.ajouter(e)
    incremental = construire_etat(
        journal=journal,
        catalogue=fx.catalogue(),
        date_reference=REF,
        athlete_id="ath-001",
    )
    assert incremental == attendu


def test_le_journal_est_append_only():
    journal = fx.journal([fx.execution(REF - timedelta(days=1))])
    nouveau = journal.ajouter(fx.execution(REF, exec_id="autre"))
    assert len(journal) == 1 and len(nouveau) == 2


def test_le_journal_refuse_un_execution_id_duplique():
    import pytest

    with pytest.raises(ValueError):
        fx.journal(
            [
                fx.execution(REF - timedelta(days=1), exec_id="x"),
                fx.execution(REF, exec_id="x"),
            ]
        )


def test_l_etat_ignore_les_executions_d_un_autre_athlete():
    from dataclasses import replace as dc_replace

    mienne = fx.execution(REF - timedelta(days=1), duree=60.0, exec_id="e1")
    autre = dc_replace(
        fx.execution(REF - timedelta(days=1), duree=999.0, exec_id="e2"),
        athlete_id="ath-002",
    )
    assert _etat([mienne, autre]).volume_7j == 60.0


# ---------------------------------------------------------------------------
# Lissage : une seance ancienne ne pese pas comme une seance recente
# ---------------------------------------------------------------------------


def _poids_apres(jours: int, champ: str) -> float:
    """Poids residuel d'une seance unique, `jours` apres son execution."""
    seance = fx.execution(REF - timedelta(days=jours), duree=60.0)
    aujourdhui = fx.execution(REF, duree=60.0, exec_id="auj")
    ancienne = getattr(_etat([seance]), champ)
    recente = getattr(_etat([aujourdhui]), champ)
    return ancienne / recente if recente else 0.0


def test_le_poids_d_une_seance_decroit_avec_son_anciennete():
    """C'est tout l'objet d'une moyenne EXPONENTIELLE : une seance vieille de
    quinze jours ne compte pas comme celle d'hier."""
    poids = [_poids_apres(j, "ctl") for j in (0, 3, 7, 15, 30)]
    assert poids == sorted(poids, reverse=True), poids
    assert poids[0] > poids[-1] * 2


def test_le_lissage_suit_la_convention_ewma():
    """`lambda = 2 / (N + 1)`, et non `1 / N`.

    La distinction n'est pas cosmetique : en `1 / 42`, une seance vieille de
    quinze jours pese encore 0,70 dans la charge chronique, contre 0,49 ici —
    la premiere forme decroit environ deux fois trop lentement et surestime la
    charge accumulee.
    """
    params = fx.params()
    for champ in ("ctl", "atl"):
        fenetre = params.i(f"etat.{champ}_fenetre_jours")
        attendu = 2.0 / (fenetre + 1)
        assert abs(params.f(f"etat.{champ}_lissage") - attendu) < 1e-4, champ

    # Verification empirique du poids a quinze jours, sur la charge chronique.
    assert abs(_poids_apres(15, "ctl") - (1 - 2 / 43) ** 15) < 0.02


def test_l_aigu_oublie_plus_vite_que_le_chronique():
    """Sept jours contre quarante-deux : c'est ce qui donne un sens au ratio."""
    assert _poids_apres(7, "atl") < _poids_apres(7, "ctl")
    assert _poids_apres(15, "atl") < 0.05


def test_l_acwr_ne_depend_pas_de_la_calibration_de_la_charge():
    """ACWR = ATL / CTL. Les deux sont des EWMA de la MEME serie de charge : un
    facteur d'echelle sur `tss_par_min` se simplifie dans le rapport.

    C'est la seule grandeur de charge exploitable aujourd'hui — `ctl`, `atl` et
    `tsb` sont faux en niveau tant que les `tss_par_min` sont des placeholders.
    """
    import dataclasses

    from cronos.catalogue import Catalogue

    base = fx.catalogue()
    executions = [
        fx.execution(REF - timedelta(days=i), duree=50.0 + i, exec_id=f"e{i}")
        for i in range(1, 30)
    ]
    ratios = []
    for facteur in (0.5, 1.0, 10.0):
        catalogue = Catalogue(
            [dataclasses.replace(a, tss_par_min=a.tss_par_min * facteur) for a in base],
            version=f"x{facteur}",
        )
        etat = _etat(executions, catalogue=catalogue)
        ratios.append(etat.atl / etat.ctl)
    assert max(ratios) - min(ratios) < 1e-9, ratios
