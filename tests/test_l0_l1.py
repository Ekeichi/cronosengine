"""L0 (gabarit macro) et L1 (budgets, dosage des slots).

Les deux sont HORS PERIMETRE V0 (§7). Ces tests verifient qu'ils sont bien des
gabarits — deterministes, sans decision automatique — et non une politique qui
se serait glissee dans le perimetre par la porte de derriere.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

import fixtures as fx
from cronos.l0 import construire_macro
from cronos.l1 import DecisionBloc, bilan_bloc, emettre_budgets, placer_slots
from cronos.types import Jour, Phase, SlotType

PARAMS = fx.params()
COURSE = date(2026, 9, 12)


def _phases(macro) -> list[Phase]:
    return [s.phase for s in macro]


# ---------------------------------------------------------------------------
# L0 — gabarit macro
# ---------------------------------------------------------------------------


def test_le_macro_se_construit_a_rebours_de_la_course():
    macro = construire_macro(date(2026, 3, 2), COURSE, PARAMS)
    assert macro[-1].phase is Phase.AFFUTAGE
    assert macro[-1].debut <= COURSE <= macro[-1].fin
    # Les phases se succedent sans retour en arriere.
    from cronos.types import ORDRE_PHASES

    rangs = [ORDRE_PHASES.index(p) for p in _phases(macro)]
    assert rangs == sorted(rangs)


def test_le_temps_manquant_rogne_la_base_jamais_le_specifique():
    """§2 : "Si le temps manque, on rogne la base, jamais le specifique ni
    l'affutage"."""
    n_specifique = PARAMS.i("gabarit_l0.semaines_specifique")
    n_affutage = PARAMS.i("gabarit_l0.semaines_affutage")

    court = construire_macro(COURSE - timedelta(weeks=13), COURSE, PARAMS)
    phases = _phases(court)
    assert phases.count(Phase.SPECIFIQUE) == n_specifique
    assert phases.count(Phase.AFFUTAGE) == n_affutage
    assert phases.count(Phase.BASE_1) == 0  # la base a ete rognee en tete


def test_un_delai_trop_court_leve_plutot_que_de_rogner_l_affutage():
    """§0.4 : une contrainte dure n'est jamais assouplie, meme si cela bloque."""
    with pytest.raises(ValueError, match="incompressibles"):
        construire_macro(COURSE - timedelta(weeks=4), COURSE, PARAMS)


def test_une_decharge_ferme_chaque_bloc():
    macro = construire_macro(date(2026, 3, 2), COURSE, PARAMS)
    taille = PARAMS.i("gabarit_l0.semaines_par_bloc")
    charge_consecutive = 0
    for semaine in macro:
        charge_consecutive = 0 if semaine.est_decharge else charge_consecutive + 1
        assert charge_consecutive <= taille


def test_l_affutage_ne_porte_pas_de_decharge():
    macro = construire_macro(date(2026, 3, 2), COURSE, PARAMS)
    assert not any(s.est_decharge for s in macro if s.phase is Phase.AFFUTAGE)


def test_le_macro_est_deterministe():
    a = construire_macro(date(2026, 3, 2), COURSE, PARAMS)
    b = construire_macro(date(2026, 3, 2), COURSE, PARAMS)
    assert a == b


def test_le_macro_ne_lit_ni_etat_ni_readiness():
    import inspect

    parametres = set(inspect.signature(construire_macro).parameters)
    assert parametres == {"date_debut", "date_course", "params"}


# ---------------------------------------------------------------------------
# L1 — budgets
# ---------------------------------------------------------------------------


def _semaine(numero=0, phase=Phase.BASE_2, decharge=False):
    from cronos.l0 import SemaineMacro

    return SemaineMacro(
        numero=numero,
        debut=fx.LUNDI + timedelta(weeks=numero),
        phase=phase,
        est_decharge=decharge,
        semaine_bloc=(numero % 4) + 1,
    )


def test_la_decision_de_bloc_est_une_entree_pas_une_sortie():
    """§7 : L1 est un rapport lu manuellement. Le moteur ne decide pas a la place
    de l'entraineur."""
    import inspect

    from cronos import l1

    # Aucune fonction du module ne retourne une DecisionBloc.
    for nom, fonction in inspect.getmembers(l1, inspect.isfunction):
        annotation = inspect.signature(fonction).return_annotation
        assert annotation is not DecisionBloc, nom


@pytest.mark.parametrize(
    "decision", [DecisionBloc.PROGRESSE, DecisionBloc.REPETE, DecisionBloc.REGRESSE]
)
def test_les_trois_decisions_de_bloc_ordonnent_les_volumes(decision):
    budgets = {
        d: emettre_budgets(_semaine(), 400.0, d, PARAMS).duree_totale
        for d in DecisionBloc
    }
    assert (
        budgets[DecisionBloc.REGRESSE]
        < budgets[DecisionBloc.REPETE]
        < budgets[DecisionBloc.PROGRESSE]
    )
    assert budgets[decision] > 0


def test_la_progression_de_l1_respecte_le_plafond_du_validateur():
    """L1 ne doit pas emettre un budget que le validateur refusera (+10 % max)."""
    assert PARAMS.f("budgets_l1.progression_volume_pct") <= PARAMS.f(
        "validateur.progression_volume_max_pct"
    )


def test_la_decharge_respecte_la_fourchette_du_validateur():
    reduction = -PARAMS.f("budgets_l1.decharge_volume_pct")
    assert (
        PARAMS.f("validateur.decharge_reduction_min_pct")
        <= reduction
        <= PARAMS.f("validateur.decharge_reduction_max_pct")
    )


def test_l_affutage_ne_progresse_jamais_meme_sur_decision_de_progresser():
    """L'affutage appartient a L0 : L1 ne peut pas y faire remonter le volume."""
    budget = emettre_budgets(
        _semaine(phase=Phase.AFFUTAGE), 400.0, DecisionBloc.PROGRESSE, PARAMS
    )
    assert budget.duree_totale < 400.0


def test_la_decharge_maintient_partiellement_l_intensite():
    """§4 : "intensite partiellement maintenue". Reduire n_qualite a zero ferait
    de la decharge un arret."""
    nominal = emettre_budgets(_semaine(), 400.0, DecisionBloc.PROGRESSE, PARAMS)
    decharge = emettre_budgets(
        _semaine(decharge=True), 400.0, DecisionBloc.PROGRESSE, PARAMS
    )
    assert decharge.duree_totale < nominal.duree_totale
    assert decharge.n_qualite > 0


def test_le_budget_ecc_reste_sous_le_plafond_typique():
    plafond = PARAMS.i("budgets.ecc_plafond_typique")
    for phase in Phase:
        budget = emettre_budgets(
            _semaine(phase=phase), 400.0, DecisionBloc.PROGRESSE, PARAMS
        )
        assert budget.ecc <= plafond


def test_le_bilan_de_bloc_est_lisible_par_un_humain():
    rapport = bilan_bloc(
        athlete_id="ath-001",
        numero_bloc=2,
        duree_planifiee=1600.0,
        duree_realisee=1200.0,
        etat=fx.etat(adherence_14j=0.75, srpe_ratio_7j=1.15),
    )
    texte = rapport.texte()
    assert "DECISION ATTENDUE" in texte
    assert "75%" in texte
    assert rapport.taux_de_charge == 0.75


# ---------------------------------------------------------------------------
# L1 — dosage des slots
# ---------------------------------------------------------------------------


def test_la_sortie_longue_tombe_le_jour_demande():
    slots = placer_slots(_semaine(), fx.contexte(), fx.budgets(), PARAMS)
    sl = next(s for s in slots if s.type is SlotType.SORTIE_LONGUE)
    assert Jour(sl.date.weekday()) is Jour.SAMEDI


def test_les_slots_de_qualite_sont_espaces_de_48h():
    slots = placer_slots(
        _semaine(), fx.contexte(), fx.budgets(n_qualite=3), PARAMS
    )
    intenses = sorted(
        s.date
        for s in slots
        if s.type in (SlotType.QUALITE, SlotType.DESCENTE, SlotType.SORTIE_LONGUE)
    )
    ecart_min = PARAMS.i("placement_slots.jours_min_entre_qualite")
    for a, b in zip(intenses, intenses[1:]):
        assert (b - a).days >= ecart_min


def test_aucun_slot_de_qualite_le_lendemain_de_la_sortie_longue():
    slots = placer_slots(_semaine(), fx.contexte(), fx.budgets(n_qualite=3), PARAMS)
    sl = next(s for s in slots if s.type is SlotType.SORTIE_LONGUE)
    lendemain = sl.date + timedelta(days=1)
    assert not any(
        s.date == lendemain and s.type is SlotType.QUALITE for s in slots
    )


def test_un_jour_de_repos_est_garanti_sans_demande_explicite():
    contexte = fx.contexte(
        jours_disponibles=tuple(Jour),
        duree_max_par_jour={j: 60.0 for j in Jour},
    )
    slots = placer_slots(_semaine(), contexte, fx.budgets(), PARAMS)
    assert len({s.date for s in slots}) <= 6


def test_la_demande_explicite_ouvre_les_sept_jours():
    contexte = fx.contexte(
        jours_disponibles=tuple(Jour),
        duree_max_par_jour={j: 60.0 for j in Jour},
        demande_explicite_sans_repos=True,
    )
    slots = placer_slots(_semaine(), contexte, fx.budgets(duree=600.0), PARAMS)
    assert len({s.date for s in slots}) == 7


def test_le_slot_de_descente_n_est_ouvert_que_si_le_budget_ecc_le_permet():
    """Sur le catalogue synthetique : le catalogue de production est marathon
    route et n'a plus aucun archetype de descente — le slot ne s'ouvre donc
    jamais, le mecanisme se desactive tout seul."""
    relief = fx.catalogue_relief()
    ctx = fx.contexte_relief()
    riche = placer_slots(_semaine(), ctx, fx.budgets(ecc=6), PARAMS, relief)
    pauvre = placer_slots(_semaine(), ctx, fx.budgets(ecc=1), PARAMS, relief)
    assert any(s.type is SlotType.DESCENTE for s in riche)
    assert not any(s.type is SlotType.DESCENTE for s in pauvre)


def test_le_slot_de_descente_ne_s_ouvre_pas_sans_archetype_de_descente():
    """Le catalogue de production n'en contient plus : le mecanisme se coupe de
    lui-meme, sans code specifique."""
    slots = placer_slots(
        _semaine(), fx.contexte_relief(), fx.budgets(ecc=6), PARAMS, fx.catalogue()
    )
    assert not any(s.type is SlotType.DESCENTE for s in slots)


def test_pas_de_slot_de_descente_sans_terrain_accessible():
    from cronos.types import Terrain

    contexte = fx.contexte_relief(terrain_accessible=frozenset({Terrain.PLAT}))
    slots = placer_slots(
        _semaine(), contexte, fx.budgets(ecc=6), PARAMS, fx.catalogue_relief()
    )
    assert not any(s.type is SlotType.DESCENTE for s in slots)


def test_les_slots_ne_depassent_pas_la_capacite_declaree_du_jour():
    contexte = fx.contexte()
    slots = placer_slots(_semaine(), contexte, fx.budgets(duree=2000.0), PARAMS)
    for slot in slots:
        assert slot.duree_dispo <= contexte.duree_max_par_jour[Jour(slot.date.weekday())]


def test_les_slots_tiennent_dans_le_budget_de_duree():
    budgets = fx.budgets(duree=400.0)
    slots = placer_slots(_semaine(), fx.contexte(), budgets, PARAMS)
    assert sum(s.duree_dispo for s in slots) <= budgets.duree_totale + 1e-9


def test_aucun_slot_n_est_ouvert_le_jour_de_la_course():
    """Le plan s'arrete a la course, il ne la programme pas comme une seance."""
    contexte = fx.contexte()
    semaine_course = _semaine()
    from cronos.l0 import SemaineMacro

    lundi_course = COURSE - timedelta(days=COURSE.weekday())
    semaine_course = SemaineMacro(
        numero=27, debut=lundi_course, phase=Phase.AFFUTAGE,
        est_decharge=False, semaine_bloc=4,
    )
    slots = placer_slots(semaine_course, contexte, fx.budgets(), PARAMS)
    assert all(s.date < COURSE for s in slots)


def test_le_placement_est_deterministe():
    a = placer_slots(_semaine(), fx.contexte(), fx.budgets(), PARAMS)
    b = placer_slots(_semaine(), fx.contexte(), fx.budgets(), PARAMS)
    assert a == b
