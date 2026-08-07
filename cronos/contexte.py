"""`contexte` — donnees declaratives (spec §1.1).

INV-06 : le moteur n'ecrit jamais dans `contexte`. C'est pour cela que toutes les
dataclasses de ce module sont `frozen=True` : la violation devient une exception
a l'ecriture, pas une revue de code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .types import (
    CategorieDistance,
    Famille,
    Jour,
    Ressenti,
    SourceProfil,
    Terrain,
    categorie_distance,
)


@dataclass(frozen=True)
class Montee:
    d_plus: float


@dataclass(frozen=True)
class Descente:
    d_moins: float
    pente_moyenne_pct: float


@dataclass(frozen=True)
class ProfilObjectif:
    """Profil derive du GPX, parse UNE fois et mis en cache (§1.1).

    Aucune politique ne lit le GPX brut, uniquement ce profil.
    """

    source: SourceProfil
    d_moins: float
    plus_longue_montee: Montee
    plus_longue_descente: Descente
    pct_distance_pente_sup_20: float
    temps_estime: float  # minutes, fourni par KAIROS


@dataclass(frozen=True)
class Objectif:
    date: date
    distance_km: float
    d_plus: float
    profil: ProfilObjectif
    technicite: int = 3
    gpx_version: str | None = None

    @property
    def categorie(self) -> CategorieDistance:
        return categorie_distance(self.distance_km)


@dataclass(frozen=True)
class CourseMarquante:
    date: date
    distance_km: float
    d_plus: float
    temps: float  # minutes
    ressenti: Ressenti


@dataclass(frozen=True)
class Blessure:
    """Blessure en cours, DATEE.

    Sans `depuis`, un filtre dur sur une famille entiere n'a aucun mecanisme
    d'expiration : l'athlete y reste enferme indefiniment. La blessure ne
    s'efface jamais toute seule — ce serait dangereux — mais au-dela du delai de
    revue, le moteur reclame une confirmation humaine par escalade.
    """

    zone: str
    depuis: date

    def a_revoir(self, aujourd_hui: date, delai_jours: int) -> bool:
        return (aujourd_hui - self.depuis).days >= delai_jours


@dataclass(frozen=True)
class ZoneRecidivante:
    zone: str
    derniere_date: date


@dataclass(frozen=True)
class Contexte:
    """Ce que l'athlete declare. Le moteur ne l'ecrit jamais (INV-06)."""

    athlete_id: str
    objectif: Objectif

    # --- disponibilite ---
    jours_disponibles: tuple[Jour, ...]
    duree_max_par_jour: dict[Jour, float]  # minutes
    jour_sortie_longue: Jour = Jour.SAMEDI
    seances_max_semaine: int | None = None

    # --- environnement ---
    terrain_accessible: frozenset[Terrain] = frozenset({Terrain.PLAT})
    d_plus_accessible: float = 0.0  # metres de D+ atteignables par sortie
    acces_salle: bool = False
    altitude_residence: float = 0.0

    # --- profil sportif (demarrage a froid, remplace par l'etat a 8 semaines) ---
    anciennete_course: float = 0.0  # annees
    volume_actuel_hebdo: float = 0.0  # minutes
    plus_grosse_semaine_12m: float | None = None
    plus_longue_sortie_12m: float | None = None
    d_plus_hebdo_actuel: float | None = None
    force_reguliere: bool = False
    #: Vitesse maximale aerobie, km/h. Optionnelle : sans elle, aucune allure
    #: n'est prescrite — le rendu se rabat sur la zone et le RPE.
    vma: float | None = None
    sports_complementaires: tuple[str, ...] = ()

    # --- experience (non derivable) ---
    courses_marquantes: tuple[CourseMarquante, ...] = ()
    experience_descente: int = 2
    experience_nuit: bool = False
    experience_chaleur: bool = False

    # --- physique ---
    date_naissance: date | None = None
    sexe: str = "M"
    masse: float | None = None
    suivi_cycle: bool = False  # opt-in explicite

    # --- fragilites ---
    blessures_en_cours: tuple[Blessure, ...] = ()
    zones_recidivantes: tuple[ZoneRecidivante, ...] = ()
    contre_indications: frozenset[Famille] = frozenset()
    sensibilite_descente: int = 3

    # --- intention ---
    objectifs_secondaires: tuple[Objectif, ...] = ()
    ambition: float = 0.5  # 0..1, terme de score, jamais un filtre (§3.5)
    preferences: dict[str, float] = field(default_factory=dict)

    # --- §4 "un jour de repos complet par semaine, sauf demande explicite" ---
    demande_explicite_sans_repos: bool = False

    def __post_init__(self) -> None:
        if not self.jours_disponibles:
            raise ValueError("jours_disponibles ne peut pas etre vide")
        manquants = set(self.jours_disponibles) - set(self.duree_max_par_jour)
        if manquants:
            raise ValueError(f"duree_max_par_jour incomplet pour {sorted(manquants)}")

    @property
    def n_seances_max(self) -> int:
        if self.seances_max_semaine is not None:
            return self.seances_max_semaine
        return len(self.jours_disponibles)
