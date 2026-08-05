"""`etat` — derive de `execution`, recalculable a tout moment (spec §1.3).

Deux regles portent ce module :

- INV-01 : aucun champ ne depend de `readiness`. Le module n'importe pas
  `cronos.readiness`, et ce fait est verifie statiquement par les tests.
- "Chaque champ declare sa derivation. Un champ sans derivation explicite est une
  observation deguisee et n'a rien a faire ici." -> `DERIVATIONS` est la
  declaration, et un test verifie qu'aucun champ n'y echappe.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import date

from .types import Intention, Zone


@dataclass(frozen=True)
class Acquis:
    """Entree de `a_deja_fait` : statut "faite" uniquement (§1.3)."""

    n: int
    derniere_date: date | None


@dataclass(frozen=True)
class DouleurSignalee:
    zone: str
    niveau: int
    date: date


@dataclass(frozen=True)
class Etat:
    """Photographie derivee a une date donnee."""

    athlete_id: str
    date_reference: date

    ctl: float = 0.0
    atl: float = 0.0
    volume_7j: float = 0.0
    volume_max_12sem: float = 0.0
    temps_zone_7j: dict[Zone, float] = field(default_factory=dict)
    charge_ecc_7j: float = 0.0
    jours_depuis_ecc: int = 0
    a_deja_fait: dict[str, Acquis] = field(default_factory=dict)
    srpe_ratio: float = 1.0
    srpe_ratio_7j: float = 1.0
    exposition_21j: dict[Intention, float] = field(default_factory=dict)
    adherence_14j: float = 1.0
    douleurs_recentes: tuple[DouleurSignalee, ...] = ()
    #: Profondeur du journal, en semaines. Sert uniquement a savoir si l'etat a
    #: assez d'historique pour remplacer le profil declare (§1.1).
    semaines_historique: float = 0.0

    @property
    def tsb(self) -> float:
        """ctl - atl (§1.3). Derive, donc calcule, jamais stocke."""
        return self.ctl - self.atl

    def n_fois(self, archetype_id: str) -> int:
        acquis = self.a_deja_fait.get(archetype_id)
        return acquis.n if acquis else 0

    def derniere_fois(self, archetype_id: str) -> date | None:
        acquis = self.a_deja_fait.get(archetype_id)
        return acquis.derniere_date if acquis else None

    def jours_depuis(self, archetype_id: str) -> int | None:
        derniere = self.derniere_fois(archetype_id)
        if derniere is None:
            return None
        return (self.date_reference - derniere).days


#: Derivation declaree de chaque champ de `Etat` (§1.3).
#: Un champ absent de cette table est une observation deguisee : test_invariants
#: echoue si `Etat` gagne un champ sans entree ici.
DERIVATIONS: dict[str, str] = {
    "athlete_id": "cle de partitionnement du journal d'executions",
    "date_reference": "date a laquelle le journal a ete rejoue",
    "ctl": "ewma_42j(charge) sur le journal d'executions",
    "atl": "ewma_7j(charge) sur le journal d'executions",
    "volume_7j": "somme(duree, 7j)",
    "volume_max_12sem": "max, sur 12 semaines, du volume glissant a 7 jours",
    "temps_zone_7j": "somme(temps_par_zone, 7j) — quantification en TEMPS",
    "charge_ecc_7j": "somme(cout_ecc_archetype, 7j)",
    "jours_depuis_ecc": "delta(derniere seance a cout_ecc >= seuil eleve)",
    "a_deja_fait": "map[archetype_id, {n, derniere_date}] sur statut == faite",
    "srpe_ratio": "mediane(rpe_reel / rpe_attendu, 2 dernieres seances)",
    "srpe_ratio_7j": "mediane(rpe_reel / rpe_attendu, 7j)",
    "exposition_21j": "part du temps par intention d'archetype sur 21j",
    "adherence_14j": "seances faites / seances prevues sur 14j, hors non_prevue",
    "douleurs_recentes": "douleurs declarees dans les executions sur la fenetre de veille",
    "semaines_historique": "(date_reference - date de la premiere execution) / 7",
}

#: Champs explicitement bannis de `etat` par la spec §1.3.
#: "pas de `rpe_derniere_seance` — un RPE isole n'est pas interpretable".
#: "Le sommeil et la HRV ne remontent jamais dans `etat`." (§1.4)
CHAMPS_INTERDITS: frozenset[str] = frozenset(
    {
        "rpe_derniere_seance",
        "rpe",
        "hrv",
        "ln_rmssd",
        "sommeil",
        "dette_sommeil",
        "fc_repos",
        "fraicheur",
        "courbatures",
        "readiness",
    }
)


def champs_etat() -> tuple[str, ...]:
    return tuple(f.name for f in fields(Etat))
