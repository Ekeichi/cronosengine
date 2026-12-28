"""Le catalogue typé d'archetypes (spec §0.1).

"Le moteur ne redige jamais une seance, il en selectionne une dans un catalogue
type et en calcule les parametres."

Un archetype porte tout ce dont le filtre dur, le score et la parametrisation ont
besoin. Il porte aussi une `version` : les plans deja generes restent
interpretables apres modification du catalogue (§8).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .params import RACINE
from .types import (
    CategorieDistance,
    CoutEcc,
    Famille,
    Intention,
    Phase,
    SlotType,
    Terrain,
    Zone,
)

CHEMIN_CATALOGUE_DEFAUT = RACINE / "archetypes.yaml"


@dataclass(frozen=True)
class ProfilSpecifique:
    """Descripteur de l'archetype dans le meme espace que `objectif.profil`.

    Sans cet espace commun, le terme `specificite` du score compare deux echelles
    differentes. C'est la meme exigence que "le D+ de la course et le D+ des
    seances doivent passer par le meme calcul de denivele" (§1.1).
    """

    plus_longue_montee: float = 0.0  # metres de D+ d'un seul tenant
    plus_longue_descente: float = 0.0  # metres de D- d'un seul tenant
    pente_descente_pct: float = 0.0
    pct_distance_pente_sup_20: float = 0.0
    technicite: int = 1


@dataclass(frozen=True)
class Prerequis:
    """Portes d'entree d'un archetype. Evaluees par `prereq_ok` (§3.3)."""

    volume_7j_min: float = 0.0  # minutes
    #: archetype_id -> nombre d'occurrences "faite" exigees
    a_deja_fait: dict[str, int] = field(default_factory=dict)
    anciennete_min: float = 0.0  # annees, lu dans le contexte


@dataclass(frozen=True)
class BornesReps:
    """Bornes de parametrisation. §3.5 interpole entre elles, ne decide rien."""

    n_reps_min: int = 1
    n_reps_max: int = 1
    duree_rep: float = 0.0  # minutes par repetition
    duree_rep_max: float = 0.0  # egale a `duree_rep` si le bloc ne s'allonge pas
    duree_recup: float = 0.0  # minutes


@dataclass(frozen=True)
class Archetype:
    id: str
    version: str
    famille: Famille
    intention: Intention
    libelle: str

    slots_compatibles: frozenset[SlotType]
    phases: frozenset[Phase]
    distances_cibles: frozenset[CategorieDistance]

    duree_min: float  # minutes
    duree_max: float
    terrain: frozenset[Terrain]

    cout_ecc: CoutEcc
    delai_ecc: int  # jours minimum depuis la derniere seance a cout ecc eleve
    rpe_attendu: float
    tss_par_min: float  # PLACEHOLDER tant que non recalibre sur donnees reelles (§8)

    #: Fractions du temps de seance par zone. Somme = 1.
    distribution_zones: dict[Zone, float]
    d_plus_par_min: float = 0.0
    d_moins_par_min: float = 0.0

    profil: ProfilSpecifique = field(default_factory=ProfilSpecifique)
    prerequis: Prerequis = field(default_factory=Prerequis)
    bornes: BornesReps = field(default_factory=BornesReps)

    #: Les blocs se courent a l'allure visee le jour J, pas a celle d'une zone.
    allure_course: bool = False

    #: §3.4 progression : chaine d'habituation -> technique -> rapide.
    chaine: str | None = None
    rang_chaine: int = 0
    predecesseur: str | None = None

    def __post_init__(self) -> None:
        if self.duree_min > self.duree_max:
            raise ValueError(f"{self.id}: duree_min > duree_max")
        somme = sum(self.distribution_zones.values())
        if abs(somme - 1.0) > 1e-6:
            raise ValueError(f"{self.id}: distribution_zones somme a {somme}, attendu 1")
        if self.bornes.n_reps_min > self.bornes.n_reps_max:
            raise ValueError(f"{self.id}: n_reps_min > n_reps_max")
        # `CoutEcc.NUL` est une extension (HYPOTHESES.md, H-04) destinee aux
        # seances sans contenu excentrique reel. Le seul mesusage plausible est
        # de l'appliquer a du travail de descente, ce qui viderait de son sens le
        # budget que §3.1 cree precisement pour rationner la descente. Interdit
        # mecaniquement plutot que laisse a la vigilance.
        if self.cout_ecc is CoutEcc.NUL and (
            self.intention is Intention.DESCENTE
            or Terrain.DESCENTE_LONGUE in self.terrain
        ):
            raise ValueError(
                f"{self.id}: cout_ecc 'nul' incompatible avec un travail de "
                "descente (intention descente ou terrain descente_longue)"
            )

    @property
    def est_intervalle(self) -> bool:
        """Seance dont le travail est structure en repetitions chiffrees."""
        return self.bornes.duree_rep > 0

    def temps_par_zone(
        self,
        duree: float,
        n_reps: float | None = None,
        duree_rep: float | None = None,
    ) -> dict[Zone, float]:
        """Repartition du temps par zone pour une seance de cette duree.

        Pour une seance a INTERVALLES, la repartition est DERIVEE de la
        parametrisation : le temps de travail vaut `n_reps * duree_rep`, il se
        repartit entre les zones hors Z1 dans les proportions declarees, et tout
        le reste (echauffement, recuperations, retour au calme) est en Z1.

        C'est la correction d'une incoherence de fond : `distribution_zones`
        etait une fraction FIXE alors que `n_reps` varie avec la duree du slot et
        le niveau de l'athlete. Les deux descriptions de la meme seance ne
        pouvaient pas rester d'accord — 57 seances sur 135 divergeaient, de
        12,6 min en moyenne. L'athlete executait les repetitions pendant que le
        moteur comptait les fractions : un plan "valide" pouvait etre un plan que
        personne ne faisait.

        Pour une seance continue (`duree_rep == 0`), ou sans zone hors Z1 (le
        renforcement : ses series ne sont pas de l'intensite cardiaque), les
        fractions declarees restent la source de verite.
        """
        part_z1 = self.distribution_zones.get(Zone.Z1, 0.0)
        hors_z1 = 1.0 - part_z1
        if n_reps is None or not self.est_intervalle or hors_z1 <= 1e-9:
            return {z: duree * part for z, part in self.distribution_zones.items()}

        travail = min(n_reps * (duree_rep or self.bornes.duree_rep), duree)
        repartition = {
            z: travail * (part / hors_z1)
            for z, part in self.distribution_zones.items()
            if z is not Zone.Z1
        }
        repartition[Zone.Z1] = duree - travail
        return repartition

    @property
    def est_qualite(self) -> bool:
        """Une seance de qualite au sens de la contrainte des 48 h (§4).

        Definie par la presence de temps en Z3+ : c'est l'intensite qui impose le
        delai de recuperation, pas l'etiquette du slot.
        """
        return any(
            part > 0
            for zone, part in self.distribution_zones.items()
            if zone >= Zone.Z3
        )

    def cout_ecc_points(self, table: dict[str, int]) -> int:
        return int(table[self.cout_ecc.value])


class Catalogue:
    """Collection immuable d'archetypes, indexee par id."""

    __slots__ = ("_par_id", "version")

    def __init__(self, archetypes: list[Archetype], version: str):
        self._par_id = {a.id: a for a in archetypes}
        if len(self._par_id) != len(archetypes):
            raise ValueError("archetype_id duplique dans le catalogue")
        self.version = version
        for a in archetypes:
            for pred in (a.predecesseur, *a.prerequis.a_deja_fait.keys()):
                if pred is not None and pred not in self._par_id:
                    raise ValueError(f"{a.id} reference un archetype inconnu : {pred}")

    def __iter__(self):
        return iter(self._par_id.values())

    def __len__(self) -> int:
        return len(self._par_id)

    def __contains__(self, archetype_id: object) -> bool:
        return archetype_id in self._par_id

    def __getitem__(self, archetype_id: str) -> Archetype:
        return self._par_id[archetype_id]

    def get(self, archetype_id: str) -> Archetype | None:
        return self._par_id.get(archetype_id)

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._par_id))

    def fallback(self, duree_cible: float) -> Archetype:
        """§3.3 : "endurance fondamentale a la duree du slot".

        Fallback TYPE, jamais un assouplissement du filtre : on ne repasse pas
        les rejetes, on sort du catalogue l'archetype d'endurance fondamentale
        dont la plage de duree couvre le mieux le slot.
        """
        candidats = [
            a
            for a in self._par_id.values()
            if a.intention is Intention.AEROBIE_BASE
            and SlotType.FACILE in a.slots_compatibles
        ]
        if not candidats:
            raise ValueError(
                "catalogue sans archetype d'endurance fondamentale : "
                "le fallback de §3.3 est impossible"
            )

        def ecart(a: Archetype) -> float:
            if duree_cible < a.duree_min:
                return a.duree_min - duree_cible
            if duree_cible > a.duree_max:
                return duree_cible - a.duree_max
            return 0.0

        return min(candidats, key=lambda a: (ecart(a), a.id))


def _enum_set(valeurs: list[str] | None, cls) -> frozenset:
    return frozenset(cls(v) for v in (valeurs or []))


def _archetype_depuis_dict(brut: dict[str, Any], version_catalogue: str) -> Archetype:
    profil = brut.get("profil") or {}
    prereq = brut.get("prerequis") or {}
    bornes = brut.get("bornes") or {}
    return Archetype(
        id=brut["id"],
        version=str(brut.get("version", version_catalogue)),
        famille=Famille(brut["famille"]),
        intention=Intention(brut["intention"]),
        libelle=brut["libelle"],
        slots_compatibles=_enum_set(brut["slots_compatibles"], SlotType),
        phases=_enum_set(brut["phases"], Phase),
        distances_cibles=_enum_set(brut["distances_cibles"], CategorieDistance),
        duree_min=float(brut["duree_min"]),
        duree_max=float(brut["duree_max"]),
        terrain=_enum_set(brut.get("terrain"), Terrain),
        cout_ecc=CoutEcc(brut["cout_ecc"]),
        delai_ecc=int(brut.get("delai_ecc", 0)),
        rpe_attendu=float(brut["rpe_attendu"]),
        tss_par_min=float(brut["tss_par_min"]),
        distribution_zones={
            Zone(int(z)): float(p) for z, p in brut["distribution_zones"].items()
        },
        d_plus_par_min=float(brut.get("d_plus_par_min", 0.0)),
        d_moins_par_min=float(brut.get("d_moins_par_min", 0.0)),
        profil=ProfilSpecifique(
            plus_longue_montee=float(profil.get("plus_longue_montee", 0.0)),
            plus_longue_descente=float(profil.get("plus_longue_descente", 0.0)),
            pente_descente_pct=float(profil.get("pente_descente_pct", 0.0)),
            pct_distance_pente_sup_20=float(
                profil.get("pct_distance_pente_sup_20", 0.0)
            ),
            technicite=int(profil.get("technicite", 1)),
        ),
        prerequis=Prerequis(
            volume_7j_min=float(prereq.get("volume_7j_min", 0.0)),
            a_deja_fait=dict(prereq.get("a_deja_fait") or {}),
            anciennete_min=float(prereq.get("anciennete_min", 0.0)),
        ),
        bornes=BornesReps(
            n_reps_min=int(bornes.get("n_reps_min", 1)),
            n_reps_max=int(bornes.get("n_reps_max", 1)),
            duree_rep=float(bornes.get("duree_rep", 0.0)),
            duree_rep_max=float(
                bornes.get("duree_rep_max", bornes.get("duree_rep", 0.0))
            ),
            duree_recup=float(bornes.get("duree_recup", 0.0)),
        ),
        allure_course=bool(brut.get("allure_course", False)),
        chaine=brut.get("chaine"),
        rang_chaine=int(brut.get("rang_chaine", 0)),
        predecesseur=brut.get("predecesseur"),
    )


def charger_catalogue(chemin: Path | str | None = None) -> Catalogue:
    chemin = Path(chemin) if chemin is not None else CHEMIN_CATALOGUE_DEFAUT
    with chemin.open(encoding="utf-8") as f:
        brut = yaml.safe_load(f)
    version = str(brut.get("version", "0"))
    archetypes = [_archetype_depuis_dict(a, version) for a in brut["archetypes"]]
    # Le hash du fichier suffixe la version : deux catalogues edites sans bump de
    # version ne peuvent pas se faire passer l'un pour l'autre dans les logs.
    empreinte = hashlib.sha256(chemin.read_bytes()).hexdigest()[:8]
    return Catalogue(archetypes, version=f"{version}+{empreinte}")
