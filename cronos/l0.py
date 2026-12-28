"""L0 — macro (spec §2).

HORS PERIMETRE V0 (§7) : "L0 -> gabarit fige ecrit a la main." Ce module est donc
volontairement un gabarit, pas une politique. Il ne lit ni `readiness` ni `etat` :
il ne connait que la date de course et le temps disponible.

Construit a rebours : affutage (2-3 sem) -> specifique (6-8) -> base 2 -> base 1,
puis troncature EN TETE selon le temps disponible. Si le temps manque, on rogne la
base, jamais le specifique ni l'affutage.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .params import Params, params_defaut
from .types import Phase


@dataclass(frozen=True)
class SemaineMacro:
    """Une case du gabarit. L1 y accroche des budgets, L2 des seances."""

    numero: int
    debut: date  # lundi
    phase: Phase
    est_decharge: bool
    semaine_bloc: int

    @property
    def fin(self) -> date:
        return self.debut + timedelta(days=6)


def _lundi_de(jour: date) -> date:
    return jour - timedelta(days=jour.weekday())


def construire_macro(
    date_debut: date, date_course: date, params: Params | None = None
) -> tuple[SemaineMacro, ...]:
    """Gabarit macro, de `date_debut` a la semaine de la course.

    Leve si la duree disponible ne couvre pas specifique + affutage : c'est une
    contrainte dure, et §0.4 interdit de l'assouplir. Un plan trop court doit
    remonter a l'humain, pas se generer en rognant l'affutage.
    """
    params = params or params_defaut()
    n_affutage = params.i("gabarit_l0.semaines_affutage")
    n_specifique = params.i("gabarit_l0.semaines_specifique")
    n_base_2 = params.i("gabarit_l0.semaines_base_2")
    n_base_1 = params.i("gabarit_l0.semaines_base_1")

    # Un depart en milieu de semaine attend le lundi suivant : partir du lundi
    # precedent creait des seances dans le passe, et une premiere semaine tronquee
    # servirait de base trop basse a toute la progression.
    lundi_debut = _lundi_de(date_debut + timedelta(days=6))
    lundi_course = _lundi_de(date_course)
    n_total = ((lundi_course - lundi_debut).days // 7) + 1
    if n_total <= 0:
        raise ValueError("aucune semaine a planifier entre date_debut et date_course")

    incompressible = n_specifique + n_affutage
    if n_total < incompressible:
        raise ValueError(
            f"{n_total} semaines disponibles < {incompressible} semaines "
            f"incompressibles (specifique {n_specifique} + affutage {n_affutage}). "
            "Le gabarit ne rogne jamais le specifique ni l'affutage : "
            "l'objectif doit etre revu."
        )

    # Construction a rebours, puis troncature en tete.
    sequence: list[Phase] = (
        [Phase.BASE_1] * n_base_1
        + [Phase.BASE_2] * n_base_2
        + [Phase.SPECIFIQUE] * n_specifique
        + [Phase.AFFUTAGE] * n_affutage
    )
    if len(sequence) > n_total:
        sequence = sequence[len(sequence) - n_total :]
    else:
        # Plus de temps que le gabarit : on rallonge la base 1, jamais le reste.
        sequence = [Phase.BASE_1] * (n_total - len(sequence)) + sequence

    return _poser_decharges(sequence, lundi_debut, params)


def _poser_decharges(
    sequence: list[Phase], lundi_debut: date, params: Params
) -> tuple[SemaineMacro, ...]:
    """Une decharge en fin de chaque bloc (§4 : toutes les 3 a 4 semaines).

    L'affutage en est exempte quand `decharge_pendant_affutage` est faux : c'est
    deja une reduction continue, y superposer une decharge la rendrait illisible.
    """
    taille_bloc = params.i("gabarit_l0.semaines_par_bloc")
    decharge_en_affutage = params.b("gabarit_l0.decharge_pendant_affutage")

    semaines: list[SemaineMacro] = []
    position_bloc = 0
    for numero, phase in enumerate(sequence):
        position_bloc += 1
        est_derniere_du_bloc = position_bloc == taille_bloc
        est_decharge = est_derniere_du_bloc and (
            decharge_en_affutage or phase is not Phase.AFFUTAGE
        )
        semaines.append(
            SemaineMacro(
                numero=numero,
                debut=lundi_debut + timedelta(weeks=numero),
                phase=phase,
                est_decharge=est_decharge,
                semaine_bloc=position_bloc,
            )
        )
        if est_derniere_du_bloc:
            position_bloc = 0
    return tuple(semaines)
