"""Orchestration : generation d'un plan complet et pilotage quotidien."""

from __future__ import annotations

from datetime import timedelta

import fixtures as fx
from cronos.engine import generer_plan, piloter_jour
from cronos.execution import JournalExecutions
from cronos.l1 import DecisionBloc
from cronos.l2 import terme_specificite
from cronos.readiness import CanalReadiness, Readiness
import pytest

from cronos.types import Action, Jour, Phase, SlotType, Statut, Terrain
from cronos.validator import Regle

PARAMS = fx.params()
CATALOGUE = fx.catalogue()


def _plan():
    return generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)


def test_le_plan_couvre_jusqu_a_la_course():
    resultat = _plan()
    derniere = resultat.plan.semaines[-1]
    assert derniere.debut <= fx.COURSE <= derniere.fin
    assert derniere.phase is Phase.AFFUTAGE


def test_le_plan_genere_ne_viole_aucune_contrainte_dure():
    resultat = _plan()
    assert resultat.violations == [], [str(v) for v in resultat.violations]


def test_les_fallbacks_restent_marginaux():
    """§3.3 : "les logs de fallback sont l'indicateur principal de trou dans le
    catalogue". Un taux eleve signale un catalogue a completer, pas un bug."""
    resultat = _plan()
    taux = len(resultat.fallbacks) / len(resultat.plan.seances)
    assert taux < 0.15, f"{taux:.0%} de fallbacks :\n" + "\n".join(
        resultat.fallbacks[:10]
    )


def test_chaque_seance_est_materialisee_depuis_un_archetype_du_catalogue():
    """§0.1 : le moteur ne redige jamais une seance."""
    resultat = _plan()
    for seance in resultat.plan.seances:
        archetype = CATALOGUE[seance.archetype_id]
        assert archetype.duree_min <= seance.duree <= archetype.duree_max
        assert abs(sum(seance.temps_par_zone.values()) - seance.duree) < 1e-9


def test_le_plan_ne_depasse_pas_les_budgets_emis():
    resultat = _plan()
    for semaine in resultat.plan.semaines:
        assert semaine.volume <= semaine.budgets.duree_totale + 1e-6
        assert (
            sum(s.cout_ecc_points for s in semaine.seances) <= semaine.budgets.ecc
        )


def test_la_decision_de_bloc_influence_le_volume():
    progresse = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    regresse = generer_plan(
        fx.contexte(),
        CATALOGUE,
        fx.LUNDI,
        decisions_bloc={i: DecisionBloc.REGRESSE for i in range(10)},
        params=PARAMS,
    )
    volume_p = sum(w.volume for w in progresse.plan.semaines[:8])
    volume_r = sum(w.volume for w in regresse.plan.semaines[:8])
    assert volume_r < volume_p


def _seances_de(resultat, phase):
    return [s for w in resultat.plan.semaines if w.phase is phase for s in w.seances]


def test_la_specificite_monte_de_phase_en_phase():
    """§3.4 : le poids de la specificite est "quasi nul en base, dominant en
    specifique". C'est la seule ponderation variable dans le temps, et l'effet
    doit se voir dans les archetypes REELLEMENT retenus.

    Mesure par MINUTE, pas par seance : le volume par seance varie d'une phase a
    l'autre, ce qui masquerait le choix de terrain.
    """
    resultat = _plan()

    def specificite_moyenne(phase) -> float:
        seances = _seances_de(resultat, phase)
        total = sum(s.duree for s in seances)
        return (
            sum(
                terme_specificite(CATALOGUE[s.archetype_id], fx.contexte(), phase, PARAMS)
                * s.duree
                for s in seances
            )
            / total
        )

    valeurs = [
        specificite_moyenne(p)
        for p in (Phase.BASE_1, Phase.BASE_2, Phase.SPECIFIQUE)
    ]
    assert valeurs[0] < valeurs[1] < valeurs[2]


def test_le_denivele_par_minute_monte_vers_la_phase_specifique():
    """La course cible porte 3800 m de D+ : le plan doit grimper de plus en plus
    densement a mesure qu'on s'en approche."""
    resultat = _plan()

    def d_plus_par_min(phase) -> float:
        seances = _seances_de(resultat, phase)
        return sum(s.d_plus for s in seances) / sum(s.duree for s in seances)

    # On compare les extremes, pas chaque palier : le D+ par minute est un
    # PROXY du terme de specificite, pas le terme lui-meme (teste au-dessus). Il
    # depend aussi du terrain disponible et des fallbacks, qui bougent d'une
    # phase a l'autre.
    assert d_plus_par_min(Phase.SPECIFIQUE) > d_plus_par_min(Phase.BASE_1)
    # L'affutage redescend : on ne charge pas le denivele avant une course.
    assert d_plus_par_min(Phase.AFFUTAGE) < d_plus_par_min(Phase.SPECIFIQUE)


def test_le_travail_intense_ne_se_repete_pas_dans_la_semaine():
    """Le terme `fraicheur` gere la monotonie ENTRE semaines : il lit
    `a_deja_fait`, qui ne bouge pas pendant qu'on remplit une semaine. Sans
    garde-fou, mardi et jeudi recevraient la meme seance de qualite.

    Ne concerne que les slots contraints : deux sorties d'endurance fondamentale
    dans la semaine sont normales, c'est le fond du plan.

    La tolerance residuelle n'est pas un relachement du garde-fou : quand le
    filtre ne laisse qu'UN seul archetype compatible avec le slot — creneau court
    en affutage, par exemple — il n'y a rien vers quoi descendre dans le
    classement. C'est un trou de catalogue, au meme titre qu'un fallback.
    """
    resultat = _plan()
    slots_en_fallback = {f.split(" : ", 1)[0] for f in resultat.fallbacks}
    prefixe = f"{resultat.plan.athlete_id}-"

    semaines_avec_doublon = []
    for semaine in resultat.plan.semaines:
        ids = [
            s.archetype_id
            for s in semaine.seances
            if s.slot_type is not SlotType.FACILE
            and s.seance_prevue_id.removeprefix(prefixe) not in slots_en_fallback
        ]
        if any(ids.count(i) > 1 for i in ids):
            semaines_avec_doublon.append(semaine.numero)

    assert len(semaines_avec_doublon) <= 1, semaines_avec_doublon


def test_la_descente_n_apparait_que_dans_un_slot_dedie():
    resultat = _plan()
    for seance in resultat.plan.seances:
        if CATALOGUE[seance.archetype_id].intention.value == "descente":
            assert seance.slot_type is SlotType.DESCENTE


def test_le_pilotage_quotidien_maintient_sans_readiness():
    resultat = _plan()
    seance = resultat.plan.seances[0]
    jour = piloter_jour(
        jour=seance.date,
        plan=resultat.plan,
        contexte=fx.contexte(),
        catalogue=CATALOGUE,
        journal_executions=JournalExecutions(),
        params=PARAMS,
    )
    assert jour is not None
    assert jour.resultat.action is Action.MAINTENIR
    assert jour.evenement.seance_prevue_id == seance.seance_prevue_id


def test_le_pilotage_degrade_sur_deux_drapeaux():
    resultat = _plan()
    seance = next(s for s in resultat.plan.seances if s.duree > 40)
    canal = CanalReadiness(
        {seance.date: Readiness(date=seance.date, fraicheur=2, courbatures=4)},
        PARAMS,
    )
    jour = piloter_jour(
        jour=seance.date,
        plan=resultat.plan,
        contexte=fx.contexte(),
        catalogue=CATALOGUE,
        journal_executions=JournalExecutions(),
        canal=canal,
        params=PARAMS,
    )
    assert jour.resultat.action is Action.DEGRADER
    assert jour.resultat.seance.duree <= seance.duree


def test_le_pilotage_retourne_none_un_jour_sans_seance():
    resultat = _plan()
    jours_occupes = {s.date for s in resultat.plan.seances}
    libre = next(
        d
        for d in (
            resultat.plan.semaines[0].debut + timedelta(days=i) for i in range(7)
        )
        if d not in jours_occupes
    )
    assert (
        piloter_jour(
            jour=libre,
            plan=resultat.plan,
            contexte=fx.contexte(),
            catalogue=CATALOGUE,
            journal_executions=JournalExecutions(),
            params=PARAMS,
        )
        is None
    )


def test_le_pilotage_lit_l_etat_reconstruit_depuis_les_executions():
    """Un srpe_ratio eleve leve un drapeau meme sans readiness du matin."""
    resultat = _plan()
    seance = resultat.plan.seances[6]
    # Deux seances recentes a RPE tres superieur a l'attendu.
    executions = [
        fx.execution(
            seance.date - timedelta(days=i),
            "seuil_continu",
            duree=60.0,
            rpe=10.0,
            exec_id=f"e{i}",
        )
        for i in (1, 2)
    ]
    jour = piloter_jour(
        jour=seance.date,
        plan=resultat.plan,
        contexte=fx.contexte(),
        catalogue=CATALOGUE,
        journal_executions=fx.journal(executions),
        params=PARAMS,
    )
    assert "flag_srpe" in jour.resultat.drapeaux


def _debutant():
    return fx.contexte(
        anciennete_course=0.5,
        volume_actuel_hebdo=150.0,
        duree_max_par_jour={j: 60.0 for j in fx.contexte().jours_disponibles},
    )


def test_un_prerequis_non_derivable_bloque_definitivement():
    """`anciennete_course` vient du contexte et n'evolue pas pendant le plan :
    un archetype qui l'exige reste inaccessible, quel que soit son score."""
    resultat = generer_plan(_debutant(), CATALOGUE, fx.LUNDI, params=PARAMS)
    ids = {s.archetype_id for s in resultat.plan.seances}
    assert CATALOGUE["sl_rando_course"].prerequis.anciennete_min > 0.5
    assert "sl_rando_course" not in ids


def test_les_chaines_de_progression_sont_respectees_dans_l_ordre():
    """Un debutant peut atteindre la descente rapide en 28 semaines, mais jamais
    avant d'avoir valide l'habituation puis la technique (§3.4)."""
    resultat = generer_plan(_debutant(), CATALOGUE, fx.LUNDI, params=PARAMS)
    premiere = {}
    for seance in sorted(resultat.plan.seances, key=lambda s: s.date):
        premiere.setdefault(seance.archetype_id, seance.date)
    chaine = ["descente_habituation", "descente_technique", "descente_rapide"]
    vues = [(a, premiere[a]) for a in chaine if a in premiere]
    assert [d for _, d in vues] == sorted(d for _, d in vues)


#: Profils de generation couverts. Le premier est le profil de reference.
PROFILS = {
    "reference": lambda: fx.contexte(),
    "faible_volume": _debutant,
    "terrain_plat": lambda: fx.contexte(
        terrain_accessible=frozenset({Terrain.PLAT})
    ),
    "trois_jours": lambda: fx.contexte(
        jours_disponibles=(Jour.MARDI, Jour.JEUDI, Jour.SAMEDI),
        duree_max_par_jour={Jour.MARDI: 60.0, Jour.JEUDI: 60.0, Jour.SAMEDI: 180.0},
        volume_actuel_hebdo=250.0,
    ),
    "sept_jours": lambda: fx.contexte(
        jours_disponibles=tuple(Jour),
        duree_max_par_jour={**{j: 90.0 for j in Jour}, Jour.SAMEDI: 300.0},
        volume_actuel_hebdo=600.0,
    ),
}


@pytest.mark.parametrize("nom", sorted(PROFILS))
def test_chaque_profil_produit_un_plan_complet(nom):
    resultat = generer_plan(PROFILS[nom](), CATALOGUE, fx.LUNDI, params=PARAMS)
    assert len(resultat.plan.semaines) == 28
    assert all(w.seances for w in resultat.plan.semaines)


@pytest.mark.parametrize("nom", sorted(PROFILS))
def test_les_ecarts_residuels_restent_des_quasi_manques_de_dosage(nom):
    """Le contrat de V0 n'est PAS "le generateur ne viole jamais rien" : §7 ne
    demande pas de boucle de reparation, il demande un validateur qui detecte.

    Ce test fixe ce qui est reellement garanti : les seuls ecarts qui subsistent
    portent sur l'AMPLEUR d'une decharge ou la coexistence volume/intensite —
    des grandeurs continues que la granularite des archetypes ne permet pas
    toujours de faire atterrir dans la fourchette. Aucune contrainte de securite
    (espacement des qualites, charge excentrique, plancher de zone 1, nouveaute
    avant course) n'est jamais violee. Voir HYPOTHESES.md (H-05).
    """
    resultat = generer_plan(PROFILS[nom](), CATALOGUE, fx.LUNDI, params=PARAMS)
    tolerees = {
        Regle.DECHARGE_AMPLEUR,
        Regle.DECHARGE_INTENSITE,
        Regle.VOLUME_ET_INTENSITE,
    }
    regles = {v.regle for v in resultat.violations}
    assert regles <= tolerees, [str(v) for v in resultat.violations]
    assert len(resultat.violations) <= 5, [str(v) for v in resultat.violations]


def test_le_profil_de_reference_ne_viole_rien():
    """Le profil de reference sert d'alarme : s'il se met a violer §4, c'est une
    regression du dosage, pas une limite de l'athlete."""
    resultat = generer_plan(PROFILS["reference"](), CATALOGUE, fx.LUNDI, params=PARAMS)
    assert resultat.violations == [], [str(v) for v in resultat.violations]


def test_une_contre_indication_disparait_du_plan_entier():
    from cronos.types import Famille

    contexte = fx.contexte(contre_indications=frozenset({Famille.DESCENTE}))
    resultat = generer_plan(contexte, CATALOGUE, fx.LUNDI, params=PARAMS)
    for seance in resultat.plan.seances:
        assert CATALOGUE[seance.archetype_id].famille is not Famille.DESCENTE


def test_un_athlete_sans_terrain_ne_recoit_que_du_terrain_accessible():
    """Terrain plat uniquement : le catalogue se vide sur les slots montagne.
    Le moteur n'assouplit pas le filtre, il tombe en fallback type et le logue."""
    contexte = fx.contexte(terrain_accessible=frozenset({Terrain.PLAT}))
    resultat = generer_plan(contexte, CATALOGUE, fx.LUNDI, params=PARAMS)
    for seance in resultat.plan.seances:
        assert CATALOGUE[seance.archetype_id].terrain <= contexte.terrain_accessible
    # Le terrain manquant se voit dans les logs de fallback, pas dans un
    # assouplissement silencieux (§3.3).
    assert any("terrain" in f for f in resultat.fallbacks)


def test_la_projection_fait_avancer_l_etat_pendant_la_generation():
    """Sans projection, `fraicheur` et `besoin` seraient figes et le plan
    repeterait la meme seance 28 semaines de suite."""
    resultat = _plan()
    qualites = [
        s.archetype_id
        for w in resultat.plan.semaines
        for s in w.seances
        if s.slot_type is SlotType.QUALITE
    ]
    assert len(set(qualites)) >= 3, qualites


def test_une_seance_sautee_n_est_pas_rattrapee():
    """INV-08. Le journal enregistre, le plan ne bouge pas."""
    resultat = _plan()
    seance = resultat.plan.seances[0]
    journal = fx.journal(
        [
            fx.execution(
                seance.date,
                seance.archetype_id,
                duree=0.0,
                statut=Statut.SAUTEE,
                prevue_id=seance.seance_prevue_id,
            )
        ]
    )
    suivante = resultat.plan.seances[1]
    jour = piloter_jour(
        jour=suivante.date,
        plan=resultat.plan,
        contexte=fx.contexte(),
        catalogue=CATALOGUE,
        journal_executions=journal,
        params=PARAMS,
    )
    # La seance du lendemain est celle prevue, pas un rattrapage.
    assert jour.resultat.seance.archetype_id == suivante.archetype_id
    assert jour.resultat.seance.duree == suivante.duree
