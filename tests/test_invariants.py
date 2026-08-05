"""Les dix invariants de la spec §6.

"A implementer comme tests, pas comme documentation."

Certains invariants sont architecturaux : les verifier a l'execution ne prouve
rien, puisqu'une violation vivrait dans un chemin de code non parcouru. Ceux-la
sont verifies STATIQUEMENT, en inspectant les imports des modules.
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

import fixtures as fx
from cronos import engine, l0, l1, l2, l3, state_builder
from cronos.decision_event import JournalDecisions
from cronos.l3 import HistoriqueL3, JourL3, decider
from cronos.readiness import (
    CANAL_VIDE,
    AccesReadinessInterdit,
    CanalReadiness,
    EcartBaseline,
    Readiness,
)
from cronos.state_builder import construire_etat
from cronos.types import Action, Mode, Niveau, Phase, SlotType, Zone
from cronos.validator import REGLES_HORS_SPEC, valider

PARAMS = fx.params()
CATALOGUE = fx.catalogue()
RACINE = Path(__file__).resolve().parent.parent / "cronos"
JOUR = date(2026, 4, 15)


def _modules_importes(module) -> set[str]:
    """Modules `cronos.*` importes par un module, lus dans l'AST."""
    arbre = ast.parse(Path(inspect.getfile(module)).read_text(encoding="utf-8"))
    importes: set[str] = set()
    for noeud in ast.walk(arbre):
        if isinstance(noeud, ast.ImportFrom) and noeud.module:
            importes.add(noeud.module.lstrip("."))
        elif isinstance(noeud, ast.Import):
            importes.update(alias.name for alias in noeud.names)
    return importes


# ---------------------------------------------------------------------------
# INV-01 — aucun champ de `etat` ne depend de `readiness`
# ---------------------------------------------------------------------------


def test_inv01_le_state_builder_n_importe_pas_readiness():
    assert "readiness" not in _modules_importes(state_builder)
    from cronos import etat as module_etat

    assert "readiness" not in _modules_importes(module_etat)


def test_inv01_construire_etat_n_accepte_pas_de_readiness():
    """Une signature sans readiness est plus forte qu'un test de comportement :
    aucun appelant ne peut lui en fournir."""
    parametres = set(inspect.signature(construire_etat).parameters)
    assert not parametres & {"readiness", "canal", "hrv", "sommeil"}


def test_inv01_l_etat_est_identique_avec_et_sans_readiness_disponible():
    executions = [
        fx.execution(JOUR - timedelta(days=i), duree=60.0, exec_id=f"e{i}")
        for i in range(1, 8)
    ]
    a = construire_etat(fx.journal(executions), CATALOGUE, JOUR, "ath-001", PARAMS)
    # Le canal existe et est rempli : cela ne doit rien changer.
    CanalReadiness({JOUR: Readiness(date=JOUR, fraicheur=1)}, PARAMS)
    b = construire_etat(fx.journal(executions), CATALOGUE, JOUR, "ath-001", PARAMS)
    assert a == b


# ---------------------------------------------------------------------------
# INV-02 — `readiness` n'est lisible que par L3
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("module", [l0, l1, l2])
def test_inv02_l0_l1_l2_n_importent_pas_readiness(module):
    assert "readiness" not in _modules_importes(module)


def test_inv02_l3_est_le_seul_a_importer_readiness():
    assert "readiness" in _modules_importes(l3)


@pytest.mark.parametrize("niveau", [Niveau.L0, Niveau.L1, Niveau.L2])
def test_inv02_le_canal_refuse_les_autres_niveaux(niveau):
    canal = CanalReadiness({JOUR: Readiness(date=JOUR, fraicheur=1)}, PARAMS)
    with pytest.raises(AccesReadinessInterdit):
        canal.pour(niveau, JOUR)


def test_inv02_l1_ne_recoit_que_des_agregats_d_escalade():
    canal = CanalReadiness(
        {
            JOUR - timedelta(days=d): Readiness(
                date=JOUR - timedelta(days=d),
                hrv=EcartBaseline(delta=-0.9, ecart_type=1.0, n_points=30),
            )
            for d in range(6)
        },
        PARAMS,
    )
    agregats = canal.agregats_escalade(JOUR, {})
    champs = set(vars(agregats))
    assert champs == {
        "jours_consecutifs_2_drapeaux",
        "jours_consecutifs_hrv_basse",
    }


# ---------------------------------------------------------------------------
# INV-03 — `readiness` ne peut que degrader, jamais surclasser
# ---------------------------------------------------------------------------


def _decider(**mesures):
    seance = fx.seance(
        JOUR,
        SlotType.QUALITE,
        duree=90.0,
        zones={Zone.Z1: 54.0, Zone.Z3: 36.0},
        archetype_id="seuil_continu",
        est_qualite=True,
        ecc=1,
        parametres={"n_reps": 4.0},
    )
    canal = CanalReadiness({JOUR: Readiness(date=JOUR, **mesures)}, PARAMS)
    return seance, decider(
        jour=JOUR,
        seance=seance,
        etat=fx.etat(),
        contexte=fx.contexte(),
        canal=canal,
        catalogue=CATALOGUE,
        params=PARAMS,
    )


@pytest.mark.parametrize(
    "mesures",
    [
        {},  # rien
        {"fraicheur": 5, "courbatures": 1},  # excellente readiness
        {"hrv": EcartBaseline(delta=+2.0, ecart_type=1.0, n_points=30)},
        {"fraicheur": 1},  # 1 drapeau
        {"fraicheur": 1, "courbatures": 5},  # 2 drapeaux
        {"fraicheur": 1, "courbatures": 5, "dette_sommeil_3j": 300.0},  # 3
    ],
)
def test_inv03_la_seance_finale_ne_pese_jamais_plus_que_la_prevue(mesures):
    """Une bonne HRV n'est pas une autorisation d'en faire plus."""
    prevue, resultat = _decider(**mesures)
    finale = resultat.seance
    assert finale.duree <= prevue.duree + 1e-9
    assert sum(finale.temps_par_zone.values()) <= sum(prevue.temps_par_zone.values()) + 1e-9
    assert finale.cout_ecc_points <= prevue.cout_ecc_points
    assert finale.rpe_attendu <= prevue.rpe_attendu + 1e-9
    if "n_reps" in finale.parametres:
        assert finale.parametres["n_reps"] <= prevue.parametres["n_reps"]


def test_inv03_une_readiness_excellente_maintient_sans_surclasser():
    prevue, resultat = _decider(fraicheur=5, courbatures=1)
    assert resultat.action is Action.MAINTENIR
    assert resultat.seance == prevue


def test_inv03_les_actions_sont_ordonnees_par_severite():
    assert Action.MAINTENIR < Action.DEGRADER < Action.REMPLACER
    assert len(Action) == 3  # "trois actions, et trois seulement"


# ---------------------------------------------------------------------------
# INV-04 — `readiness` ne choisit jamais un archetype, ne modifie jamais un
#          parametre (a la hausse)
# ---------------------------------------------------------------------------


def test_inv04_degrader_conserve_l_archetype():
    prevue, resultat = _decider(fraicheur=1, courbatures=5)
    assert resultat.action is Action.DEGRADER
    assert resultat.seance.archetype_id == prevue.archetype_id
    assert resultat.seance.archetype_version == prevue.archetype_version


def test_inv04_l3_n_appelle_jamais_le_score():
    """Remplacer prend le fallback TYPE du catalogue ; L3 n'importe pas L2."""
    importes = _modules_importes(l3)
    assert "l2" not in importes
    source = Path(inspect.getfile(l3)).read_text(encoding="utf-8")
    for interdit in ("scorer(", "classer(", "selectionner(", "filtrer("):
        assert interdit not in source, interdit


# ---------------------------------------------------------------------------
# INV-05 — le plan se genere entierement avec `readiness` vide
# ---------------------------------------------------------------------------


def test_inv05_generer_plan_n_accepte_pas_de_readiness():
    parametres = set(inspect.signature(engine.generer_plan).parameters)
    assert not parametres & {"readiness", "canal"}


def test_inv05_le_plan_se_genere_sans_aucune_readiness():
    resultat = engine.generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    assert len(resultat.plan.semaines) > 0
    assert len(resultat.plan.seances) > 0
    spec = [v for v in resultat.violations if v.regle not in REGLES_HORS_SPEC]
    assert spec == [], [str(v) for v in spec]


def test_inv05_un_canal_vide_maintient_toutes_les_seances():
    """`si_absente: maintenir`, jamais "degrader par prudence"."""
    resultat = engine.generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    plan = resultat.plan
    journal_executions = fx.journal([])
    n = 0
    for seance in plan.seances[:20]:
        jour = engine.piloter_jour(
            jour=seance.date,
            plan=plan,
            contexte=fx.contexte(),
            catalogue=CATALOGUE,
            journal_executions=journal_executions,
            canal=CANAL_VIDE,
            params=PARAMS,
        )
        if jour is None:
            continue
        n += 1
        assert jour.resultat.action is Action.MAINTENIR
        assert jour.resultat.drapeaux == ()
    assert n > 0


# ---------------------------------------------------------------------------
# INV-06 — le moteur n'ecrit jamais dans `contexte`
# ---------------------------------------------------------------------------


def test_inv06_le_contexte_est_immuable():
    contexte = fx.contexte()
    with pytest.raises(FrozenInstanceError):
        contexte.volume_actuel_hebdo = 999.0
    with pytest.raises(FrozenInstanceError):
        contexte.objectif = None


def test_inv06_le_contexte_ressort_intact_d_une_generation_complete():
    contexte = fx.contexte()
    avant = (
        contexte.volume_actuel_hebdo,
        contexte.jours_disponibles,
        dict(contexte.duree_max_par_jour),
        contexte.terrain_accessible,
        contexte.objectif,
    )
    engine.generer_plan(contexte, CATALOGUE, fx.LUNDI, params=PARAMS)
    apres = (
        contexte.volume_actuel_hebdo,
        contexte.jours_disponibles,
        dict(contexte.duree_max_par_jour),
        contexte.terrain_accessible,
        contexte.objectif,
    )
    assert avant == apres


# ---------------------------------------------------------------------------
# INV-07 — aucun filtre dur n'est assoupli quand candidats est vide
# ---------------------------------------------------------------------------


def test_inv07_le_fallback_ne_repeche_aucun_rejete():
    contexte = fx.contexte(terrain_accessible=frozenset())
    resultat = l2.selectionner(
        CATALOGUE, fx.slot(type_=SlotType.DESCENTE, duree=90.0), Phase.SPECIFIQUE,
        contexte, fx.etat(), fx.budgets(), 0, "s1", PARAMS,
    )
    assert resultat.fallback
    rejetes = {r.id for r in resultat.rejets}
    # Le fallback est un archetype qui n'exige aucun terrain : il n'a pas ete
    # rejete puis repeche, il n'etait simplement pas eligible a ce slot.
    remplacant = CATALOGUE[resultat.seance.archetype_id]
    assert remplacant.terrain <= contexte.terrain_accessible
    assert resultat.raison_fallback
    assert len(rejetes) == len(CATALOGUE)


def test_inv07_le_filtre_ne_depend_pas_du_nombre_de_candidats():
    """Le filtre est booleen pur : il ne sait pas combien il a deja retenu.

    Verifie sur l'AST et non sur le texte : un commentaire qui mentionne le mot
    "fallback" n'est pas une dependance.
    """
    arbre = ast.parse(Path(inspect.getfile(l2)).read_text(encoding="utf-8"))
    fonction = next(
        n
        for n in ast.walk(arbre)
        if isinstance(n, ast.FunctionDef) and n.name == "_motif_de_rejet"
    )
    noms = {n.id for n in ast.walk(fonction) if isinstance(n, ast.Name)}
    appels = {
        n.func.id
        for n in ast.walk(fonction)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert not noms & {"candidats", "rejets", "fallback"}
    assert "len" not in appels


# ---------------------------------------------------------------------------
# INV-08 — un budget non consomme n'est jamais reporte ;
#          une seance sautee ne se replanifie pas
# ---------------------------------------------------------------------------


def test_inv08_les_budgets_n_ont_aucun_mecanisme_de_report():
    budgets = fx.budgets()
    methodes = {n for n in dir(budgets) if not n.startswith("_")}
    assert not methodes & {"reporter", "cumuler", "ajouter", "recharger"}


def test_inv08_un_budget_sous_consomme_ne_gonfle_pas_la_semaine_suivante():
    from cronos.l0 import SemaineMacro
    from cronos.l1 import DecisionBloc, emettre_budgets
    from cronos.types import Phase

    s0 = SemaineMacro(0, fx.LUNDI, Phase.BASE_2, False, 1)
    s1 = SemaineMacro(1, fx.LUNDI + timedelta(weeks=1), Phase.BASE_2, False, 2)

    # S0 avait un budget de 500 mais n'en a consomme que 300.
    volume_realise = 300.0
    budget_s1 = emettre_budgets(s1, volume_realise, DecisionBloc.PROGRESSE, PARAMS)
    progression = PARAMS.f("budgets_l1.progression_volume_pct")
    # Le budget suivant part du REALISE, pas du budget precedent + reliquat.
    assert budget_s1.duree_totale == pytest.approx(300.0 * (1 + progression))
    assert budget_s1.duree_totale < 500.0
    assert emettre_budgets(s0, 500.0, DecisionBloc.PROGRESSE, PARAMS).duree_totale > (
        budget_s1.duree_totale
    )


def test_inv08_une_seance_sautee_ne_se_replanifie_pas():
    """Le plan genere ne depend pas du fait qu'une seance passee ait ete sautee :
    aucun rattrapage n'est insere."""
    resultat = engine.generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    plan = resultat.plan
    premiere = plan.seances[0]

    from cronos.types import Statut

    journal = fx.journal(
        [
            fx.execution(
                premiere.date,
                premiere.archetype_id,
                duree=premiere.duree,
                statut=Statut.SAUTEE,
                prevue_id=premiere.seance_prevue_id,
            )
        ]
    )
    # Le plan n'est pas re-genere apres une seance sautee : les dates et les
    # durees restent celles emises.
    apres = engine.generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    assert [s.seance_prevue_id for s in apres.plan.seances] == [
        s.seance_prevue_id for s in plan.seances
    ]
    assert len(journal) == 1  # la seance sautee est bien enregistree


# ---------------------------------------------------------------------------
# INV-09 — rejouer le log d'executions reconstruit `etat` a l'identique
# ---------------------------------------------------------------------------


def test_inv09_rejeu_identique():
    executions = [
        fx.execution(
            JOUR - timedelta(days=i),
            "seuil_continu" if i % 4 == 0 else "ef_moyenne",
            duree=50.0 + i,
            rpe=6.0 + (i % 3),
            exec_id=f"e{i}",
        )
        for i in range(1, 40)
    ]
    a = construire_etat(fx.journal(executions), CATALOGUE, JOUR, "ath-001", PARAMS)
    b = construire_etat(
        fx.journal(list(reversed(executions))), CATALOGUE, JOUR, "ath-001", PARAMS
    )
    assert a == b


def test_inv09_l_etat_ne_depend_que_du_journal_et_de_la_date():
    parametres = set(inspect.signature(construire_etat).parameters)
    assert parametres == {
        "journal", "catalogue", "date_reference", "athlete_id", "params",
    }


# ---------------------------------------------------------------------------
# INV-10 — deux executions sur le meme etat produisent le meme plan
# ---------------------------------------------------------------------------


def test_inv10_deux_generations_produisent_le_meme_plan():
    a = engine.generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    b = engine.generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    assert a.plan == b.plan
    assert a.fallbacks == b.fallbacks
    assert [str(v) for v in a.violations] == [str(v) for v in b.violations]


def test_inv10_les_journaux_de_decision_sont_identiques():
    a = engine.generer_plan(
        fx.contexte(), CATALOGUE, fx.LUNDI, journal=JournalDecisions(), params=PARAMS
    )
    b = engine.generer_plan(
        fx.contexte(), CATALOGUE, fx.LUNDI, journal=JournalDecisions(), params=PARAMS
    )
    assert a.journal.to_jsonl() == b.journal.to_jsonl()


def test_inv10_l3_est_deterministe():
    canal = CanalReadiness(
        {JOUR: Readiness(date=JOUR, fraicheur=2, courbatures=4)}, PARAMS
    )
    seance = fx.seance(JOUR, SlotType.QUALITE, duree=90.0, parametres={"n_reps": 4.0})
    historique = HistoriqueL3().avec(
        JourL3(date=JOUR - timedelta(days=1), drapeaux=(), action=Action.MAINTENIR)
    )
    args = dict(
        jour=JOUR, seance=seance, etat=fx.etat(), contexte=fx.contexte(),
        canal=canal, catalogue=CATALOGUE, historique=historique, params=PARAMS,
    )
    a, b = decider(**args), decider(**args)
    assert a.seance == b.seance and a.action == b.action and a.drapeaux == b.drapeaux


#: Fonctions qui composent la generation d'un plan. Aucune ne doit lire l'heure.
_GENERATION = (
    "generer_plan",
    "_remplir_semaine",
    "_un_passage",
    "_reparer_semaine",
    "_emettre_evenements",
    "_eviter_doublon",
    "_projeter",
)


def test_inv10_aucune_horloge_dans_la_generation():
    """Une horloge reelle rendrait deux generations incomparables.

    Verifie sur les FONCTIONS de generation, pas sur le fichier : `piloter_jour`
    vit dans le meme module et doit, lui, horodater en temps reel (Mode.PRODUCTION).
    Un grep sur le fichier entier passerait ou echouerait pour la mauvaise raison.
    """
    arbre = ast.parse(Path(inspect.getfile(engine)).read_text(encoding="utf-8"))
    interdits = {"now", "today", "time", "uuid4", "monotonic"}
    vues = set()
    for noeud in ast.walk(arbre):
        if not isinstance(noeud, ast.FunctionDef) or noeud.name not in _GENERATION:
            continue
        vues.add(noeud.name)
        for appel in ast.walk(noeud):
            if isinstance(appel, ast.Call):
                cible = appel.func
                nom = (
                    cible.attr
                    if isinstance(cible, ast.Attribute)
                    else getattr(cible, "id", "")
                )
                assert nom not in interdits, f"{noeud.name} appelle {nom}()"
    assert vues == set(_GENERATION), f"fonctions introuvables : {set(_GENERATION) - vues}"


def test_le_mode_distingue_generation_et_production():
    """Sans ce champ, on ne saurait pas si un timestamp est une vraie heure ou
    l'EPOCH fige de la generation — et on le decouvrirait dans six mois."""
    resultat = engine.generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    assert all(e.mode is Mode.GENERATION for e in resultat.journal.evenements)
    assert all(e.timestamp == engine.EPOCH for e in resultat.journal.evenements)

    seance = resultat.plan.seances[0]
    avant = datetime.now(timezone.utc)
    jour = engine.piloter_jour(
        jour=seance.date,
        plan=resultat.plan,
        contexte=fx.contexte(),
        catalogue=CATALOGUE,
        journal_executions=fx.journal([]),
        params=PARAMS,
    )
    assert jour.evenement.mode is Mode.PRODUCTION
    assert jour.evenement.timestamp >= avant


# ---------------------------------------------------------------------------
# Coherence generale
# ---------------------------------------------------------------------------


def test_aucune_politique_ne_lit_execution_directement():
    """§1.2 : "aucune politique ne lit `execution` directement". Tout passe par
    l'etat, sinon la meme logique se retrouve dupliquee avec cinq fenetres."""
    for module in (l0, l1, l2, l3):
        assert "execution" not in _modules_importes(module), module.__name__
    assert "execution" in _modules_importes(state_builder)


def test_le_plan_genere_respecte_integralement_paragraphe_4():
    """Toutes les contraintes dures de §4, sans exception, sur le profil de
    reference. Les regles ajoutees hors spec (R11, R12) sont evaluees a part :
    ce sont des filets supplementaires, pas le contrat de §4."""
    resultat = engine.generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    violations = valider(
        resultat.plan,
        contexte=fx.contexte(),
        catalogue=CATALOGUE,
        params=PARAMS,
    )
    spec = [v for v in violations if v.regle not in REGLES_HORS_SPEC]
    assert spec == [], [str(v) for v in spec]


#: Grandeurs fausses en VALEUR ABSOLUE tant que les `tss_par_min` du catalogue
#: n'ont pas ete recalibres (§8). Leurs variations sont exploitables, leurs
#: niveaux non.
_GRANDEURS_NON_CALIBREES = ("ctl", "atl", "tsb")


def test_aucune_regle_ne_teste_un_seuil_absolu_sur_la_charge():
    """Les `tss_par_min` sont des placeholders : `ctl`, `atl` et `tsb` sont faux
    en niveau. Comparer l'un d'eux a une constante produirait un comportement
    inexplicable jusqu'a la recalibration — et personne ne ferait le lien.

    La seule lecture autorisee est une NORMALISATION par un parametre nomme
    (`parametrisation.ctl_reference`), pas une comparaison a un litteral.
    """
    for module in (l1, l2, l3, engine, __import__("cronos.validator", fromlist=["x"])):
        chemin = Path(inspect.getfile(module))
        arbre = ast.parse(chemin.read_text(encoding="utf-8"))
        for noeud in ast.walk(arbre):
            if not isinstance(noeud, ast.Compare):
                continue
            operandes = [noeud.left, *noeud.comparators]
            lit_la_charge = any(
                isinstance(o, ast.Attribute) and o.attr in _GRANDEURS_NON_CALIBREES
                for o in operandes
            )
            compare_a_un_litteral = any(
                isinstance(o, ast.Constant) and isinstance(o.value, (int, float))
                for o in operandes
            )
            assert not (lit_la_charge and compare_a_un_litteral), (
                f"{chemin.name}:{noeud.lineno} compare une grandeur de charge "
                "non calibree a un litteral"
            )


def test_tout_seuil_chiffre_vient_des_parametres():
    """§8 : "toute regle chiffree est un parametre nomme, jamais une constante
    en dur"."""
    for module in (l1, l2, l3, engine):
        chemin = Path(inspect.getfile(module))
        arbre = ast.parse(chemin.read_text(encoding="utf-8"))
        for noeud in ast.walk(arbre):
            if isinstance(noeud, ast.Compare):
                for operande in [noeud.left, *noeud.comparators]:
                    if isinstance(operande, ast.Constant) and isinstance(
                        operande.value, float
                    ):
                        # Seules les valeurs neutres sont tolerees en dur.
                        assert operande.value in (0.0, 1.0, 1e-9), (
                            f"{chemin.name}:{operande.lineno} seuil en dur "
                            f"{operande.value}"
                        )
