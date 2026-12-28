"""CRONOS — moteur de generation et de pilotage de plans d'entrainement marathon route.

Perimetre V0 (spec §7), dans l'ordre de construction impose :

1. `validator`      — contraintes dures du plan (§4)
2. `state_builder`  — `execution` -> `etat` (§1.3)
3. `l2`             — filtre, score, parametrisation (§3)
4. `l3`             — drapeaux et table de decision (§2)
5. `decision_event` — tracabilite complete (§5)

`l0` et `l1` sont volontairement des gabarits : hors perimetre V0, sans dette
d'architecture.
"""

from .catalogue import Archetype, Catalogue, charger_catalogue
from .contexte import Contexte, Objectif, ProfilObjectif
from .decision_event import DecisionEvent, JournalDecisions, Outcome
from .engine import generer_plan, piloter_jour, replanifier, vue_athlete
from .etat import Etat
from .execution import Execution, JournalExecutions
from .l0 import construire_macro
from .l1 import DecisionBloc, bilan_bloc, emettre_budgets, placer_slots
from .l2 import filtrer, scorer, selectionner
from .l3 import decider, lever_drapeaux
from .params import Params, params_defaut
from .plan import Budgets, Plan, SeancePrevue, SemainePlan, Slot
from .readiness import CanalReadiness, Readiness, construire_readiness
from .rendu import decrire, texte
from .state_builder import construire_etat
from .validator import Violation, est_valide, valider

__all__ = [
    "Archetype",
    "Budgets",
    "CanalReadiness",
    "Catalogue",
    "Contexte",
    "DecisionBloc",
    "DecisionEvent",
    "Etat",
    "Execution",
    "JournalDecisions",
    "JournalExecutions",
    "Objectif",
    "Outcome",
    "Params",
    "Plan",
    "ProfilObjectif",
    "Readiness",
    "SeancePrevue",
    "SemainePlan",
    "Slot",
    "Violation",
    "bilan_bloc",
    "charger_catalogue",
    "construire_etat",
    "construire_macro",
    "construire_readiness",
    "decider",
    "decrire",
    "emettre_budgets",
    "est_valide",
    "filtrer",
    "generer_plan",
    "lever_drapeaux",
    "params_defaut",
    "piloter_jour",
    "replanifier",
    "placer_slots",
    "scorer",
    "selectionner",
    "texte",
    "valider",
    "vue_athlete",
]
