"""Le plan : slots, seances prevues, semaines, budgets.

Attention au piege de vocabulaire de la spec : la seance PREVUE est un OUTPUT du
moteur (la commande), la seance REALISEE (`cronos.execution`) est un INPUT (la
mesure). Elles partagent `seance_prevue_id` et rien d'autre.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import cached_property
from datetime import date, timedelta

from .catalogue import Archetype
from .types import Jour, Phase, SlotType, Terrain, Zone


@dataclass(frozen=True)
class Budgets:
    """§3.1 : L1 alloue, L2 depense, L3 n'y touche pas.

    INV-08 : un budget non consomme n'est jamais reporte. C'est pour cela qu'il
    n'existe aucune methode de report ici — la seule facon de creer des budgets
    est de les emettre pour une semaine donnee.
    """

    duree_totale: float  # minutes
    n_qualite: int
    d_plus: float  # metres
    ecc: int  # points

    def consommer(
        self, duree: float, qualite: bool, d_plus: float, ecc: int
    ) -> Budgets:
        return Budgets(
            duree_totale=self.duree_totale - duree,
            n_qualite=self.n_qualite - (1 if qualite else 0),
            d_plus=self.d_plus - d_plus,
            ecc=self.ecc - ecc,
        )

    @property
    def epuise(self) -> bool:
        return self.duree_totale <= 0 or self.n_qualite < 0 or self.ecc < 0


@dataclass(frozen=True)
class Slot:
    """Une case a remplir. Definie par L0/L1, remplie par L2."""

    slot_id: str
    date: date
    type: SlotType
    duree_dispo: float  # minutes, plafonnee par contexte.duree_max_par_jour

    @property
    def jour(self) -> Jour:
        return Jour(self.date.weekday())


@dataclass(frozen=True)
class SeancePrevue:
    """Sortie de L2 (puis eventuellement degradee par L3).

    Porte `archetype_version` et `policy_version` : un plan deja genere reste
    interpretable apres modification du catalogue (§8).
    """

    seance_prevue_id: str
    date: date
    slot_type: SlotType
    archetype_id: str
    archetype_version: str
    duree: float
    temps_par_zone: dict[Zone, float]
    d_plus: float
    d_moins: float
    cout_ecc_points: int
    rpe_attendu: float
    est_qualite: bool
    parametres: dict[str, float] = field(default_factory=dict)
    #: True quand L3 a agi. Sert a distinguer un plan nominal d'un plan pilote.
    degradee: bool = False
    remplacee: bool = False

    @property
    def temps_zone_1(self) -> float:
        return self.temps_par_zone.get(Zone.Z1, 0.0)

    @cached_property
    def temps_z2_z3(self) -> float:
        return self.temps_par_zone.get(Zone.Z2, 0.0) + self.temps_par_zone.get(
            Zone.Z3, 0.0
        )

    @property
    def contient_z2_z3(self) -> bool:
        return self.temps_z2_z3 > 0

    @property
    def charge_ecc(self) -> int:
        return self.cout_ecc_points


def seance_depuis_archetype(
    seance_prevue_id: str,
    slot: Slot,
    archetype: Archetype,
    duree: float,
    cout_ecc_points: int,
    parametres: dict[str, float] | None = None,
) -> SeancePrevue:
    """Materialise un archetype a une duree donnee. Aucune decision ici.

    `temps_par_zone` est derive de `n_reps` : la seance comptee par le moteur et
    la seance prescrite a l'athlete sont la meme.
    """
    parametres = dict(parametres or {})
    return SeancePrevue(
        seance_prevue_id=seance_prevue_id,
        date=slot.date,
        slot_type=slot.type,
        archetype_id=archetype.id,
        archetype_version=archetype.version,
        duree=duree,
        temps_par_zone=archetype.temps_par_zone(duree, parametres.get("n_reps")),
        d_plus=archetype.d_plus_par_min * duree,
        d_moins=archetype.d_moins_par_min * duree,
        cout_ecc_points=cout_ecc_points,
        rpe_attendu=archetype.rpe_attendu,
        est_qualite=archetype.est_qualite,
        parametres=parametres,
    )


@dataclass(frozen=True)
class SemainePlan:
    numero: int  # index absolu dans le plan, 0 = premiere semaine
    debut: date  # lundi
    phase: Phase
    est_decharge: bool
    budgets: Budgets
    seances: tuple[SeancePrevue, ...] = ()
    #: Numero de la semaine dans son bloc (1..n), fourni par L0/L1.
    semaine_bloc: int = 1

    @property
    def fin(self) -> date:
        return self.debut + timedelta(days=6)

    # Les agregats ci-dessous sont mis en CACHE. La semaine est immuable — sa
    # seule methode de modification, `avec_seances`, retourne une instance
    # neuve — donc le cache ne peut pas devenir obsolete.
    #
    # Ce n'est pas une micro-optimisation : la passe de reparation revalide le
    # prefixe entier du plan a chaque essai, et ces agregats etaient recalcules
    # a chaque acces. Sur 52 semaines, 122 000 appels a `sum` pour une centaine
    # de valeurs distinctes.

    @cached_property
    def volume(self) -> float:
        return sum(s.duree for s in self.seances)

    @cached_property
    def temps_par_zone(self) -> dict[Zone, float]:
        total: dict[Zone, float] = {}
        for s in self.seances:
            for zone, minutes in s.temps_par_zone.items():
                total[zone] = total.get(zone, 0.0) + minutes
        return total

    @cached_property
    def temps_z2_z3(self) -> float:
        z = self.temps_par_zone
        return z.get(Zone.Z2, 0.0) + z.get(Zone.Z3, 0.0)

    @cached_property
    def temps_intensite(self) -> float:
        """Tout ce qui n'est pas Z1. Support de "volume ET intensite" (§4)."""
        return sum(m for zone, m in self.temps_par_zone.items() if zone != Zone.Z1)

    @cached_property
    def part_zone_1(self) -> float:
        volume = self.volume
        if volume <= 0:
            return 1.0
        return self.temps_par_zone.get(Zone.Z1, 0.0) / volume

    @cached_property
    def n_seances_z2_z3(self) -> int:
        return sum(1 for s in self.seances if s.contient_z2_z3)

    @cached_property
    def jours_avec_seance(self) -> set[date]:
        return {s.date for s in self.seances if s.duree > 0}

    @cached_property
    def n_jours_repos(self) -> int:
        return 7 - len(self.jours_avec_seance)

    @cached_property
    def sortie_longue(self) -> SeancePrevue | None:
        candidates = [s for s in self.seances if s.slot_type is SlotType.SORTIE_LONGUE]
        if not candidates:
            return None
        return max(candidates, key=lambda s: s.duree)

    def avec_seances(self, seances: tuple[SeancePrevue, ...]) -> SemainePlan:
        return replace(self, seances=seances)


@dataclass(frozen=True)
class Plan:
    athlete_id: str
    date_course: date
    semaines: tuple[SemainePlan, ...]
    policy_version: str
    catalogue_version: str

    @property
    def seances(self) -> list[SeancePrevue]:
        return [s for semaine in self.semaines for s in semaine.seances]

    def semaine_de(self, jour: date) -> SemainePlan | None:
        for semaine in self.semaines:
            if semaine.debut <= jour <= semaine.fin:
                return semaine
        return None


def duree_dispo(
    jour: date, duree_max_par_jour: dict[Jour, float], plafond: float | None = None
) -> float:
    dispo = duree_max_par_jour.get(Jour(jour.weekday()), 0.0)
    return min(dispo, plafond) if plafond is not None else dispo


def terrain_ok(requis: frozenset[Terrain], accessible: frozenset[Terrain]) -> bool:
    """§3.3 : `a.terrain <= contexte.terrain_accessible`."""
    return requis <= accessible
