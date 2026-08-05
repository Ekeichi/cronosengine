"""DecisionEvent — emis par les quatre niveaux, un seul schema (spec §5).

"C'est la seule piece du systeme qui ne peut pas etre reconstituee
retroactivement. Elle doit etre correcte des le premier jour, meme si elle ne sert
a rien immediatement."

Deux exigences structurent le module :

- `etat_snapshot` est une COPIE, jamais une reference. `EtatSnapshot` est un
  `frozen` construit par valeur : muter l'etat apres l'emission ne peut pas
  reecrire l'histoire.
- On logue les REJETES autant que les retenus. Une contrainte qui rejette 90 %
  des candidats en permanence est mal calibree, et cela ne se voit que la.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime

from .etat import Etat
from .l2 import Candidat, Rejet, ResultatL2
from .l3 import ResultatL3
from .plan import Budgets
from .types import Action, ActionEvent, Niveau, Phase, SlotType, Statut


@dataclass(frozen=True)
class BudgetRestant:
    duree: float
    ecc: int
    n_qualite: int

    @classmethod
    def depuis(cls, budgets: Budgets) -> BudgetRestant:
        return cls(
            duree=budgets.duree_totale, ecc=budgets.ecc, n_qualite=budgets.n_qualite
        )


@dataclass(frozen=True)
class EtatSnapshot:
    """COPIE de l'etat au moment de la decision (§5).

    "Sans elle, impossible de reconstituer pourquoi une decision a ete prise."
    Les dictionnaires sont recopies, pas partages.
    """

    ctl: float
    atl: float
    tsb: float
    volume_7j: float
    srpe_ratio: float
    jours_depuis_ecc: int
    a_deja_fait: dict[str, int]
    exposition_21j: dict[str, float]
    budget_restant: BudgetRestant | None
    drapeaux: tuple[str, ...]

    @classmethod
    def depuis(
        cls,
        etat: Etat,
        budgets: Budgets | None = None,
        drapeaux: tuple[str, ...] = (),
    ) -> EtatSnapshot:
        return cls(
            ctl=etat.ctl,
            atl=etat.atl,
            tsb=etat.tsb,
            volume_7j=etat.volume_7j,
            srpe_ratio=etat.srpe_ratio,
            jours_depuis_ecc=etat.jours_depuis_ecc,
            a_deja_fait={k: v.n for k, v in etat.a_deja_fait.items()},
            exposition_21j={i.value: p for i, p in etat.exposition_21j.items()},
            budget_restant=(
                BudgetRestant.depuis(budgets) if budgets is not None else None
            ),
            drapeaux=tuple(drapeaux),
        )


@dataclass(frozen=True)
class ContexteDecision:
    slot: str | None = None
    phase: str | None = None
    semaine_bloc: int | None = None


@dataclass(frozen=True)
class CandidatLogue:
    id: str
    score: float
    termes: dict[str, float]

    @classmethod
    def depuis(cls, candidat: Candidat) -> CandidatLogue:
        return cls(
            id=candidat.id, score=candidat.score, termes=candidat.termes.as_dict()
        )


@dataclass(frozen=True)
class RejetLogue:
    id: str
    raison: str

    @classmethod
    def depuis(cls, rejet: Rejet) -> RejetLogue:
        return cls(id=rejet.id, raison=rejet.raison)


@dataclass(frozen=True)
class Choix:
    archetype_id: str
    version: str
    parametres: dict[str, float]


@dataclass(frozen=True)
class Outcome:
    """Rempli a posteriori via `seance_prevue_id` (§5).

    "Le seul lien entre une decision et sa consequence. Sans lui, les donnees
    produites sont inexploitables retroactivement."
    """

    statut: Statut
    adherence: float
    rpe: float | None
    srpe_ratio: float | None


@dataclass(frozen=True)
class DecisionEvent:
    decision_id: str
    athlete_id: str
    timestamp: datetime
    niveau: Niveau
    policy_version: str
    catalogue_version: str

    contexte: ContexteDecision
    etat_snapshot: EtatSnapshot

    candidats: tuple[CandidatLogue, ...] = ()
    rejetes_par_filtre: tuple[RejetLogue, ...] = ()

    choisi: Choix | None = None
    action: ActionEvent = ActionEvent.SELECTION
    raison: str = ""

    #: Lien vers la seance emise. Cle de jointure avec `execution`.
    seance_prevue_id: str | None = None
    outcome: Outcome | None = None

    def avec_outcome(self, outcome: Outcome) -> DecisionEvent:
        """Reconciliation a posteriori. L'evenement d'origine n'est pas mute :
        le journal reste append-only."""
        return replace(self, outcome=outcome)

    def to_dict(self) -> dict:
        brut = asdict(self)
        brut["timestamp"] = self.timestamp.isoformat()
        brut["niveau"] = self.niveau.value
        brut["action"] = self.action.value
        if self.outcome is not None:
            brut["outcome"]["statut"] = self.outcome.statut.value
        return brut

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, default=str)


def _identifiant(niveau: Niveau, athlete_id: str, cle: str) -> str:
    """Identifiant deterministe : deux executions sur le meme etat produisent le
    meme plan (INV-10), donc les memes decision_id. Un uuid4 casserait la
    comparabilite de deux runs."""
    if cle.startswith(f"{athlete_id}-"):
        return f"{niveau.value}-{cle}"
    return f"{niveau.value}-{athlete_id}-{cle}"


def evenement_l2(
    athlete_id: str,
    timestamp: datetime,
    resultat: ResultatL2,
    etat: Etat,
    budgets: Budgets,
    phase: Phase,
    slot_type: SlotType,
    semaine_bloc: int,
    policy_version: str,
    catalogue_version: str,
) -> DecisionEvent:
    """§5 pour une selection L2. Top 5 des candidats, tous les rejets."""
    seance = resultat.seance
    raison = (
        f"fallback : {resultat.raison_fallback}"
        if resultat.fallback
        else f"argmax sur {len(resultat.candidats)} candidat(s) retenus au filtre"
    )
    return DecisionEvent(
        decision_id=_identifiant(Niveau.L2, athlete_id, seance.seance_prevue_id),
        athlete_id=athlete_id,
        timestamp=timestamp,
        niveau=Niveau.L2,
        policy_version=policy_version,
        catalogue_version=catalogue_version,
        contexte=ContexteDecision(
            slot=slot_type.value, phase=phase.value, semaine_bloc=semaine_bloc
        ),
        etat_snapshot=EtatSnapshot.depuis(etat, budgets),
        candidats=tuple(CandidatLogue.depuis(c) for c in resultat.candidats),
        rejetes_par_filtre=tuple(RejetLogue.depuis(r) for r in resultat.rejets),
        choisi=Choix(
            archetype_id=seance.archetype_id,
            version=seance.archetype_version,
            parametres=dict(seance.parametres),
        ),
        action=ActionEvent.SELECTION,
        raison=raison,
        seance_prevue_id=seance.seance_prevue_id,
    )


_ACTION_VERS_EVENT = {
    Action.MAINTENIR: ActionEvent.MAINTENIR,
    Action.DEGRADER: ActionEvent.DEGRADER,
    Action.REMPLACER: ActionEvent.REMPLACER,
}


def evenement_l3(
    athlete_id: str,
    jour: date,
    timestamp: datetime,
    resultat: ResultatL3,
    etat: Etat,
    budgets: Budgets | None,
    phase: Phase,
    semaine_bloc: int,
    policy_version: str,
    catalogue_version: str,
) -> DecisionEvent:
    """§5 pour une decision L3. Pas de candidats : L3 ne selectionne pas."""
    seance = resultat.seance
    raison = resultat.raison
    if resultat.escalades:
        declencheurs = ", ".join(e.declencheur for e in resultat.escalades)
        raison = f"{raison} | escalade : {declencheurs}"
    return DecisionEvent(
        decision_id=_identifiant(
            Niveau.L3, athlete_id, f"{jour.isoformat()}-{seance.seance_prevue_id}"
        ),
        athlete_id=athlete_id,
        timestamp=timestamp,
        niveau=Niveau.L3,
        policy_version=policy_version,
        catalogue_version=catalogue_version,
        contexte=ContexteDecision(
            slot=seance.slot_type.value, phase=phase.value, semaine_bloc=semaine_bloc
        ),
        etat_snapshot=EtatSnapshot.depuis(etat, budgets, resultat.drapeaux),
        choisi=Choix(
            archetype_id=seance.archetype_id,
            version=seance.archetype_version,
            parametres=dict(seance.parametres),
        ),
        action=_ACTION_VERS_EVENT[resultat.action],
        raison=raison,
        seance_prevue_id=seance.seance_prevue_id,
    )


@dataclass
class JournalDecisions:
    """Collecteur d'evenements. Append-only, indexe par `seance_prevue_id` pour
    la reconciliation a posteriori."""

    evenements: list[DecisionEvent] = field(default_factory=list)

    def emettre(self, evenement: DecisionEvent) -> DecisionEvent:
        self.evenements.append(evenement)
        return evenement

    def pour_seance(self, seance_prevue_id: str) -> list[DecisionEvent]:
        return [
            e for e in self.evenements if e.seance_prevue_id == seance_prevue_id
        ]

    def reconcilier(self, seance_prevue_id: str, outcome: Outcome) -> int:
        """Remplit `outcome` sur tous les evenements lies a cette seance."""
        n = 0
        for i, evenement in enumerate(self.evenements):
            if evenement.seance_prevue_id == seance_prevue_id:
                self.evenements[i] = evenement.avec_outcome(outcome)
                n += 1
        return n

    def to_jsonl(self) -> str:
        return "\n".join(e.to_json() for e in self.evenements)
