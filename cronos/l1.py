"""L1 — meso (spec §2).

HORS PERIMETRE V0 (§7) : "L1 -> rapport de fin de bloc lu manuellement avant
relance de la generation." Ce module fournit donc :

- `bilan_bloc` : le rapport que l'humain lit ;
- `emettre_budgets` : la traduction MECANIQUE d'une decision humaine
  (progresse / repete / regresse) en budgets ;
- `placer_slots` : le dosage des slots, qui est bien un droit de L1 (§2).

Il ne prend AUCUNE decision automatique. `DecisionBloc` est un parametre d'entree,
pas une sortie calculee : c'est la difference entre "hors perimetre" et "dette
d'architecture".

Droits de lecture (§2) : L1 lit `contexte` et `etat`, et de `readiness`
uniquement les agregats d'escalade — jamais les mesures (INV-02).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations
from enum import Enum

from .catalogue import Catalogue
from .contexte import Contexte
from .etat import Etat
from .l0 import SemaineMacro
from .l3 import Escalade
from .params import Params, params_defaut
from .plan import Budgets, Slot
from .types import Jour, Phase, SlotType, Terrain


class DecisionBloc(str, Enum):
    """§2 : "Prend UNE SEULE decision : le bloc suivant progresse, se repete,
    ou regresse." """

    PROGRESSE = "progresse"
    REPETE = "repete"
    REGRESSE = "regresse"


@dataclass(frozen=True)
class BilanBloc:
    """Le rapport de fin de bloc, lu manuellement en V0 (§7).

    Contient exactement ce que §2 dit que L1 lit : charge realisee vs planifiee,
    adherence, tendance srpe, et rien de `readiness` sauf les agregats d'escalade.
    """

    athlete_id: str
    numero_bloc: int
    duree_planifiee: float
    duree_realisee: float
    adherence: float
    srpe_ratio_7j: float
    ctl: float
    tsb: float
    escalades: tuple[Escalade, ...] = ()

    @property
    def taux_de_charge(self) -> float:
        if self.duree_planifiee <= 0:
            return 0.0
        return self.duree_realisee / self.duree_planifiee

    def texte(self) -> str:
        lignes = [
            f"Bilan bloc {self.numero_bloc} — {self.athlete_id}",
            f"  charge realisee / planifiee : {self.duree_realisee:.0f} / "
            f"{self.duree_planifiee:.0f} min ({self.taux_de_charge:.0%})",
            f"  adherence                   : {self.adherence:.0%}",
            f"  srpe_ratio_7j               : {self.srpe_ratio_7j:.2f}",
            f"  ctl / tsb                   : {self.ctl:.1f} / {self.tsb:.1f}",
        ]
        if self.escalades:
            lignes.append("  escalades en attente :")
            lignes += [
                f"    - {e.declencheur} -> {e.action_proposee} ({e.detail})"
                for e in self.escalades
            ]
        lignes.append("  DECISION ATTENDUE : progresse | repete | regresse")
        return "\n".join(lignes)


def bilan_bloc(
    athlete_id: str,
    numero_bloc: int,
    duree_planifiee: float,
    duree_realisee: float,
    etat: Etat,
    escalades: tuple[Escalade, ...] = (),
) -> BilanBloc:
    return BilanBloc(
        athlete_id=athlete_id,
        numero_bloc=numero_bloc,
        duree_planifiee=duree_planifiee,
        duree_realisee=duree_realisee,
        adherence=etat.adherence_14j,
        srpe_ratio_7j=etat.srpe_ratio_7j,
        ctl=etat.ctl,
        tsb=etat.tsb,
        escalades=escalades,
    )


def emettre_budgets(
    semaine: SemaineMacro,
    volume_reference: float,
    decision: DecisionBloc,
    params: Params | None = None,
) -> Budgets:
    """Traduit une decision de bloc en enveloppe hebdomadaire (§3.1).

    `volume_reference` est le volume de la semaine de charge precedente. INV-08 :
    aucun report d'un budget non consomme — la reference est un volume REALISABLE,
    pas un cumul de reliquats.
    """
    params = params or params_defaut()
    phase = semaine.phase.value

    if semaine.est_decharge:
        variation = params.f("budgets_l1.decharge_volume_pct")
    elif semaine.phase is Phase.AFFUTAGE:
        # L'affutage appartient a L0 : aucune decision de bloc ne peut y faire
        # remonter le volume. L1 ne fait qu'appliquer la reduction.
        variation = params.f("budgets_l1.affutage_volume_pct")
    elif decision is DecisionBloc.PROGRESSE:
        variation = params.f("budgets_l1.progression_volume_pct")
    elif decision is DecisionBloc.REGRESSE and semaine.semaine_bloc == 1:
        # Une marche, pas une pente : appliquee chaque semaine, la baisse de 15 %
        # se composait en -40 % sur le bloc.
        variation = params.f("budgets_l1.regression_volume_pct")
    else:
        variation = 0.0

    duree = max(0.0, volume_reference * (1.0 + variation))

    n_qualite_phase = int(params.d("budgets_l1.n_qualite_par_phase")[phase])
    if semaine.est_decharge:
        # Jamais PLUS de qualite qu'une semaine de charge de la meme phase : en
        # base 1 le nominal est de une seance, et la decharge en recevait deux.
        # Une decharge maintient partiellement l'intensite, elle ne l'augmente pas.
        n_qualite = min(params.i("budgets_l1.n_qualite_decharge"), n_qualite_phase)
        ecc = params.i("budgets_l1.ecc_decharge")
    else:
        n_qualite = n_qualite_phase
        ecc = int(params.d("budgets_l1.ecc_par_phase")[phase])

    d_plus_par_min = float(params.d("budgets_l1.d_plus_par_min_par_phase")[phase])
    return Budgets(
        duree_totale=duree,
        n_qualite=n_qualite,
        d_plus=duree * d_plus_par_min,
        ecc=min(ecc, params.i("budgets.ecc_plafond_typique")),
    )


# ---------------------------------------------------------------------------
# Dosage des slots (§2 : L1 decide "les budgets du bloc suivant, dosage des slots")
# ---------------------------------------------------------------------------


def _jours_de_la_semaine(debut: date) -> list[date]:
    return [debut + timedelta(days=i) for i in range(7)]


def _jours_ouverts(
    contexte: Contexte, semaine_debut: date, params: Params
) -> list[date]:
    """Jours disponibles, en garantissant le jour de repos complet de §4.

    La veille, le jour de course et les jours suivants ne sont jamais ouverts : le
    plan s'arrete a la course, il ne la programme pas comme une seance.
    """
    repos = timedelta(days=params.i("placement_slots.jours_repos_avant_course"))
    disponibles = [
        j
        for j in _jours_de_la_semaine(semaine_debut)
        if Jour(j.weekday()) in contexte.jours_disponibles
        and contexte.duree_max_par_jour.get(Jour(j.weekday()), 0.0) > 0
        and j < contexte.objectif.date - repos
    ]
    if contexte.demande_explicite_sans_repos or len(disponibles) < 7:
        return disponibles
    # 7 jours ouverts et pas de demande explicite : on ferme le jour le plus court.
    def cle(j: date) -> tuple[float, int]:
        return (contexte.duree_max_par_jour[Jour(j.weekday())], j.weekday())

    a_fermer = min(disponibles, key=cle)
    return [j for j in disponibles if j != a_fermer]


def placer_slots(
    semaine: SemaineMacro,
    contexte: Contexte,
    budgets: Budgets,
    params: Params | None = None,
    catalogue: Catalogue | None = None,
    plafond_sortie_longue: float | None = None,
    plafond_qualite: int | None = None,
) -> tuple[Slot, ...]:
    """Ouvre les slots de la semaine, du plus contraint au plus souple (§3.2).

    Les `slot_id` portent la DATE de la semaine, pas son rang dans le plan : un
    rang relatif est reattribue a chaque regeneration et fabriquerait des
    identifiants qui entrent en collision avec le plan precedent.

    Le placement previent par construction les regles de §4 qui portent sur les
    DATES : >= 48 h entre deux qualites, >= 72 h entre deux charges excentriques,
    jamais de qualite le lendemain de la sortie longue, un jour de repos complet.
    Une contrainte dure vaut mieux prevenue que constatee.

    Les slots intenses sont dimensionnes sur le BUDGET restant, pas sur la seule
    capacite du jour : sinon une semaine de decharge ouvre un slot de qualite a
    pleine taille et affame les slots faciles jusqu'a les fermer.
    """
    params = params or params_defaut()
    jours = _jours_ouverts(contexte, semaine.debut, params)
    if not jours:
        return ()

    duree_max = contexte.duree_max_par_jour

    def dispo(j: date) -> float:
        return duree_max.get(Jour(j.weekday()), 0.0)

    # §4 : une decharge reduit le VOLUME en maintenant partiellement l'intensite.
    # Les slots intenses y gardent donc une part plus grande d'un budget plus
    # petit : c'est le volume facile qui absorbe la coupe.
    part_intense = params.f(
        "placement_slots.part_qualite_du_reste_decharge"
        if semaine.est_decharge
        else "placement_slots.part_qualite_du_reste"
    )
    plancher_intense = params.f("placement_slots.duree_min_slot_intense")
    ecart_qualite = params.i("placement_slots.jours_min_entre_qualite")
    ecart_ecc = params.i("placement_slots.jours_min_entre_ecc")

    def taille_intense(
        jour: date, reste: float, est_qualite: bool = True
    ) -> float | None:
        """Duree d'un slot contraint, ou None si le budget ne peut pas l'accueillir.

        Un slot trop court ne peut recevoir aucun archetype de qualite : il
        tomberait en fallback sur de l'endurance fondamentale et la semaine
        perdrait son intensite.

        `est_qualite=False` pour le slot de descente : la descente d'habituation
        est a 100 % de zone 1 — c'est de la charge EXCENTRIQUE, pas de
        l'intensite, et §3.1 leur donne deux budgets distincts.
        """
        if reste < plancher_intense:
            return None
        # Plafond en part du budget TOTAL : sur une petite semaine, le plancher
        # de duree ferait d'un seul slot de qualite les deux tiers du volume.
        # Sous le plancher, aucun archetype de qualite ne tient : on n'ouvre pas
        # le slot, et la semaine reste entierement facile — ce qui est le bon
        # dosage pour un athlete a faible volume.
        plafond_budget = budgets.duree_totale * params.f(
            "placement_slots.part_max_intense_du_budget_decharge"
            if semaine.est_decharge
            else "placement_slots.part_max_intense_du_budget"
        )
        taille = min(
            dispo(jour),
            max(reste * part_intense, plancher_intense),
            reste,
            plafond_budget,
        )
        return taille if taille >= plancher_intense else None

    # --- 1. sortie longue : le slot le plus contraint ------------------------
    jour_sl = next(
        (j for j in jours if Jour(j.weekday()) is contexte.jour_sortie_longue), None
    )
    if jour_sl is None:
        jour_sl = max(jours, key=lambda j: (dispo(j), -j.weekday()))
    duree_sl = min(
        dispo(jour_sl),
        budgets.duree_totale * params.f("placement_slots.part_sortie_longue"),
    )
    if plafond_sortie_longue is not None:
        duree_sl = min(duree_sl, plafond_sortie_longue)

    # La semaine de course, c'est la course qui tient lieu de sortie longue. Sa part
    # du budget n'est pas redistribuee : elle est courue le jour J.
    dernier_jour_charge = contexte.objectif.date - timedelta(
        days=params.i("validateur.jours_faciles_avant_course")
    )
    slots_sl: list[Slot] = []
    if jour_sl <= dernier_jour_charge:
        slots_sl.append(
            Slot(
                slot_id=f"{semaine.debut:%Y%m%d}-sl",
                date=jour_sl,
                type=SlotType.SORTIE_LONGUE,
                duree_dispo=duree_sl,
            )
        )
    jours_sl = [s.date for s in slots_sl]
    libres = [j for j in jours if j not in jours_sl]
    reste_apres_sl = max(0.0, budgets.duree_totale - duree_sl)

    interdits = {j for j in libres if j > dernier_jour_charge}
    if params.b("placement_slots.interdire_qualite_lendemain_sl"):
        interdits.update(j + timedelta(days=1) for j in jours_sl)

    def placer_qualite(
        disponibles: list[date], intenses: list[date], reste: float
    ) -> tuple[list[Slot], float]:
        """Choisit l'ENSEMBLE de jours de qualite, pas un jour a la fois.

        Un choix glouton par capacite decroissante prend le creneau le plus large
        et bloque, par la regle des 48 h, tous les autres : sur cinq jours ouvres
        avec la sortie longue le samedi, mercredi seul empeche mardi ET jeudi.
        Le nombre de combinaisons est minuscule (au plus quelques dizaines), donc
        on les enumere et on garde la meilleure : d'abord le nombre de slots,
        ensuite la capacite.
        """
        # §4 : "jamais volume ET intensite en hausse la meme semaine", formulee
        # en NOMBRE de seances (H-05). Le plafond est donc un entier, jamais une
        # reduction de taille : rogner les durees finissait par fermer le dernier
        # slot, la semaine tombait a zero qualite, et cette semaine degeneree
        # devenait la reference de la suivante — un verrou dont le plan ne
        # ressortait plus. Le plancher a 1, pose par `engine._plafond_qualite`,
        # empeche ce verrou.
        # Une seance reste toujours facile : les creneaux contraints sont plafonnes
        # en part du budget, sans elle le solde se perd et le volume s'effondre.
        n_max = max(
            0, min(budgets.n_qualite, contexte.n_seances_max - len(intenses) - 1)
        )
        if plafond_qualite is not None:
            n_max = min(n_max, plafond_qualite)
        candidats = [
            j
            for j in disponibles
            if j not in interdits
            and all(abs((j - a).days) >= ecart_qualite for a in intenses)
        ]
        meilleure: tuple[int, float] | None = None
        retenue: tuple[date, ...] = ()
        for taille_combi in range(min(n_max, len(candidats)), 0, -1):
            for combi in combinations(sorted(candidats), taille_combi):
                if any(
                    abs((a - b).days) < ecart_qualite
                    for a, b in combinations(combi, 2)
                ):
                    continue
                cle = (len(combi), sum(dispo(j) for j in combi))
                if meilleure is None or cle > meilleure:
                    meilleure, retenue = cle, combi
            if retenue:
                break

        poses: list[Slot] = []
        for i, jour in enumerate(retenue):
            taille = taille_intense(jour, reste)
            if taille is None:
                break
            reste -= taille
            poses.append(
                Slot(
                    slot_id=f"{semaine.debut:%Y%m%d}-q{i}",
                    date=jour,
                    type=SlotType.QUALITE,
                    duree_dispo=taille,
                )
            )
        return poses, reste

    # --- 2. descente : slot dedie (§4), conditionne au budget ecc et au terrain
    # Le jour est choisi pour ce qu'il LAISSE, pas pour ce qu'il prend : sur une
    # semaine a cinq jours ouvres, le creneau le plus large peut rendre tout slot
    # de qualite impossible et produire une semaine sans intensite. Une telle
    # semaine fait ensuite echouer "jamais volume ET intensite" la semaine
    # suivante — et une semaine sans intensite ne se rattrape pas.
    slot_descente: Slot | None = None
    qualites, reste = placer_qualite(libres, jours_sl, reste_apres_sl)

    # Le budget requis est celui du MOINS CHER des archetypes de descente du
    # catalogue, pas "eleve" en dur : exiger 4 points fermait le slot dans toutes
    # les semaines de decharge, alors qu'une descente d'habituation en coute 2.
    # Un trou de descente tous les quatre blocs faisait echouer R11.
    cout_descente_min = _cout_descente_minimal(catalogue, params)
    # Jamais de descente en decharge : c'est le stimulus le plus traumatisant, et
    # sur un budget excentrique reduit il ne laisse plus de quoi financer la
    # seance de qualite — la semaine tombe a zero intensite, ce que §4 interdit.
    # R11 en tient compte : sa fenetre couvre un bloc entier.
    ouvre_descente = (
        Terrain.DESCENTE_LONGUE in contexte.terrain_accessible
        and cout_descente_min is not None
        and budgets.ecc >= cout_descente_min
        and semaine.phase is not Phase.AFFUTAGE
        and not semaine.est_decharge
    )
    if ouvre_descente:
        meilleur = None
        for jour in libres:
            if any(abs((jour - j).days) < ecart_ecc for j in jours_sl):
                continue
            taille = taille_intense(jour, reste_apres_sl)
            if taille is None:
                continue
            restants = [j for j in libres if j != jour]
            avec, reste_avec = placer_qualite(
                restants, [*jours_sl, jour], reste_apres_sl - taille
            )
            # Aucune qualite possible avec cette descente : ce jour est refuse.
            if not avec and budgets.n_qualite > 0:
                continue
            cle = (len(avec), dispo(jour), -jour.weekday())
            if meilleur is None or cle > meilleur[0]:
                meilleur = (
                    cle,
                    Slot(
                        slot_id=f"{semaine.debut:%Y%m%d}-desc",
                        date=jour,
                        type=SlotType.DESCENTE,
                        duree_dispo=taille,
                    ),
                    avec,
                    reste_avec,
                )
        if meilleur is not None:
            _, slot_descente, qualites, reste = meilleur

    slots: list[Slot] = [*slots_sl, *qualites]
    if slot_descente is not None:
        slots.append(slot_descente)
    occupes = {s.date for s in slots}

    # --- 3. facile : variable d'ajustement (§3.2) ----------------------------
    restants = sorted(j for j in libres if j not in occupes)
    duree_plancher = params.f("placement_slots.duree_min_slot_facile")
    reste = max(0.0, reste)
    # Un slot plus court que le plus court archetype ne peut rien recevoir :
    # l'ouvrir garantit un fallback. Mais fermer TOUS les jours des que la part
    # par jour passe sous le plancher laisserait une semaine de decharge tres
    # en dessous de son enveloppe. On ouvre donc MOINS de slots, plus longs :
    # le budget se depense, et chaque seance reste realisable.
    n_ouvrables = min(
        len(restants), int(reste // duree_plancher), contexte.n_seances_max - len(slots)
    )
    if n_ouvrables > 0:
        # On garde les jours les plus capacitaires, puis on retrie par date.
        choisis = sorted(
            sorted(restants, key=lambda j: (-dispo(j), j.weekday()))[:n_ouvrables]
        )
        part = reste / n_ouvrables
        plafond_course = params.f("placement_slots.duree_max_facile_avant_course")
        for i, jour in enumerate(choisis):
            plafond = plafond_course if jour > dernier_jour_charge else dispo(jour)
            slots.append(
                Slot(
                    slot_id=f"{semaine.debut:%Y%m%d}-f{i}",
                    date=jour,
                    type=SlotType.FACILE,
                    duree_dispo=min(dispo(jour), part, plafond),
                )
            )

    return _normaliser_sortie_longue(slots, catalogue, params)


def _cout_descente_minimal(
    catalogue: Catalogue | None, params: Params
) -> int | None:
    """Cout excentrique du moins cher des archetypes de slot descente."""
    if catalogue is None:
        return params.d("budgets.cout_ecc")["eleve"]
    table = params.d("budgets.cout_ecc")
    couts = [
        a.cout_ecc_points(table)
        for a in catalogue
        if SlotType.DESCENTE in a.slots_compatibles
    ]
    return min(couts) if couts else None


def _capacite_realisable(slot: Slot, catalogue: Catalogue | None) -> float:
    """Duree que ce slot peut REELLEMENT porter.

    Une seance ne remplit pas forcement son slot : `recup_active` plafonne a
    45 min, meme dans un creneau de 70. Sans cette correction, le volume estime
    de la semaine est surevalue et la part de la sortie longue derape.
    """
    if catalogue is None:
        return slot.duree_dispo
    durees = [
        min(slot.duree_dispo, a.duree_max)
        for a in catalogue
        if slot.type in a.slots_compatibles and a.duree_min <= slot.duree_dispo
    ]
    return max(durees) if durees else slot.duree_dispo


def _normaliser_sortie_longue(
    slots: list[Slot], catalogue: Catalogue | None, params: Params
) -> tuple[Slot, ...]:
    """Ramene la sortie longue sous le plafond de §4.

    Elle est dimensionnee sur le BUDGET, mais la regle porte sur le volume
    REELLEMENT realise. On la borne donc contre la capacite realisable des autres
    slots — prevenir la violation plutot que la laisser constater a la fin.
    """
    part_max = params.f("validateur.sortie_longue_max_pct_volume")
    longues = [s for s in slots if s.type is SlotType.SORTIE_LONGUE]
    if not longues:
        return tuple(sorted(slots, key=lambda s: (s.date, s.slot_id)))

    sl = longues[0]
    autres = sum(
        _capacite_realisable(s, catalogue) for s in slots if s is not sl
    )
    plafond = part_max * autres / (1.0 - part_max)
    if sl.duree_dispo <= plafond:
        return tuple(sorted(slots, key=lambda s: (s.date, s.slot_id)))

    ajustes = [
        Slot(
            slot_id=s.slot_id, date=s.date, type=s.type,
            duree_dispo=min(s.duree_dispo, plafond),
        )
        if s is sl
        else s
        for s in slots
    ]
    return tuple(sorted(ajustes, key=lambda s: (s.date, s.slot_id)))
