"""`readiness` — observee, bruitee, optionnelle (spec §1.4).

Regles non negociables encodees ici :

- Jamais de valeur brute : `Readiness` n'expose que des ecarts a la baseline
  individuelle glissante. Les series brutes n'existent que dans le constructeur.
- Seuil utile ~ 0,5 ecart-type individuel. En dessous, il n'y a pas de signal.
- Jamais de declenchement sur un point isole -> `n_points` conditionne la validite.
- Le sommeil et la HRV ne remontent jamais dans `etat` (INV-01).
- `si_absente: maintenir`. Jamais "degrader par prudence".

INV-02 est realise par `CanalReadiness` : c'est lui qui circule dans le moteur,
et il ne rend les mesures qu'a L3. L1 n'obtient que des agregats d'escalade.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date, timedelta

from .params import Params, params_defaut
from .types import Niveau


class AccesReadinessInterdit(PermissionError):
    """Un niveau autre que L3 a tente de lire les mesures de readiness."""


@dataclass(frozen=True)
class EcartBaseline:
    """Ecart d'une mesure a sa propre baseline glissante.

    `delta` est dans l'unite de la mesure ; `delta_sd` la ramene en ecarts-types
    individuels, seule echelle comparable entre athletes.
    """

    delta: float
    ecart_type: float | None
    n_points: int

    @property
    def delta_sd(self) -> float | None:
        if self.ecart_type is None or self.ecart_type <= 0:
            return None
        return self.delta / self.ecart_type

    def exploitable(self, n_minimum: int) -> bool:
        """§1.4 "jamais de declenchement sur un point isole"."""
        return self.n_points >= n_minimum


@dataclass(frozen=True)
class Readiness:
    """Mesures du matin, deja ramenees a des ecarts. Tous les champs optionnels."""

    date: date
    hrv: EcartBaseline | None = None  # ln_rmssd, moyenne_7j vs baseline_60j
    fc_repos: EcartBaseline | None = None  # fc_min_nocturne, moy_3j vs baseline_30j
    dette_sommeil_3j: float | None = None  # minutes
    fraicheur: int | None = None  # 1..5, declaratif matin
    courbatures: int | None = None  # 1..5, declaratif matin

    @property
    def vide(self) -> bool:
        return all(
            v is None
            for v in (
                self.hrv,
                self.fc_repos,
                self.dette_sommeil_3j,
                self.fraicheur,
                self.courbatures,
            )
        )


class SerieObservee:
    """Serie temporelle brute d'une mesure. Ne sort jamais de ce module."""

    __slots__ = ("_points",)

    def __init__(self, points: dict[date, float] | None = None):
        self._points = dict(points or {})

    def ajouter(self, jour: date, valeur: float) -> None:
        self._points[jour] = valeur

    def _fenetre(self, fin: date, jours: int) -> list[float]:
        debut = fin - timedelta(days=jours)
        return [v for j, v in sorted(self._points.items()) if debut < j <= fin]

    def ecart(self, fin: date, jours_court: int, jours_baseline: int) -> EcartBaseline | None:
        court = self._fenetre(fin, jours_court)
        long = self._fenetre(fin, jours_baseline)
        if not court or len(long) < 2:
            return None
        moyenne_courte = statistics.fmean(court)
        baseline = statistics.fmean(long)
        ecart_type = statistics.pstdev(long) if len(long) >= 2 else None
        return EcartBaseline(
            delta=moyenne_courte - baseline,
            ecart_type=ecart_type,
            n_points=len(long),
        )

    def somme(self, fin: date, jours: int) -> float | None:
        valeurs = self._fenetre(fin, jours)
        return sum(valeurs) if valeurs else None


def construire_readiness(
    jour: date,
    hrv_ln_rmssd: SerieObservee | None = None,
    fc_min_nocturne: SerieObservee | None = None,
    dette_sommeil_quotidienne: SerieObservee | None = None,
    fraicheur: int | None = None,
    courbatures: int | None = None,
) -> Readiness:
    """Transforme des series brutes en ecarts. Les fenetres viennent de §1.4.

    Un trou dans une serie ne produit pas une valeur degradee : il produit None,
    et `si_absente: maintenir` s'applique.
    """
    return Readiness(
        date=jour,
        hrv=hrv_ln_rmssd.ecart(jour, 7, 60) if hrv_ln_rmssd else None,
        fc_repos=fc_min_nocturne.ecart(jour, 3, 30) if fc_min_nocturne else None,
        dette_sommeil_3j=(
            dette_sommeil_quotidienne.somme(jour, 3)
            if dette_sommeil_quotidienne
            else None
        ),
        fraicheur=fraicheur,
        courbatures=courbatures,
    )


@dataclass(frozen=True)
class AgregatsEscalade:
    """Le seul canal par lequel une information de readiness atteint L1 (§2).

    Des compteurs, pas des mesures : L1 ne peut pas reconstituer une HRV a partir
    de "nombre de jours consecutifs sous la baseline".
    """

    jours_consecutifs_2_drapeaux: int = 0
    jours_consecutifs_hrv_basse: int = 0


class CanalReadiness:
    """Porte d'acces a la readiness. INV-02 realise par construction.

    Le moteur fait circuler ce canal, jamais un `Readiness` nu. L0 et L2 peuvent
    le detenir sans pouvoir le lire : `pour(Niveau.L2)` leve.
    """

    __slots__ = ("_par_date", "_params")

    def __init__(
        self,
        mesures: dict[date, Readiness] | None = None,
        params: Params | None = None,
    ):
        self._par_date = dict(mesures or {})
        self._params = params or params_defaut()

    def enregistrer(self, readiness: Readiness) -> None:
        self._par_date[readiness.date] = readiness

    def pour(self, niveau: Niveau, jour: date) -> Readiness | None:
        """Retourne les mesures du jour. Seul L3 y a droit (INV-02)."""
        if niveau is not Niveau.L3:
            raise AccesReadinessInterdit(
                f"{niveau.value} ne peut pas lire `readiness` (INV-02). "
                "Seul L3 le peut ; L1 passe par agregats_escalade()."
            )
        return self._par_date.get(jour)

    def agregats_escalade(
        self, jour: date, historique_drapeaux: dict[date, int] | None = None
    ) -> AgregatsEscalade:
        """Agregats destines a L1 (§2, ligne "Escalade").

        `historique_drapeaux` est fourni par L3 : le comptage de drapeaux est une
        decision L3, pas une mesure. Ce canal ne fait que l'agreger.
        """
        params = self._params
        seuil_drapeaux = params.i("escalade.drapeaux_min")
        n_min_baseline = params.i("drapeaux.n_points_minimum_baseline")
        k_sd = params.f("drapeaux.hrv_sd_multiplicateur")

        consecutifs_drapeaux = 0
        historique_drapeaux = historique_drapeaux or {}
        curseur = jour
        while historique_drapeaux.get(curseur, 0) >= seuil_drapeaux:
            consecutifs_drapeaux += 1
            curseur -= timedelta(days=1)

        consecutifs_hrv = 0
        curseur = jour
        while True:
            mesure = self._par_date.get(curseur)
            if mesure is None or mesure.hrv is None:
                break
            if not mesure.hrv.exploitable(n_min_baseline):
                break
            delta_sd = mesure.hrv.delta_sd
            if delta_sd is None or delta_sd >= -k_sd:
                break
            consecutifs_hrv += 1
            curseur -= timedelta(days=1)

        return AgregatsEscalade(
            jours_consecutifs_2_drapeaux=consecutifs_drapeaux,
            jours_consecutifs_hrv_basse=consecutifs_hrv,
        )


#: Canal vide : le plan doit se generer entierement avec (INV-05).
CANAL_VIDE = CanalReadiness()
