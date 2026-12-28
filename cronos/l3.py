"""L3 — daily : drapeaux, table de decision, escalade (spec §2).

Trois actions, et trois seulement : maintenir, degrader, remplacer.

Ce module est le SEUL a lire `readiness`, et il le fait a travers
`CanalReadiness.pour(Niveau.L3, ...)` (INV-02). Il ne choisit jamais un archetype
par score et ne modifie jamais un parametre a la hausse (INV-03, INV-04) :
degrader reprend le meme archetype en moins, remplacer prend le fallback type.

L3 ne touche pas aux autres jours : `decider` prend un seul jour et retourne une
seule seance.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from .catalogue import Catalogue
from .contexte import Contexte
from .etat import Etat
from .params import Params, params_defaut
from .plan import SeancePrevue
from .readiness import CanalReadiness, Readiness
from .types import Action, Niveau, SlotType


class Drapeau:
    """Identifiants des drapeaux de §2. Un drapeau absent n'est jamais leve :
    l'absence de mesure n'est pas un signal (`si_absente: maintenir`)."""

    HRV = "flag_hrv"
    FC_REPOS = "flag_fc_repos"
    SOMMEIL = "flag_sommeil"
    SRPE = "flag_srpe"
    COURBATURES = "flag_courbatures"
    SUBJECTIF = "flag_subjectif"


@dataclass(frozen=True)
class JourL3:
    """Ce que L3 a decide un jour donne. Historique propre a L3."""

    date: date
    drapeaux: tuple[str, ...]
    action: Action

    @property
    def n_drapeaux(self) -> int:
        return len(self.drapeaux)


@dataclass(frozen=True)
class HistoriqueL3:
    """Journal des decisions L3, indispensable a l'hysteresis et au plafond."""

    jours: dict[date, JourL3] = field(default_factory=dict)
    #: Derniere emission de chaque declencheur d'escalade. Une escalade est une
    #: DEMANDE a L1, qui tranche en fin de bloc ; la reemettre chaque matin
    #: pendant que l'episode dure ne fait que noyer le signal.
    escalades: dict[str, date] = field(default_factory=dict)

    def avec(self, jour: JourL3) -> HistoriqueL3:
        return HistoriqueL3(
            jours={**self.jours, jour.date: jour}, escalades=dict(self.escalades)
        )

    def avec_escalades(
        self, jour: date, declencheurs: tuple[str, ...]
    ) -> HistoriqueL3:
        return HistoriqueL3(
            jours=dict(self.jours),
            escalades={**self.escalades, **{d: jour for d in declencheurs}},
        )

    def escalade_deja_emise(
        self, declencheur: str, jour: date, refractaire: int
    ) -> bool:
        derniere = self.escalades.get(declencheur)
        return derniere is not None and (jour - derniere).days < refractaire

    def compte_drapeaux(self) -> dict[date, int]:
        return {d: j.n_drapeaux for d, j in self.jours.items()}

    def degradations_consecutives(self, avant: date) -> int:
        """Nombre de jours DEGRADER d'affilee immediatement avant `avant`."""
        n = 0
        curseur = avant - timedelta(days=1)
        while (j := self.jours.get(curseur)) is not None and j.action is Action.DEGRADER:
            n += 1
            curseur -= timedelta(days=1)
        return n

    def jours_propres_consecutifs(self, jusqu_a: date) -> int:
        """Jours sans AUCUN drapeau d'affilee, en remontant depuis `jusqu_a`."""
        n = 0
        curseur = jusqu_a
        while (j := self.jours.get(curseur)) is not None and j.n_drapeaux == 0:
            n += 1
            curseur -= timedelta(days=1)
        return n

    def en_regime_degrade(self, avant: date) -> bool:
        """La derniere decision connue avant `avant` etait-elle non nominale ?"""
        curseur = avant - timedelta(days=1)
        j = self.jours.get(curseur)
        return j is not None and j.action is not Action.MAINTENIR

    def actions_dans_fenetre(self, fin: date, jours: int, action: Action) -> int:
        debut = fin - timedelta(days=jours)
        return sum(
            1 for d, j in self.jours.items() if debut < d <= fin and j.action is action
        )


# ---------------------------------------------------------------------------
# Drapeaux (§2)
# ---------------------------------------------------------------------------


def lever_drapeaux(
    readiness: Readiness | None, etat: Etat, params: Params
) -> list[str]:
    """Table des drapeaux de §2.

    `flag_srpe` vient de l'etat, pas d'une mesure du matin : c'est le seul
    drapeau qui reste disponible quand l'athlete ne porte pas sa montre.
    """
    drapeaux: list[str] = []
    n_min = params.i("drapeaux.n_points_minimum_baseline")
    sd_utile = params.f("drapeaux.sd_minimal_exploitable")

    if etat.srpe_ratio > params.f("drapeaux.srpe_ratio_seuil"):
        drapeaux.append(Drapeau.SRPE)

    if readiness is None:
        return drapeaux  # si_absente: maintenir

    if readiness.hrv is not None and readiness.hrv.exploitable(n_min):
        delta_sd = readiness.hrv.delta_sd
        seuil = params.f("drapeaux.hrv_sd_multiplicateur")
        # En dessous du seuil utile il n'y a pas de signal (§1.4) : un ecart-type
        # individuel trop petit rend la mesure ininterpretable, pas alarmante.
        if delta_sd is not None and seuil >= sd_utile and delta_sd < -seuil:
            drapeaux.append(Drapeau.HRV)

    if readiness.fc_repos is not None and readiness.fc_repos.exploitable(n_min):
        if readiness.fc_repos.delta > params.f("drapeaux.fc_repos_delta_bpm"):
            drapeaux.append(Drapeau.FC_REPOS)

    if readiness.dette_sommeil_3j is not None:
        if readiness.dette_sommeil_3j > params.f("drapeaux.sommeil_dette_min"):
            drapeaux.append(Drapeau.SOMMEIL)

    if readiness.courbatures is not None:
        if readiness.courbatures >= params.i("drapeaux.courbatures_seuil"):
            drapeaux.append(Drapeau.COURBATURES)

    if readiness.fraicheur is not None:
        if readiness.fraicheur <= params.i("drapeaux.fraicheur_seuil"):
            drapeaux.append(Drapeau.SUBJECTIF)

    return sorted(drapeaux)


def action_nominale(n_drapeaux: int, params: Params) -> Action:
    """0-1 -> maintenir, 2 -> degrader, 3+ -> remplacer (§2)."""
    if n_drapeaux >= params.i("decision_daily.seuil_remplacer"):
        return Action.REMPLACER
    if n_drapeaux >= params.i("decision_daily.seuil_degrader"):
        return Action.DEGRADER
    return Action.MAINTENIR


# ---------------------------------------------------------------------------
# Application de l'action a la seance
# ---------------------------------------------------------------------------


def degrader(
    seance: SeancePrevue, catalogue: Catalogue, params: Params
) -> SeancePrevue:
    """Meme type, moins de repetitions ou une intensite en dessous.
    Jamais supprimee, allegee (§2).

    L'archetype ne change pas : L3 n'a pas le droit d'en choisir un (INV-04).
    La charge resultante est necessairement <= la charge prevue (INV-03).
    """
    archetype = catalogue.get(seance.archetype_id)
    parametres = dict(seance.parametres)

    n_reps = parametres.get("n_reps")
    reduction = params.i("decision_daily.degradation_reduction_reps")
    reps_reduites = False
    if archetype is not None and n_reps is not None:
        cible = max(float(archetype.bornes.n_reps_min), n_reps - reduction)
        if cible < n_reps:
            parametres["n_reps"] = cible
            reps_reduites = True

    # Si les repetitions sont deja au plancher, on allege par la duree : une
    # seance degradee doit toujours peser moins que la seance prevue.
    facteur = params.f("decision_daily.degradation_facteur_duree")
    duree = seance.duree if reps_reduites else seance.duree * facteur
    if archetype is not None:
        duree = max(min(duree, seance.duree), 0.0)
        if not reps_reduites and "duree_rep" in parametres:
            # Sans ca, 2 x 25 min resteraient 2 x 25 min dans une seance ecourtee.
            parametres["duree_rep"] = max(
                archetype.bornes.duree_rep, float(int(parametres["duree_rep"] * facteur))
            )

    ratio = duree / seance.duree if seance.duree > 0 else 0.0
    # `temps_par_zone` est recalcule depuis les NOUVELLES repetitions, pas
    # simplement mis a l'echelle : retirer une repetition sans retirer le temps
    # intense correspondant ferait diverger la seance prescrite et la seance
    # comptee — la meme incoherence que celle corrigee dans `Archetype`.
    if archetype is not None:
        temps_par_zone = archetype.temps_par_zone(
            duree, parametres.get("n_reps"), parametres.get("duree_rep")
        )
    else:
        temps_par_zone = {z: m * ratio for z, m in seance.temps_par_zone.items()}
    return replace(
        seance,
        duree=duree,
        temps_par_zone=temps_par_zone,
        d_plus=seance.d_plus * ratio,
        d_moins=seance.d_moins * ratio,
        parametres=parametres,
        degradee=True,
    )


def remplacer(
    seance: SeancePrevue, catalogue: Catalogue, params: Params
) -> SeancePrevue:
    """Remplacement par du facile (§2). Le repos est le cas limite : duree nulle.

    Le remplacant est le fallback TYPE du catalogue, pas un choix par score :
    la readiness ne selectionne jamais un archetype (INV-04).
    """
    facteur = params.f("decision_daily.remplacement_facteur_duree")
    duree_cible = seance.duree * facteur
    archetype = catalogue.fallback(duree_cible)
    duree = min(max(duree_cible, archetype.duree_min), archetype.duree_max)
    # Un remplacement ne doit jamais couter plus cher que la seance remplacee.
    duree = min(duree, seance.duree)

    table_ecc = params.d("budgets.cout_ecc")
    return replace(
        seance,
        slot_type=SlotType.FACILE,
        archetype_id=archetype.id,
        archetype_version=archetype.version,
        duree=duree,
        temps_par_zone=archetype.temps_par_zone(duree),
        d_plus=archetype.d_plus_par_min * duree,
        d_moins=archetype.d_moins_par_min * duree,
        cout_ecc_points=min(
            seance.cout_ecc_points, archetype.cout_ecc_points(table_ecc)
        ),
        rpe_attendu=min(seance.rpe_attendu, archetype.rpe_attendu),
        est_qualite=False,
        parametres={},
        remplacee=True,
    )


# ---------------------------------------------------------------------------
# Escalade (§2) — seul canal de remontee vers L1
# ---------------------------------------------------------------------------


class Declencheur:
    DRAPEAUX_PERSISTANTS = "2+_drapeaux_pendant_3_jours"
    HRV_PROLONGEE = "hrv_7j_sous_baseline_depuis_5_jours"
    DEGRADATIONS_REPETEES = "3_degradations_en_7_jours"
    ADHERENCE_BASSE = "adherence_sous_60pct_sur_2_semaines"
    DOULEUR_RECIDIVANTE = "douleur_4_sur_zone_recidivante"
    DOULEUR_FORTE = "douleur_4_sur_zone_nouvelle"
    BLESSURE_A_REVOIR = "blessure_en_cours_depuis_plus_du_delai_de_revue"
    PLAFOND_DEGRADATIONS = "plafond_de_2_degradations_consecutives"


@dataclass(frozen=True)
class Escalade:
    declencheur: str
    action_proposee: str
    detail: str = ""


def evaluer_escalade(
    jour: date,
    historique: HistoriqueL3,
    etat: Etat,
    contexte: Contexte,
    canal: CanalReadiness,
    params: Params,
) -> list[Escalade]:
    """Table d'escalade de §2. Propose, ne decide pas : L1 tranche."""
    escalades: list[Escalade] = []
    agregats = canal.agregats_escalade(jour, historique.compte_drapeaux())

    if agregats.jours_consecutifs_2_drapeaux >= params.i(
        "escalade.drapeaux_jours_consecutifs"
    ):
        escalades.append(
            Escalade(
                declencheur=Declencheur.DRAPEAUX_PERSISTANTS,
                action_proposee="decharge_anticipee",
                detail=f"{agregats.jours_consecutifs_2_drapeaux} jours consecutifs",
            )
        )
    if agregats.jours_consecutifs_hrv_basse >= params.i(
        "escalade.hrv_sous_baseline_jours"
    ):
        escalades.append(
            Escalade(
                declencheur=Declencheur.HRV_PROLONGEE,
                action_proposee="decharge_anticipee",
                detail=f"{agregats.jours_consecutifs_hrv_basse} jours consecutifs",
            )
        )

    fenetre = params.i("escalade.degradations_fenetre_jours")
    n_degradations = historique.actions_dans_fenetre(jour, fenetre, Action.DEGRADER)
    if n_degradations >= params.i("escalade.degradations_max_fenetre"):
        escalades.append(
            Escalade(
                declencheur=Declencheur.DEGRADATIONS_REPETEES,
                action_proposee="revision_des_budgets_du_bloc",
                detail=f"{n_degradations} degradations sur {fenetre} jours",
            )
        )

    if etat.adherence_14j < params.f("escalade.adherence_seuil"):
        escalades.append(
            Escalade(
                declencheur=Declencheur.ADHERENCE_BASSE,
                action_proposee="revision_des_budgets_du_bloc",
                detail=f"adherence {etat.adherence_14j:.0%}",
            )
        )

    # Une blessure declaree bloque une famille entiere par filtre dur (§3.5).
    # Sans relance, l'athlete y reste enferme : le moteur ne leve jamais le
    # filtre de lui-meme, il reclame une confirmation.
    delai_revue = params.i("escalade.blessure_delai_revue_jours")
    for blessure in contexte.blessures_en_cours:
        if blessure.a_revoir(jour, delai_revue):
            anciennete = (jour - blessure.depuis).days
            escalades.append(
                Escalade(
                    declencheur=Declencheur.BLESSURE_A_REVOIR,
                    action_proposee="confirmer_ou_lever_la_blessure",
                    detail=(
                        f"{blessure.zone} declaree depuis {anciennete} jours "
                        f"(delai de revue : {delai_revue})"
                    ),
                )
            )

    seuil_douleur = params.i("escalade.douleur_seuil")
    zones_recidivantes = {z.zone for z in contexte.zones_recidivantes}
    for douleur in etat.douleurs_recentes:
        if douleur.niveau >= seuil_douleur:
            escalades.append(
                Escalade(
                    declencheur=(
                        Declencheur.DOULEUR_RECIDIVANTE
                        if douleur.zone in zones_recidivantes
                        else Declencheur.DOULEUR_FORTE
                    ),
                    action_proposee="suspension_de_la_famille_et_revue_manuelle",
                    detail=f"{douleur.zone} niveau {douleur.niveau} le {douleur.date}",
                )
            )
    return escalades


# ---------------------------------------------------------------------------
# Decision du jour
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResultatL3:
    seance: SeancePrevue
    action: Action
    drapeaux: tuple[str, ...]
    raison: str
    escalades: tuple[Escalade, ...] = ()
    historique: HistoriqueL3 = field(default_factory=HistoriqueL3)


def decider(
    jour: date,
    seance: SeancePrevue,
    etat: Etat,
    contexte: Contexte,
    canal: CanalReadiness,
    catalogue: Catalogue,
    historique: HistoriqueL3 | None = None,
    params: Params | None = None,
) -> ResultatL3:
    """Decide du sort de la seance du jour. Ne touche a aucun autre jour."""
    params = params or params_defaut()
    historique = historique or HistoriqueL3()

    readiness = canal.pour(Niveau.L3, jour)  # seul acces autorise (INV-02)
    drapeaux = lever_drapeaux(readiness, etat, params)
    action = action_nominale(len(drapeaux), params)
    raison = f"{len(drapeaux)} drapeau(x)"

    # --- Hysterese : 2 jours sans drapeau avant retour au nominal (§2) --------
    seuil_propres = params.i("decision_daily.hysteresis_jours_sans_drapeau")
    if (
        action is Action.MAINTENIR
        and historique.en_regime_degrade(jour)
        and historique.jours_propres_consecutifs(jour - timedelta(days=1))
        < seuil_propres
    ):
        action = Action.DEGRADER
        raison = (
            f"{len(drapeaux)} drapeau(x) mais hysterese : "
            f"moins de {seuil_propres} jours sans drapeau depuis la degradation"
        )

    # --- Plafond : 2 degradations consecutives -> pas une troisieme (§2) ------
    escalade_plafond: Escalade | None = None
    plafond = params.i("decision_daily.max_degradations_consecutives")
    if (
        action is Action.DEGRADER
        and historique.degradations_consecutives(jour) >= plafond
    ):
        # La decharge est une decision L1 : L3 ne peut pas la prendre, il la
        # demande. En attendant, il applique la seule action a sa main qui ne
        # soit pas une troisieme degradation.
        action = Action.REMPLACER
        raison = (
            f"plafond de {plafond} degradations consecutives atteint : "
            "remplacement et demande de decharge a L1"
        )
        escalade_plafond = Escalade(
            declencheur=Declencheur.PLAFOND_DEGRADATIONS,
            action_proposee="decharge_anticipee",
            detail=f"{plafond} degradations consecutives",
        )

    if action is Action.DEGRADER:
        seance_finale = degrader(seance, catalogue, params)
    elif action is Action.REMPLACER:
        seance_finale = remplacer(seance, catalogue, params)
    else:
        seance_finale = seance

    historique = historique.avec(
        JourL3(date=jour, drapeaux=tuple(drapeaux), action=action)
    )
    escalades = evaluer_escalade(jour, historique, etat, contexte, canal, params)
    if escalade_plafond is not None:
        escalades = [escalade_plafond, *escalades]

    # Periode refractaire : tant que l'episode dure, la demande a L1 reste la
    # meme. La repeter chaque matin transformerait le canal d'escalade — qui
    # est le SEUL canal de remontee vers L1 (§2) — en bruit de fond.
    refractaire = params.i("escalade.periode_refractaire_jours")
    nouvelles = tuple(
        e
        for e in escalades
        if not historique.escalade_deja_emise(e.declencheur, jour, refractaire)
    )
    historique = historique.avec_escalades(
        jour, tuple(e.declencheur for e in nouvelles)
    )
    escalades = list(nouvelles)

    return ResultatL3(
        seance=seance_finale,
        action=action,
        drapeaux=tuple(drapeaux),
        raison=raison,
        escalades=tuple(escalades),
        historique=historique,
    )
