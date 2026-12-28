"""L2 — micro, hebdomadaire : filtre, score, parametrisation (spec §3).

Trois temps, jamais melanges :

1. FILTRER — booleen pur, aucune ponderation. Si le resultat est vide, on
   n'assouplit rien (INV-07) : fallback type et log de la raison.
2. SCORER — 4 termes, argmax, tie-break deterministe.
3. PARAMETRER — interpolation entre les bornes de l'archetype. Aucune decision.

Ce module ne lit ni `execution` (il passe par `etat`) ni `readiness` (INV-02).
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field

from .catalogue import Archetype, Catalogue
from .contexte import Contexte
from .etat import Etat
from .params import Params, params_defaut
from .plan import Budgets, Slot, SeancePrevue, seance_depuis_archetype
from .types import Famille, Phase, SlotType


class Raison:
    """Motifs de rejet. Loggue tel quel dans le DecisionEvent (§5).

    "Une contrainte qui rejette 90 % des candidats en permanence est mal
    calibree" — d'ou des motifs distincts et non un booleen.
    """

    SLOT = "slot_incompatible"
    PHASE = "phase_incompatible"
    DISTANCE = "distance_cible_incompatible"
    DUREE = "duree_min_superieure_au_slot"
    TROP_COURTE = "ne_remplit_pas_le_creneau_facile"
    TERRAIN = "terrain_inaccessible"
    PREREQ_VOLUME = "prerequis_volume_7j"
    PREREQ_ACQUIS = "prerequis_a_deja_fait"
    PREREQ_ANCIENNETE = "prerequis_anciennete"
    BUDGET_ECC = "budget_ecc_insuffisant"
    DELAI_ECC = "delai_ecc_non_ecoule"
    CONTRE_INDICATION = "famille_contre_indiquee"
    BLESSURE = "famille_interdite_par_blessure_en_cours"



@dataclass(frozen=True)
class Rejet:
    id: str
    raison: str


@dataclass(frozen=True)
class Termes:
    besoin: float
    specificite: float
    fraicheur: float
    progression: float

    def as_dict(self) -> dict[str, float]:
        return {
            "besoin": self.besoin,
            "specificite": self.specificite,
            "fraicheur": self.fraicheur,
            "progression": self.progression,
        }


@dataclass(frozen=True)
class Candidat:
    archetype: Archetype
    score: float
    termes: Termes

    @property
    def id(self) -> str:
        return self.archetype.id


@dataclass(frozen=True)
class ResultatL2:
    seance: SeancePrevue
    #: Top 5, ce que le DecisionEvent logue (§5).
    candidats: tuple[Candidat, ...]
    rejets: tuple[Rejet, ...]
    fallback: bool = False
    raison_fallback: str | None = None
    parametres: dict[str, float] = field(default_factory=dict)
    #: Classement complet, pour l'appelant qui doit reconcilier le choix par slot
    #: avec les contraintes de plan de §4. Non logue.
    classement: tuple[Candidat, ...] = ()


# ---------------------------------------------------------------------------
# 1. FILTRE DUR (§3.3) — booleen pur
# ---------------------------------------------------------------------------


def _familles_interdites_par_blessure(
    contexte: Contexte, params: Params
) -> frozenset[Famille]:
    table = params.get("zones_a_familles_interdites") or {}
    interdites: set[Famille] = set()
    for blessure in contexte.blessures_en_cours:
        if blessure.zone not in table:
            # Une zone mal orthographiee ne bloquerait rien, sans le dire.
            raise ValueError(
                f"zone de blessure inconnue : {blessure.zone!r} "
                f"(connues : {', '.join(sorted(table))})"
            )
        for nom in table[blessure.zone]:
            interdites.add(Famille(nom))
    return frozenset(interdites)


def volume_de_reference(contexte: Contexte, etat: Etat, params: Params) -> float:
    """Volume hebdomadaire servant aux prerequis.

    §1.1 : le profil sportif declare est un "demarrage a froid, remplace par
    l'etat apres 8 semaines de donnees". Sans cette bascule, un athlete sans
    historique echoue tous les prerequis de volume et ne recoit que des fallbacks.
    """
    seuil = params.f("etat.semaines_avant_bascule_profil")
    if etat.semaines_historique >= seuil:
        return etat.volume_7j
    return max(etat.volume_7j, contexte.volume_actuel_hebdo)


def _motif_de_rejet(
    archetype: Archetype,
    slot: Slot,
    phase: Phase,
    contexte: Contexte,
    etat: Etat,
    budget: Budgets,
    familles_bloquees: frozenset[Famille],
    table_ecc: dict[str, int],
    volume_reference: float,
) -> str | None:
    """Retourne le premier motif de rejet, ou None si l'archetype passe.

    L'ordre suit §3.3. Un seul motif est retourne : logger le premier suffit a
    diagnostiquer un trou de catalogue, et evite de faire croire que les motifs
    sont independants.
    """
    if slot.type not in archetype.slots_compatibles:
        return Raison.SLOT
    if phase not in archetype.phases:
        return Raison.PHASE
    if contexte.objectif.categorie not in archetype.distances_cibles:
        return Raison.DISTANCE
    if archetype.duree_min > slot.duree_dispo:
        return Raison.DUREE
    if not archetype.terrain <= contexte.terrain_accessible:
        return Raison.TERRAIN
    if volume_reference < archetype.prerequis.volume_7j_min:
        return Raison.PREREQ_VOLUME
    for requis_id, n_requis in sorted(archetype.prerequis.a_deja_fait.items()):
        if etat.n_fois(requis_id) < n_requis:
            return Raison.PREREQ_ACQUIS
    if contexte.anciennete_course < archetype.prerequis.anciennete_min:
        return Raison.PREREQ_ANCIENNETE

    cout = archetype.cout_ecc_points(table_ecc)
    if budget.ecc < cout:
        return Raison.BUDGET_ECC
    # `etat.jours_depuis_ecc` est date de `etat.date_reference` — la fin de la
    # semaine precedente, puisque L2 tourne a la semaine. Le delai de §3.3 est une
    # contrainte de RECUPERATION : il doit se compter au jour ou la seance aura
    # lieu, pas au jour ou l'etat a ete calcule. Sans ce decalage, une seance
    # excentrique le samedi bloquait tout le slot descente de la semaine suivante,
    # meme place le mercredi, quatre jours plus tard.
    ecart = max(0, (slot.date - etat.date_reference).days)
    if etat.jours_depuis_ecc + ecart < archetype.delai_ecc:
        return Raison.DELAI_ECC

    if archetype.famille in contexte.contre_indications:
        return Raison.CONTRE_INDICATION
    if archetype.famille in familles_bloquees:
        return Raison.BLESSURE

    # §3.3 ne fait figurer QUE le budget ecc dans le filtre, et c'est deliberé :
    # les trois autres budgets se depensent par l'allocation des slots (§3.2), pas
    # par le filtre. `duree_totale` borne `slot.duree_dispo`, `n_qualite` borne le
    # nombre de slots de qualite ouverts, `d_plus` est une dimension de suivi.
    # Les filtrer en plus affamait les slots faciles, remplis en dernier, et
    # produisait des fallbacks en cascade.
    return None


def filtrer(
    catalogue: Catalogue,
    slot: Slot,
    phase: Phase,
    contexte: Contexte,
    etat: Etat,
    budget: Budgets,
    params: Params | None = None,
) -> tuple[list[Archetype], list[Rejet]]:
    """§3.3. Retourne (candidats, rejets). Aucun assouplissement (INV-07)."""
    params = params or params_defaut()
    familles_bloquees = _familles_interdites_par_blessure(contexte, params)
    table_ecc = params.d("budgets.cout_ecc")
    # La plus grosse semaine recente, pas la derniere : sinon une decharge retire
    # l'acces aux seances que l'athlete encaisse depuis des mois.
    volume_reference = max(
        volume_de_reference(contexte, etat, params), etat.volume_max_12sem
    )

    candidats: list[Archetype] = []
    rejets: list[Rejet] = []
    for archetype in sorted(catalogue, key=lambda a: a.id):
        motif = _motif_de_rejet(
            archetype,
            slot,
            phase,
            contexte,
            etat,
            budget,
            familles_bloquees,
            table_ecc,
            volume_reference,
        )
        if motif is None:
            candidats.append(archetype)
        else:
            rejets.append(Rejet(id=archetype.id, raison=motif))

    # Un creneau facile doit etre rempli : 45 min de recuperation dans un creneau
    # de 70 perdent 25 min, et la semaine suivante progresse depuis ce volume
    # ampute. Le plan ne montait jamais.
    if slot.type is SlotType.FACILE and candidats:
        remplissage = {a.id: min(a.duree_max, slot.duree_dispo) for a in candidats}
        plein = max(remplissage.values())
        rejets += [
            Rejet(id=a.id, raison=Raison.TROP_COURTE)
            for a in candidats
            if remplissage[a.id] < plein
        ]
        candidats = [a for a in candidats if remplissage[a.id] == plein]
    return candidats, rejets


# ---------------------------------------------------------------------------
# 2. SCORE (§3.4)
# ---------------------------------------------------------------------------


def _clamp(x: float, bas: float = 0.0, haut: float = 1.0) -> float:
    return max(bas, min(haut, x))


def terme_besoin(archetype: Archetype, phase: Phase, etat: Etat, params: Params) -> float:
    """Ecart entre l'exposition recente (21 j) et la cible de la phase.

    Terme dominant : c'est lui qui fait converger la distribution d'intensite
    sans l'imposer seance par seance. Un deficit nul donne 0, pas un score negatif :
    le score est un argmax, pas une somme a equilibrer.
    """
    cibles = params.d(f"cibles_phase.{phase.value}")
    cible = float(cibles.get(archetype.intention.value, 0.0))
    if cible <= 0:
        return 0.0
    exposition = etat.exposition_21j.get(archetype.intention, 0.0)
    return _clamp((cible - exposition) / cible)


def terme_specificite(
    archetype: Archetype, contexte: Contexte, phase: Phase, params: Params
) -> float:
    """Proximite au profil de la course, ponderee par la phase.

    Seule ponderation variable dans le temps (§3.4) : quasi nulle en base,
    dominante en specifique.

    L'archetype et l'objectif decrivent leur relief dans le MEME espace
    (`ProfilSpecifique` vs `ProfilObjectif`) — sans quoi le terme comparerait
    deux echelles differentes.
    """
    profil_course = contexte.objectif.profil
    profil_seance = archetype.profil
    poids = params.d("score.specificite_composantes")
    echelles = params.d("score.specificite_echelles")

    composantes = (
        (float(poids["poids_allure_course"]), float(archetype.allure_course), 1.0, 1.0),
        (
            float(poids["poids_montee"]),
            profil_seance.plus_longue_montee,
            profil_course.plus_longue_montee.d_plus,
            float(echelles["montee_m"]),
        ),
        (
            float(poids["poids_descente"]),
            profil_seance.plus_longue_descente,
            profil_course.plus_longue_descente.d_moins,
            float(echelles["descente_m"]),
        ),
        (
            float(poids["poids_pente_descente"]),
            profil_seance.pente_descente_pct,
            profil_course.plus_longue_descente.pente_moyenne_pct,
            float(echelles["pente_pct"]),
        ),
        (
            float(poids["poids_pct_pente_sup_20"]),
            profil_seance.pct_distance_pente_sup_20,
            profil_course.pct_distance_pente_sup_20,
            float(echelles["pct_pente"]),
        ),
    )

    total_poids = sum(p for p, _, _, _ in composantes)
    if total_poids <= 0:
        return 0.0
    similarite = 0.0
    for poids_i, valeur_seance, valeur_course, echelle in composantes:
        ecart = abs(valeur_seance - valeur_course) / max(echelle, 1e-9)
        similarite += poids_i * (1.0 - _clamp(ecart))
    similarite /= total_poids

    facteur = params.f(f"score.specificite_facteur_phase.{phase.value}")
    return similarite * facteur


def terme_fraicheur(archetype: Archetype, etat: Etat, params: Params) -> float:
    """Penalite decroissante depuis la derniere occurrence. Gere la monotonie.

    Jamais fait -> 1.0 : la nouveaute est parfaitement "fraiche". C'est le filtre
    des prerequis, pas ce terme, qui empeche de servir une seance trop avancee.
    """
    jours = etat.jours_depuis(archetype.id)
    if jours is None:
        return 1.0
    demi_vie = params.f("score.fraicheur_demi_vie_jours")
    if demi_vie <= 0:
        return 1.0
    return 1.0 - math.pow(0.5, jours / demi_vie)


def terme_progression(archetype: Archetype, etat: Etat, params: Params) -> float:
    """Bonus si l'archetype est le successeur d'un archetype maitrise dans sa
    chaine (habituation -> technique -> rapide)."""
    if archetype.chaine is None:
        return 0.0
    n_maitrise = params.i("score.progression_n_pour_maitrise")
    if archetype.predecesseur is None:
        # Entree de chaine : utile tant que la chaine n'est pas amorcee.
        if etat.n_fois(archetype.id) < n_maitrise:
            return params.f("score.progression_bonus_entree_chaine")
        return 0.0
    if etat.n_fois(archetype.predecesseur) >= n_maitrise:
        return params.f("score.progression_bonus_successeur")
    return 0.0


def scorer(
    archetype: Archetype,
    phase: Phase,
    contexte: Contexte,
    etat: Etat,
    params: Params,
) -> Candidat:
    poids = params.d("score.poids")
    termes = Termes(
        besoin=terme_besoin(archetype, phase, etat, params),
        specificite=terme_specificite(archetype, contexte, phase, params),
        fraicheur=terme_fraicheur(archetype, etat, params),
        progression=terme_progression(archetype, etat, params),
    )
    score = (
        float(poids["besoin"]) * termes.besoin
        + float(poids["specificite"]) * termes.specificite
        + float(poids["fraicheur"]) * termes.fraicheur
        + float(poids["progression"]) * termes.progression
    )
    return Candidat(archetype=archetype, score=score, termes=termes)


def cle_tie_break(athlete_id: str, numero_semaine: int, archetype_id: str) -> str:
    """§3.4 : tie-break deterministe par seed derivee de (athlete_id, semaine).

    sha256 et non `hash()` : le hash de Python est sale par process, ce qui
    casserait INV-10 d'une execution a l'autre.
    """
    graine = f"{athlete_id}|{numero_semaine}|{archetype_id}".encode()
    return hashlib.sha256(graine).hexdigest()


def classer(
    candidats: list[Candidat], athlete_id: str, numero_semaine: int
) -> list[Candidat]:
    """Argmax, puis tie-break deterministe."""
    return sorted(
        candidats,
        key=lambda c: (
            -c.score,
            cle_tie_break(athlete_id, numero_semaine, c.id),
        ),
    )


# ---------------------------------------------------------------------------
# 3. PARAMETRISATION (§3.5) — deterministe, aucune decision
# ---------------------------------------------------------------------------


def parametrer(
    archetype: Archetype,
    slot: Slot,
    phase: Phase,
    etat: Etat,
    budget: Budgets,
    params: Params,
) -> tuple[float, dict[str, float]]:
    """Retourne (duree, parametres).

    n_reps = min + (max - min) * f(ctl_normalise, n_fois_deja_fait)
    `duree_rep` suit la meme formule, arrondie en dessous au pas.
    """
    # Le filtre garantit deja `duree_min <= slot.duree_dispo` : on borne par le
    # haut, jamais par le bas. Etirer une seance jusqu'au minimum de son
    # archetype la ferait deborder de son slot et du budget.
    duree = min(slot.duree_dispo, archetype.duree_max)

    ctl_ref = params.f("parametrisation.ctl_reference")
    ctl_norm = _clamp(etat.ctl / ctl_ref) if ctl_ref > 0 else 0.0
    n_pour_max = params.f("parametrisation.n_fois_pour_familiarite_max")
    familiarite = (
        _clamp(etat.n_fois(archetype.id) / n_pour_max) if n_pour_max > 0 else 0.0
    )
    f = _clamp(
        params.f("parametrisation.poids_ctl") * ctl_norm
        + params.f("parametrisation.poids_familiarite") * familiarite
    )

    bornes = archetype.bornes
    n_reps = bornes.n_reps_min + (bornes.n_reps_max - bornes.n_reps_min) * f
    n_reps = int(round(n_reps))

    # Une seance ne peut pas contenir plus de travail que sa duree n'en tient,
    # echauffement compris. La derniere repetition n'a pas de recuperation.
    bloc = duree - params.f("parametrisation.hors_bloc_min") + bornes.duree_recup
    duree_rep = bornes.duree_rep
    if bornes.duree_rep_max > bornes.duree_rep:
        pas = params.f("parametrisation.pas_duree_rep_min")
        visee = duree_rep + (bornes.duree_rep_max - duree_rep) * f
        visee = min(visee, bloc / bornes.n_reps_min - bornes.duree_recup)
        if phase is Phase.AFFUTAGE:
            # La familiarite monte encore : sans ca, la plus longue seance a
            # allure de course du plan tombait dix jours avant la course.
            visee -= pas
        duree_rep = max(duree_rep, visee // pas * pas)
    cycle = duree_rep + bornes.duree_recup
    if cycle > 0:
        n_reps = min(n_reps, int(bloc // cycle))
    n_reps = max(bornes.n_reps_min, min(bornes.n_reps_max, n_reps))

    return duree, {
        "n_reps": float(n_reps),
        "duree_rep": duree_rep,
        "duree_recup": bornes.duree_recup,
        "ctl_normalise": ctl_norm,
        "familiarite": familiarite,
    }


# ---------------------------------------------------------------------------
# Selection complete
# ---------------------------------------------------------------------------


def materialiser(
    archetype: Archetype,
    slot: Slot,
    phase: Phase,
    etat: Etat,
    budget: Budgets,
    seance_prevue_id: str,
    params: Params,
) -> SeancePrevue:
    """Applique la parametrisation a un archetype deja retenu.

    Expose separement de `selectionner` pour que l'appelant puisse materialiser
    le 2e, 3e... candidat du classement sans jamais retoucher au filtre : le
    recours a un candidat moins bien classe n'est pas un assouplissement (INV-07),
    l'ensemble des candidats reste identique.
    """
    duree, parametres = parametrer(archetype, slot, phase, etat, budget, params)
    return seance_depuis_archetype(
        seance_prevue_id=seance_prevue_id,
        slot=slot,
        archetype=archetype,
        duree=duree,
        cout_ecc_points=archetype.cout_ecc_points(params.d("budgets.cout_ecc")),
        parametres=parametres,
    )


def selectionner(
    catalogue: Catalogue,
    slot: Slot,
    phase: Phase,
    contexte: Contexte,
    etat: Etat,
    budget: Budgets,
    numero_semaine: int,
    seance_prevue_id: str,
    params: Params | None = None,
) -> ResultatL2:
    """Filtre, score, parametre, et retourne la seance prevue + la trace.

    Si le filtre ne laisse rien : fallback type (endurance fondamentale a la duree
    du slot) et raison loggee. Aucune contrainte n'est relachee (INV-07).
    """
    params = params or params_defaut()
    table_ecc = params.d("budgets.cout_ecc")
    admissibles, rejets = filtrer(
        catalogue, slot, phase, contexte, etat, budget, params
    )

    if not admissibles:
        archetype = catalogue.fallback(slot.duree_dispo)
        duree = min(slot.duree_dispo, archetype.duree_max)
        raison = _resumer_rejets(rejets)
        return ResultatL2(
            seance=seance_depuis_archetype(
                seance_prevue_id=seance_prevue_id,
                slot=slot,
                archetype=archetype,
                duree=duree,
                cout_ecc_points=archetype.cout_ecc_points(table_ecc),
            ),
            candidats=(),
            rejets=tuple(rejets),
            fallback=True,
            raison_fallback=raison,
        )

    classes = classer(
        [scorer(a, phase, contexte, etat, params) for a in admissibles],
        contexte.athlete_id,
        numero_semaine,
    )
    seance = materialiser(
        classes[0].archetype, slot, phase, etat, budget, seance_prevue_id, params
    )

    return ResultatL2(
        seance=seance,
        candidats=tuple(classes[:5]),  # top 5 pour le DecisionEvent (§5)
        classement=tuple(classes),
        rejets=tuple(rejets),
        parametres=dict(seance.parametres),
    )


def _resumer_rejets(rejets: list[Rejet]) -> str:
    """Motif dominant du fallback. C'est cette chaine qui, agregee sur des
    milliers de decisions, revele un trou de catalogue (§3.3)."""
    if not rejets:
        return "catalogue vide"
    comptes: dict[str, int] = {}
    for r in rejets:
        comptes[r.raison] = comptes.get(r.raison, 0) + 1
    ordonnes = sorted(comptes.items(), key=lambda kv: (-kv[1], kv[0]))
    detail = ", ".join(f"{raison}={n}" for raison, n in ordonnes)
    return f"aucun candidat ({detail})"
