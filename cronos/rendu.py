"""Rendu lisible d'une seance prevue.

Le moteur produit un archetype, une duree et des parametres. Cette couche les
met en phrase. Elle ne DECIDE rien et ne calcule aucune charge : si une valeur
n'est pas deja dans la seance, elle n'apparait pas ici.

Separee du moteur a dessein — changer la formulation d'une consigne ne doit pas
pouvoir changer un plan.
"""

from __future__ import annotations

from dataclasses import dataclass

from .catalogue import Archetype, Catalogue
from .contexte import Contexte
from .params import Params
from .plan import SeancePrevue
from .types import Intention, SlotType, Terrain, Zone

#: Terrains sur lesquels une allure a un sens. Ailleurs la vitesse est fonction
#: de la pente, pas de l'intensite : prescrire "4:30/km" sur 2 min de montee
#: raide n'a aucun sens.
TERRAINS_PLATS = frozenset({Terrain.PLAT, Terrain.PISTE})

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
class Allures:
    """Fourchettes d'allure par zone, en minutes par kilometre.

    Construites hors du rendu et passees en argument : la couche de rendu ne va
    rien chercher toute seule.
    """

    par_zone: dict[Zone, tuple[float, float]]
    #: Allure visee le jour J : temps estime / distance.
    course: float | None = None

    @classmethod
    def depuis_vma(
        cls,
        vma_kmh: float,
        pct_par_zone: dict[int, list[float]],
        course: float | None = None,
    ) -> Allures:
        par_zone = {}
        for zone, (bas, haut) in pct_par_zone.items():
            if bas <= 0 or haut <= 0:
                continue
            # Plus la fraction de VMA est haute, plus l'allure est rapide :
            # les bornes s'inversent au passage en min/km.
            par_zone[Zone(int(zone))] = (
                60.0 / (vma_kmh * haut),
                60.0 / (vma_kmh * bas),
            )
        return cls(par_zone=par_zone, course=course)

    def fourchette(self, zone: Zone) -> str | None:
        bornes = self.par_zone.get(zone)
        return f"{_mmss(bornes[0])}–{_mmss(bornes[1])}/km" if bornes else None


def allures_de(contexte: Contexte, params: Params) -> Allures | None:
    """Allures de l'athlete, ou None s'il n'a pas declare de VMA.

    Absence de reference = pas d'allure affichee. Meme principe que pour la
    readiness : on ne fabrique pas une precision qu'on n'a pas.
    """
    if not contexte.vma or contexte.vma <= 0:
        return None
    objectif = contexte.objectif
    return Allures.depuis_vma(
        contexte.vma,
        params.d("allures.pct_vma_par_zone"),
        course=objectif.profil.temps_estime / objectif.distance_km or None,
    )


def _mmss(minutes: float) -> str:
    total = round(minutes * 60)
    return f"{total // 60}:{total % 60:02d}"


def allure_prescriptible(archetype: Archetype | None) -> bool:
    """Vrai si l'archetype se court sur un terrain ou l'allure a un sens.

    Le terrain VIDE signifie "court partout", donc du relief possible — et un
    ensemble vide est mathematiquement inclus dans n'importe quel autre. D'ou le
    test de non-vacuite, sans lequel toute l'endurance fondamentale recevrait
    une allure de piste.
    """
    return bool(archetype and archetype.terrain and archetype.terrain <= TERRAINS_PLATS)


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
    allure: str | None
    cout_ecc: int
    degradee: bool
    remplacee: bool


def _zone_de_travail(seance: SeancePrevue) -> Zone | None:
    """Zone dans laquelle se fait le travail : la plus haute hors Z1."""
    hors_z1 = [z for z, m in seance.temps_par_zone.items() if z is not Zone.Z1 and m > 0]
    return max(hors_z1) if hors_z1 else None


def allure_de(
    seance: SeancePrevue, catalogue: Catalogue, allures: Allures | None
) -> str | None:
    """Fourchette d'allure de la zone de travail, si elle a un sens ici."""
    archetype = catalogue.get(seance.archetype_id)
    if allures is None or archetype is None or not allure_prescriptible(archetype):
        return None
    if archetype.allure_course:
        return f"{_mmss(allures.course)}/km" if allures.course else None
    zone = _zone_de_travail(seance) or Zone.Z1
    return allures.fourchette(zone)


def consigne(
    seance: SeancePrevue, catalogue: Catalogue, allures: Allures | None = None
) -> str:
    """La ligne que l'athlete lit. Rien d'autre que ce que la seance porte."""
    archetype = catalogue.get(seance.archetype_id)
    allure = allure_de(seance, catalogue, allures)
    n_reps = int(seance.parametres.get("n_reps", 0))
    duree_rep = seance.parametres.get("duree_rep", 0.0)
    recup = seance.parametres.get("duree_recup", 0.0)
    zone = _zone_de_travail(seance)

    if archetype is not None and archetype.est_intervalle and n_reps >= 1:
        bloc = f"{n_reps} x {duree_rep:.0f} min"
        if archetype.allure_course:
            bloc += " a allure de course"
        elif zone is not None:
            bloc += f" en {ZONES[zone]}"
        else:
            # Series sans zone hors Z1 : ce n'est pas de l'intensite cardiaque.
            # Ce que c'est vraiment se lit dans l'intention de l'archetype —
            # une descente d'habituation n'est pas du renforcement.
            bloc += TRAVAIL_SANS_INTENSITE.get(archetype.intention, " de travail")
        if allure:
            bloc += f" ({allure})" if archetype.allure_course else f" a {allure}"
        if recup > 0:
            bloc += f", recup {recup:.0f} min"
        return bloc

    if zone is not None:
        minutes = seance.duree - seance.temps_par_zone.get(Zone.Z1, 0.0)
        ligne = f"{minutes:.0f} min en {ZONES[zone]} sur la seance"
    else:
        ligne = "continu en endurance"
    return f"{ligne} a {allure}" if allure else ligne


def decrire(
    seance: SeancePrevue, catalogue: Catalogue, allures: Allures | None = None
) -> SeanceLisible:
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
        consigne=consigne(seance, catalogue, allures),
        detail=" · ".join(detail),
        d_plus=round(seance.d_plus),
        d_moins=round(seance.d_moins),
        rpe=seance.rpe_attendu,
        zones={
            ZONES[z]: round(m)
            for z, m in sorted(seance.temps_par_zone.items())
            if m >= 1
        },
        allure=allure_de(seance, catalogue, allures),
        cout_ecc=seance.cout_ecc_points,
        degradee=seance.degradee,
        remplacee=seance.remplacee,
    )


def texte(
    seance: SeancePrevue, catalogue: Catalogue, allures: Allures | None = None
) -> str:
    """Une ligne, pour un terminal ou un export plat."""
    lisible = decrire(seance, catalogue, allures)
    ligne = f"{lisible.titre} — {lisible.duree_min} min — {lisible.consigne}"
    return f"{ligne} ({lisible.detail})" if lisible.detail else ligne
