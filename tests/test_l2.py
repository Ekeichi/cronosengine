"""L2 (spec §3) — filtre, score, parametrisation."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

import fixtures as fx
from cronos.contexte import Blessure
from cronos.etat import Acquis
from cronos.l2 import (
    Raison,
    classer,
    filtrer,
    parametrer,
    scorer,
    selectionner,
    terme_besoin,
    terme_fraicheur,
    terme_progression,
    terme_specificite,
)
from cronos.plan import Budgets
from cronos.types import Famille, Phase, SlotType, Terrain

PARAMS = fx.params()
CATALOGUE = fx.catalogue()
#: Catalogue synthetique portant du relief : le catalogue de production est
#: marathon route, mais les mecanismes doivent rester testes. Voir fixtures.py.
RELIEF = fx.catalogue_relief()


def _filtrer(**surcharges):
    args = dict(
        catalogue=CATALOGUE,
        slot=fx.slot(),
        phase=Phase.BASE_2,
        contexte=fx.contexte(),
        etat=fx.etat(),
        budget=fx.budgets(),
        params=PARAMS,
    )
    args.update(surcharges)
    return filtrer(**args)


def _raisons(rejets) -> dict[str, str]:
    return {r.id: r.raison for r in rejets}


# ---------------------------------------------------------------------------
# 1. Filtre dur (§3.3)
# ---------------------------------------------------------------------------


def test_le_filtre_partitionne_le_catalogue():
    """Booleen pur : chaque archetype est soit candidat, soit rejete, jamais les
    deux, et aucun ne disparait."""
    candidats, rejets = _filtrer()
    assert len(candidats) + len(rejets) == len(CATALOGUE)
    assert set(a.id for a in candidats).isdisjoint(_raisons(rejets))


def test_filtre_slot_incompatible():
    _, rejets = _filtrer(slot=fx.slot(type_=SlotType.QUALITE))
    assert _raisons(rejets)["ef_moyenne"] == Raison.SLOT


def test_filtre_phase_incompatible():
    _, rejets = _filtrer(phase=Phase.BASE_1, slot=fx.slot(type_=SlotType.QUALITE))
    # seuil_continu n'existe qu'a partir de base_2.
    assert _raisons(rejets)["seuil_continu"] == Raison.PHASE


def test_filtre_distance_cible():
    court = fx.contexte(objectif=replace(fx.objectif(), distance_km=12.0))
    _, rejets = _filtrer(
        catalogue=RELIEF, contexte=court, slot=fx.slot(type_=SlotType.QUALITE)
    )
    # t_cote ne cible pas le format court.
    assert _raisons(rejets)["t_cote"] == Raison.DISTANCE


def test_filtre_duree_du_slot():
    _, rejets = _filtrer(slot=fx.slot(type_=SlotType.FACILE, duree=28.0))
    assert _raisons(rejets)["ef_moyenne"] == Raison.DUREE


def test_filtre_terrain_inaccessible():
    plat = fx.contexte(terrain_accessible=frozenset({Terrain.PLAT}))
    _, rejets = _filtrer(
        catalogue=RELIEF, contexte=plat, slot=fx.slot(type_=SlotType.QUALITE)
    )
    assert _raisons(rejets)["t_cote"] == Raison.TERRAIN


def test_filtre_prerequis_de_volume():
    _, rejets = _filtrer(
        etat=fx.etat(volume_7j=0.0),
        contexte=fx.contexte(volume_actuel_hebdo=0.0),
        slot=fx.slot(type_=SlotType.QUALITE),
    )
    assert _raisons(rejets)["seuil_continu"] == Raison.PREREQ_VOLUME


def test_le_profil_declare_remplace_l_etat_au_demarrage_a_froid():
    """§1.1 : le profil sportif est un demarrage a froid. Sans lui, un athlete
    sans historique echoue tous les prerequis de volume."""
    candidats, _ = _filtrer(
        etat=fx.etat(volume_7j=0.0),
        contexte=fx.contexte(volume_actuel_hebdo=420.0),
        slot=fx.slot(type_=SlotType.QUALITE),
    )
    assert "seuil_continu" in {a.id for a in candidats}


def test_filtre_prerequis_a_deja_fait():
    _, rejets = _filtrer(
        catalogue=RELIEF, contexte=fx.contexte_relief(),
        slot=fx.slot(type_=SlotType.DESCENTE, duree=90.0)
    )
    assert _raisons(rejets)["t_descente_2"] == Raison.PREREQ_ACQUIS


def test_le_prerequis_a_deja_fait_s_ouvre_une_fois_acquis():
    etat = fx.etat(acquis={"t_descente_1": 3})
    candidats, _ = _filtrer(
        catalogue=RELIEF, contexte=fx.contexte_relief(),
        slot=fx.slot(type_=SlotType.DESCENTE, duree=90.0), etat=etat
    )
    assert "t_descente_2" in {a.id for a in candidats}


def test_filtre_budget_ecc():
    _, rejets = _filtrer(
        catalogue=RELIEF,
        contexte=fx.contexte_relief(),
        slot=fx.slot(type_=SlotType.DESCENTE, duree=90.0),
        budget=fx.budgets(ecc=1),
        etat=fx.etat(acquis={"t_descente_1": 3}),
    )
    assert _raisons(rejets)["t_descente_2"] == Raison.BUDGET_ECC


def test_filtre_delai_ecc():
    _, rejets = _filtrer(
        catalogue=RELIEF,
        contexte=fx.contexte_relief(),
        slot=fx.slot(type_=SlotType.DESCENTE, duree=90.0, jour=fx.LUNDI),
        etat=fx.etat(acquis={"t_descente_1": 3}, jours_depuis_ecc=1),
    )
    assert _raisons(rejets)["t_descente_2"] == Raison.DELAI_ECC


def test_filtre_contre_indication_est_dur():
    """§3.5 : `contre_indications` est un filtre dur, pas un terme de score."""
    contexte = fx.contexte_relief(contre_indications=frozenset({Famille.DESCENTE}))
    _, rejets = _filtrer(
        catalogue=RELIEF,
        contexte=contexte,
        slot=fx.slot(type_=SlotType.DESCENTE, duree=90.0),
        etat=fx.etat(acquis={"t_descente_1": 3}),
    )
    assert _raisons(rejets)["t_descente_2"] == Raison.CONTRE_INDICATION


def test_filtre_blessure_en_cours_est_dur():
    contexte = fx.contexte_relief(
        blessures_en_cours=(Blessure(zone="quadriceps", depuis=fx.LUNDI),)
    )
    _, rejets = _filtrer(
        catalogue=RELIEF,
        contexte=contexte,
        slot=fx.slot(type_=SlotType.DESCENTE, duree=90.0),
        etat=fx.etat(acquis={"t_descente_1": 3}),
    )
    assert _raisons(rejets)["t_descente_2"] == Raison.BLESSURE


def test_inv07_aucun_assouplissement_quand_les_candidats_sont_vides():
    """INV-07. Le fallback est TYPE, il ne rouvre pas le filtre."""
    contexte = fx.contexte(terrain_accessible=frozenset())
    resultat = selectionner(
        catalogue=CATALOGUE,
        slot=fx.slot(type_=SlotType.DESCENTE, duree=90.0),
        phase=Phase.SPECIFIQUE,
        contexte=contexte,
        etat=fx.etat(),
        budget=fx.budgets(),
        numero_semaine=0,
        seance_prevue_id="s1",
        params=PARAMS,
    )
    assert resultat.fallback
    assert resultat.candidats == ()
    # Le remplacant est une endurance fondamentale, pas un archetype de descente
    # repeche.
    assert CATALOGUE[resultat.seance.archetype_id].intention.value == "aerobie_base"
    # La raison est loggee : c'est l'indicateur de trou de catalogue (§3.3).
    assert resultat.raison_fallback and "aucun candidat" in resultat.raison_fallback


def test_le_fallback_choisit_une_duree_adaptee_au_slot():
    contexte = fx.contexte(terrain_accessible=frozenset())
    court = selectionner(
        CATALOGUE, fx.slot(type_=SlotType.DESCENTE, duree=30.0), Phase.SPECIFIQUE,
        contexte, fx.etat(), fx.budgets(), 0, "s1", PARAMS,
    )
    long = selectionner(
        CATALOGUE, fx.slot(type_=SlotType.DESCENTE, duree=100.0), Phase.SPECIFIQUE,
        contexte, fx.etat(), fx.budgets(), 0, "s2", PARAMS,
    )
    assert court.seance.duree < long.seance.duree


def test_tous_les_rejets_sont_loggues():
    """§5 : "logger les rejets autant que les retenus"."""
    resultat = selectionner(
        CATALOGUE, fx.slot(type_=SlotType.QUALITE), Phase.BASE_2, fx.contexte(),
        fx.etat(), fx.budgets(), 0, "s1", PARAMS,
    )
    total = len(resultat.rejets) + len(resultat.classement)
    assert total == len(CATALOGUE)


# ---------------------------------------------------------------------------
# 2. Score (§3.4)
# ---------------------------------------------------------------------------


def test_les_poids_du_score_somment_a_un():
    poids = PARAMS.d("score.poids")
    assert abs(sum(float(v) for v in poids.values()) - 1.0) < 1e-9
    assert poids["besoin"] == 0.45  # terme dominant


def test_besoin_est_l_ecart_a_la_cible_de_phase():
    archetype = CATALOGUE["seuil_continu"]
    from cronos.types import Intention

    # Aucune exposition au seuil -> deficit maximal.
    jeune = fx.etat(exposition_21j={})
    assert terme_besoin(archetype, Phase.BASE_2, jeune, PARAMS) == 1.0

    # Exposition au-dela de la cible -> deficit nul, jamais negatif.
    sature = fx.etat(exposition_21j={Intention.SEUIL: 0.9})
    assert terme_besoin(archetype, Phase.BASE_2, sature, PARAMS) == 0.0


def test_specificite_croit_avec_la_phase():
    """§3.4 : "quasi nul en base, dominant en specifique". Seule ponderation
    variable dans le temps."""
    archetype = RELIEF["t_descente_2"]
    contexte = fx.contexte_relief()
    valeurs = [
        terme_specificite(archetype, contexte, phase, PARAMS)
        for phase in (Phase.BASE_1, Phase.BASE_2, Phase.SPECIFIQUE)
    ]
    assert valeurs[0] < valeurs[1] < valeurs[2]


def test_specificite_recompense_la_proximite_au_profil_de_course():
    """L'objectif de fixtures : 900 m de montee, 850 m de descente a 14 %."""
    contexte = fx.contexte_relief()
    proche = terme_specificite(RELIEF["t_descente_2"], contexte, Phase.SPECIFIQUE, PARAMS)
    loin = terme_specificite(CATALOGUE["seuil_continu"], contexte, Phase.SPECIFIQUE, PARAMS)
    assert proche > loin


def test_fraicheur_est_maximale_pour_un_archetype_jamais_fait():
    assert terme_fraicheur(CATALOGUE["seuil_continu"], fx.etat(), PARAMS) == 1.0


def test_fraicheur_croit_avec_le_temps_ecoule():
    jour = fx.LUNDI

    def freshness(jours: int) -> float:
        etat = fx.etat(
            jour=jour,
            a_deja_fait={
                "seuil_continu": Acquis(n=1, derniere_date=jour - timedelta(days=jours))
            },
        )
        return terme_fraicheur(CATALOGUE["seuil_continu"], etat, PARAMS)

    assert freshness(0) == 0.0
    assert freshness(1) < freshness(7) < freshness(28)


def test_progression_recompense_le_successeur_d_un_archetype_maitrise():
    """§3.4 : chaine habituation -> technique -> rapide."""
    technique = RELIEF["t_descente_2"]
    novice = fx.etat()
    maitre = fx.etat(acquis={"t_descente_1": 3})
    assert terme_progression(technique, novice, PARAMS) == 0.0
    assert terme_progression(technique, maitre, PARAMS) > 0.0


def test_progression_amorce_la_chaine_puis_s_efface():
    habituation = RELIEF["t_descente_1"]
    assert terme_progression(habituation, fx.etat(), PARAMS) > 0.0
    rodé = fx.etat(acquis={"t_descente_1": 5})
    assert terme_progression(habituation, rodé, PARAMS) == 0.0


def test_le_score_est_la_combinaison_lineaire_des_quatre_termes():
    archetype = CATALOGUE["seuil_continu"]
    candidat = scorer(archetype, Phase.BASE_2, fx.contexte(), fx.etat(), PARAMS)
    poids = PARAMS.d("score.poids")
    attendu = sum(
        float(poids[nom]) * valeur
        for nom, valeur in candidat.termes.as_dict().items()
    )
    assert abs(candidat.score - attendu) < 1e-12


def test_tie_break_deterministe_entre_deux_executions():
    """§3.4 : seed derivee de (athlete_id, numero_semaine). Le `hash()` de Python
    etant sale par process, seul un hash stable tient INV-10."""
    candidats = [
        scorer(a, Phase.BASE_2, fx.contexte(), fx.etat(), PARAMS) for a in CATALOGUE
    ]
    a = [c.id for c in classer(candidats, "ath-001", 3)]
    b = [c.id for c in classer(list(reversed(candidats)), "ath-001", 3)]
    assert a == b


def test_tie_break_depend_de_l_athlete_et_de_la_semaine():
    egaux = [
        scorer(a, Phase.BASE_2, fx.contexte(), fx.etat(), PARAMS) for a in CATALOGUE
    ]
    # Meme scores, seeds differentes : l'ordre des ex aequo doit differer.
    from cronos.l2 import cle_tie_break

    assert cle_tie_break("ath-001", 1, "x") != cle_tie_break("ath-001", 2, "x")
    assert cle_tie_break("ath-001", 1, "x") != cle_tie_break("ath-002", 1, "x")
    assert len(egaux) > 1


# ---------------------------------------------------------------------------
# 3. Parametrisation (§3.5)
# ---------------------------------------------------------------------------


def test_n_reps_interpole_entre_les_bornes_de_l_archetype():
    archetype = CATALOGUE["vo2_intervalles"]  # 8 a 16 reps
    slot = fx.slot(type_=SlotType.QUALITE, duree=75.0)

    debutant = fx.etat(ctl=0.0)
    expert = fx.etat(ctl=100.0, acquis={"vo2_intervalles": 10})

    _, p_debutant = parametrer(archetype, slot, Phase.BASE_2, debutant, fx.budgets(), PARAMS)
    _, p_expert = parametrer(archetype, slot, Phase.BASE_2, expert, fx.budgets(), PARAMS)

    assert p_debutant["n_reps"] == archetype.bornes.n_reps_min
    assert p_expert["n_reps"] == archetype.bornes.n_reps_max
    assert p_debutant["n_reps"] < p_expert["n_reps"]


def test_n_reps_ne_sort_jamais_des_bornes():
    archetype = CATALOGUE["seuil_continu"]
    for ctl in (0.0, 30.0, 60.0, 500.0):
        for n in (0, 1, 4, 50):
            _, p = parametrer(
                archetype,
                fx.slot(type_=SlotType.QUALITE, duree=90.0),
                Phase.BASE_2,
                fx.etat(ctl=ctl, acquis={"seuil_continu": n}),
                fx.budgets(),
                PARAMS,
            )
            assert (
                archetype.bornes.n_reps_min
                <= p["n_reps"]
                <= archetype.bornes.n_reps_max
            )


def test_un_creneau_court_limite_la_duree_du_bloc():
    """55 min, coureur aguerri : 2 x 30 min ne laisserait aucun echauffement."""
    archetype = CATALOGUE["allure_specifique"]
    duree, p = parametrer(
        archetype, fx.slot(type_=SlotType.QUALITE, duree=55.0), Phase.SPECIFIQUE,
        fx.etat(ctl=100.0, acquis={"allure_specifique": 10}), fx.budgets(), PARAMS,
    )
    bloc = p["n_reps"] * (p["duree_rep"] + p["duree_recup"]) - p["duree_recup"]
    assert duree - bloc >= PARAMS.f("parametrisation.hors_bloc_min")


def test_la_parametrisation_est_deterministe():
    archetype = CATALOGUE["seuil_continu"]
    args = (archetype, fx.slot(type_=SlotType.QUALITE, duree=90.0), Phase.BASE_2,
            fx.etat(), fx.budgets(), PARAMS)
    assert parametrer(*args) == parametrer(*args)


def test_la_duree_respecte_les_bornes_de_l_archetype_et_du_slot():
    archetype = CATALOGUE["ef_moyenne"]  # 55 a 110 min
    duree, _ = parametrer(
        archetype, fx.slot(type_=SlotType.FACILE, duree=200.0), Phase.BASE_2,
        fx.etat(), fx.budgets(), PARAMS,
    )
    assert duree == archetype.duree_max


def test_selection_complete_produit_une_seance_coherente():
    resultat = selectionner(
        CATALOGUE, fx.slot(type_=SlotType.QUALITE, duree=90.0), Phase.SPECIFIQUE,
        fx.contexte(), fx.etat(), fx.budgets(), 0, "s1", PARAMS,
    )
    seance = resultat.seance
    archetype = CATALOGUE[seance.archetype_id]
    assert not resultat.fallback
    assert seance.seance_prevue_id == "s1"
    assert archetype.duree_min <= seance.duree <= archetype.duree_max
    assert abs(sum(seance.temps_par_zone.values()) - seance.duree) < 1e-9
    assert seance.archetype_version == archetype.version
    assert len(resultat.candidats) <= 5  # top 5 pour le DecisionEvent


def test_deux_selections_identiques_donnent_le_meme_resultat():
    args = (CATALOGUE, fx.slot(type_=SlotType.QUALITE, duree=90.0), Phase.SPECIFIQUE,
            fx.contexte(), fx.etat(), fx.budgets(), 7, "s1", PARAMS)
    a, b = selectionner(*args), selectionner(*args)
    assert a.seance == b.seance
    assert [c.id for c in a.classement] == [c.id for c in b.classement]


def test_un_budget_epuise_ne_se_reporte_pas():
    """INV-08. `Budgets` n'expose aucun mecanisme de report."""
    budgets = Budgets(duree_totale=300.0, n_qualite=2, d_plus=1000.0, ecc=6)
    apres = budgets.consommer(duree=100.0, qualite=True, d_plus=400.0, ecc=4)
    assert apres.duree_totale == 200.0 and apres.ecc == 2
    assert not hasattr(budgets, "reporter")
    with pytest.raises(AttributeError):
        budgets.duree_totale = 999.0  # frozen : pas de recharge silencieuse


# ---------------------------------------------------------------------------
# Le glouton et le budget ecc (§3.2 ordre de remplissage, §3.3 filtre)
# ---------------------------------------------------------------------------


def test_seul_le_budget_ecc_se_depense_sequentiellement():
    """Les trois autres budgets sont partitionnes par L1 AVANT que L2 ne tourne.

    C'est ce qui empeche un slot rempli tot de manger les minutes d'un slot
    rempli tard : `parametrer` lit `slot.duree_dispo`, jamais le budget courant.
    Si ce test casse, le glouton de L2 devient expose a la famine sur `duree`.
    """
    slot = fx.slot(type_=SlotType.FACILE, duree=60.0)
    arch = CATALOGUE.get("ef_moyenne")
    riche = Budgets(duree_totale=10_000.0, n_qualite=9, d_plus=10_000.0, ecc=9)
    pauvre = Budgets(duree_totale=1.0, n_qualite=0, d_plus=0.0, ecc=9)
    etat = fx.etat()
    assert parametrer(arch, slot, Phase.BASE_2, etat, riche, PARAMS) == parametrer(
        arch, slot, Phase.BASE_2, etat, pauvre, PARAMS
    ), "la parametrisation ne doit dependre que du slot, pas du budget restant"


def _rejet(catalogue, arch_id, slot, budget, contexte, etat, phase=Phase.BASE_2):
    retenus, rejets = filtrer(
        catalogue, slot, phase, contexte, etat, budget, PARAMS
    )
    if arch_id in {a.id for a in retenus}:
        return None
    return next(r.raison for r in rejets if r.id == arch_id)


def test_le_filtre_refuse_un_archetype_que_le_budget_ecc_ne_couvre_pas():
    """Premiere ligne de defense : on ne peut pas depenser ce qu'on n'a pas."""
    slot = fx.slot(type_=SlotType.DESCENTE, duree=70.0)
    cout = RELIEF.get("t_descente_2").cout_ecc_points(PARAMS.d("budgets.cout_ecc"))
    assert cout > 0, "le cas n'a de sens que si l'archetype coute de l'ecc"
    sans_le_sou = Budgets(
        duree_totale=600.0, n_qualite=2, d_plus=2000.0, ecc=cout - 1
    )
    # t_descente_2 exige d'avoir deja pratique t_descente_1 : ce prerequis est
    # teste avant le budget, il masquerait le rejet qu'on veut observer.
    etat = fx.etat(acquis={"t_descente_1": 5})
    assert (
        _rejet(RELIEF, "t_descente_2", slot, sans_le_sou,
               fx.contexte_relief(), etat)
        is Raison.BUDGET_ECC
    )


def test_un_slot_precoce_gourmand_en_ecc_affame_un_slot_tardif():
    """LE risque du glouton, isole et epingle.

    `descente` est servie avant `qualite` (ORDRE_REMPLISSAGE). Rien dans le
    score de la descente ne tient compte de ce qu'elle laisse aux suivants :
    les quatre termes de §3.3 regardent la seance, jamais le reste de la
    semaine. Un argmax couteux fait donc tomber `qualite` en repli.

    Ce test ne decrit pas un bug, il decrit la propriete du glouton, pour
    qu'on sache si elle change. Elle est inoffensive sur le catalogue
    marathon, ou tous les `cout_ecc` valent `nul`.
    """
    table = PARAMS.d("budgets.cout_ecc")
    cout_desc = RELIEF.get("t_descente_2").cout_ecc_points(table)
    cout_qual = RELIEF.get("t_cote").cout_ecc_points(table)
    assert cout_desc > 0 and cout_qual > 0

    # Un budget qui suffit aux deux separement, mais pas aux deux ensemble.
    budget = Budgets(
        duree_totale=600.0, n_qualite=2, d_plus=3000.0,
        ecc=cout_desc + cout_qual - 1,
    )
    slot_q = fx.slot(type_=SlotType.QUALITE, duree=70.0)
    ctx, etat = fx.contexte_relief(), fx.etat()

    assert _rejet(RELIEF, "t_cote", slot_q, budget, ctx, etat) is None, (
        "avant que la descente ne depense, la qualite passe"
    )
    apres = replace(budget, ecc=budget.ecc - cout_desc)
    assert (
        _rejet(RELIEF, "t_cote", slot_q, apres, ctx, etat) is Raison.BUDGET_ECC
    ), "apres, elle ne passe plus : c'est la famine"


def test_le_catalogue_marathon_neutralise_la_famine_ecc():
    """Sur route, tous les archetypes coutent zero : le canal est dormant.

    Si un archetype route se met a couter de l'ecc, la famine ci-dessus
    redevient possible et ce test le signale.
    """
    table = PARAMS.d("budgets.cout_ecc")
    couteux = [
        i for i in CATALOGUE.ids if CATALOGUE.get(i).cout_ecc_points(table) > 0
    ]
    assert not couteux, couteux
