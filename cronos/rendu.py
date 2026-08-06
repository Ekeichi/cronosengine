"""Rendu lisible d'une seance prevue.

Le moteur produit un archetype, une duree et des parametres. Cette couche les
met en phrase. Elle ne DECIDE rien et ne calcule aucune charge : si une valeur
n'est pas deja dans la seance, elle n'apparait pas ici.

Separee du moteur a dessein — changer la formulation d'une consigne ne doit pas
pouvoir changer un plan.
"""

from __future__ import annotations

from dataclasses import dataclass

from .catalogue import Catalogue
from .plan import SeancePrevue
from .types import Intention, SlotType, Zone

#: Nom lisible des zones. Le vocabulaire de l'athlete, pas celui du modele.
ZONES = {
    Zone.Z1: "endurance",
    Zone.Z2: "tempo",
    Zone.Z3: "seuil",
    Zone.Z4: "VO2max",
    Zone.Z5: "sprint",
}

#: Nature du travail quand les series ne portent aucune intensite cardiaque.
TRAVAIL_SANS_INTENSITE = {
    Intention.DESCENTE: " en descente",
    Intention.FORCE_SPECIFIQUE: " de travail de force",
    Intention.TECHNIQUE: " de pilotage",
}

SLOTS = {
    SlotType.SORTIE_LONGUE: "Sortie longue",
    SlotType.QUALITE: "Qualite",
    SlotType.DESCENTE: "Descente",
    SlotType.FACILE: "Facile",
    SlotType.REPOS: "Repos",
}


@dataclass(frozen=True)
class SeanceLisible:
    titre: str
    slot: str
    duree_min: int
    consigne: str
    detail: str
    d_plus: int
    d_moins: int
    rpe: float
    zones: dict[str, int]
    cout_ecc: int
    degradee: bool
    remplacee: bool


def _zone_de_travail(seance: SeancePrevue) -> Zone | None:
    """Zone dans laquelle se fait le travail : la plus haute hors Z1."""
    hors_z1 = [z for z, m in seance.temps_par_zone.items() if z is not Zone.Z1 and m > 0]
    return max(hors_z1) if hors_z1 else None


def consigne(seance: SeancePrevue, catalogue: Catalogue) -> str:
    """La ligne que l'athlete lit. Rien d'autre que ce que la seance porte."""
    archetype = catalogue.get(seance.archetype_id)
    n_reps = int(seance.parametres.get("n_reps", 0))
    duree_rep = seance.parametres.get("duree_rep", 0.0)
    recup = seance.parametres.get("duree_recup", 0.0)
    zone = _zone_de_travail(seance)

    if archetype is not None and archetype.est_intervalle and n_reps >= 1:
        bloc = f"{n_reps} x {duree_rep:.0f} min"
        if zone is not None:
            bloc += f" en {ZONES[zone]}"
        else:
            # Series sans zone hors Z1 : ce n'est pas de l'intensite cardiaque.
            # Ce que c'est vraiment se lit dans l'intention de l'archetype —
            # une descente d'habituation n'est pas du renforcement.
            bloc += TRAVAIL_SANS_INTENSITE.get(archetype.intention, " de travail")
        if recup > 0:
            bloc += f", recup {recup:.0f} min"
        return bloc

    if zone is not None:
        minutes = seance.duree - seance.temps_par_zone.get(Zone.Z1, 0.0)
        return f"{minutes:.0f} min en {ZONES[zone]} sur la seance"
    return "continu en endurance"


def decrire(seance: SeancePrevue, catalogue: Catalogue) -> SeanceLisible:
    archetype = catalogue.get(seance.archetype_id)
    detail = []
    if seance.d_plus >= 100:
        detail.append(f"{seance.d_plus:.0f} m D+")
    if seance.d_moins >= 100:
        detail.append(f"{seance.d_moins:.0f} m D-")
    if seance.degradee:
        detail.append("allegee ce matin")
    if seance.remplacee:
        detail.append("remplacee ce matin")

    return SeanceLisible(
        titre=archetype.libelle if archetype else seance.archetype_id,
        slot=SLOTS.get(seance.slot_type, seance.slot_type.value),
        duree_min=round(seance.duree),
        consigne=consigne(seance, catalogue),
        detail=" · ".join(detail),
        d_plus=round(seance.d_plus),
        d_moins=round(seance.d_moins),
        rpe=seance.rpe_attendu,
        zones={
            ZONES[z]: round(m)
            for z, m in sorted(seance.temps_par_zone.items())
            if m >= 1
        },
        cout_ecc=seance.cout_ecc_points,
        degradee=seance.degradee,
        remplacee=seance.remplacee,
    )


def texte(seance: SeancePrevue, catalogue: Catalogue) -> str:
    """Une ligne, pour un terminal ou un export plat."""
    lisible = decrire(seance, catalogue)
    ligne = f"{lisible.titre} — {lisible.duree_min} min — {lisible.consigne}"
    return f"{ligne} ({lisible.detail})" if lisible.detail else ligne
