"""Chargement des parametres nommes (spec §8).

Aucun module de CRONOS ne contient de constante chiffree de decision. Tout passe
par `Params`, charge depuis `params.yaml`. L'acces par chemin pointe leve sur une
cle absente : un parametre manquant est un bug, pas une valeur par defaut.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

#: Les YAML vivent DANS le paquet : une installation non editable les embarque.
RACINE = Path(__file__).resolve().parent
CHEMIN_PARAMS_DEFAUT = RACINE / "params.yaml"


class ParametreManquant(KeyError):
    """Un parametre reference n'existe pas dans params.yaml."""


@dataclass(frozen=True)
class Params:
    """Arbre de parametres en lecture seule."""

    donnees: dict[str, Any]
    source: Path | None = None

    @classmethod
    def charger(cls, chemin: Path | str | None = None) -> Params:
        chemin = Path(chemin) if chemin is not None else CHEMIN_PARAMS_DEFAUT
        with chemin.open(encoding="utf-8") as f:
            donnees = yaml.safe_load(f)
        if not isinstance(donnees, dict):
            raise ValueError(f"{chemin} ne contient pas un mapping")
        return cls(donnees=donnees, source=chemin)

    @classmethod
    def depuis_dict(cls, donnees: dict[str, Any]) -> Params:
        return cls(donnees=donnees, source=None)

    def get(self, chemin: str) -> Any:
        """Lit `a.b.c`. Leve ParametreManquant si le chemin n'existe pas."""
        courant: Any = self.donnees
        for element in chemin.split("."):
            if not isinstance(courant, dict) or element not in courant:
                raise ParametreManquant(
                    f"parametre absent : {chemin!r} (bloque sur {element!r})"
                )
            courant = courant[element]
        return courant

    def f(self, chemin: str) -> float:
        return float(self.get(chemin))

    def i(self, chemin: str) -> int:
        return int(self.get(chemin))

    def b(self, chemin: str) -> bool:
        return bool(self.get(chemin))

    def d(self, chemin: str) -> dict[str, Any]:
        valeur = self.get(chemin)
        if not isinstance(valeur, dict):
            raise ParametreManquant(f"{chemin!r} n'est pas un mapping")
        return dict(valeur)

    @property
    def policy_version(self) -> str:
        return str(self.get("policy_version"))


_cache: Params | None = None


def params_defaut() -> Params:
    """Params partages du process. Charge une fois."""
    global _cache
    if _cache is None:
        _cache = Params.charger()
    return _cache
