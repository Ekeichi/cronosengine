"""`execution` — journal des seances realisees (spec §1.2).

Append-only, immuable, c'est la source de verite. C'est un INPUT (la mesure), a ne
pas confondre avec la seance prevue qui est un OUTPUT du moteur (la commande) ;
le lien entre les deux est `seance_prevue_id`.

AUCUNE POLITIQUE NE LIT CE MODULE. Seul `state_builder` en depend. La regle est
verifiee statiquement par tests/test_invariants.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .types import Statut, Zone


@dataclass(frozen=True)
class Douleur:
    zone: str
    niveau: int  # 0..5

    def __post_init__(self) -> None:
        if not 0 <= self.niveau <= 5:
            raise ValueError(f"douleur.niveau hors bornes : {self.niveau}")


@dataclass(frozen=True)
class Execution:
    """Une seance realisee. `sautee` cree quand meme un enregistrement :
    une seance manquee est une donnee (§1.2)."""

    execution_id: str
    athlete_id: str
    date: date
    statut: Statut
    duree: float = 0.0  # minutes
    seance_prevue_id: str | None = None
    d_plus: float = 0.0
    d_moins: float = 0.0
    temps_par_zone: dict[Zone, float] = field(default_factory=dict)
    rpe: float | None = None  # defaut = rpe attendu de l'archetype
    douleur: Douleur | None = None
    #: Renseigne a l'ingestion depuis la seance prevue. Necessaire pour retrouver
    #: le cout excentrique et le rpe attendu sans relire le catalogue par tatonnement.
    archetype_id: str | None = None

    def __post_init__(self) -> None:
        if self.statut is Statut.NON_PREVUE:
            if self.seance_prevue_id is not None:
                raise ValueError("statut non_prevue implique seance_prevue_id null")
        elif self.seance_prevue_id is None:
            raise ValueError(f"statut {self.statut.value} exige un seance_prevue_id")
        if self.rpe is not None and not 0 <= self.rpe <= 10:
            raise ValueError(f"rpe hors bornes : {self.rpe}")
        if self.duree < 0:
            raise ValueError("duree negative")

    @property
    def realisee(self) -> bool:
        """A produit de la charge. `sautee` est enregistree mais n'en produit pas."""
        return self.statut is not Statut.SAUTEE

    @property
    def compte_pour_a_deja_fait(self) -> bool:
        """§1.3 : `a_deja_fait` ne compte que le statut "faite".

        `non_prevue` compte dans la charge mais n'incremente pas `a_deja_fait`
        et n'entre pas dans l'adherence (§1.2).
        """
        return self.statut is Statut.FAITE

    @property
    def compte_pour_adherence(self) -> bool:
        return self.statut is not Statut.NON_PREVUE


class JournalExecutions:
    """Vue append-only du journal. Trie et fige a la construction.

    Le tri est (date, execution_id) : deterministe meme si deux executions
    partagent une date, ce qui est la condition de INV-09.
    """

    __slots__ = ("_executions",)

    def __init__(self, executions: list[Execution] | tuple[Execution, ...] = ()):
        self._executions = tuple(
            sorted(executions, key=lambda e: (e.date, e.execution_id))
        )
        ids = [e.execution_id for e in self._executions]
        if len(set(ids)) != len(ids):
            raise ValueError("execution_id duplique dans le journal")

    def __iter__(self):
        return iter(self._executions)

    def __len__(self) -> int:
        return len(self._executions)

    def __getitem__(self, i: int) -> Execution:
        return self._executions[i]

    def ajouter(self, execution: Execution) -> JournalExecutions:
        """Append-only : retourne un nouveau journal, ne mute jamais."""
        return JournalExecutions([*self._executions, execution])

    def jusqu_a(self, jour: date) -> JournalExecutions:
        return JournalExecutions([e for e in self._executions if e.date <= jour])

    def fenetre(self, fin: date, jours: int) -> list[Execution]:
        """Executions dans ]fin - jours, fin]."""
        from datetime import timedelta

        debut = fin - timedelta(days=jours)
        return [e for e in self._executions if debut < e.date <= fin]
