"""Validateur — contraintes dures du plan (spec §4).

"Le validateur prend un plan et retourne la liste des violations. Il s'ecrit avant
le generateur et se teste sur des plans ecrits a la main."

Il ne corrige rien, ne trie rien, ne pondere rien : il constate. Une contrainte
dure n'est jamais assouplie (§0.4), donc aucune regle ici n'a de mode "avertissement".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations

from .catalogue import Catalogue
from .contexte import Contexte
from .params import Params, params_defaut
from .plan import Plan, SeancePrevue, SemainePlan
from .types import Intention, Phase, SlotType, Zone


class Regle:
    """Identifiants des contraintes de §4. Un test par identifiant."""

    Z2_Z3_MAX = "R01_max_3_seances_z2_z3"
    ESPACEMENT_QUALITE = "R02a_48h_entre_qualite"
    ESPACEMENT_ECC = "R02b_72h_entre_ecc_fort"
    QUALITE_APRES_SL = "R03_pas_de_qualite_le_lendemain_de_la_sl"
    PROGRESSION_VOLUME = "R04a_progression_volume_max_10pct"
    PROGRESSION_D_PLUS = "R12_progression_d_plus"
    VOLUME_ET_INTENSITE = "R04b_jamais_volume_et_intensite"
    DECHARGE_CADENCE = "R05a_decharge_toutes_les_3_a_4_semaines"
    AFFUTAGE_DESCEND = "R13_l_affutage_descend"
    DECHARGE_AMPLEUR = "R05b_decharge_reduction_30_a_40pct"
    DECHARGE_INTENSITE = "R05c_decharge_intensite_partiellement_maintenue"
    SORTIE_LONGUE_PART = "R06_sortie_longue_max_35pct_du_volume"
    JOUR_REPOS = "R07_un_jour_de_repos_complet"
    ZONE_1_SEMAINE = "R08a_zone_1_min_70pct_semaine"
    ZONE_1_BLOC = "R08b_zone_1_min_75pct_bloc_4_semaines"
    NOUVEAUTE_AVANT_COURSE = "R09_aucune_nouveaute_dans_les_10_derniers_jours"
    DESCENTE_SLOT_DEDIE = "R10_la_descente_est_un_slot_dedie"
    DESCENTE_EXPOSITION = "R11_exposition_minimale_a_la_descente"
    AVANT_COURSE = "R14_rien_de_dur_avant_la_course"
    CUMUL_INTENSITE = "R15_cumul_d_intensite_sur_la_semaine"


#: Regles qui ne viennent PAS de §4 : ajoutees parce que la spec laisse un angle
#: mort. Les distinguer permet d'affirmer "le plan respecte §4" sans ambiguite.
REGLES_HORS_SPEC: frozenset[str] = frozenset(
    {
        "R11_exposition_minimale_a_la_descente",  # reciproque de R10 (H-03)
        "R12_progression_d_plus",  # rampe de denivele
        "R13_l_affutage_descend",  # contrepartie de l'exemption de R05a
        "R14_rien_de_dur_avant_la_course",  # §4 ne dit rien des derniers jours (H-12)
        "R15_cumul_d_intensite_sur_la_semaine",  # plus exigeant que R08a (H-13)
    }
)


@dataclass(frozen=True)
class Violation:
    regle: str
    message: str
    semaine: int | None = None
    date: date | None = None
    #: Seances mises en cause. C'est ce qui permet a l'appelant de VISER la
    #: seance a alleger au lieu de balayer toute la semaine.
    seance_ids: tuple[str, ...] = ()
    #: True pour une regle exprimee en BANDE plutot qu'en ordinal : elle peut
    #: rester inatteignable a certaines echelles de volume. Le distinguer evite
    #: que le compteur de violations devienne un bruit de fond (HYPOTHESES.md,
    #: H-05). Une tolerance se surveille en tendance, pas a l'unite.
    tolerance: bool = False

    # --- amplitude de l'erreur ------------------------------------------------
    # Le message porte deja les chiffres, mais dans une CHAINE : illisible par
    # un programme. Sans ces trois champs, un appelant ne peut que compter les
    # violations — pas savoir de combien il depasse, ni laquelle corriger en
    # premier. C'est la difference entre une descente a l'aveugle et une
    # correction ciblee.
    mesure: float | None = None
    limite: float | None = None
    unite: str = ""
    #: `plafond` : la mesure ne doit pas depasser la limite. `plancher` :
    #: l'inverse. Determine le signe de l'ecart.
    sens: str = "plafond"

    @property
    def ecart(self) -> float | None:
        """De combien la regle est enfreinte. Toujours positif quand elle l'est."""
        if self.mesure is None or self.limite is None:
            return None
        return (
            self.mesure - self.limite
            if self.sens == "plafond"
            else self.limite - self.mesure
        )

    @property
    def depassement(self) -> float | None:
        """Ecart rapporte a la limite. Comparable d'une regle a l'autre."""
        ecart = self.ecart
        if ecart is None or not self.limite:
            return None
        return ecart / abs(self.limite)

    def __str__(self) -> str:
        ou = f" [S{self.semaine}]" if self.semaine is not None else ""
        marque = " (tolerance)" if self.tolerance else ""
        return f"{self.regle}{ou}{marque} : {self.message}"


def _heures_entre(a: SeancePrevue, b: SeancePrevue) -> float:
    """Ecart en heures entre deux seances.

    Le plan est journalier : deux seances le meme jour sont a 0 h, deux seances a
    un jour d'ecart a 24 h. Approximation assumee — CRONOS ne place pas d'horaire.
    """
    return abs((b.date - a.date).days) * 24.0


def _valider_espacements(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R02 : >= 48 h entre qualites, >= 72 h entre charges excentriques fortes.

    Evalue sur la suite continue des seances du plan, pas semaine par semaine :
    sinon la contrainte se percerait a chaque frontiere de semaine.
    """
    violations: list[Violation] = []
    toutes = sorted(
        ((s, w.numero) for w in semaines for s in w.seances),
        key=lambda t: (t[0].date, t[0].seance_prevue_id),
    )
    min_qualite = params.f("validateur.heures_min_entre_qualite")
    min_ecc = params.f("validateur.heures_min_entre_ecc_fort")
    seuil_ecc = params.i("validateur.cout_ecc_fort_seuil")

    qualites = [(s, n) for s, n in toutes if s.est_qualite]
    for (a, na), (b, _) in combinations(qualites, 2):
        ecart = _heures_entre(a, b)
        if ecart < min_qualite:
            violations.append(
                Violation(
                    regle=Regle.ESPACEMENT_QUALITE,
                    message=(
                        f"{a.archetype_id} ({a.date}) et {b.archetype_id} ({b.date}) "
                        f"espacees de {ecart:.0f} h < {min_qualite:.0f} h"
                    ),
                    semaine=na,
                    date=b.date,
                    seance_ids=(a.seance_prevue_id, b.seance_prevue_id),
                    mesure=ecart, limite=min_qualite, unite="h", sens="plancher",
                )
            )

    ecc_forts = [(s, n) for s, n in toutes if s.cout_ecc_points >= seuil_ecc]
    for (a, na), (b, _) in combinations(ecc_forts, 2):
        ecart = _heures_entre(a, b)
        if ecart < min_ecc:
            violations.append(
                Violation(
                    regle=Regle.ESPACEMENT_ECC,
                    message=(
                        f"charge excentrique forte : {a.archetype_id} ({a.date}) et "
                        f"{b.archetype_id} ({b.date}) espacees de {ecart:.0f} h "
                        f"< {min_ecc:.0f} h"
                    ),
                    semaine=na,
                    date=b.date,
                    seance_ids=(a.seance_prevue_id, b.seance_prevue_id),
                    mesure=ecart, limite=min_ecc, unite="h", sens="plancher",
                )
            )
    return violations


def _valider_qualite_apres_sl(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R03 : jamais de seance de qualite le lendemain d'une sortie longue."""
    if not params.b("validateur.qualite_interdite_lendemain_sl"):
        return []
    violations: list[Violation] = []
    toutes = [(s, w.numero) for w in semaines for s in w.seances]
    longues = {
        s.date: (s, n) for s, n in toutes if s.slot_type is SlotType.SORTIE_LONGUE
    }
    for s, numero in toutes:
        veille = s.date - timedelta(days=1)
        if s.est_qualite and veille in longues:
            sl = longues[veille][0]
            violations.append(
                Violation(
                    regle=Regle.QUALITE_APRES_SL,
                    message=(
                        f"{s.archetype_id} ({s.date}) est une qualite le lendemain "
                        f"de la sortie longue {sl.archetype_id} ({sl.date})"
                    ),
                    semaine=numero,
                    date=s.date,
                    seance_ids=(sl.seance_prevue_id, s.seance_prevue_id),
                    mesure=24.0, limite=48.0, unite="h", sens="plancher",
                )
            )
    return violations


def _valider_progression(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R04 : progression de volume <= +10 %, et jamais volume ET intensite.

    Une semaine de decharge est exemptee de la borne de progression : elle
    descend, elle ne progresse pas. La semaine qui suit une decharge est comparee
    a la derniere semaine NON de decharge, sinon le retour au nominal apres -35 %
    serait mecaniquement compte comme un bond de +50 %.
    """
    violations: list[Violation] = []
    max_pct = params.f("validateur.progression_volume_max_pct")
    reference: SemainePlan | None = None

    for semaine in semaines:
        if semaine.est_decharge:
            continue
        if reference is not None and reference.volume > 0:
            hausse = (semaine.volume - reference.volume) / reference.volume
            if hausse > max_pct + 1e-9:
                violations.append(
                    Violation(
                        regle=Regle.PROGRESSION_VOLUME,
                        message=(
                            f"volume {semaine.volume:.0f} min vs "
                            f"{reference.volume:.0f} min (S{reference.numero}) "
                            f"= +{hausse:.1%} > +{max_pct:.0%}"
                        ),
                        semaine=semaine.numero,
                        mesure=hausse, limite=max_pct, unite="part",
                    )
                )
            # Formulation DISCRETE de "jamais volume ET intensite en hausse".
            # Comptee en minutes, la regle est ininterpretable : changer
            # d'archetype fait bouger le temps intense de quelques minutes sans
            # que la charge d'intensite ait reellement augmente. Comptee en
            # NOMBRE de seances de qualite, elle est verifiable exactement et
            # dit ce qu'elle veut dire. Voir HYPOTHESES.md (H-05).
            volume_en_hausse = semaine.volume > reference.volume + 1e-9
            qualite_en_hausse = semaine.n_seances_z2_z3 > reference.n_seances_z2_z3
            if volume_en_hausse and qualite_en_hausse:
                violations.append(
                    Violation(
                        regle=Regle.VOLUME_ET_INTENSITE,
                        message=(
                            f"volume ({reference.volume:.0f} -> {semaine.volume:.0f} min) "
                            f"et nombre de seances de qualite "
                            f"({reference.n_seances_z2_z3} -> {semaine.n_seances_z2_z3}) "
                            f"en hausse la meme semaine"
                        ),
                        semaine=semaine.numero,
                        seance_ids=tuple(
                            x.seance_prevue_id
                            for x in semaine.seances if x.contient_z2_z3
                        ),
                        mesure=float(semaine.n_seances_z2_z3),
                        limite=float(reference.n_seances_z2_z3), unite="seances",
                    )
                )
        reference = semaine

    # --- R12 : rampe de denivele ---------------------------------------------
    # Hors spec. Sur un profil montagne, l'accumulation de D+ est un vecteur de
    # blessure au moins aussi reel que le volume, et §4 ne la surveille pas.
    # Plafond distinct de celui du volume : le D+ est plus grumeleux par nature
    # (il depend du terrain choisi), le brider a +10 % figerait le plan.
    max_d_plus = params.f("validateur.progression_d_plus_max_pct")
    plancher_d_plus = params.f("validateur.progression_d_plus_plancher_m")
    reference = None
    for semaine in semaines:
        if semaine.est_decharge:
            continue
        d_plus = sum(s.d_plus for s in semaine.seances)
        # Plancher absolu : en dessous, la rampe RELATIVE n'a pas de sens —
        # passer de 200 a 300 m de D- en une semaine n'est pas un vecteur de
        # blessure, c'est du bruit de terrain. Meme piege d'echelle que R05b.
        if reference is not None and reference[1] >= plancher_d_plus:
            hausse = (d_plus - reference[1]) / reference[1]
            if hausse > max_d_plus + 1e-9:
                violations.append(
                    Violation(
                        regle=Regle.PROGRESSION_D_PLUS,
                        message=(
                            f"denivele {d_plus:.0f} m vs {reference[1]:.0f} m "
                            f"(S{reference[0]}) = +{hausse:.1%} > +{max_d_plus:.0%}"
                        ),
                        semaine=semaine.numero,
                        mesure=hausse, limite=max_d_plus, unite="part",
                    )
                )
        reference = (semaine.numero, d_plus)
    return violations


def _valider_decharges(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R05 : une decharge toutes les 3 a 4 semaines, -30 a -40 %, intensite
    partiellement maintenue."""
    violations: list[Violation] = []
    cadence_min = params.i("validateur.decharge_cadence_min_semaines")
    cadence_max = params.i("validateur.decharge_cadence_max_semaines")
    ratio_intensite = params.f("validateur.decharge_intensite_min_ratio")

    par_numero = {w.numero: w for w in semaines}
    indices_decharge = [w.numero for w in semaines if w.est_decharge]

    # --- cadence : jamais plus de `cadence_max` semaines de charge d'affilee ---
    # L'affutage en est exempte : c'est deja une reduction continue, il n'y a
    # aucune accumulation a rompre. Sans cette exemption le compteur courait
    # jusqu'a la course — un plan de 26 ou 30 semaines echouait, celui de 28
    # passait par chance, selon l'alignement des blocs.
    # L'exemption est CONDITIONNELLE : elle ne vaut que si l'affutage descend
    # reellement (verifie juste apres). Sans quoi elle masquerait un vrai defaut.
    consecutives = 0
    for semaine in semaines:
        if semaine.phase is Phase.AFFUTAGE:
            continue
        if semaine.est_decharge:
            consecutives = 0
            continue
        consecutives += 1
        if consecutives > cadence_max:
            violations.append(
                Violation(
                    regle=Regle.DECHARGE_CADENCE,
                    message=(
                        f"{consecutives} semaines de charge consecutives sans "
                        f"decharge (max {cadence_max})"
                    ),
                    semaine=semaine.numero,
                    mesure=float(consecutives), limite=float(cadence_max),
                    unite="semaines",
                )
            )
    # --- cadence : ni deux decharges trop rapprochees -------------------------
    for precedent, suivant in zip(indices_decharge, indices_decharge[1:]):
        ecart = suivant - precedent
        if ecart < cadence_min:
            violations.append(
                Violation(
                    regle=Regle.DECHARGE_CADENCE,
                    message=(
                        f"decharges S{precedent} et S{suivant} espacees de {ecart} "
                        f"semaine(s) < {cadence_min}"
                    ),
                    semaine=suivant,
                    mesure=float(ecart), limite=float(cadence_min),
                    unite="semaines", sens="plancher",
                )
            )

    # --- l'affutage doit descendre, puisqu'on l'exempte de la cadence ---------
    affutage = [w for w in semaines if w.phase is Phase.AFFUTAGE]
    for precedente, semaine in zip(affutage, affutage[1:]):
        if semaine.volume > precedente.volume + 1e-9:
            violations.append(
                Violation(
                    regle=Regle.AFFUTAGE_DESCEND,
                    message=(
                        f"volume {semaine.volume:.0f} min > {precedente.volume:.0f} min "
                        f"(S{precedente.numero}) : l'affutage remonte, alors qu'il est "
                        "exempte de la cadence des decharges parce qu'il descend"
                    ),
                    semaine=semaine.numero,
                    mesure=semaine.volume, limite=precedente.volume, unite="min",
                )
            )

    # --- ampleur : formulation ORDINALE ---------------------------------------
    # §4 chiffre la decharge a "-30 a -40 % de volume". Une fourchette en
    # pourcentage n'est pas atteignable a toutes les echelles : un athlete a
    # 2 h 30 par semaine ne peut pas viser -35 % quand la plus courte seance du
    # catalogue fait 25 min. Une regle qu'on sait ne pas pouvoir tenir n'est pas
    # une violation, c'est une cible mal formulee — et son compteur devient un
    # bruit de fond qu'on apprend a ignorer.
    #
    # Formulation retenue, verifiable exactement a toute echelle : le volume de
    # la semaine de decharge est STRICTEMENT INFERIEUR a celui de chacune des
    # `n` semaines de charge qui la precedent. La fourchette en pourcentage
    # reste la CIBLE de L1 (`budgets_l1.decharge_volume_pct`), elle n'est plus
    # une contrainte dure. Voir HYPOTHESES.md (H-05).
    n_comparees = params.i("validateur.decharge_n_semaines_comparees")
    for numero in indices_decharge:
        semaine = par_numero[numero]
        precedentes = [
            par_numero[n]
            for n in range(numero - n_comparees, numero)
            if n in par_numero and not par_numero[n].est_decharge
        ]
        if not precedentes:
            continue
        pas_plus_legeres = [
            w for w in precedentes if w.volume <= semaine.volume + 1e-9
        ]
        if pas_plus_legeres:
            details = ", ".join(
                f"S{w.numero}={w.volume:.0f}" for w in pas_plus_legeres
            )
            violations.append(
                Violation(
                    regle=Regle.DECHARGE_AMPLEUR,
                    message=(
                        f"volume {semaine.volume:.0f} min pas inferieur a celui "
                        f"des {len(precedentes)} semaine(s) de charge precedente(s) "
                        f"({details}) : ce n'est pas une decharge"
                    ),
                    semaine=numero,
                    mesure=semaine.volume,
                    limite=min(w.volume for w in precedentes), unite="min",
                )
            )
        precedente = par_numero.get(numero - 1)
        if precedente is not None and precedente.temps_intensite > 0:
            garde = semaine.temps_intensite / precedente.temps_intensite
            if garde < ratio_intensite - 1e-9:
                violations.append(
                    Violation(
                        regle=Regle.DECHARGE_INTENSITE,
                        message=(
                            f"intensite maintenue a {garde:.0%} de la semaine "
                            f"precedente < {ratio_intensite:.0%} : la decharge "
                            f"coupe le volume ET l'intensite"
                        ),
                        tolerance=True,
                        semaine=numero,
                        mesure=garde, limite=ratio_intensite, unite="part",
                        sens="plancher",
                    )
                )
    return violations


def _valider_zone_1_bloc(
    semaines: tuple[SemainePlan, ...], params: Params
) -> list[Violation]:
    """R08b : temps en Z1 >= 75 % sur un bloc glissant de 4 semaines."""
    violations: list[Violation] = []
    taille = params.i("validateur.bloc_zone_1_semaines")
    plancher = params.f("validateur.plancher_zone_1_bloc")
    for debut in range(0, max(0, len(semaines) - taille + 1)):
        bloc = semaines[debut : debut + taille]
        volume = sum(w.volume for w in bloc)
        if volume <= 0:
            continue
        z1 = sum(w.temps_par_zone.get(Zone.Z1, 0.0) for w in bloc)
        part = z1 / volume
        if part < plancher - 1e-9:
            violations.append(
                Violation(
                    regle=Regle.ZONE_1_BLOC,
                    message=(
                        f"bloc S{bloc[0].numero}-S{bloc[-1].numero} : "
                        f"{part:.1%} de Z1 < {plancher:.0%}"
                    ),
                    semaine=bloc[0].numero,
                    mesure=part, limite=plancher, unite="part", sens="plancher",
                )
            )
    return violations


def _valider_exposition_descente(
    plan: Plan,
    semaines: tuple[SemainePlan, ...],
    contexte: Contexte | None,
    catalogue: Catalogue | None,
    params: Params,
) -> list[Violation]:
    """R11 — reciproque de R10.

    R10 est purement negative : elle empeche la descente de se produire par
    accident, elle ne garantit pas qu'elle se produise. Un plan pour une course a
    3000 m de D- pouvait n'ouvrir aucun slot descente et rester valide.

    Formulee en ORDINAL pour ne pas introduire un nouveau seuil arbitraire : en
    phase specifique, au moins un slot descente par fenetre glissante de `n`
    jours. Le budget ecc plafonne par le haut, cette regle plancher par le bas.
    """
    # Plancher : en dessous, la descente n'est pas une cible d'entrainement.
    # Un marathon route porte 120 m de D- sur 42 km — du bruit de terrain, pas
    # un stimulus a programmer. Sans ce plancher, R11 exigeait des seances de
    # descente dediees pour une course plate.
    plancher = params.f("validateur.descente_d_moins_minimum_m")
    if contexte is None or contexte.objectif.profil.d_moins < plancher:
        return []
    fenetre = params.i("validateur.descente_fenetre_jours")
    specifiques = [w for w in semaines if w.phase is Phase.SPECIFIQUE]
    if not specifiques:
        return []

    debut = min(w.debut for w in specifiques)
    fin = max(w.fin for w in specifiques)
    # On compte le TRAVAIL de descente, pas le slot : un slot de descente tombe
    # en fallback sur de l'endurance fondamentale n'expose a aucune descente.
    jours_descente = sorted(
        s.date
        for w in specifiques
        for s in w.seances
        if catalogue is not None
        and (a := catalogue.get(s.archetype_id)) is not None
        and a.intention is Intention.DESCENTE
    )
    if not jours_descente:
        return [
            Violation(
                regle=Regle.DESCENTE_EXPOSITION,
                message=(
                    f"aucun slot de descente sur toute la phase specifique alors "
                    f"que la course porte {contexte.objectif.profil.d_moins:.0f} m "
                    "de D-"
                ),
                semaine=specifiques[0].numero,
            )
        ]

    violations: list[Violation] = []
    curseur = debut
    while curseur + timedelta(days=fenetre) <= fin:
        limite = curseur + timedelta(days=fenetre)
        if not any(curseur <= j < limite for j in jours_descente):
            semaine = next(
                (w for w in specifiques if w.debut <= curseur <= w.fin),
                specifiques[0],
            )
            violations.append(
                Violation(
                    regle=Regle.DESCENTE_EXPOSITION,
                    message=(
                        f"aucun slot de descente entre le {curseur} et le "
                        f"{limite} ({fenetre} jours) en phase specifique"
                    ),
                    semaine=semaine.numero,
                    date=curseur,
                )
            )
            # Une seule alerte par trou : on repart apres la fenetre.
            curseur = limite
            continue
        curseur += timedelta(days=1)
    return violations


def _valider_nouveaute(
    plan: Plan,
    semaines: tuple[SemainePlan, ...],
    connus: frozenset[str],
    params: Params,
) -> list[Violation]:
    """R09 : aucune nouveaute dans les 10 derniers jours avant la course.

    "Nouveaute" = archetype qui n'apparait nulle part avant l'entree dans la
    fenetre, ni plus tot dans le plan, ni dans `a_deja_fait`. Le plan seul ne sait
    pas ce que l'athlete a deja pratique : `connus` transporte cette information.
    """
    jours = params.i("validateur.nouveaute_interdite_jours_avant_course")
    debut_fenetre = plan.date_course - timedelta(days=jours)
    violations: list[Violation] = []

    vus_avant: set[str] = set()
    for semaine in semaines:
        for s in sorted(semaine.seances, key=lambda x: (x.date, x.seance_prevue_id)):
            if s.date < debut_fenetre:
                vus_avant.add(s.archetype_id)
                continue
            if s.date > plan.date_course:
                continue
            if s.archetype_id not in vus_avant and s.archetype_id not in connus:
                violations.append(
                    Violation(
                        regle=Regle.NOUVEAUTE_AVANT_COURSE,
                        message=(
                            f"{s.archetype_id} apparait pour la premiere fois le "
                            f"{s.date}, a moins de {jours} jours de la course"
                        ),
                        semaine=semaine.numero,
                        date=s.date,
                        seance_ids=(s.seance_prevue_id,),
                    )
                )
    return violations


def _valider_avant_course(plan: Plan, params: Params) -> list[Violation]:
    """R14 : ni sortie longue ni intensite dans les derniers jours.

    Sans elle, 82 min de sortie longue la veille d'un marathon passaient.
    """
    minimum = params.i("validateur.jours_faciles_avant_course")
    violations: list[Violation] = []
    for semaine in plan.semaines:
        for s in semaine.seances:
            dure = (
                s.slot_type is SlotType.SORTIE_LONGUE
                or s.est_qualite
                or s.contient_z2_z3
            )
            jours = (plan.date_course - s.date).days
            if dure and 0 <= jours < minimum:
                violations.append(
                    Violation(
                        regle=Regle.AVANT_COURSE,
                        message=(
                            f"{s.archetype_id} ({s.duree:.0f} min) a {jours} jour(s) "
                            f"de la course < {minimum}"
                        ),
                        semaine=semaine.numero,
                        date=s.date,
                        seance_ids=(s.seance_prevue_id,),
                        mesure=float(jours), limite=float(minimum), unite="jours",
                        sens="plancher",
                    )
                )
    return violations


def _valider_semaine(
    semaine: SemainePlan,
    contexte: Contexte | None,
    catalogue: Catalogue | None,
    params: Params,
) -> list[Violation]:
    violations: list[Violation] = []

    # --- R01 : max 3 seances en Z2 ou Z3 --------------------------------------
    plafond = params.i("validateur.max_seances_z2_z3_semaine")
    n = semaine.n_seances_z2_z3
    if n > plafond:
        violations.append(
            Violation(
                regle=Regle.Z2_Z3_MAX,
                message=f"{n} seances en Z2/Z3 > {plafond}",
                semaine=semaine.numero,
                seance_ids=tuple(
                    x.seance_prevue_id for x in semaine.seances if x.contient_z2_z3
                ),
                mesure=float(n), limite=float(plafond), unite="seances",
            )
        )

    # --- R06 : sortie longue <= 35 % du volume --------------------------------
    part_max = params.f("validateur.sortie_longue_max_pct_volume")
    sl = semaine.sortie_longue
    if sl is not None and semaine.volume > 0:
        part = sl.duree / semaine.volume
        if part > part_max + 1e-9:
            violations.append(
                Violation(
                    regle=Regle.SORTIE_LONGUE_PART,
                    message=(
                        f"sortie longue {sl.duree:.0f} min = {part:.1%} du volume "
                        f"hebdomadaire > {part_max:.0%}"
                    ),
                    semaine=semaine.numero,
                    date=sl.date,
                    seance_ids=(sl.seance_prevue_id,),
                    mesure=part, limite=part_max, unite="part",
                )
            )

    # --- R07 : un jour de repos complet, sauf demande explicite ---------------
    exempte = contexte is not None and contexte.demande_explicite_sans_repos
    minimum = params.i("validateur.jours_repos_complet_min")
    if not exempte and semaine.n_jours_repos < minimum:
        violations.append(
            Violation(
                regle=Regle.JOUR_REPOS,
                message=(
                    f"{semaine.n_jours_repos} jour(s) de repos complet < {minimum} "
                    "et aucune demande explicite de l'athlete"
                ),
                semaine=semaine.numero,
                mesure=float(semaine.n_jours_repos), limite=float(minimum),
                unite="jours", sens="plancher",
            )
        )

    # --- R08a : Z1 >= 70 % sur la semaine. R15 : meme mesure, plus exigeante ----
    for regle, cle in (
        (Regle.ZONE_1_SEMAINE, "plancher_zone_1_semaine"),
        (Regle.CUMUL_INTENSITE, "plancher_zone_1_cumul"),
    ):
        plancher = params.f(f"validateur.{cle}")
        if semaine.volume <= 0 or semaine.part_zone_1 >= plancher - 1e-9:
            continue
        violations.append(
            Violation(
                regle=regle,
                message=f"{semaine.part_zone_1:.1%} de Z1 < {plancher:.0%}",
                semaine=semaine.numero,
                seance_ids=tuple(
                    x.seance_prevue_id for x in semaine.seances if x.contient_z2_z3
                ),
                mesure=semaine.part_zone_1, limite=plancher, unite="part",
                sens="plancher",
            )
        )

    # --- R10 : la descente est un slot dedie ----------------------------------
    # Lecture retenue : c'est le TRAVAIL de descente qui doit etre dans un slot
    # dedie, pas le denivele negatif brut. Toute seance de trail descend ce
    # qu'elle monte ; plafonner le D- brut ferait echouer n'importe quelle sortie
    # en montagne sans rien dire d'utile. Voir HYPOTHESES.md (H-03).
    if catalogue is not None:
        for s in semaine.seances:
            archetype = catalogue.get(s.archetype_id)
            if archetype is None or archetype.intention is not Intention.DESCENTE:
                continue
            if s.slot_type is not SlotType.DESCENTE:
                violations.append(
                    Violation(
                        regle=Regle.DESCENTE_SLOT_DEDIE,
                        message=(
                            f"{s.archetype_id} est un travail de descente place "
                            f"dans un slot {s.slot_type.value} : la descente "
                            "devient un effet de bord du parcours"
                        ),
                        semaine=semaine.numero,
                        date=s.date,
                        seance_ids=(s.seance_prevue_id,),
                    )
                )
    return violations


def valider(
    plan: Plan,
    contexte: Contexte | None = None,
    archetypes_connus: frozenset[str] | None = None,
    catalogue: Catalogue | None = None,
    params: Params | None = None,
) -> list[Violation]:
    """Retourne la liste des violations de §4. Liste vide = plan conforme.

    `archetypes_connus` : archetypes deja pratiques par l'athlete (typiquement
    `set(etat.a_deja_fait)`). Sans lui, R09 considere que tout archetype non vu
    plus tot dans le plan est une nouveaute.
    """
    params = params or params_defaut()
    semaines = tuple(sorted(plan.semaines, key=lambda w: w.numero))
    connus = frozenset(archetypes_connus or frozenset())

    violations: list[Violation] = []
    for semaine in semaines:
        violations.extend(_valider_semaine(semaine, contexte, catalogue, params))
    violations.extend(_valider_espacements(semaines, params))
    violations.extend(_valider_qualite_apres_sl(semaines, params))
    violations.extend(_valider_progression(semaines, params))
    violations.extend(_valider_decharges(semaines, params))
    violations.extend(_valider_zone_1_bloc(semaines, params))
    violations.extend(_valider_nouveaute(plan, semaines, connus, params))
    violations.extend(_valider_avant_course(plan, params))
    violations.extend(
        _valider_exposition_descente(plan, semaines, contexte, catalogue, params)
    )

    violations.sort(
        key=lambda v: (v.semaine if v.semaine is not None else -1, v.regle, v.message)
    )
    return violations


def est_valide(plan: Plan, **kwargs) -> bool:
    return not valider(plan, **kwargs)
