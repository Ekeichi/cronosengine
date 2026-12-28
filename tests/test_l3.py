"""L3 (spec §2) — drapeaux, table de decision, hysteresis, plafond, escalade."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

import fixtures as fx
from cronos.etat import DouleurSignalee
from cronos.l3 import (
    Declencheur,
    Drapeau,
    HistoriqueL3,
    JourL3,
    action_nominale,
    decider,
    degrader,
    evaluer_escalade,
    lever_drapeaux,
    remplacer,
)
from cronos.readiness import (
    CANAL_VIDE,
    AccesReadinessInterdit,
    CanalReadiness,
    EcartBaseline,
    Readiness,
)
from cronos.types import Action, Niveau, SlotType, Zone

PARAMS = fx.params()
CATALOGUE = fx.catalogue()
JOUR = date(2026, 4, 15)


def readiness(**champs) -> Readiness:
    return Readiness(date=JOUR, **champs)


def ecart(delta: float, sd: float = 1.0, n: int = 30) -> EcartBaseline:
    return EcartBaseline(delta=delta, ecart_type=sd, n_points=n)


def canal(mesure: Readiness | None = None) -> CanalReadiness:
    return CanalReadiness({mesure.date: mesure} if mesure else {}, PARAMS)


def seance_qualite(jour: date = JOUR):
    return fx.seance(
        jour,
        SlotType.QUALITE,
        duree=90.0,
        zones={Zone.Z1: 54.0, Zone.Z3: 36.0},
        archetype_id="seuil_continu",
        est_qualite=True,
        parametres={"n_reps": 4.0},
    )


# ---------------------------------------------------------------------------
# Drapeaux (§2)
# ---------------------------------------------------------------------------


def test_readiness_absente_ne_leve_aucun_drapeau():
    """§1.4 : `si_absente: maintenir`, jamais "degrader par prudence"."""
    assert lever_drapeaux(None, fx.etat(), PARAMS) == []
    assert lever_drapeaux(readiness(), fx.etat(), PARAMS) == []


def test_drapeau_hrv_sous_la_baseline():
    basse = readiness(hrv=ecart(-0.8))
    haute = readiness(hrv=ecart(+0.8))
    assert Drapeau.HRV in lever_drapeaux(basse, fx.etat(), PARAMS)
    assert Drapeau.HRV not in lever_drapeaux(haute, fx.etat(), PARAMS)


def test_le_seuil_hrv_est_un_ecart_type_individuel_pas_une_valeur_brute():
    """§1.4 : "jamais de valeur brute, uniquement un ecart a la baseline"."""
    # Meme delta absolu, ecart-type individuel different -> conclusion differente.
    etroit = readiness(hrv=ecart(-0.4, sd=0.5))  # -0.8 SD
    large = readiness(hrv=ecart(-0.4, sd=2.0))  # -0.2 SD
    assert Drapeau.HRV in lever_drapeaux(etroit, fx.etat(), PARAMS)
    assert Drapeau.HRV not in lever_drapeaux(large, fx.etat(), PARAMS)


def test_une_baseline_trop_courte_ne_declenche_pas():
    """§1.4 : "jamais de declenchement sur un point isole"."""
    isolee = readiness(hrv=ecart(-3.0, n=2))
    assert Drapeau.HRV not in lever_drapeaux(isolee, fx.etat(), PARAMS)


def test_drapeau_fc_repos():
    assert Drapeau.FC_REPOS in lever_drapeaux(
        readiness(fc_repos=ecart(6.0)), fx.etat(), PARAMS
    )
    assert Drapeau.FC_REPOS not in lever_drapeaux(
        readiness(fc_repos=ecart(2.0)), fx.etat(), PARAMS
    )


def test_drapeau_sommeil():
    assert Drapeau.SOMMEIL in lever_drapeaux(
        readiness(dette_sommeil_3j=120.0), fx.etat(), PARAMS
    )
    assert Drapeau.SOMMEIL not in lever_drapeaux(
        readiness(dette_sommeil_3j=60.0), fx.etat(), PARAMS
    )


def test_drapeaux_declaratifs():
    assert Drapeau.COURBATURES in lever_drapeaux(
        readiness(courbatures=4), fx.etat(), PARAMS
    )
    assert Drapeau.SUBJECTIF in lever_drapeaux(readiness(fraicheur=2), fx.etat(), PARAMS)


def test_drapeau_srpe_vient_de_l_etat_pas_du_matin():
    """§2 : "vient de l'etat, pas d'une mesure du matin". C'est le seul drapeau
    disponible quand l'athlete ne porte pas sa montre."""
    charge = fx.etat(srpe_ratio=1.5)
    assert Drapeau.SRPE in lever_drapeaux(None, charge, PARAMS)
    assert Drapeau.SRPE not in lever_drapeaux(None, fx.etat(srpe_ratio=1.0), PARAMS)


# ---------------------------------------------------------------------------
# Table de decision (§2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "n,attendu",
    [
        (0, Action.MAINTENIR),
        (1, Action.MAINTENIR),
        (2, Action.DEGRADER),
        (3, Action.REMPLACER),
        (6, Action.REMPLACER),
    ],
)
def test_table_de_decision(n, attendu):
    assert action_nominale(n, PARAMS) == attendu


def test_deux_drapeaux_degradent_la_seance():
    resultat = decider(
        jour=JOUR,
        seance=seance_qualite(),
        etat=fx.etat(),
        contexte=fx.contexte(),
        canal=canal(readiness(courbatures=4, fraicheur=2)),
        catalogue=CATALOGUE,
        params=PARAMS,
    )
    assert resultat.action is Action.DEGRADER
    assert resultat.seance.degradee
    assert resultat.seance.archetype_id == "seuil_continu"  # meme type


def test_trois_drapeaux_remplacent_la_seance():
    resultat = decider(
        jour=JOUR,
        seance=seance_qualite(),
        etat=fx.etat(),
        contexte=fx.contexte(),
        canal=canal(readiness(courbatures=4, fraicheur=2, dette_sommeil_3j=200.0)),
        catalogue=CATALOGUE,
        params=PARAMS,
    )
    assert resultat.action is Action.REMPLACER
    assert resultat.seance.remplacee
    assert not resultat.seance.est_qualite
    assert CATALOGUE[resultat.seance.archetype_id].intention.value == "aerobie_base"


# ---------------------------------------------------------------------------
# Degradation et remplacement
# ---------------------------------------------------------------------------


def test_degrader_allege_sans_supprimer():
    """§2 : "Jamais supprimee, allegee"."""
    seance = seance_qualite()
    allegee = degrader(seance, CATALOGUE, PARAMS)
    assert allegee.duree > 0
    assert allegee.archetype_id == seance.archetype_id
    assert allegee.parametres["n_reps"] < seance.parametres["n_reps"]


def test_degrader_reduit_la_duree_quand_les_reps_sont_au_plancher():
    seance = seance_qualite()
    au_plancher = replace(seance, parametres={"n_reps": 2.0})
    allegee = degrader(au_plancher, CATALOGUE, PARAMS)
    assert allegee.duree < au_plancher.duree
    assert sum(allegee.temps_par_zone.values()) < sum(au_plancher.temps_par_zone.values())


def test_remplacer_ne_choisit_pas_par_score():
    """INV-04 : la readiness ne selectionne jamais un archetype. Le remplacant
    est le fallback type, quelle que soit la seance remplacee."""
    a = remplacer(seance_qualite(), CATALOGUE, PARAMS)
    autre = fx.seance(JOUR, SlotType.SORTIE_LONGUE, duree=180.0, archetype_id="sl_plate")
    b = remplacer(autre, CATALOGUE, PARAMS)
    assert CATALOGUE[a.archetype_id].intention is CATALOGUE[b.archetype_id].intention


# ---------------------------------------------------------------------------
# Hysteresis et plafond (§2)
# ---------------------------------------------------------------------------


def test_hysteresis_retarde_le_retour_au_nominal():
    """§2 : "2 jours sans drapeau avant retour au nominal"."""
    historique = HistoriqueL3().avec(
        JourL3(date=JOUR - timedelta(days=1), drapeaux=("a", "b"), action=Action.DEGRADER)
    )
    resultat = decider(
        jour=JOUR,
        seance=seance_qualite(),
        etat=fx.etat(),
        contexte=fx.contexte(),
        canal=CANAL_VIDE,  # aucun drapeau aujourd'hui
        catalogue=CATALOGUE,
        historique=historique,
        params=PARAMS,
    )
    assert resultat.drapeaux == ()
    assert resultat.action is Action.DEGRADER
    assert "hysterese" in resultat.raison


def test_hysteresis_relachee_apres_deux_jours_propres():
    historique = HistoriqueL3()
    historique = historique.avec(
        JourL3(date=JOUR - timedelta(days=3), drapeaux=("a", "b"), action=Action.DEGRADER)
    )
    for delta in (2, 1):
        historique = historique.avec(
            JourL3(date=JOUR - timedelta(days=delta), drapeaux=(), action=Action.MAINTENIR)
        )
    resultat = decider(
        jour=JOUR,
        seance=seance_qualite(),
        etat=fx.etat(),
        contexte=fx.contexte(),
        canal=CANAL_VIDE,
        catalogue=CATALOGUE,
        historique=historique,
        params=PARAMS,
    )
    assert resultat.action is Action.MAINTENIR


def test_plafond_deux_degradations_consecutives():
    """§2 : "2 degradations consecutives declenchent une decharge, pas une
    troisieme degradation"."""
    historique = HistoriqueL3()
    for delta in (2, 1):
        historique = historique.avec(
            JourL3(
                date=JOUR - timedelta(days=delta),
                drapeaux=("a", "b"),
                action=Action.DEGRADER,
            )
        )
    resultat = decider(
        jour=JOUR,
        seance=seance_qualite(),
        etat=fx.etat(),
        contexte=fx.contexte(),
        canal=canal(readiness(courbatures=4, fraicheur=2)),
        catalogue=CATALOGUE,
        historique=historique,
        params=PARAMS,
    )
    assert resultat.action is not Action.DEGRADER
    # La decharge appartient a L1 : L3 la demande par escalade.
    declencheurs = {e.declencheur for e in resultat.escalades}
    assert Declencheur.PLAFOND_DEGRADATIONS in declencheurs
    assert any(e.action_proposee == "decharge_anticipee" for e in resultat.escalades)


# ---------------------------------------------------------------------------
# Escalade (§2)
# ---------------------------------------------------------------------------


def test_escalade_sur_drapeaux_persistants():
    historique = HistoriqueL3()
    for delta in (2, 1, 0):
        historique = historique.avec(
            JourL3(date=JOUR - timedelta(days=delta), drapeaux=("a", "b"), action=Action.DEGRADER)
        )
    escalades = evaluer_escalade(
        JOUR, historique, fx.etat(), fx.contexte(), CANAL_VIDE, PARAMS
    )
    assert Declencheur.DRAPEAUX_PERSISTANTS in {e.declencheur for e in escalades}


def test_escalade_sur_hrv_prolongee():
    mesures = {
        JOUR - timedelta(days=d): Readiness(
            date=JOUR - timedelta(days=d), hrv=ecart(-0.9)
        )
        for d in range(6)
    }
    escalades = evaluer_escalade(
        JOUR, HistoriqueL3(), fx.etat(), fx.contexte(),
        CanalReadiness(mesures, PARAMS), PARAMS,
    )
    assert Declencheur.HRV_PROLONGEE in {e.declencheur for e in escalades}


def test_escalade_sur_degradations_repetees():
    historique = HistoriqueL3()
    for delta in (5, 3, 1):
        historique = historique.avec(
            JourL3(date=JOUR - timedelta(days=delta), drapeaux=("a", "b"), action=Action.DEGRADER)
        )
    escalades = evaluer_escalade(
        JOUR, historique, fx.etat(), fx.contexte(), CANAL_VIDE, PARAMS
    )
    assert Declencheur.DEGRADATIONS_REPETEES in {e.declencheur for e in escalades}


def test_escalade_sur_adherence_basse():
    escalades = evaluer_escalade(
        JOUR, HistoriqueL3(), fx.etat(adherence_14j=0.4), fx.contexte(),
        CANAL_VIDE, PARAMS,
    )
    assert Declencheur.ADHERENCE_BASSE in {e.declencheur for e in escalades}


def test_escalade_sur_douleur_en_zone_recidivante():
    from cronos.contexte import ZoneRecidivante

    contexte = fx.contexte(
        zones_recidivantes=(ZoneRecidivante(zone="genou", derniere_date=JOUR),)
    )
    etat = fx.etat(
        douleurs_recentes=(DouleurSignalee(zone="genou", niveau=4, date=JOUR),)
    )
    escalades = evaluer_escalade(
        JOUR, HistoriqueL3(), etat, contexte, CANAL_VIDE, PARAMS
    )
    proposition = next(
        e for e in escalades if e.declencheur == Declencheur.DOULEUR_RECIDIVANTE
    )
    assert "suspension" in proposition.action_proposee


def test_escalade_quand_une_blessure_traine_au_dela_du_delai_de_revue():
    """§3.5 fait de `blessures_en_cours` un filtre dur sur une famille entiere.
    Sans relance, l'athlete y reste enferme indefiniment. Le moteur ne leve
    jamais le filtre seul — il reclame une confirmation."""
    from cronos.contexte import Blessure

    delai = PARAMS.i("escalade.blessure_delai_revue_jours")
    recente = fx.contexte(
        blessures_en_cours=(Blessure(zone="genou", depuis=JOUR - timedelta(days=3)),)
    )
    ancienne = fx.contexte(
        blessures_en_cours=(
            Blessure(zone="genou", depuis=JOUR - timedelta(days=delai + 1)),
        )
    )
    for contexte, attendu in ((recente, False), (ancienne, True)):
        escalades = evaluer_escalade(
            JOUR, HistoriqueL3(), fx.etat(), contexte, CANAL_VIDE, PARAMS
        )
        presente = Declencheur.BLESSURE_A_REVOIR in {
            e.declencheur for e in escalades
        }
        assert presente is attendu


def test_une_blessure_ancienne_reste_bloquante_jusqu_a_confirmation():
    """La relance n'est pas une expiration : le filtre continue de bloquer."""
    from cronos.contexte import Blessure
    from cronos.l2 import filtrer
    from cronos.types import Famille, Phase

    contexte = fx.contexte(
        blessures_en_cours=(
            Blessure(zone="quadriceps", depuis=JOUR - timedelta(days=365)),
        )
    )
    candidats, _ = filtrer(
        CATALOGUE,
        fx.slot(type_=SlotType.DESCENTE, duree=90.0),
        Phase.SPECIFIQUE,
        contexte,
        fx.etat(acquis={"descente_habituation": 3}),
        fx.budgets(),
        PARAMS,
    )
    assert not any(a.famille is Famille.DESCENTE for a in candidats)


def test_une_douleur_forte_sur_une_zone_nouvelle_alerte_aussi():
    """La spec limitait l'alerte aux zones recidivantes : une premiere douleur a
    5/5 passait sous silence (H-12)."""
    etat = fx.etat(
        douleurs_recentes=(DouleurSignalee(zone="epaule", niveau=5, date=JOUR),)
    )
    escalades = evaluer_escalade(
        JOUR, HistoriqueL3(), etat, fx.contexte(), CANAL_VIDE, PARAMS
    )
    assert Declencheur.DOULEUR_FORTE in {e.declencheur for e in escalades}


# ---------------------------------------------------------------------------
# Acces a la readiness (INV-02)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("niveau", [Niveau.L0, Niveau.L1, Niveau.L2])
def test_seul_l3_peut_lire_la_readiness(niveau):
    c = canal(readiness(fraicheur=1))
    with pytest.raises(AccesReadinessInterdit):
        c.pour(niveau, JOUR)
    assert c.pour(Niveau.L3, JOUR) is not None


def test_l1_ne_recoit_que_des_agregats():
    """§2 : L1 lit `readiness` par "agregats d'escalade uniquement"."""
    mesures = {
        JOUR - timedelta(days=d): Readiness(date=JOUR - timedelta(days=d), hrv=ecart(-0.9))
        for d in range(6)
    }
    agregats = CanalReadiness(mesures, PARAMS).agregats_escalade(JOUR, {})
    assert agregats.jours_consecutifs_hrv_basse == 6
    # Des compteurs, jamais une mesure : impossible de remonter a la HRV.
    assert not hasattr(agregats, "hrv")


def test_une_escalade_ne_se_repete_pas_tant_que_l_episode_dure():
    """L'escalade est le SEUL canal de remontee vers L1 (§2), et L1 tranche en
    fin de bloc. Reemettre la meme demande chaque matin pendant une semaine de
    HRV basse noierait le signal — sur une saison simulee, un seul episode
    produisait huit semaines d'escalades quotidiennes."""
    canal = CanalReadiness(
        {
            JOUR - timedelta(days=d): Readiness(
                date=JOUR - timedelta(days=d), hrv=ecart(-0.9)
            )
            for d in range(20)
        },
        PARAMS,
    )
    seance = fx.seance(JOUR, SlotType.QUALITE, duree=60.0)
    historique = HistoriqueL3()
    emissions = []
    for delta in range(8):
        jour = JOUR - timedelta(days=7 - delta)
        resultat = decider(
            jour=jour, seance=fx.seance(jour, SlotType.QUALITE, duree=60.0),
            etat=fx.etat(), contexte=fx.contexte(), canal=canal,
            catalogue=CATALOGUE, historique=historique, params=PARAMS,
        )
        historique = resultat.historique
        emissions += [
            e.declencheur
            for e in resultat.escalades
            if e.declencheur == Declencheur.HRV_PROLONGEE
        ]
    assert seance is not None
    assert 1 <= len(emissions) <= 2, emissions
