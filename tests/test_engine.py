"""Orchestration : generation d'un plan complet et pilotage quotidien."""

from __future__ import annotations

from datetime import timedelta

import fixtures as fx
from cronos.engine import generer_plan, piloter_jour
from cronos.execution import JournalExecutions
from cronos.l1 import DecisionBloc
from cronos.l2 import terme_specificite
from cronos.readiness import CanalReadiness, Readiness
from cronos.state_builder import construire_etat
import pytest

from cronos.contexte import Objectif, ProfilObjectif
from cronos.types import (
    Action,
    Intention,
    Jour,
    Phase,
    SlotType,
    Statut,
    Terrain,
    Zone,
)
from cronos.validator import REGLES_HORS_SPEC, Regle

PARAMS = fx.params()
CATALOGUE = fx.catalogue()


def _plan():
    return generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)


def test_le_plan_couvre_jusqu_a_la_course():
    resultat = _plan()
    derniere = resultat.plan.semaines[-1]
    assert derniere.debut <= fx.COURSE <= derniere.fin
    assert derniere.phase is Phase.AFFUTAGE


def test_le_plan_genere_respecte_integralement_paragraphe_4():
    """Le profil de reference sert d'alarme : une violation de §4 ici est une
    regression du dosage, pas une limite de l'athlete."""
    resultat = _plan()
    spec = [v for v in resultat.violations if v.regle not in REGLES_HORS_SPEC]
    assert spec == [], [str(v) for v in spec]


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


def test_l_affutage_reduit_l_intensite():
    """On ne charge pas avant une course.

    Mesure sur l'intensite et non sur le denivele : le catalogue est marathon
    route, tous les archetypes y sont a denivele nul.
    """
    resultat = _plan()

    def part_intense(phase) -> float:
        seances = _seances_de(resultat, phase)
        hors_z1 = sum(
            s.duree - s.temps_par_zone.get(Zone.Z1, 0.0) for s in seances
        )
        return hors_z1 / sum(s.duree for s in seances)

    assert part_intense(Phase.AFFUTAGE) < part_intense(Phase.SPECIFIQUE)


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


def test_un_prerequis_de_volume_bloque_un_athlete_a_faible_volume():
    """Les prerequis du catalogue sont des filtres durs : un athlete a faible
    volume ne recoit pas les seances qui en exigent, quel que soit leur score."""
    resultat = generer_plan(_debutant(), CATALOGUE, fx.LUNDI, params=PARAMS)
    ids = {s.archetype_id for s in resultat.plan.seances}
    exigeant = max(CATALOGUE, key=lambda a: a.prerequis.volume_7j_min)
    assert exigeant.prerequis.volume_7j_min >= 300
    assert exigeant.id not in ids


def test_les_chaines_de_progression_sont_respectees_dans_l_ordre():
    """Un archetype n'apparait jamais avant son predecesseur (§3.4)."""
    resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    premiere = {}
    for seance in sorted(resultat.plan.seances, key=lambda s: s.date):
        premiere.setdefault(seance.archetype_id, seance.date)
    chaine = ["fartlek_leger", "seuil_continu", "seuil_long_plat"]
    vues = [premiere[a] for a in chaine if a in premiere]
    assert vues == sorted(vues)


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
def test_aucune_contrainte_de_securite_n_est_jamais_violee(nom):
    """Le contrat de V0 n'est PAS "le generateur ne viole jamais rien" : §7 ne
    demande pas de boucle de reparation, il demande un validateur qui detecte.

    Ce test fixe le noyau incompressible : aucune regle de SECURITE ne cede,
    quel que soit le profil. Espacement des qualites et des charges
    excentriques, pas de qualite le lendemain d'une sortie longue, plafond de
    seances Z2/Z3, jour de repos, planchers de zone 1, part de la sortie longue,
    progression de volume, cadence des decharges, aucune nouveaute avant la
    course, descente en slot dedie.
    """
    resultat = generer_plan(PROFILS[nom](), CATALOGUE, fx.LUNDI, params=PARAMS)
    hors_securite = {
        Regle.DECHARGE_INTENSITE,  # tolerance a bande, voir H-05
        Regle.DESCENTE_EXPOSITION,  # objectif hors de portee, voir ci-dessous
        Regle.PROGRESSION_D_PLUS,  # filet ajoute hors spec, voir H-06
    }
    securite = [v for v in resultat.violations if v.regle not in hors_securite]
    assert securite == [], [str(v) for v in securite]


@pytest.mark.parametrize("nom", sorted(PROFILS))
def test_r11_ne_se_declenche_que_sur_un_objectif_hors_de_portee(nom):
    """R11 n'est pas un defaut de dosage : c'est le moteur qui constate que
    l'objectif declare n'est pas preparable sous les contraintes declarees.

    Terrain plat pour une course a 3800 m de D-, ou trois jours par semaine qui
    ne laissent pas de place a un slot de descente une fois la sortie longue et
    la qualite posees. Le signal est juste, et il doit remonter a l'athlete au
    moment de fixer l'objectif — pas etre absorbe par le generateur.
    """
    contexte = PROFILS[nom]()
    resultat = generer_plan(contexte, CATALOGUE, fx.LUNDI, params=PARAMS)
    manque_descente = [
        v for v in resultat.violations if v.regle == Regle.DESCENTE_EXPOSITION
    ]
    if not manque_descente:
        return
    contraint = (
        Terrain.DESCENTE_LONGUE not in contexte.terrain_accessible
        or len(contexte.jours_disponibles) <= 3
        or contexte.volume_actuel_hebdo < 200.0
    )
    assert contraint, (
        f"{nom} n'est pas contraint : R11 signale un defaut de dosage, "
        f"pas un objectif hors de portee — {[str(v) for v in manque_descente]}"
    )


def test_les_regles_hors_spec_sont_des_filets_pas_le_contrat():
    """R11 et R12 n'ont pas de base dans §4 : elles comblent un angle mort de la
    spec. Elles doivent rester identifiables comme telles, sinon on ne peut plus
    affirmer "ce plan respecte la specification"."""
    assert Regle.DESCENTE_EXPOSITION in REGLES_HORS_SPEC
    assert Regle.PROGRESSION_D_PLUS in REGLES_HORS_SPEC
    assert Regle.ESPACEMENT_QUALITE not in REGLES_HORS_SPEC


def test_une_contre_indication_disparait_du_plan_entier():
    from cronos.types import Famille

    contexte = fx.contexte(contre_indications=frozenset({Famille.DESCENTE}))
    resultat = generer_plan(contexte, CATALOGUE, fx.LUNDI, params=PARAMS)
    for seance in resultat.plan.seances:
        assert CATALOGUE[seance.archetype_id].famille is not Famille.DESCENTE


def test_un_athlete_sans_terrain_ne_recoit_que_du_terrain_accessible():
    """Le moteur n'assouplit jamais le filtre : quand le catalogue se vide, il
    tombe en fallback type et le logue."""
    contexte = fx.contexte(terrain_accessible=frozenset({Terrain.PLAT}))
    resultat = generer_plan(contexte, CATALOGUE, fx.LUNDI, params=PARAMS)
    for seance in resultat.plan.seances:
        assert CATALOGUE[seance.archetype_id].terrain <= contexte.terrain_accessible
    # Le terrain manquant se voit dans les logs de fallback, pas dans un
    # assouplissement silencieux (§3.3).
    sans_terrain = fx.contexte(terrain_accessible=frozenset())
    resultat = generer_plan(sans_terrain, CATALOGUE, fx.LUNDI, params=PARAMS)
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


def test_la_vue_athlete_ne_detaille_que_le_bloc_en_cours():
    """H-02 : au-dela du bloc courant, le plan est une fiction a adherence
    100 %. L1 va le contredire toutes les quatre semaines ; le detailler
    creerait une attente que le moteur contredira."""
    from cronos.engine import vue_athlete

    resultat = _plan()
    vue = vue_athlete(resultat.plan, semaine_courante=5, params=PARAMS)
    taille = PARAMS.i("gabarit_l0.semaines_par_bloc")

    assert len(vue.bloc_courant) == taille
    assert all(w.seances for w in vue.bloc_courant)
    # Au-dela : la forme macro seulement, aucune seance.
    numeros = {n for n, _, _, _ in vue.horizon}
    assert numeros and numeros.isdisjoint({w.numero for w in vue.bloc_courant})
    assert all(isinstance(volume, float) for _, _, volume, _ in vue.horizon)


def test_l3_est_neutre_sur_un_plan_projete():
    """La projection pose rpe = rpe_attendu, donc srpe_ratio = 1, donc aucun
    drapeau. Il ne faut pas en conclure que le plan a ete "valide par L3"."""
    from cronos.state_builder import construire_etat
    from cronos.engine import _projeter
    from cronos.execution import JournalExecutions
    from cronos.l3 import lever_drapeaux

    resultat = _plan()
    projection = JournalExecutions()
    for semaine in resultat.plan.semaines[:4]:
        projection = _projeter(projection, semaine, resultat.plan.athlete_id)

    etat = construire_etat(
        projection, CATALOGUE, resultat.plan.semaines[3].fin,
        resultat.plan.athlete_id, PARAMS,
    )
    assert etat.srpe_ratio == 1.0
    assert lever_drapeaux(None, etat, PARAMS) == []


def test_la_seance_prescrite_et_la_seance_comptee_sont_la_meme():
    """La seance que l'athlete execute et celle que le moteur comptabilise ne
    peuvent pas diverger.

    `distribution_zones` etait une fraction FIXE alors que `n_reps` varie avec la
    duree du slot et le niveau de l'athlete : 57 seances sur 135 decrivaient deux
    seances differentes, de 12,6 min d'ecart en moyenne. Tout l'aval — plancher
    de zone 1, compteur Z2/Z3, `temps_zone_7j`, `srpe_ratio` — se calculait sur
    la distribution declaree pendant que l'athlete faisait les repetitions.
    """
    resultat = _plan()
    for seance in resultat.plan.seances:
        archetype = CATALOGUE[seance.archetype_id]
        n_reps = seance.parametres.get("n_reps")
        if not archetype.est_intervalle or not n_reps:
            continue
        if archetype.distribution_zones.get(Zone.Z1, 0.0) >= 1.0:
            continue  # series de renforcement : pas de l'intensite cardiaque
        travail = n_reps * archetype.bornes.duree_rep
        hors_z1 = seance.duree - seance.temps_par_zone.get(Zone.Z1, 0.0)
        assert abs(travail - hors_z1) < 1e-6, (
            f"{seance.seance_prevue_id} : {travail:.1f} min prescrits, "
            f"{hors_z1:.1f} min comptes"
        )


def test_le_temps_intense_suit_les_repetitions():
    """Deux fois plus de repetitions, deux fois plus de temps hors zone 1."""
    archetype = CATALOGUE["seuil_continu"]
    court = archetype.temps_par_zone(75.0, n_reps=2)
    long = archetype.temps_par_zone(75.0, n_reps=4)
    assert long[Zone.Z3] == 2 * court[Zone.Z3]
    assert court[Zone.Z1] > long[Zone.Z1]
    for repartition in (court, long):
        assert abs(sum(repartition.values()) - 75.0) < 1e-9


def test_une_seance_continue_garde_ses_fractions_declarees():
    """Sans structure de repetitions, la distribution declaree reste la source
    de verite : une sortie longue progressive n'a pas de series."""
    archetype = CATALOGUE["sl_progressive"]
    assert not archetype.est_intervalle
    repartition = archetype.temps_par_zone(120.0, n_reps=1)
    assert repartition[Zone.Z2] == 120.0 * archetype.distribution_zones[Zone.Z2]


def test_degrader_recalcule_le_temps_intense_depuis_les_nouvelles_repetitions():
    """Retirer une repetition sans retirer le temps intense correspondant
    recreerait l'incoherence, cote L3 cette fois."""
    from cronos.l3 import degrader
    from cronos.plan import seance_depuis_archetype

    archetype = CATALOGUE["seuil_continu"]
    prevue = seance_depuis_archetype(
        "s1",
        fx.slot(type_=SlotType.QUALITE, duree=75.0),
        archetype,
        75.0,
        0,
        {"n_reps": 4.0},
    )
    allegee = degrader(prevue, CATALOGUE, PARAMS)

    attendu = allegee.parametres["n_reps"] * archetype.bornes.duree_rep
    hors_z1 = allegee.duree - allegee.temps_par_zone[Zone.Z1]
    assert allegee.parametres["n_reps"] < prevue.parametres["n_reps"]
    assert abs(hors_z1 - attendu) < 1e-9
    assert hors_z1 < prevue.duree - prevue.temps_par_zone[Zone.Z1]


def test_un_volume_de_reference_absent_leve_au_lieu_de_produire_un_plan_vide():
    """Sans `volume_actuel_hebdo` ni historique, L1 emet des budgets nuls et le
    plan sortait avec 28 semaines de seances a zero minute, sans rien signaler.
    Un plan absurde doit etre impossible, pas silencieux (§0.1)."""
    import pytest

    nu = fx.contexte(volume_actuel_hebdo=0.0)
    with pytest.raises(ValueError, match="volume de reference"):
        generer_plan(nu, CATALOGUE, fx.LUNDI, params=PARAMS)


def test_un_historique_reel_suffit_a_amorcer_le_plan():
    """Le volume peut venir de l'etat plutot que du profil declare (§1.1)."""
    from datetime import timedelta

    executions = [
        fx.execution(fx.LUNDI - timedelta(days=i), duree=60.0, exec_id=f"e{i}")
        for i in range(1, 6)
    ]
    etat = construire_etat(
        fx.journal(executions), CATALOGUE, fx.LUNDI, "ath-001", PARAMS
    )
    resultat = generer_plan(
        fx.contexte(volume_actuel_hebdo=0.0), CATALOGUE, fx.LUNDI,
        etat=etat, params=PARAMS,
    )
    assert sum(w.volume for w in resultat.plan.semaines) > 0


def test_replanifier_ne_rejoue_pas_l0():
    """§2 : "L0 ne tourne qu'une fois, sauf changement d'objectif ou blessure."

    Une replanification de fin de bloc est une decision de L1. Repasser par
    `generer_plan` reconstruirait le macro depuis la date du jour : il rognerait
    la base deja effectuee, decalerait les phases, et refuserait meme de generer
    des qu'il reste moins que specifique + affutage — alors que l'athlete a deja
    fait la moitie du specifique.
    """

    from cronos.engine import replanifier

    initial = _plan()
    reprise = initial.plan.semaines[12].debut
    etat = construire_etat(fx.journal([]), CATALOGUE, reprise, "ath-001", PARAMS)

    refait = replanifier(
        initial.plan, fx.contexte(), CATALOGUE, reprise, etat=etat, params=PARAMS
    )
    avant = {(w.numero, w.phase, w.est_decharge) for w in initial.plan.semaines}
    apres = {(w.numero, w.phase, w.est_decharge) for w in refait.plan.semaines}
    assert avant == apres, "le macro a bouge"

    # Les semaines anterieures sont conservees a l'identique.
    for a, b in zip(initial.plan.semaines[:12], refait.plan.semaines[:12]):
        assert a.seances == b.seances


def test_replanifier_tard_dans_la_saison_ne_leve_pas():
    """Huit semaines avant la course, `generer_plan` refuse (specifique +
    affutage sont incompressibles). `replanifier` doit tenir : le specifique est
    a moitie fait."""
    import pytest

    from cronos.engine import replanifier

    initial = _plan()
    tard = initial.plan.semaines[20].debut
    etat = construire_etat(fx.journal([]), CATALOGUE, tard, "ath-001", PARAMS)

    with pytest.raises(ValueError, match="incompressibles"):
        generer_plan(fx.contexte(), CATALOGUE, tard, etat=etat, params=PARAMS)

    refait = replanifier(
        initial.plan, fx.contexte(), CATALOGUE, tard, etat=etat, params=PARAMS
    )
    assert len(refait.plan.semaines) == len(initial.plan.semaines)


def test_deux_generations_ne_partagent_aucun_identifiant_de_seance():
    """`seance_prevue_id` est la cle de jointure entre une decision et son
    execution (§1.2, §5). Derive du rang RELATIF de la semaine, il entrait en
    collision des qu'on replanifiait — une execution se serait rattachee a la
    mauvaise decision."""
    from datetime import timedelta

    a = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    b = generer_plan(
        fx.contexte(), CATALOGUE, fx.LUNDI + timedelta(weeks=8), params=PARAMS
    )
    ids_a = {s.seance_prevue_id for s in a.plan.seances}
    ids_b = {s.seance_prevue_id for s in b.plan.seances}
    assert ids_a and ids_b
    assert not (ids_a & ids_b)


# ---------------------------------------------------------------------------
# Marathon route — le moteur n'est pas specifique au trail, le catalogue l'est
# ---------------------------------------------------------------------------


def _marathon():
    from cronos.contexte import Descente, Montee
    from cronos.types import SourceProfil

    return fx.contexte(
        athlete_id="marathon-01",
        objectif=Objectif(
            date=fx.COURSE,
            distance_km=42.2,
            d_plus=120.0,
            technicite=1,
            profil=ProfilObjectif(
                source=SourceProfil.ESTIME,
                d_moins=120.0,
                plus_longue_montee=Montee(d_plus=30.0),
                plus_longue_descente=Descente(d_moins=30.0, pente_moyenne_pct=1.5),
                pct_distance_pente_sup_20=0.0,
                temps_estime=195.0,
            ),
        ),
        terrain_accessible=frozenset({Terrain.PLAT, Terrain.PISTE}),
        vma=17.0,
    )


def test_un_marathon_route_se_genere_sans_violation():
    resultat = generer_plan(_marathon(), CATALOGUE, fx.LUNDI, params=PARAMS)
    assert resultat.violations == [], [str(v) for v in resultat.violations]


def test_le_score_ecarte_le_catalogue_montagne_sur_un_objectif_plat():
    """Rien n'est filtre par la distance : c'est le terme de specificite qui
    lit le profil plat de l'objectif et ecarte les cotes."""
    resultat = generer_plan(_marathon(), CATALOGUE, fx.LUNDI, params=PARAMS)
    for seance in resultat.plan.seances:
        archetype = CATALOGUE[seance.archetype_id]
        assert archetype.intention is not Intention.DESCENTE, archetype.id
        assert Terrain.MONTEE not in archetype.terrain, archetype.id


def test_une_preparation_marathon_contient_de_l_allure_de_course():
    """C'est la seance la plus importante d'une preparation marathon, et elle
    n'existait pas : le catalogue etait entierement trail."""
    resultat = generer_plan(_marathon(), CATALOGUE, fx.LUNDI, params=PARAMS)
    ids = {s.archetype_id for s in resultat.plan.seances}
    assert "allure_specifique" in ids


def test_r11_ne_demande_pas_de_descente_pour_une_course_plate():
    """120 m de D- sur 42 km, c'est du bruit de terrain, pas un stimulus a
    programmer."""
    resultat = generer_plan(_marathon(), CATALOGUE, fx.LUNDI, params=PARAMS)
    assert Regle.DESCENTE_EXPOSITION not in {v.regle for v in resultat.violations}


def test_un_archetype_declare_plat_ne_fabrique_pas_de_denivele():
    """Declarer 3 m/min sur une "sortie longue roulante" fabrique 435 m de D+
    sur 145 min — ce n'est plus une sortie roulante, et ca faisait echouer la
    rampe de denivele sur un plan route entierement plat."""
    plats = {Terrain.PLAT, Terrain.PISTE}
    for archetype in CATALOGUE:
        if archetype.terrain and archetype.terrain <= plats:
            assert archetype.d_plus_par_min == 0, archetype.id
            assert archetype.d_moins_par_min == 0, archetype.id


@pytest.mark.parametrize("n_semaines", [24, 26, 28, 30, 32])
def test_la_cadence_des_decharges_tient_a_toutes_les_durees(n_semaines):
    """L'affutage ne porte jamais de decharge, donc le compteur de R05a courait
    jusqu'a la course : un plan de 26 ou 30 semaines echouait, celui de 28
    passait par chance selon l'alignement des blocs."""
    from datetime import timedelta

    contexte = fx.contexte()
    debut = contexte.objectif.date - timedelta(weeks=n_semaines - 1)
    debut -= timedelta(days=debut.weekday())
    resultat = generer_plan(contexte, CATALOGUE, debut, params=PARAMS)
    assert Regle.DECHARGE_CADENCE not in {v.regle for v in resultat.violations}


def test_l_affutage_descend_puisqu_il_est_exempte_de_la_cadence():
    """L'exemption de R05a est conditionnelle : elle ne vaut que si l'affutage
    descend reellement. R13 est sa contrepartie."""
    resultat = _plan()
    affutage = [w for w in resultat.plan.semaines if w.phase is Phase.AFFUTAGE]
    volumes = [w.volume for w in affutage]
    assert len(volumes) >= 2
    assert volumes == sorted(volumes, reverse=True), volumes
    assert Regle.AFFUTAGE_DESCEND not in {v.regle for v in resultat.violations}


# ---------------------------------------------------------------------------
# Cout de la passe de reparation
# ---------------------------------------------------------------------------


def test_la_reparation_est_bornee_meme_quand_rien_ne_s_ameliore():
    """La passe de reparation n'est pas un essai-erreur aveugle.

    Trois choses la bornent, et la troisieme est la plus importante :
    1. les candidats viennent du classement DEJA produit par le filtre ;
    2. le nombre de passes est plafonne par un parametre ;
    3. un echange n'est retenu que s'il fait STRICTEMENT baisser le compte de
       violations — donc des qu'une passe n'ameliore rien, la boucle sort.

    Ce test place une violation insatisfiable : aucun echange ne peut la lever.
    C'est le pire cas par construction, et il doit rester borne.
    """
    from cronos import validator as module_validator
    from cronos.validator import Violation

    vrai = module_validator.valider
    appels = {"n": 0}

    def insatisfiable(plan, **kwargs):
        appels["n"] += 1
        return [*vrai(plan, **kwargs), Violation(regle="R99_test", message="x")]

    import cronos.engine as moteur

    moteur.valider = insatisfiable
    try:
        resultat = generer_plan(fx.contexte(), CATALOGUE, fx.LUNDI, params=PARAMS)
    finally:
        moteur.valider = vrai

    par_semaine = appels["n"] / len(resultat.plan.semaines)
    # Borne theorique : passes_dosage x passes_reparation x slots x candidats,
    # soit plus de mille. La descente stricte la ramene a un ordre de grandeur.
    theorique = (
        PARAMS.i("generation.passes_de_dosage")
        * PARAMS.i("generation.passes_de_reparation")
        * 6
        * len(CATALOGUE)
    )
    assert par_semaine < theorique / 20, f"{par_semaine:.0f} appels/semaine"


def test_les_agregats_d_une_semaine_sont_calcules_une_seule_fois():
    """La semaine est immuable : recalculer son volume a chaque acces coutait
    122 000 appels a `sum` sur un plan de 52 semaines, la passe de reparation
    revalidant le prefixe entier a chaque essai."""
    semaine = fx.semaine_nominale()
    volume = semaine.volume
    assert "volume" in semaine.__dict__  # mis en cache
    assert semaine.volume is volume or semaine.volume == volume

    # `avec_seances` retourne une instance neuve : le cache ne peut pas trainer.
    reduite = semaine.avec_seances(semaine.seances[:2])
    assert reduite.volume < volume
