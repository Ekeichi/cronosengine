#!/usr/bin/env python3
"""Simulation d'une saison complete sur donnees synthetiques.

    .venv/bin/python simulation.py

Un athlete fictif suit le plan pendant 28 semaines. Chaque jour :

    L3 lit la readiness  ->  maintenir / degrader / remplacer
    l'athlete execute (ou saute)  ->  journal d'executions
    le state builder rejoue le journal  ->  etat

A chaque fin de bloc, L1 produit son bilan, un humain simule tranche
(progresse / repete / regresse), et le plan restant est REGENERE depuis l'etat
reel — pas depuis la projection.

Tout est seede : deux executions donnent la meme saison.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from cronos import (
    CanalReadiness,
    Contexte,
    JournalDecisions,
    JournalExecutions,
    Objectif,
    ProfilObjectif,
    charger_catalogue,
    construire_etat,
    generer_plan,
    params_defaut,
    piloter_jour,
    replanifier,
)
from cronos.contexte import Descente, Montee
from cronos.execution import Douleur, Execution
from cronos.l1 import DecisionBloc, bilan_bloc
from cronos.l3 import HistoriqueL3
from cronos.readiness import SerieObservee, construire_readiness
from cronos.types import Jour, SourceProfil, Statut, Terrain

COURSE = date(2026, 9, 12)
GRAINE = 20260302
N_SEMAINES_DEFAUT = 28


def debut_pour(n_semaines: int) -> date:
    """Lundi de la premiere semaine, pour une saison de `n_semaines`."""
    lundi_course = COURSE - timedelta(days=COURSE.weekday())
    return lundi_course - timedelta(weeks=n_semaines - 1)


# ---------------------------------------------------------------------------
# L'athlete synthetique
# ---------------------------------------------------------------------------


def contexte() -> Contexte:
    return Contexte(
        athlete_id="sim-001",
        objectif=Objectif(
            date=COURSE,
            distance_km=65.0,
            d_plus=3800.0,
            technicite=4,
            profil=ProfilObjectif(
                source=SourceProfil.GPX,
                d_moins=3800.0,
                plus_longue_montee=Montee(d_plus=900.0),
                plus_longue_descente=Descente(d_moins=850.0, pente_moyenne_pct=14.0),
                pct_distance_pente_sup_20=0.22,
                temps_estime=600.0,
            ),
        ),
        jours_disponibles=(
            Jour.MARDI, Jour.MERCREDI, Jour.JEUDI, Jour.SAMEDI, Jour.DIMANCHE
        ),
        duree_max_par_jour={
            Jour.MARDI: 75.0, Jour.MERCREDI: 90.0, Jour.JEUDI: 75.0,
            Jour.SAMEDI: 240.0, Jour.DIMANCHE: 120.0,
        },
        jour_sortie_longue=Jour.SAMEDI,
        terrain_accessible=frozenset(Terrain) - {Terrain.TAPIS},
        anciennete_course=5.0,
        volume_actuel_hebdo=420.0,
    )


@dataclass
class Perturbation:
    """Un episode de la vie reelle.

    Positionne par une PART de la saison, pas par une date absolue : un episode
    doit tomber au meme endroit du plan quelle que soit sa longueur, sinon on ne
    compare plus rien.
    """

    libelle: str
    part_saison: float
    jours: int
    #: multiplicateur sur la HRV (1.0 = normal), delta sur la FC de repos
    hrv: float = 1.0
    fc_bpm: float = 0.0
    dette_sommeil: float = 0.0
    fraicheur: int | None = None
    courbatures: int | None = None
    #: probabilite de sauter une seance pendant l'episode
    p_saut: float = 0.0
    #: multiplicateur sur le RPE ressenti
    rpe: float = 1.0

    _debut: date | None = None

    def cale(self, debut: date, n_semaines: int) -> None:
        self._debut = debut + timedelta(days=int(self.part_saison * n_semaines * 7))

    @property
    def debut(self) -> date:
        assert self._debut is not None, "perturbation non calee"
        return self._debut

    def actif(self, jour: date) -> bool:
        return self.debut <= jour < self.debut + timedelta(days=self.jours)


#: Le scenario. Trois episodes, choisis pour declencher trois mecanismes
#: differents de L3 et de l'escalade.
PERTURBATIONS = [
    Perturbation(
        "semaine de surmenage au travail",
        0.25, 9,
        hrv=0.93, fc_bpm=5.0, dette_sommeil=140.0, fraicheur=2, p_saut=0.35, rpe=1.30,
    ),
    Perturbation(
        "episode infectieux",
        0.50, 6,
        hrv=0.88, fc_bpm=8.0, dette_sommeil=90.0, fraicheur=1, courbatures=4,
        p_saut=0.7, rpe=1.45,
    ),
    Perturbation(
        "canicule",
        0.79, 10,
        hrv=0.96, fc_bpm=3.0, fraicheur=2, courbatures=3, p_saut=0.15, rpe=1.20,
    ),
]


class Physiologie:
    """Genere la readiness du matin. Seedee, donc rejouable."""

    def __init__(self, graine: int):
        self.alea = random.Random(graine)
        self.hrv = SerieObservee()
        self.fc = SerieObservee()
        self.sommeil = SerieObservee()
        self.declaratif: dict[date, tuple[int, int]] = {}

    def journee(self, jour: date, tsb: float) -> None:
        """Produit les mesures du matin.

        La HRV repond a la charge AIGUE relative a la chronique — donc au TSB,
        qui est moyenne-reversible. Un modele qui la ferait deriver avec la CTL
        la placerait durablement sous sa propre baseline glissante et
        declencherait l'escalade en permanence : un artefact de modelisation,
        pas un signal.
        """
        perturbations = [p for p in PERTURBATIONS if p.actif(jour)]
        facteur_hrv = 1.0
        delta_fc = 0.0
        dette = max(0.0, self.alea.gauss(20.0, 25.0))
        fraicheur, courbatures = 4, 2

        for p in perturbations:
            facteur_hrv *= p.hrv
            delta_fc += p.fc_bpm
            dette += p.dette_sommeil
            if p.fraicheur is not None:
                fraicheur = min(fraicheur, p.fraicheur)
            if p.courbatures is not None:
                courbatures = max(courbatures, p.courbatures)

        # TSB tres negatif = surcharge aigue : la HRV plonge, la FC monte.
        # Le TSB revient vers zero, donc l'effet ne derive pas.
        fatigue = min(0.05, max(0.0, -tsb) / 400.0)
        ln_rmssd = 4.20 * facteur_hrv * (1.0 - fatigue) + self.alea.gauss(0, 0.055)
        self.hrv.ajouter(jour, ln_rmssd)
        self.fc.ajouter(jour, 46.0 + delta_fc + fatigue * 40 + self.alea.gauss(0, 1.1))
        self.sommeil.ajouter(jour, dette)
        self.declaratif[jour] = (fraicheur, courbatures)

    def canal(self, jusqu_a: date, params) -> CanalReadiness:
        canal = CanalReadiness({}, params)
        jour = jusqu_a - timedelta(days=70)
        while jour <= jusqu_a:
            if jour in self.declaratif:
                fraicheur, courbatures = self.declaratif[jour]
                canal.enregistrer(
                    construire_readiness(
                        jour, self.hrv, self.fc, self.sommeil, fraicheur, courbatures
                    )
                )
            jour += timedelta(days=1)
        return canal


def executer(
    seance, jour: date, alea: random.Random, catalogue
) -> Execution:
    """L'athlete fait la seance — ou pas. Adherence et RPE synthetiques."""
    p_saut = 0.04
    facteur_rpe = 1.0
    for p in PERTURBATIONS:
        if p.actif(jour):
            p_saut = max(p_saut, p.p_saut)
            facteur_rpe = max(facteur_rpe, p.rpe)

    if alea.random() < p_saut:
        return Execution(
            execution_id=f"x-{seance.seance_prevue_id}",
            athlete_id="sim-001", date=jour, statut=Statut.SAUTEE, duree=0.0,
            seance_prevue_id=seance.seance_prevue_id,
            archetype_id=seance.archetype_id,
        )

    # Faite, parfois raccourcie.
    ratio = 1.0
    statut = Statut.FAITE
    if alea.random() < 0.18:
        ratio = alea.uniform(0.72, 0.94)
        statut = Statut.FAITE_MODIFIEE

    rpe = min(10.0, seance.rpe_attendu * facteur_rpe * alea.gauss(1.0, 0.07))
    douleur = None
    if alea.random() < 0.05:
        douleur = Douleur(zone="genou", niveau=alea.choice([1, 2, 3, 4]))

    return Execution(
        execution_id=f"x-{seance.seance_prevue_id}",
        athlete_id="sim-001", date=jour, statut=statut, duree=seance.duree * ratio,
        seance_prevue_id=seance.seance_prevue_id,
        d_plus=seance.d_plus * ratio, d_moins=seance.d_moins * ratio,
        temps_par_zone={z: m * ratio for z, m in seance.temps_par_zone.items()},
        rpe=round(rpe, 1), douleur=douleur, archetype_id=seance.archetype_id,
    )


def decider_bloc(bilan) -> tuple[DecisionBloc, str]:
    """L'entraineur lit le rapport de fin de bloc (§7 : L1 est manuel en V0)."""
    if bilan.escalades:
        motifs = {e.action_proposee for e in bilan.escalades}
        if "revision_des_budgets_du_bloc" in motifs:
            return DecisionBloc.REGRESSE, "escalade : revision des budgets demandee"
        return DecisionBloc.REPETE, "escalade en attente, on ne progresse pas"
    if bilan.adherence < 0.70:
        return DecisionBloc.REGRESSE, f"adherence {bilan.adherence:.0%}"
    if bilan.srpe_ratio_7j > 1.20:
        return DecisionBloc.REGRESSE, f"srpe_ratio {bilan.srpe_ratio_7j:.2f}"
    if bilan.taux_de_charge < 0.85:
        return DecisionBloc.REPETE, f"charge realisee {bilan.taux_de_charge:.0%}"
    return DecisionBloc.PROGRESSE, "bloc encaisse"


# ---------------------------------------------------------------------------
# La saison
# ---------------------------------------------------------------------------


@dataclass
class Semaine:
    numero: int
    debut: date
    phase: str
    decharge: bool
    prevu: float = 0.0
    realise: float = 0.0
    n_prevues: int = 0
    n_faites: int = 0
    n_sautees: int = 0
    actions: Counter = field(default_factory=Counter)
    ctl: float = 0.0
    tsb: float = 0.0
    srpe: float = 1.0
    escalades: list[str] = field(default_factory=list)
    regenere: str | None = None


def simuler(n_semaines: int = N_SEMAINES_DEFAUT, retourne_plan: bool = False):
    params = params_defaut()
    catalogue = charger_catalogue()
    ctx = contexte()
    alea = random.Random(GRAINE)
    physio = Physiologie(GRAINE)
    debut = debut_pour(n_semaines)
    for perturbation in PERTURBATIONS:
        perturbation.cale(debut, n_semaines)

    # 70 jours de physiologie avant le debut : les baselines HRV/FC ont besoin
    # d'historique, sinon L3 est aveugle pendant deux mois.
    jour = debut - timedelta(days=70)
    while jour < debut:
        physio.journee(jour, 0.0)
        jour += timedelta(days=1)

    journal = JournalExecutions()
    decisions = JournalDecisions()
    historique = HistoriqueL3()
    resultat = generer_plan(ctx, catalogue, debut, params=params)
    plan = resultat.plan
    taille_bloc = params.i("gabarit_l0.semaines_par_bloc")

    rapport: list[Semaine] = []
    decisions_bloc: dict[int, DecisionBloc] = {}
    tsb_courant = 0.0

    for index in range(len(plan.semaines)):
        semaine_plan = next(
            (w for w in plan.semaines if w.numero == index), None
        )
        if semaine_plan is None:
            continue
        ligne = Semaine(
            numero=index, debut=semaine_plan.debut,
            phase=semaine_plan.phase.value, decharge=semaine_plan.est_decharge,
            prevu=semaine_plan.volume, n_prevues=len(semaine_plan.seances),
        )

        for delta in range(7):
            jour = semaine_plan.debut + timedelta(days=delta)
            if jour > COURSE:
                break
            physio.journee(jour, tsb_courant)

            resultat_jour = piloter_jour(
                jour=jour, plan=plan, contexte=ctx, catalogue=catalogue,
                journal_executions=journal, canal=physio.canal(jour, params),
                historique=historique, journal=decisions, params=params,
            )
            if resultat_jour is None:
                continue

            historique = resultat_jour.resultat.historique
            ligne.actions[resultat_jour.resultat.action.name] += 1
            for escalade in resultat_jour.resultat.escalades:
                ligne.escalades.append(escalade.declencheur)

            seance = resultat_jour.resultat.seance
            if seance.duree <= 0:
                continue
            execution = executer(seance, jour, alea, catalogue)
            journal = journal.ajouter(execution)
            if execution.statut is Statut.SAUTEE:
                ligne.n_sautees += 1
            else:
                ligne.n_faites += 1
                ligne.realise += execution.duree

        etat = construire_etat(journal, catalogue, semaine_plan.fin, "sim-001", params)
        ligne.ctl, ligne.tsb, ligne.srpe = etat.ctl, etat.tsb, etat.srpe_ratio_7j
        tsb_courant = etat.tsb
        rapport.append(ligne)

        # --- fin de bloc : L1 lit, tranche, on regenere le reste -------------
        fin_de_bloc = (index + 1) % taille_bloc == 0
        reste = COURSE - semaine_plan.fin
        if fin_de_bloc and reste > timedelta(weeks=4):
            bloc = rapport[-taille_bloc:]
            bilan = bilan_bloc(
                athlete_id="sim-001",
                numero_bloc=index // taille_bloc,
                duree_planifiee=sum(s.prevu for s in bloc),
                duree_realisee=sum(s.realise for s in bloc),
                etat=etat,
                escalades=tuple(),
            )
            escalades_bloc = {e for s in bloc for e in s.escalades}
            bilan = type(bilan)(
                **{**bilan.__dict__,
                   "escalades": tuple(
                       type("E", (), {"declencheur": e, "action_proposee":
                                      "revision_des_budgets_du_bloc"
                                      if "adherence" in e or "degradations" in e
                                      else "decharge_anticipee", "detail": ""})()
                       for e in sorted(escalades_bloc))},
            )
            decision, motif = decider_bloc(bilan)
            decisions_bloc[(index // taille_bloc) + 1] = decision
            ligne.regenere = f"{decision.value} — {motif}"

            # L0 ne rejoue PAS : les phases, decharges et la date d'affutage
            # sont fixees pour la saison (§2). Seuls L1 et L2 repassent.
            suite = semaine_plan.debut + timedelta(weeks=1)
            plan = replanifier(
                plan, ctx, catalogue, suite, etat=etat,
                decisions_bloc=decisions_bloc, journal=decisions,
                journal_reel=journal, params=params,
            ).plan

    return (rapport, plan, journal, decisions) if retourne_plan else rapport


def main() -> None:
    import sys

    n_semaines = int(sys.argv[1]) if len(sys.argv) > 1 else N_SEMAINES_DEFAUT
    rapport, plan, journal, decisions = simuler(n_semaines, retourne_plan=True)
    print(
        f"SIMULATION — athlete synthetique, {n_semaines} semaines, "
        f"graine {GRAINE}"
    )
    print()
    for p in PERTURBATIONS:
        fin = p.debut + timedelta(days=p.jours - 1)
        print(f"  episode : {p.libelle:<32} {p.debut} -> {fin}")
    print()

    entete = (
        f"{'sem':>4} {'phase':<11} {'prevu':>6} {'fait':>6} {'adh':>5} "
        f"{'CTL':>5} {'TSB':>6} {'sRPE':>5}  L3"
    )
    print(entete)
    print("-" * (len(entete) + 18))
    for s in rapport:
        adherence = s.n_faites / s.n_prevues if s.n_prevues else 0.0
        actions = " ".join(
            f"{n}{a[:3].lower()}" for a, n in sorted(s.actions.items())
            if a != "MAINTENIR"
        )
        marque = " (dech)" if s.decharge else ""
        print(
            f"S{s.numero:<3} {s.phase + marque:<11} {s.prevu:6.0f} {s.realise:6.0f} "
            f"{adherence:5.0%} {s.ctl:5.1f} {s.tsb:+6.1f} {s.srpe:5.2f}  {actions}"
        )
        if s.escalades:
            for e in sorted(set(s.escalades)):
                print(f"{'':>4} ↑ escalade : {e}")
        if s.regenere:
            print(f"{'':>4} ⟳ L1 : {s.regenere}")

    # --- ce que la saison a produit ------------------------------------------
    from cronos import valider

    catalogue = charger_catalogue()
    violations = valider(
        plan, contexte=contexte(), catalogue=catalogue, params=params_defaut()
    )
    prevu = sum(s.prevu for s in rapport)
    fait = sum(s.realise for s in rapport)
    print()
    print(f"BILAN — {prevu:.0f} min planifies, {fait:.0f} min realises "
          f"({fait / prevu:.0%})")
    print(f"  executions      : {len(journal)} "
          f"({sum(1 for e in journal if e.statut is Statut.SAUTEE)} sautees)")
    print(f"  decisions       : {len(decisions.evenements)}")
    actions = Counter(e.action.value for e in decisions.evenements)
    print(f"                    {dict(actions.most_common())}")
    print(f"  plan final      : {len(plan.semaines)} semaines, "
          f"{len(plan.seances)} seances, {len(violations)} violation(s)")
    for v in violations:
        print(f"    {v}")

    # Chaque execution se rattache-t-elle a une decision ? (§5, `outcome`)
    ids_decisions = {
        e.seance_prevue_id for e in decisions.evenements if e.seance_prevue_id
    }
    orphelines = [
        e for e in journal
        if e.seance_prevue_id and e.seance_prevue_id not in ids_decisions
    ]
    print(f"  executions orphelines (non rattachables a une decision) : "
          f"{len(orphelines)}")

    archetypes = Counter(
        e.archetype_id for e in journal if e.statut is not Statut.SAUTEE
    )
    print(f"  archetypes vus  : {len(archetypes)} — "
          f"{dict(archetypes.most_common(6))}")


if __name__ == "__main__":
    main()
