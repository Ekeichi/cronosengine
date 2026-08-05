#!/usr/bin/env python3
"""Demo CRONOS : genere un plan, le valide, puis pilote une journee.

    .venv/bin/python demo.py

Rien ici n'est de la logique metier — tout est dans `cronos/`. Ce fichier montre
seulement dans quel ordre les pieces s'appellent.
"""

from __future__ import annotations

from collections import Counter
from datetime import date

from cronos import (
    CanalReadiness,
    Contexte,
    JournalExecutions,
    Objectif,
    ProfilObjectif,
    Readiness,
    charger_catalogue,
    generer_plan,
    params_defaut,
    piloter_jour,
    valider,
)
from cronos.contexte import Descente, Montee
from cronos.types import Jour, SlotType, SourceProfil, Terrain

DEBUT = date(2026, 3, 2)  # un lundi
COURSE = date(2026, 9, 12)


def contexte_demo() -> Contexte:
    """Un athlete plausible : 7 h/semaine, montagne accessible, 65 km / 3800 m."""
    return Contexte(
        athlete_id="demo-001",
        objectif=Objectif(
            date=COURSE,
            distance_km=65.0,
            d_plus=3800.0,
            technicite=4,
            profil=ProfilObjectif(
                source=SourceProfil.GPX,
                d_moins=3800.0,
                plus_longue_montee=Montee(d_plus=900.0),
                plus_longue_descente=Descente(d_moins=850.0, pente_moyenne_pct=14.0),
                pct_distance_pente_sup_20=0.22,
                temps_estime=600.0,
            ),
        ),
        jours_disponibles=(Jour.MARDI, Jour.MERCREDI, Jour.JEUDI, Jour.SAMEDI, Jour.DIMANCHE),
        duree_max_par_jour={
            Jour.MARDI: 75.0,
            Jour.MERCREDI: 90.0,
            Jour.JEUDI: 75.0,
            Jour.SAMEDI: 240.0,
            Jour.DIMANCHE: 120.0,
        },
        jour_sortie_longue=Jour.SAMEDI,
        terrain_accessible=frozenset(Terrain) - {Terrain.TAPIS},
        anciennete_course=5.0,
        volume_actuel_hebdo=420.0,
    )


def main() -> None:
    params = params_defaut()
    catalogue = charger_catalogue()
    contexte = contexte_demo()

    print(f"catalogue : {len(catalogue)} archetypes (version {catalogue.version})")
    print(f"objectif  : {contexte.objectif.distance_km:.0f} km / "
          f"{contexte.objectif.d_plus:.0f} m D+ le {COURSE}\n")

    # --- L0 -> L1 -> L2 -------------------------------------------------------
    resultat = generer_plan(contexte, catalogue, DEBUT, params=params)
    plan = resultat.plan

    print(f"PLAN — {len(plan.semaines)} semaines, {len(plan.seances)} seances\n")
    entete = f"{'sem':>4} {'phase':<11} {'vol':>5} {'Z1':>5} {'D+':>6}  seances"
    print(entete)
    print("-" * len(entete))
    for semaine in plan.semaines:
        marque = " (decharge)" if semaine.est_decharge else ""
        resume = ", ".join(
            f"{s.archetype_id}:{s.duree:.0f}" for s in semaine.seances
        )
        print(
            f"S{semaine.numero:<3} {semaine.phase.value:<11} {semaine.volume:5.0f} "
            f"{semaine.part_zone_1:5.0%} "
            f"{sum(s.d_plus for s in semaine.seances):6.0f}  {resume}{marque}"
        )

    # --- Validateur (§4) ------------------------------------------------------
    violations = valider(
        plan, contexte=contexte, catalogue=catalogue, params=params
    )
    print(f"\nVALIDATEUR — {len(violations)} violation(s)")
    for violation in violations:
        print(f"  {violation}")

    # --- Fallbacks : l'indicateur de trou de catalogue (§3.3) -----------------
    print(f"\nFALLBACKS — {len(resultat.fallbacks)} / {len(plan.seances)} seances")
    motifs: Counter[str] = Counter()
    for ligne in resultat.fallbacks:
        for morceau in ligne.split("(")[-1].rstrip(")").split(", "):
            motifs[morceau.split("=")[0]] += 1
    for motif, n in motifs.most_common(5):
        print(f"  {motif:<38} {n}")

    # --- Repartition des archetypes ------------------------------------------
    print("\nREPARTITION")
    for slot_type in (SlotType.SORTIE_LONGUE, SlotType.QUALITE, SlotType.DESCENTE):
        choix = Counter(
            s.archetype_id for s in plan.seances if s.slot_type is slot_type
        )
        if choix:
            print(f"  {slot_type.value:<14} {dict(choix.most_common())}")

    # --- L3 : la meme journee, avec et sans readiness -------------------------
    seance = next(s for s in plan.seances if s.est_qualite)
    print(f"\nL3 — {seance.date}, prevu : {seance.archetype_id} {seance.duree:.0f} min")

    for libelle, canal in (
        ("aucune mesure", CanalReadiness({}, params)),
        (
            "fraicheur 2 + courbatures 4",
            CanalReadiness(
                {seance.date: Readiness(date=seance.date, fraicheur=2, courbatures=4)},
                params,
            ),
        ),
        (
            "+ dette de sommeil 200 min",
            CanalReadiness(
                {
                    seance.date: Readiness(
                        date=seance.date,
                        fraicheur=2,
                        courbatures=4,
                        dette_sommeil_3j=200.0,
                    )
                },
                params,
            ),
        ),
    ):
        jour = piloter_jour(
            jour=seance.date,
            plan=plan,
            contexte=contexte,
            catalogue=catalogue,
            journal_executions=JournalExecutions(),
            canal=canal,
            params=params,
        )
        r = jour.resultat
        print(
            f"  {libelle:<28} -> {r.action.name:<10} "
            f"{r.seance.archetype_id} {r.seance.duree:.0f} min "
            f"[{len(r.drapeaux)} drapeau(x)]"
        )

    # --- DecisionEvent (§5) ---------------------------------------------------
    evenement = resultat.journal.pour_seance(seance.seance_prevue_id)[0]
    print(f"\nDECISION EVENT — {evenement.decision_id}")
    print(f"  action    : {evenement.action.value}")
    print(f"  raison    : {evenement.raison}")
    print(f"  choisi    : {evenement.choisi.archetype_id} v{evenement.choisi.version}")
    print("  candidats :")
    for candidat in evenement.candidats:
        termes = " ".join(f"{k[:4]}={v:.2f}" for k, v in candidat.termes.items())
        print(f"    {candidat.id:<24} score={candidat.score:.3f}  {termes}")
    rejets = Counter(r.raison for r in evenement.rejetes_par_filtre)
    print(f"  rejetes   : {len(evenement.rejetes_par_filtre)} — {dict(rejets)}")


if __name__ == "__main__":
    main()
