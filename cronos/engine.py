"""Orchestration : L0 -> L1 -> L2 (generation) et L3 (pilotage quotidien).

Deux invariants pilotent ce module :

- INV-05 : le plan se genere entierement avec `readiness` vide. `generer_plan` ne
  prend meme pas de canal de readiness en parametre — c'est plus fort qu'un test.
- INV-10 : deux executions sur le meme etat produisent le meme plan. Aucune
  horloge, aucun uuid, aucun `set` itere : tout est trie explicitement.

Le point non specifie de ce module est documente dans HYPOTHESES.md (H-01) :
§3 choisit une seance par slot, §4 contraint le PLAN, et la spec ne dit pas qui
reconcilie les deux. Choix retenu : parcourir le classement des candidats deja
produit par le filtre, du meilleur au moins bon, jusqu'a en trouver un qui
n'introduise pas de violation monotone. L'ensemble des candidats n'est jamais
modifie — INV-07 est intact.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from .catalogue import Catalogue
from .contexte import Contexte
from .decision_event import (
    DecisionEvent,
    JournalDecisions,
    evenement_l2,
    evenement_l3,
    evenement_reparation,
    horodatage_production,
)
from .etat import Etat
from .l0 import SemaineMacro, construire_macro
from .l1 import DecisionBloc, emettre_budgets, placer_slots
from .l2 import ResultatL2, materialiser, selectionner, volume_de_reference
from .l3 import HistoriqueL3, ResultatL3, decider
from .params import Params, params_defaut
from .plan import Budgets, Plan, SeancePrevue, SemainePlan
from .readiness import CANAL_VIDE, CanalReadiness
from .state_builder import construire_etat
from .execution import Execution, JournalExecutions
from .types import ORDRE_REMPLISSAGE, ActionEvent, Mode, Phase, SlotType, Statut
from .validator import REGLES_HORS_SPEC, Violation, valider

#: Horodatage fixe des DecisionEvent de GENERATION. Une horloge reelle casserait
#: la comparabilite bit-a-bit de deux generations (INV-10). Les decisions L3 en
#: PRODUCTION portent au contraire l'heure reelle : voir `piloter_jour`.
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass
class ResultatGeneration:
    plan: Plan
    journal: JournalDecisions
    violations: list[Violation] = field(default_factory=list)
    fallbacks: list[str] = field(default_factory=list)


def identifiant_seance(athlete_id: str, generation: str, slot_id: str) -> str:
    """Cle de jointure entre une decision et son execution (§1.2, §5).

    Elle porte la GENERATION en plus du slot : replanifier une semaine deja
    planifiee produit une nouvelle seance, pas une revision de l'ancienne, et
    les deux doivent rester distinguables dans le journal. Sans ce
    discriminant, une execution se rattacherait a la mauvaise decision.

    Deterministe — la generation est datee, pas horodatee (INV-10).
    """
    return f"{athlete_id}|{generation}|{slot_id}"


def _slot_de(seance_prevue_id: str) -> str:
    return seance_prevue_id.rsplit("|", 1)[-1]


def _ordre_slots(slots: tuple, ordre) -> list:
    """§3.2 : par contrainte decroissante, jamais par ordre chronologique."""
    rang = {t: i for i, t in enumerate(ordre)}
    return sorted(
        slots, key=lambda s: (rang.get(s.type, len(rang)), s.date, s.slot_id)
    )


def _remplir_semaine(
    semaine_macro: SemaineMacro,
    budgets: Budgets,
    contexte: Contexte,
    etat: Etat,
    catalogue: Catalogue,
    plan_prefixe: tuple[SemainePlan, ...],
    date_course: date,
    policy_version: str,
    generation: str,
    journal: JournalDecisions,
    timestamp: datetime,
    params: Params,
) -> tuple[SemainePlan, list[str]]:
    """Remplit une semaine en trois temps : dosage, remplissage, reparation.

    1. DOSAGE (L1) — les slots sont dimensionnes sur le budget.
    2. REMPLISSAGE (L2) — slot par slot, dans l'ordre de contrainte decroissante
       (§3.2), budget decremente a chaque depense.
    3. REPARATION — le remplissage optimise SLOT PAR SLOT, alors que §4 contraint
       la SEMAINE. Une passe echange un choix contre un autre candidat DEJA RETENU
       PAR LE FILTRE tant que cela reduit le nombre de violations. Le filtre n'est
       jamais rejoue ni relache (INV-07). Voir HYPOTHESES.md (H-01).

    Le dosage est repris quand la semaine realise nettement moins que son budget.
    §3.1 le veut ainsi : le budget est un PLAFOND, pas une cible ("un moteur qui
    vise une cible cumulee finit par empiler"). Mais une sortie longue calibree
    sur un budget non consomme depasse mecaniquement sa part du volume REEL. On
    redemande donc a L1 de doser, cette fois sur le volume realisable.
    """
    plafond_sl = _plafond_progression_sl(contexte, plan_prefixe, params)
    plafond_qualite: int | None = None
    enveloppe = budgets
    meilleur: (
        tuple[tuple[int, int], SemainePlan, dict, list[str], dict[str, str]] | None
    ) = None

    for _ in range(params.i("generation.passes_de_dosage")):
        semaine, resultats, fallbacks, deviations = _un_passage(
            semaine_macro, enveloppe, contexte, etat, catalogue, plan_prefixe,
            date_course, policy_version, generation, params, plafond_sl,
            plafond_qualite,
        )
        violations = valider(
            _plan_partiel(
                contexte, semaine_macro, plan_prefixe,
                list(semaine.seances), date_course, policy_version,
                catalogue, budgets,
            ),
            contexte=contexte,
            archetypes_connus=frozenset(etat.a_deja_fait),
            catalogue=catalogue,
            params=params,
        )
        # A nombre egal, une regle de §4 compte plus qu'une regle hors spec.
        n_violations = (
            len(violations),
            sum(v.regle not in REGLES_HORS_SPEC for v in violations),
        )
        # `<=` et non `<` : a nombre de violations egal, on garde la passe la
        # plus recente. Les corrections de dosage ont ete calculees pour une
        # raison ; les jeter au profit d'une passe anterieure equivalente
        # annulerait un gel de volume ou un plafond de qualite deja applique.
        # La boucle est bornee, donc pas d'oscillation infinie.
        if meilleur is None or n_violations <= meilleur[0]:
            meilleur = (n_violations, semaine, resultats, fallbacks, deviations)
        if not violations:
            break

        nouveau_sl = _plafond_sortie_longue(semaine, params)
        nouveau_q = _plafond_qualite(semaine, plan_prefixe, params)
        correction = _correction_decharge(semaine, plan_prefixe, params)
        if nouveau_sl is None and nouveau_q is None and correction is None:
            break
        plafond_sl = nouveau_sl if nouveau_sl is not None else plafond_sl
        if nouveau_q is not None:
            plafond_qualite, geler = nouveau_q
            if geler:
                # On ne peut plus baisser la qualite : c'est le volume qui gele.
                reference = next(
                    (w for w in reversed(plan_prefixe) if not w.est_decharge), None
                )
                if reference is not None:
                    enveloppe = Budgets(
                        duree_totale=min(
                            enveloppe.duree_totale, reference.volume
                        ),
                        n_qualite=enveloppe.n_qualite,
                        d_plus=enveloppe.d_plus,
                        ecc=enveloppe.ecc,
                    )
        if correction is not None:
            enveloppe = Budgets(
                duree_totale=enveloppe.duree_totale * correction,
                n_qualite=enveloppe.n_qualite,
                d_plus=enveloppe.d_plus * correction,
                ecc=enveloppe.ecc,
            )

    _, semaine, resultats, fallbacks, deviations = meilleur

    _emettre_evenements(
        semaine, resultats, deviations, budgets, contexte, etat, semaine_macro,
        policy_version, catalogue, journal, timestamp,
    )
    return semaine, fallbacks


def _plafond_progression_sl(
    contexte: Contexte, prefixe: tuple[SemainePlan, ...], params: Params
) -> float | None:
    """Plafond de la sortie longue pour qui a declare sa plus longue sortie.

    Sans lui, la premiere sortie longue vaut 32 % du volume : 145 min pour un
    athlete qui n'a jamais depasse une heure. Non declaree, rien n'est borne.
    """
    if contexte.plus_longue_sortie_12m is None:
        return None
    deja = [w.sortie_longue.duree for w in prefixe if w.sortie_longue is not None]
    return max(contexte.plus_longue_sortie_12m, *deja, 0.0) * (
        1.0 + params.f("validateur.progression_volume_max_pct")
    )


def _plafond_sortie_longue(semaine: SemainePlan, params: Params) -> float | None:
    """Plafond a imposer a la sortie longue, ou None si §4 est deja respecte.

    La sortie longue est dimensionnee sur le BUDGET, mais §4 la borne sur le
    volume REALISE — et §3.1 interdit de viser le budget comme une cible. Quand
    l'ecart fait deraper sa part, on redemande a L1 de doser, cette fois avec le
    plafond calcule sur les seances effectivement placees. Une seule grandeur
    bouge : personne ne retouche silencieusement le reste de la semaine.
    """
    sl = semaine.sortie_longue
    if sl is None or semaine.volume <= 0:
        return None
    part_max = params.f("validateur.sortie_longue_max_pct_volume")
    if sl.duree <= part_max * semaine.volume + 1e-9:
        return None
    autres = semaine.volume - sl.duree
    return part_max * autres / (1.0 - part_max)


def _plafond_qualite(
    semaine: SemainePlan, prefixe: tuple[SemainePlan, ...], params: Params
) -> tuple[int, bool] | None:
    """Plafond sur le NOMBRE de slots de qualite, ou None si §4 est respecte.

    "Jamais volume ET intensite en hausse la meme semaine" (§4), dans sa
    formulation discrete (H-05). Quand les deux montent, on ne touche pas au
    volume — c'est la decision de L1 — on ramene le nombre de seances de qualite
    a celui de la derniere semaine de charge.

    Retourne `(plafond, geler_volume)`. Le plafond vaut au moins 1 : une semaine
    ne doit pas tomber a zero qualite, sans quoi elle devient une reference
    degeneree qui interdit a la suivante de remonter.

    `geler_volume` est vrai quand le plancher de 1 rend le plafond insuffisant —
    typiquement au retour d'une semaine sans qualite. §4 interdit de monter les
    deux : puisqu'on ne peut plus baisser la qualite, c'est le volume qui gele.

    Exception, a petit volume : gele, il serait trop bas pour qu'un creneau de
    qualite s'ouvre, et le plan resterait bloque sans volume NI qualite. Le volume
    monte alors seul une semaine, et la qualite entre la suivante.

    R15 passe d'abord : si aucun echange n'a ramene le cumul d'intensite sous sa
    limite, une seance de qualite se retire et son temps redevient facile.
    """
    n_qualite = sum(s.slot_type is SlotType.QUALITE for s in semaine.seances)
    if n_qualite > 1 and semaine.part_zone_1 < (
        params.f("validateur.plancher_zone_1_cumul") - 1e-9
    ):
        return n_qualite - 1, False

    reference = next((w for w in reversed(prefixe) if not w.est_decharge), None)
    if reference is None or semaine.est_decharge:
        return None
    if semaine.volume <= reference.volume + 1e-9:
        return None
    if semaine.n_seances_z2_z3 <= reference.n_seances_z2_z3:
        return None

    # Toutes les seances Z2/Z3 ne viennent pas d'un slot de qualite : une sortie
    # longue progressive en porte. Le plafond ne peut agir que sur les slots de
    # qualite, il doit donc deduire le reste.
    hors_qualite = sum(
        1
        for s in semaine.seances
        if s.contient_z2_z3 and s.slot_type is not SlotType.QUALITE
    )
    cible = reference.n_seances_z2_z3 - hors_qualite
    if cible < 1 and reference.volume * params.f(
        "placement_slots.part_max_intense_du_budget"
    ) < params.f("placement_slots.duree_min_slot_intense"):
        return 0, False
    return max(1, cible), cible < 1


def _correction_decharge(
    semaine: SemainePlan,
    prefixe: tuple[SemainePlan, ...],
    params: Params,
) -> float | None:
    """Facteur a appliquer au budget d'une decharge, ou None si §4 est respecte.

    §4 borne la decharge a [-40 %, -30 %] du volume REALISE de la semaine
    precedente. La granularite des archetypes fait que le volume place ne tombe
    pas exactement sur l'enveloppe emise : on redemande donc a L1 une enveloppe
    qui, elle, atterrit dans la fourchette. C'est L1 qui possede l'amplitude de
    la decharge — personne d'autre ne la retouche.
    """
    if not semaine.est_decharge or not prefixe or semaine.volume <= 0:
        return None
    precedente = prefixe[-1]
    if precedente.volume <= 0:
        return None
    reduction = (precedente.volume - semaine.volume) / precedente.volume
    bas = params.f("validateur.decharge_reduction_min_pct")
    haut = params.f("validateur.decharge_reduction_max_pct")
    if bas - 1e-9 <= reduction <= haut + 1e-9:
        return None
    cible = precedente.volume * (1.0 - (bas + haut) / 2.0)
    return cible / semaine.volume


def _un_passage(
    semaine_macro: SemaineMacro,
    budgets: Budgets,
    contexte: Contexte,
    etat: Etat,
    catalogue: Catalogue,
    plan_prefixe: tuple[SemainePlan, ...],
    date_course: date,
    policy_version: str,
    generation: str,
    params: Params,
    plafond_sortie_longue: float | None = None,
    plafond_qualite: int | None = None,
):
    """Un cycle dosage -> remplissage -> reparation."""
    slots = _ordre_slots(
        placer_slots(
            semaine_macro, contexte, budgets, params, catalogue,
            plafond_sortie_longue, plafond_qualite,
        ),
        ORDRE_REMPLISSAGE,
    )
    resultats: dict[str, ResultatL2] = {}
    seances: dict[str, SeancePrevue] = {}
    fallbacks: list[str] = []
    deviations: dict[str, str] = {}
    budget_restant = budgets

    for slot in slots:
        resultat = selectionner(
            catalogue=catalogue,
            slot=slot,
            phase=semaine_macro.phase,
            contexte=contexte,
            etat=etat,
            budget=budget_restant,
            numero_semaine=semaine_macro.numero,
            seance_prevue_id=identifiant_seance(
                contexte.athlete_id, generation, slot.slot_id
            ),
            params=params,
        )
        resultats[slot.slot_id] = resultat
        seances[slot.slot_id] = _eviter_doublon(
            resultat, slot, seances, etat, budget_restant, semaine_macro.phase,
            params, deviations,
        )
        if resultat.fallback:
            fallbacks.append(f"{slot.slot_id} : {resultat.raison_fallback}")
        retenue = seances[slot.slot_id]
        budget_restant = budget_restant.consommer(
            duree=retenue.duree,
            qualite=retenue.est_qualite,
            d_plus=retenue.d_plus,
            ecc=retenue.cout_ecc_points,
        )

    seances = _reparer_semaine(
        slots, resultats, seances, semaine_macro, budgets, contexte, etat,
        catalogue, plan_prefixe, date_course, policy_version, params, deviations,
    )
    return (
        _semaine(semaine_macro, budgets, list(seances.values())),
        resultats,
        fallbacks,
        deviations,
    )


def _emettre_evenements(
    semaine: SemainePlan,
    resultats: dict[str, ResultatL2],
    deviations: dict[str, str],
    budgets: Budgets,
    contexte: Contexte,
    etat: Etat,
    semaine_macro: SemaineMacro,
    policy_version: str,
    catalogue: Catalogue,
    journal: JournalDecisions,
    timestamp: datetime,
) -> None:
    """Emet la trace de la semaine (§5).

    Un evenement `selection` par slot, portant le choix REEL de l'argmax et son
    classement — jamais amende. Puis, quand le plan a finalement retenu autre
    chose, un second evenement `reparation` qui designe le premier par
    `remplace`. Les deux coexistent : sans le premier on ignore ce que le score
    voulait, sans le second le log ne decrit pas le plan.
    """
    par_slot = {_slot_de(s.seance_prevue_id): s for s in semaine.seances}
    budget_restant = budgets

    for slot_id in sorted(resultats):
        resultat = resultats[slot_id]
        finale = par_slot.get(slot_id)
        if finale is None:
            continue

        origine = journal.emettre(
            evenement_l2(
                athlete_id=contexte.athlete_id,
                timestamp=timestamp,
                resultat=resultat,
                etat=etat,
                budgets=budget_restant,
                phase=semaine_macro.phase,
                slot_type=finale.slot_type,
                semaine_bloc=semaine_macro.semaine_bloc,
                policy_version=policy_version,
                catalogue_version=catalogue.version,
            )
        )

        budget_restant = budget_restant.consommer(
            duree=finale.duree,
            qualite=finale.est_qualite,
            d_plus=finale.d_plus,
            ecc=finale.cout_ecc_points,
        )

        if finale.archetype_id != resultat.seance.archetype_id:
            raison = deviations.get(
                slot_id, "reconciliation slot/plan (raison non tracee)"
            )
            journal.emettre(
                evenement_reparation(
                    athlete_id=contexte.athlete_id,
                    timestamp=timestamp,
                    origine=origine,
                    seance=finale,
                    raison=raison,
                    action=(
                        ActionEvent.DIVERSIFICATION
                        if raison.startswith("doublon")
                        else ActionEvent.REPARATION
                    ),
                    etat=etat,
                    budgets=budget_restant,
                    policy_version=policy_version,
                    catalogue_version=catalogue.version,
                )
            )


def _eviter_doublon(
    resultat: ResultatL2,
    slot,
    deja: dict[str, SeancePrevue],
    etat: Etat,
    budget: Budgets,
    phase: Phase,
    params: Params,
    deviations: dict[str, str],
) -> SeancePrevue:
    """Evite de servir deux fois le meme travail INTENSE dans la meme semaine.

    Le terme `fraicheur` de §3.4 gere la monotonie ENTRE semaines : il lit
    `a_deja_fait`, qui ne bouge pas pendant qu'on remplit une semaine. Deux slots
    de qualite peuvent donc recevoir le meme archetype le mardi et le jeudi.

    Ne s'applique qu'aux slots contraints : deux sorties d'endurance fondamentale
    dans la meme semaine ne sont pas de la monotonie, c'est le fond du plan.

    On descend dans le classement DEJA produit par le filtre jusqu'au premier
    archetype non encore place — exactement le mecanisme de la passe de
    reparation. Le filtre n'est ni rejoue ni relache (INV-07).
    """
    if resultat.fallback or not resultat.classement:
        return resultat.seance
    if slot.type is SlotType.FACILE:
        return resultat.seance
    places = {
        s.archetype_id
        for s in deja.values()
        if s.slot_type is not SlotType.FACILE
    }
    if resultat.seance.archetype_id not in places:
        return resultat.seance
    for candidat in resultat.classement:
        if candidat.id in places:
            continue
        deviations[slot.slot_id] = (
            f"doublon intra-semaine : {resultat.seance.archetype_id} deja place "
            f"sur un autre slot contraint -> {candidat.id}"
        )
        return materialiser(
            candidat.archetype, slot, phase, etat, budget,
            resultat.seance.seance_prevue_id, params,
        )
    return resultat.seance


def _slots_mis_en_cause(
    violations, seances: dict[str, SeancePrevue]
) -> dict[str, float]:
    """slot_id -> gravite du depassement le plus grave qui le met en cause.

    Sans le champ `seance_ids` et l'amplitude portes par la violation, il n'y
    aurait rien a viser : la reparation ne saurait que compter des violations et
    devrait tout essayer.
    """
    par_seance = {s.seance_prevue_id: cle for cle, s in seances.items()}
    vises: dict[str, float] = {}
    for v in violations:
        # `depassement` est l'ecart rapporte a la limite : comparable d'une
        # regle a l'autre, contrairement a l'ecart brut qui melange des minutes,
        # des heures et des parts.
        gravite = v.depassement if v.depassement is not None else 0.0
        for seance_id in v.seance_ids:
            slot_id = par_seance.get(seance_id)
            if slot_id is not None:
                # On retient la PIRE infraction qui met ce creneau en cause.
                vises[slot_id] = max(vises.get(slot_id, 0.0), gravite)
    return vises


def _budget_disponible(
    budgets: Budgets, seances: dict[str, SeancePrevue], sauf: str
) -> Budgets:
    """Budget restant si toutes les seances sauf `sauf` sont conservees.

    INV-08 : c'est bien un RESTE de la semaine courante, jamais un report.
    """
    restant = budgets
    for slot_id, seance in seances.items():
        if slot_id == sauf:
            continue
        restant = restant.consommer(
            duree=seance.duree,
            qualite=seance.est_qualite,
            d_plus=seance.d_plus,
            ecc=seance.cout_ecc_points,
        )
    return restant


def _reparer_semaine(
    slots: list,
    resultats: dict[str, ResultatL2],
    seances: dict[str, SeancePrevue],
    semaine_macro: SemaineMacro,
    budgets: Budgets,
    contexte: Contexte,
    etat: Etat,
    catalogue: Catalogue,
    plan_prefixe: tuple[SemainePlan, ...],
    date_course: date,
    policy_version: str,
    params: Params,
    deviations: dict[str, str] | None = None,
) -> dict[str, SeancePrevue]:
    """Echange les choix tant que cela reduit les violations de §4.

    Descente stricte du couple (nombre de violations, somme des depassements). A
    nombre egal, reduire l'ampleur compte : une semaine a 63 % de Z1 peut demander
    deux echanges, dont le premier ne leve rien a lui seul. Les choix sont en
    nombre fini et `passes_de_reparation` borne la boucle.
    Si aucun echange ne l'ameliore, la semaine sort telle quelle et la violation
    remonte au validateur — mieux vaut un plan signale non conforme qu'un plan
    silencieusement retouche.
    """
    connus = frozenset(etat.a_deja_fait)
    deviations = deviations if deviations is not None else {}

    def diagnostiquer(candidates: dict[str, SeancePrevue]):
        violations = (
            valider(
                _plan_partiel(
                    contexte, semaine_macro, plan_prefixe,
                    list(candidates.values()), date_course, policy_version,
                    catalogue, budgets,
                ),
                contexte=contexte,
                archetypes_connus=connus,
                catalogue=catalogue,
                params=params,
            )
        )
        return violations

    def compter(candidates):
        v = diagnostiquer(candidates)
        ampleur = round(sum(x.depassement or 0.0 for x in v), 9)
        return (len(v), ampleur), {x.regle for x in v}, v

    courant, regles_courantes, violations = compter(seances)
    passes_max = params.i("generation.passes_de_reparation")
    visees: defaultdict[str, set[str]] = defaultdict(set)

    def a_allure_course(semaine: dict[str, SeancePrevue]) -> bool:
        return any(catalogue[s.archetype_id].allure_course for s in semaine.values())

    def tenter(candidats_slots, garder_allure: bool) -> bool:
        """Essaie d'ameliorer en ne touchant qu'aux creneaux donnes.

        `garder_allure` : refuse l'echange qui retire la derniere seance a allure
        de course de la semaine.
        """
        nonlocal seances, courant, regles_courantes, violations
        ameliore = False
        for slot in candidats_slots:
            resultat = resultats[slot.slot_id]
            if resultat.fallback:
                continue  # rien a echanger : le filtre n'a laisse aucun candidat
            dispo = _budget_disponible(budgets, seances, slot.slot_id)
            for candidat in resultat.classement:
                if candidat.id == seances[slot.slot_id].archetype_id:
                    continue
                essai = materialiser(
                    candidat.archetype, slot, semaine_macro.phase, etat, dispo,
                    seances[slot.slot_id].seance_prevue_id, params,
                )
                apres = dispo.consommer(
                    duree=essai.duree, qualite=essai.est_qualite,
                    d_plus=essai.d_plus, ecc=essai.cout_ecc_points,
                )
                # Tolerance : une semaine qui remplit son budget tombe a -1e-14, et
                # sans elle plus aucun echange n'etait possible.
                if apres.ecc < 0 or apres.n_qualite < 0 or apres.duree_totale < -1e-6:
                    continue  # L2 depense dans l'enveloppe, il ne la depasse pas
                if slot.type is not SlotType.FACILE and any(
                    autre.archetype_id == candidat.id
                    and autre.slot_type is not SlotType.FACILE
                    for cle, autre in seances.items()
                    if cle != slot.slot_id
                ):
                    continue  # ne pas reintroduire un doublon deja evite
                essai_seances = {**seances, slot.slot_id: essai}
                if (
                    garder_allure
                    and a_allure_course(seances)
                    and not a_allure_course(essai_seances)
                ):
                    continue
                n, regles, v = compter(essai_seances)
                if n < courant:
                    # Un creneau peut etre echange deux fois : on cumule les regles
                    # visees, et l'argmax cite reste celui du score.
                    visees[slot.slot_id] |= (
                        regles_courantes - regles
                    ) or regles_courantes
                    deviations[slot.slot_id] = (
                        "reconciliation slot/plan : "
                        f"{', '.join(sorted(visees[slot.slot_id]))} "
                        f"(argmax {resultat.seance.archetype_id}"
                        f" -> {essai.archetype_id})"
                    )
                    seances, courant, regles_courantes = essai_seances, n, regles
                    violations = v
                    ameliore = True
                    break
        return ameliore

    for _ in range(passes_max):
        if not violations:
            break
        # Le validateur ne dit pas seulement QUE la semaine est fautive : il
        # nomme les seances en cause et chiffre le depassement. On essaie donc
        # d'abord celles-la, de la plus grosse infraction a la plus petite.
        vises = _slots_mis_en_cause(violations, seances)
        ordonnes = sorted(
            (s for s in slots if s.slot_id in vises),
            key=lambda s: (-vises[s.slot_id], s.slot_id),  # le pire d'abord
        )
        # Le balayage reste en second rideau, et seulement si le tir cible a
        # echoue : certaines regles portent sur la semaine entiere sans designer
        # de seance, et une correction peut passer par un creneau que le
        # validateur n'a pas montre du doigt.
        restants = [s for s in slots if s.slot_id not in vises]
        # La seance a allure de course est la cle de la phase : on n'y touche qu'en
        # dernier recours.
        if not any(
            tenter(groupe, garder_allure)
            for garder_allure in (True, False)
            for groupe in (ordonnes, restants)
        ):
            break

    return seances


def _semaine(
    semaine_macro: SemaineMacro,
    budgets: Budgets,
    seances: list[SeancePrevue],
) -> SemainePlan:
    return SemainePlan(
        numero=semaine_macro.numero,
        debut=semaine_macro.debut,
        phase=semaine_macro.phase,
        est_decharge=semaine_macro.est_decharge,
        budgets=budgets,
        seances=tuple(sorted(seances, key=lambda s: (s.date, s.seance_prevue_id))),
        semaine_bloc=semaine_macro.semaine_bloc,
    )


def _plan_partiel(
    contexte: Contexte,
    semaine_macro: SemaineMacro,
    prefixe: tuple[SemainePlan, ...],
    seances: list[SeancePrevue],
    date_course: date,
    policy_version: str,
    catalogue: Catalogue,
    budgets: Budgets,
) -> Plan:
    return Plan(
        athlete_id=contexte.athlete_id,
        date_course=date_course,
        semaines=(*prefixe, _semaine(semaine_macro, budgets, seances)),
        policy_version=policy_version,
        catalogue_version=catalogue.version,
    )


def _projeter(
    projection: JournalExecutions, semaine: SemainePlan, athlete_id: str
) -> JournalExecutions:
    """Ajoute les seances de la semaine au journal de projection, comme si elles
    etaient executees telles que prevues.

    C'est une PROJECTION, pas une observation : elle ne sert qu'a faire avancer
    l'etat pendant la generation. Elle ne touche jamais le vrai journal
    d'executions, qui reste la seule source de verite (§1.2).

    AVERTISSEMENT — la projection pose `rpe = rpe_attendu` sur chaque seance.
    Donc `srpe_ratio` y vaut invariablement 1, donc `flag_srpe` ne se leve
    jamais, donc L3 est NEUTRE sur un plan projete. C'est coherent (on ne peut
    pas simuler la fatigue d'un athlete qui n'a rien couru) mais il ne faut
    surtout pas en conclure que le plan a ete "valide par L3" : brancher la
    readiness sur la projection ne produirait que du bruit sans signal.
    """
    courant = projection
    for s in semaine.seances:
        if s.duree <= 0:
            continue
        courant = courant.ajouter(
            Execution(
                execution_id=f"proj-{s.seance_prevue_id}",
                athlete_id=athlete_id,
                date=s.date,
                statut=Statut.FAITE,
                duree=s.duree,
                seance_prevue_id=s.seance_prevue_id,
                d_plus=s.d_plus,
                d_moins=s.d_moins,
                temps_par_zone=dict(s.temps_par_zone),
                rpe=s.rpe_attendu,
                archetype_id=s.archetype_id,
            )
        )
    return courant


def _derouler(
    macro: tuple[SemaineMacro, ...],
    contexte: Contexte,
    catalogue: Catalogue,
    etat: Etat,
    volume_reference: float,
    decisions_bloc: dict[int, DecisionBloc],
    generation: str,
    prefixe: tuple[SemainePlan, ...],
    journal: JournalDecisions,
    projection: JournalExecutions,
    timestamp: datetime,
    params: Params,
) -> tuple[list[SemainePlan], list[str]]:
    """Deroule L1 puis L2 sur une sequence de semaines macro deja fixee.

    Partage par `generer_plan` et `replanifier` : la difference entre les deux
    n'est PAS ce qu'elles font semaine par semaine, c'est d'ou vient le macro.
    """
    taille_bloc = params.i("gabarit_l0.semaines_par_bloc")
    semaines: list[SemainePlan] = []
    fallbacks: list[str] = []
    etat_courant = etat

    for semaine_macro in macro:
        numero_bloc = semaine_macro.numero // taille_bloc
        decision = decisions_bloc.get(numero_bloc, DecisionBloc.PROGRESSE)
        budgets = emettre_budgets(
            semaine_macro, volume_reference, decision, params
        )
        semaine, fallbacks_semaine = _remplir_semaine(
            semaine_macro=semaine_macro,
            budgets=budgets,
            contexte=contexte,
            etat=etat_courant,
            catalogue=catalogue,
            plan_prefixe=(*prefixe, *semaines),
            date_course=contexte.objectif.date,
            policy_version=params.policy_version,
            generation=generation,
            journal=journal,
            timestamp=timestamp,
            params=params,
        )
        semaines.append(semaine)
        fallbacks.extend(fallbacks_semaine)
        # La reference du budget suivant est le volume REALISE de la semaine de
        # charge. C'est sur les volumes realises que porte la borne de +10 % de
        # §4 : progresser depuis l'enveloppe emise laisserait le budget filer
        # au-dessus de ce que le plan place reellement.
        # INV-08 est respecte : rien n'est reporte, aucun reliquat n'est cumule.
        if not semaine_macro.est_decharge:
            volume_reference = semaine.volume

        # Projection de l'etat : L2 tourne chaque semaine sur l'etat du moment
        # (§2). Derouler plusieurs semaines d'un coup exige donc de faire
        # avancer l'etat comme si le plan etait suivi. Voir HYPOTHESES.md (H-02).
        projection = _projeter(projection, semaine, contexte.athlete_id)
        etat_courant = construire_etat(
            journal=projection,
            catalogue=catalogue,
            date_reference=semaine_macro.fin,
            athlete_id=contexte.athlete_id,
            params=params,
        )

    return semaines, fallbacks


def _volume_de_depart(contexte: Contexte, etat: Etat, params: Params) -> float:
    """Volume qui amorce les budgets de L1.

    Reutilise la meme bascule que les prerequis du catalogue (§1.1) : le profil
    declare vaut au demarrage a froid, l'etat le remplace apres 8 semaines de
    donnees. Garder `volume_actuel_hebdo` comme plancher permanent maintiendrait
    un athlete detrained a un volume declare des mois plus tot.
    """
    volume = volume_de_reference(contexte, etat, params)
    if volume <= 0:
        # Sans volume de reference, L1 emet des budgets nuls et le plan sort
        # avec 28 semaines de seances a zero minute — sans rien signaler. Un
        # plan absurde doit etre impossible, pas silencieux (§0.1).
        raise ValueError(
            "aucun volume de reference : renseigner `contexte.volume_actuel_hebdo` "
            "(demarrage a froid, §1.1) ou fournir un `journal_reel` non vide. "
            "Sans lui, tous les budgets valent zero."
        )
    return volume


def generer_plan(
    contexte: Contexte,
    catalogue: Catalogue,
    date_debut: date,
    etat: Etat | None = None,
    decisions_bloc: dict[int, DecisionBloc] | None = None,
    journal: JournalDecisions | None = None,
    journal_reel: JournalExecutions | None = None,
    timestamp: datetime = EPOCH,
    params: Params | None = None,
) -> ResultatGeneration:
    """Genere le plan complet, de `date_debut` a la course. Fait tourner L0.

    Ne prend PAS de readiness : INV-05 par construction.

    `decisions_bloc` porte les decisions L1 prises manuellement (§7), indexees par
    numero de bloc. Un bloc absent vaut PROGRESSE.

    `journal_reel` amorce la projection avec l'historique reel de l'athlete.

    Pour replanifier en cours de saison, utiliser `replanifier` : §2 dit que L0
    "ne tourne qu'une fois, sauf changement d'objectif ou blessure".
    """
    params = params or params_defaut()
    journal = journal or JournalDecisions()
    etat = etat or Etat(athlete_id=contexte.athlete_id, date_reference=date_debut)

    semaines, fallbacks = _derouler(
        macro=construire_macro(date_debut, contexte.objectif.date, params),
        contexte=contexte,
        catalogue=catalogue,
        etat=etat,
        volume_reference=_volume_de_depart(contexte, etat, params),
        decisions_bloc=decisions_bloc or {},
        # Discriminant de generation : replanifier a une autre date produit des
        # seances distinctes, meme sur la meme semaine calendaire. Date et non
        # horodatage — la generation reste sans horloge (INV-10).
        generation=f"{date_debut:%Y%m%d}",
        prefixe=(),
        journal=journal,
        projection=journal_reel or JournalExecutions(),
        timestamp=timestamp,
        params=params,
    )
    return _resultat(contexte, catalogue, semaines, fallbacks, journal, etat, params)


def replanifier(
    plan: Plan,
    contexte: Contexte,
    catalogue: Catalogue,
    a_partir_de: date,
    etat: Etat,
    decisions_bloc: dict[int, DecisionBloc] | None = None,
    journal: JournalDecisions | None = None,
    journal_reel: JournalExecutions | None = None,
    timestamp: datetime = EPOCH,
    params: Params | None = None,
) -> ResultatGeneration:
    """Refait L1 et L2 a partir d'une semaine, en CONSERVANT le macro de L0.

    §2 : "L0 ne tourne qu'une fois, sauf changement d'objectif ou blessure." Une
    replanification de fin de bloc est une decision de L1 — les phases, les
    semaines de decharge et la date d'affutage ne bougent pas.

    Repasser par `generer_plan` reconstruirait le macro depuis la date du jour :
    il rognerait la base deja effectuee, decalerait les phases, et refuserait
    meme de generer des qu'il reste moins que specifique + affutage — alors que
    l'athlete a deja fait la moitie du specifique.

    Les semaines anterieures a `a_partir_de` sont conservees telles quelles.
    """
    params = params or params_defaut()
    journal = journal or JournalDecisions()

    conservees = tuple(w for w in plan.semaines if w.debut < a_partir_de)
    a_refaire = tuple(w for w in plan.semaines if w.debut >= a_partir_de)
    if not a_refaire:
        return _resultat(
            contexte, catalogue, list(conservees), [], journal, etat, params
        )

    macro = tuple(
        SemaineMacro(
            numero=w.numero, debut=w.debut, phase=w.phase,
            est_decharge=w.est_decharge, semaine_bloc=w.semaine_bloc,
        )
        for w in a_refaire
    )
    derniere_charge = next(
        (w.volume for w in reversed(conservees) if not w.est_decharge), 0.0
    )
    semaines, fallbacks = _derouler(
        macro=macro,
        contexte=contexte,
        catalogue=catalogue,
        etat=etat,
        # Pas de `max` avec le volume declare : il faisait remonter d'un coup un
        # athlete qui sortait d'une semaine de maladie.
        volume_reference=derniere_charge
        or _volume_de_depart(contexte, etat, params),
        decisions_bloc=decisions_bloc or {},
        generation=f"{a_partir_de:%Y%m%d}",
        prefixe=conservees,
        journal=journal,
        projection=journal_reel or JournalExecutions(),
        timestamp=timestamp,
        params=params,
    )
    return _resultat(
        contexte, catalogue, [*conservees, *semaines], fallbacks, journal,
        etat, params,
    )


def _resultat(
    contexte: Contexte,
    catalogue: Catalogue,
    semaines: list[SemainePlan],
    fallbacks: list[str],
    journal: JournalDecisions,
    etat: Etat,
    params: Params,
) -> ResultatGeneration:
    plan = Plan(
        athlete_id=contexte.athlete_id,
        date_course=contexte.objectif.date,
        semaines=tuple(semaines),
        policy_version=params.policy_version,
        catalogue_version=catalogue.version,
    )
    violations = valider(
        plan,
        contexte=contexte,
        archetypes_connus=frozenset(etat.a_deja_fait),
        catalogue=catalogue,
        params=params,
    )
    return ResultatGeneration(
        plan=plan, journal=journal, violations=violations, fallbacks=fallbacks
    )


# ---------------------------------------------------------------------------
# Pilotage quotidien
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VueAthlete:
    """Ce qu'on montre a l'athlete (H-02).

    Au-dela du bloc en cours, le plan est une fiction a adherence 100 % : L1 va
    le contredire a chaque fin de bloc. Affiche en detail sur 28 semaines, il
    serait vecu comme de l'instabilite plutot que comme du coaching. On expose
    donc le detail du bloc courant, et la forme macro au-dela.

    La projection continue de tourner en interne — L0 et L1 en ont besoin pour
    dimensionner — elle n'est simplement pas montree.
    """

    bloc_courant: tuple[SemainePlan, ...]
    #: (numero, phase, volume cible en minutes, semaine de decharge)
    horizon: tuple[tuple[int, str, float, bool], ...]


def vue_athlete(plan: Plan, semaine_courante: int, params: Params) -> VueAthlete:
    """Detail du bloc en cours, macro au-dela."""
    taille = params.i("gabarit_l0.semaines_par_bloc")
    debut_bloc = (semaine_courante // taille) * taille
    fin_bloc = debut_bloc + taille
    return VueAthlete(
        bloc_courant=tuple(
            w for w in plan.semaines if debut_bloc <= w.numero < fin_bloc
        ),
        horizon=tuple(
            (w.numero, w.phase.value, w.budgets.duree_totale, w.est_decharge)
            for w in plan.semaines
            if w.numero >= fin_bloc
        ),
    )


@dataclass
class ResultatJour:
    resultat: ResultatL3
    evenement: DecisionEvent


def piloter_jour(
    jour: date,
    plan: Plan,
    contexte: Contexte,
    catalogue: Catalogue,
    journal_executions: JournalExecutions,
    canal: CanalReadiness = CANAL_VIDE,
    historique: HistoriqueL3 | None = None,
    journal: JournalDecisions | None = None,
    timestamp: datetime | None = None,
    mode: Mode = Mode.PRODUCTION,
    params: Params | None = None,
) -> ResultatJour | None:
    """Decision L3 du jour. Retourne None si le plan ne prevoit rien ce jour.

    L'etat est reconstruit depuis le journal d'executions : L3 lit `etat` et
    `readiness`, jamais `execution` directement (§1.2).

    `timestamp` non fourni : heure reelle en PRODUCTION, EPOCH en GENERATION.
    Les tests passent un horodatage explicite pour rester reproductibles.
    """
    params = params or params_defaut()
    if timestamp is None:
        timestamp = (
            horodatage_production() if mode is Mode.PRODUCTION else EPOCH
        )
    journal = journal or JournalDecisions()
    semaine = plan.semaine_de(jour)
    if semaine is None:
        return None
    seances = [s for s in semaine.seances if s.date == jour]
    if not seances:
        return None
    seance = seances[0]

    etat = construire_etat(
        journal=journal_executions,
        catalogue=catalogue,
        date_reference=jour,
        athlete_id=contexte.athlete_id,
        params=params,
    )
    resultat = decider(
        jour=jour,
        seance=seance,
        etat=etat,
        contexte=contexte,
        canal=canal,
        catalogue=catalogue,
        historique=historique,
        params=params,
    )
    evenement = journal.emettre(
        evenement_l3(
            athlete_id=contexte.athlete_id,
            jour=jour,
            timestamp=timestamp,
            resultat=resultat,
            etat=etat,
            budgets=semaine.budgets,
            phase=semaine.phase,
            semaine_bloc=semaine.semaine_bloc,
            policy_version=params.policy_version,
            catalogue_version=catalogue.version,
            mode=mode,
        )
    )
    return ResultatJour(resultat=resultat, evenement=evenement)
