"""Enumerations du domaine CRONOS.

Tout espace de valeurs ferme vit ici. Un champ qui accepte une chaine libre est
une porte ouverte a une valeur absurde : la spec §0 exige un espace d'actions fini.
"""

from __future__ import annotations

from enum import Enum, IntEnum


class Jour(IntEnum):
    LUNDI = 0
    MARDI = 1
    MERCREDI = 2
    JEUDI = 3
    VENDREDI = 4
    SAMEDI = 5
    DIMANCHE = 6


class Zone(IntEnum):
    """Zones d'intensite. La quantification se fait en TEMPS (spec §1.3)."""

    Z1 = 1
    Z2 = 2
    Z3 = 3
    Z4 = 4
    Z5 = 5


ZONES_QUALITE = frozenset({Zone.Z2, Zone.Z3, Zone.Z4, Zone.Z5})
# §4 "Maximum 3 seances en zone 2 ou 3 par semaine."
ZONES_Z2_Z3 = frozenset({Zone.Z2, Zone.Z3})


class Phase(str, Enum):
    BASE_1 = "base_1"
    BASE_2 = "base_2"
    SPECIFIQUE = "specifique"
    AFFUTAGE = "affutage"


#: Ordre chronologique des phases, du plus loin de la course au plus proche.
ORDRE_PHASES: tuple[Phase, ...] = (
    Phase.BASE_1,
    Phase.BASE_2,
    Phase.SPECIFIQUE,
    Phase.AFFUTAGE,
)


class SlotType(str, Enum):
    """Types de slot. §3.2 : l'ordre de remplissage suit la contrainte, pas le calendrier."""

    SORTIE_LONGUE = "sortie_longue"
    QUALITE = "qualite"
    FACILE = "facile"
    DESCENTE = "descente"  # §4 : la descente est un slot dedie
    REPOS = "repos"


#: §3.2 Ordre de remplissage, par contrainte decroissante.
ORDRE_REMPLISSAGE: tuple[SlotType, ...] = (
    SlotType.SORTIE_LONGUE,
    SlotType.DESCENTE,
    SlotType.QUALITE,
    SlotType.FACILE,
)


class Terrain(str, Enum):
    PLAT = "plat"
    MONTEE = "montee"
    DESCENTE_LONGUE = "descente_longue"
    TECHNIQUE = "technique"
    PISTE = "piste"
    TAPIS = "tapis"


class Intention(str, Enum):
    """Intention physiologique. Support du terme `besoin` du score (§3.4)."""

    AEROBIE_BASE = "aerobie_base"
    ENDURANCE_LONGUE = "endurance_longue"
    SEUIL = "seuil"
    VO2MAX = "vo2max"
    FORCE_SPECIFIQUE = "force_specifique"
    DESCENTE = "descente"
    TECHNIQUE = "technique"


class Famille(str, Enum):
    """Famille d'archetype. Cible des `contre_indications` et des suspensions (§2)."""

    ENDURANCE = "endurance"
    SEUIL = "seuil"
    VO2MAX = "vo2max"
    COTE = "cote"
    DESCENTE = "descente"
    RENFORCEMENT = "renforcement"


class CoutEcc(str, Enum):
    """Cout excentrique. Converti en points via params.budgets.cout_ecc.

    NUL est une EXTENSION de la spec (§3.1 n'enumere que faible/modere/eleve) :
    sans plancher a zero, une sortie plate consomme du budget excentrique et
    affame les slots faciles. Voir HYPOTHESES.md (H-04).
    """

    NUL = "nul"
    FAIBLE = "faible"
    MODERE = "modere"
    ELEVE = "eleve"


class CategorieDistance(str, Enum):
    COURT = "court"  # < 25 km
    MOYEN = "moyen"  # 25-55 km
    LONG = "long"  # 55-100 km
    ULTRA = "ultra"  # > 100 km


class Statut(str, Enum):
    """Statut d'une execution (§1.2)."""

    FAITE = "faite"
    FAITE_MODIFIEE = "faite_modifiee"
    SAUTEE = "sautee"
    NON_PREVUE = "non_prevue"


class Niveau(str, Enum):
    L0 = "L0"
    L1 = "L1"
    L2 = "L2"
    L3 = "L3"


class Action(IntEnum):
    """Actions L3 (§2).

    Ordonnees par severite croissante : l'ordre est ce qui rend INV-03 testable
    ("readiness ne peut que degrader, jamais surclasser").
    """

    MAINTENIR = 0
    DEGRADER = 1
    REMPLACER = 2


class ActionEvent(str, Enum):
    """Champ `action` du DecisionEvent (§5).

    `REPARATION` n'est pas dans §5. Elle y est ajoutee parce que la passe de
    reconciliation slot/plan (HYPOTHESES.md, H-01) peut ecarter l'argmax : sans
    un evenement propre, le log dirait que le score a choisi X alors que le plan
    contient Y, et la piste d'audit serait fausse exactement la ou elle est la
    plus interessante.
    """

    SELECTION = "selection"
    #: Le choix de l'argmax cassait une contrainte de §4 : on est descendu dans
    #: le classement. C'est un CONFLIT entre le score et les regles.
    REPARATION = "reparation"
    #: Deux creneaux contraints de la meme semaine auraient recu le meme
    #: archetype. Ce n'est pas un conflit : a l'interieur d'une semaine l'etat
    #: ne bouge pas, donc les deux creneaux scorent a l'identique et l'argmax
    #: est le meme. On diversifie. Confondre les deux faisait passer un taux de
    #: reparation pour un taux de conflit — 21,8 % annonces contre 6,4 % reels.
    DIVERSIFICATION = "diversification"
    MAINTENIR = "maintenir"
    DEGRADER = "degrader"
    REMPLACER = "remplacer"


class Mode(str, Enum):
    """Regime d'emission d'un DecisionEvent.

    En GENERATION l'horodatage est fige : deux generations sur le meme etat
    doivent etre comparables bit a bit (INV-10). En PRODUCTION il porte l'heure
    reelle, sans quoi les decisions quotidiennes ne sont pas analysables dans le
    temps. Sans ce champ, on ne saurait pas lequel des deux on lit.
    """

    GENERATION = "generation"
    PRODUCTION = "production"


class Ressenti(str, Enum):
    BON = "bon"
    CORRECT = "correct"
    ABANDON = "abandon"


class SourceProfil(str, Enum):
    GPX = "gpx"
    ESTIME = "estime"


def categorie_distance(distance_km: float) -> CategorieDistance:
    """Classe une distance. Bornes volontairement dans le code : ce sont les
    definitions des categories, pas des seuils de decision calibrables."""
    if distance_km < 25:
        return CategorieDistance.COURT
    if distance_km < 55:
        return CategorieDistance.MOYEN
    if distance_km < 100:
        return CategorieDistance.LONG
    return CategorieDistance.ULTRA
