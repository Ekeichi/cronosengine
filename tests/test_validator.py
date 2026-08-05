"""Validateur (spec §4) — teste sur des plans ECRITS A LA MAIN.

C'est l'exigence de §7 : le validateur s'ecrit avant le generateur et se teste
independamment de lui. Aucun test de ce fichier n'appelle le moteur.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import fixtures as fx
from cronos.plan import Plan, SemainePlan
from cronos.types import SlotType, Zone
from cronos.validator import Regle, est_valide, valider


def regles(violations) -> set[str]:
    return {v.regle for v in violations}


def test_plan_ecrit_a_la_main_est_conforme():
    """Le plan de reference ne doit lever aucune violation : sans ce test, tous
    les autres passeraient meme si le validateur criait sur tout."""
    plan = fx.plan_conforme()
    violations = valider(plan, contexte=fx.contexte(), catalogue=fx.catalogue())
    assert violations == [], [str(v) for v in violations]
    assert est_valide(plan, contexte=fx.contexte(), catalogue=fx.catalogue())


def test_r01_max_3_seances_z2_z3():
    semaine = fx.semaine_nominale()
    # 4 seances portant du Z2/Z3 : le plafond est de 3.
    seances = list(semaine.seances)
    for i in (1, 3):
        seances[i] = replace(
            seances[i], temps_par_zone={Zone.Z1: 30.0, Zone.Z2: 20.0}
        )
    plan = _plan([semaine.avec_seances(tuple(seances))])
    assert Regle.Z2_Z3_MAX in regles(valider(plan, contexte=fx.contexte()))


def test_r02a_48h_entre_qualites():
    semaine = fx.semaine_nominale()
    seances = list(semaine.seances)
    # On deplace la 2e qualite au lendemain de la 1re : 24 h d'ecart.
    seances[2] = replace(seances[2], date=seances[0].date + timedelta(days=1))
    plan = _plan([semaine.avec_seances(tuple(seances))])
    assert Regle.ESPACEMENT_QUALITE in regles(valider(plan, contexte=fx.contexte()))


def test_r02a_traverse_la_frontiere_de_semaine():
    """Deux qualites a cheval sur deux semaines doivent etre vues.

    Une validation semaine par semaine percerait la contrainte chaque dimanche.
    """
    s0 = fx.semaine_nominale(numero=0)
    s1 = fx.semaine_nominale(numero=1, debut=fx.LUNDI + timedelta(weeks=1))
    # Dimanche de S0 en qualite, lundi de S1 en qualite -> 24 h.
    seances0 = list(s0.seances)
    seances0[-1] = replace(seances0[-1], est_qualite=True)
    seances1 = list(s1.seances)
    seances1[0] = replace(seances1[0], date=s1.debut, est_qualite=True)
    plan = _plan(
        [s0.avec_seances(tuple(seances0)), s1.avec_seances(tuple(seances1))]
    )
    assert Regle.ESPACEMENT_QUALITE in regles(valider(plan, contexte=fx.contexte()))


def test_r02b_72h_entre_charges_excentriques_fortes():
    semaine = fx.semaine_nominale()
    seances = list(semaine.seances)
    seances[0] = replace(seances[0], cout_ecc_points=4)
    seances[2] = replace(seances[2], cout_ecc_points=4)  # 48 h plus tard
    plan = _plan([semaine.avec_seances(tuple(seances))])
    assert Regle.ESPACEMENT_ECC in regles(valider(plan, contexte=fx.contexte()))


def test_r03_pas_de_qualite_le_lendemain_de_la_sortie_longue():
    semaine = fx.semaine_nominale()
    sl = semaine.sortie_longue
    seances = list(semaine.seances)
    seances[-1] = replace(
        seances[-1],
        date=sl.date + timedelta(days=1),
        est_qualite=True,
        temps_par_zone={Zone.Z1: 40.0, Zone.Z3: 20.0},
    )
    plan = _plan([semaine.avec_seances(tuple(seances))])
    assert Regle.QUALITE_APRES_SL in regles(valider(plan, contexte=fx.contexte()))


def test_r04a_progression_de_volume_plafonnee():
    s0 = fx.semaine_nominale(numero=0)
    s1 = fx.semaine_nominale(
        numero=1, debut=fx.LUNDI + timedelta(weeks=1), facteur=1.2
    )
    plan = _plan([s0, s1])
    assert Regle.PROGRESSION_VOLUME in regles(valider(plan, contexte=fx.contexte()))


def test_r04a_ignore_la_decharge_et_le_retour_au_nominal():
    """Remonter apres une decharge n'est pas une progression de +50 %."""
    s0 = fx.semaine_nominale(numero=0)
    s1 = fx.semaine_nominale(
        numero=1, debut=fx.LUNDI + timedelta(weeks=1), est_decharge=True, facteur=0.65
    )
    s2 = fx.semaine_nominale(numero=2, debut=fx.LUNDI + timedelta(weeks=2))
    plan = _plan([s0, s1, s2])
    assert Regle.PROGRESSION_VOLUME not in regles(
        valider(plan, contexte=fx.contexte())
    )


def test_r04b_jamais_volume_et_intensite():
    s0 = fx.semaine_nominale(numero=0)
    # S1 : meme structure, mais plus de volume ET plus de temps intense.
    s1 = fx.semaine_nominale(numero=1, debut=fx.LUNDI + timedelta(weeks=1))
    seances1 = list(s1.seances)
    seances1[0] = replace(
        seances1[0], duree=66.0, temps_par_zone={Zone.Z1: 30.0, Zone.Z3: 36.0}
    )
    plan = _plan([s0, s1.avec_seances(tuple(seances1))])
    trouvees = regles(valider(plan, contexte=fx.contexte()))
    assert Regle.VOLUME_ET_INTENSITE in trouvees


def test_r05a_cadence_des_decharges():
    """5 semaines de charge d'affilee sans decharge : la cadence max est 4."""
    semaines = [
        fx.semaine_nominale(numero=i, debut=fx.LUNDI + timedelta(weeks=i))
        for i in range(5)
    ]
    plan = _plan(semaines)
    assert Regle.DECHARGE_CADENCE in regles(valider(plan, contexte=fx.contexte()))


def test_r05b_ampleur_de_la_decharge():
    s0 = fx.semaine_nominale(numero=0)
    # -10 % seulement : hors de la fourchette [-40 %, -30 %].
    s1 = fx.semaine_nominale(
        numero=1, debut=fx.LUNDI + timedelta(weeks=1), est_decharge=True, facteur=0.9
    )
    plan = _plan([s0, s1])
    assert Regle.DECHARGE_AMPLEUR in regles(valider(plan, contexte=fx.contexte()))


def test_r05c_la_decharge_ne_coupe_pas_l_intensite():
    s0 = fx.semaine_nominale(numero=0)
    s1 = fx.semaine_nominale(
        numero=1, debut=fx.LUNDI + timedelta(weeks=1), est_decharge=True, facteur=0.65
    )
    # On supprime tout le temps intense de la semaine de decharge.
    seances = tuple(
        replace(s, temps_par_zone={Zone.Z1: s.duree}) for s in s1.seances
    )
    plan = _plan([s0, s1.avec_seances(seances)])
    assert Regle.DECHARGE_INTENSITE in regles(valider(plan, contexte=fx.contexte()))


def test_r06_part_de_la_sortie_longue():
    semaine = fx.semaine_nominale()
    sl = semaine.sortie_longue
    seances = tuple(
        replace(s, duree=300.0, temps_par_zone={Zone.Z1: 300.0})
        if s is sl
        else s
        for s in semaine.seances
    )
    plan = _plan([semaine.avec_seances(seances)])
    assert Regle.SORTIE_LONGUE_PART in regles(valider(plan, contexte=fx.contexte()))


def test_r07_jour_de_repos_complet():
    semaine = fx.semaine_nominale()
    # On ajoute une seance le lundi : plus aucun jour vide.
    seances = (*semaine.seances, fx.seance(semaine.debut, duree=40.0))
    plan = _plan([semaine.avec_seances(seances)])
    assert Regle.JOUR_REPOS in regles(valider(plan, contexte=fx.contexte()))


def test_r07_exempte_sur_demande_explicite_de_l_athlete():
    semaine = fx.semaine_nominale()
    seances = (*semaine.seances, fx.seance(semaine.debut, duree=40.0))
    plan = _plan([semaine.avec_seances(seances)])
    contexte = fx.contexte(demande_explicite_sans_repos=True)
    assert Regle.JOUR_REPOS not in regles(valider(plan, contexte=contexte))


def test_r08a_plancher_de_zone_1_hebdomadaire():
    semaine = fx.semaine_nominale()
    seances = tuple(
        replace(s, temps_par_zone={Zone.Z1: s.duree * 0.5, Zone.Z3: s.duree * 0.5})
        for s in semaine.seances
    )
    plan = _plan([semaine.avec_seances(seances)])
    assert Regle.ZONE_1_SEMAINE in regles(valider(plan, contexte=fx.contexte()))


def test_r08b_plancher_de_zone_1_sur_un_bloc_de_4_semaines():
    """Chaque semaine passe a 72 % (>= 70 %), mais le bloc echoue a 75 %."""
    semaines = []
    for i in range(4):
        base = fx.semaine_nominale(numero=i, debut=fx.LUNDI + timedelta(weeks=i))
        seances = tuple(
            replace(
                s, temps_par_zone={Zone.Z1: s.duree * 0.72, Zone.Z2: s.duree * 0.28}
            )
            for s in base.seances
        )
        semaines.append(base.avec_seances(seances))
    trouvees = regles(valider(_plan(semaines), contexte=fx.contexte()))
    assert Regle.ZONE_1_BLOC in trouvees
    assert Regle.ZONE_1_SEMAINE not in trouvees


def _semaine_avant_course() -> tuple[Plan, frozenset[str]]:
    """Semaine entierement contenue dans les 10 jours precedant la course.

    Retourne aussi l'ensemble des archetypes du plan HORS celui sous test : sans
    lui, chaque archetype de la semaine serait une nouveaute et le test passerait
    pour la mauvaise raison.
    """
    semaine = fx.semaine_nominale()
    seances = list(semaine.seances)
    seances[0] = replace(seances[0], archetype_id="descente_rapide")
    semaine = semaine.avec_seances(tuple(seances))
    plan = Plan(
        athlete_id="ath-001",
        date_course=semaine.fin + timedelta(days=5),
        semaines=(semaine,),
        policy_version="test",
        catalogue_version="test",
    )
    autres = frozenset(
        s.archetype_id for s in semaine.seances if s.archetype_id != "descente_rapide"
    )
    return plan, autres


def test_r09_aucune_nouveaute_avant_la_course():
    plan, autres = _semaine_avant_course()
    violations = [
        v
        for v in valider(plan, contexte=fx.contexte(), archetypes_connus=autres)
        if v.regle == Regle.NOUVEAUTE_AVANT_COURSE
    ]
    assert len(violations) == 1
    assert "descente_rapide" in violations[0].message


def test_r09_un_archetype_deja_pratique_n_est_pas_une_nouveaute():
    plan, autres = _semaine_avant_course()
    trouvees = regles(
        valider(
            plan,
            contexte=fx.contexte(),
            archetypes_connus=autres | {"descente_rapide"},
        )
    )
    assert Regle.NOUVEAUTE_AVANT_COURSE not in trouvees


def test_r10_la_descente_est_un_slot_dedie():
    """Un travail de descente hors slot de descente est une violation."""
    semaine = fx.semaine_nominale()
    seances = list(semaine.seances)
    seances[1] = replace(
        seances[1], archetype_id="descente_habituation", slot_type=SlotType.FACILE
    )
    plan = _plan([semaine.avec_seances(tuple(seances))])
    trouvees = regles(
        valider(plan, contexte=fx.contexte(), catalogue=fx.catalogue())
    )
    assert Regle.DESCENTE_SLOT_DEDIE in trouvees


def test_r10_le_meme_archetype_dans_son_slot_dedie_passe():
    semaine = fx.semaine_nominale()
    seances = list(semaine.seances)
    seances[1] = replace(
        seances[1], archetype_id="descente_habituation", slot_type=SlotType.DESCENTE
    )
    plan = _plan([semaine.avec_seances(tuple(seances))])
    trouvees = regles(
        valider(plan, contexte=fx.contexte(), catalogue=fx.catalogue())
    )
    assert Regle.DESCENTE_SLOT_DEDIE not in trouvees


def test_le_validateur_ne_corrige_rien():
    """Il constate. Le plan qu'on lui passe ressort intact."""
    plan = fx.plan_conforme()
    avant = [s.archetype_id for s in plan.seances]
    valider(plan, contexte=fx.contexte(), catalogue=fx.catalogue())
    assert [s.archetype_id for s in plan.seances] == avant


def test_violations_ordonnees_de_facon_deterministe():
    semaine = fx.semaine_nominale()
    seances = tuple(
        replace(s, temps_par_zone={Zone.Z1: s.duree * 0.4, Zone.Z2: s.duree * 0.6})
        for s in semaine.seances
    )
    plan = _plan([semaine.avec_seances(seances)])
    a = [str(v) for v in valider(plan, contexte=fx.contexte())]
    b = [str(v) for v in valider(plan, contexte=fx.contexte())]
    assert a == b and len(a) > 1


def _plan(semaines: list[SemainePlan]) -> Plan:
    return Plan(
        athlete_id="ath-001",
        date_course=fx.LUNDI + timedelta(weeks=40),
        semaines=tuple(semaines),
        policy_version="test",
        catalogue_version="test",
    )
