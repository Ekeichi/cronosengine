# CRONOS — Spécification du moteur de plan d'entraînement

Tu implémentes CRONOS, le générateur de plans d'entraînement trail de PeakFlow.
Cette spécification est normative : les règles marquées comme invariants sont des
`assert`, pas des préférences. Tout comportement non spécifié doit être signalé,
jamais improvisé.

---

## 0. Principes fondateurs

1. **Le moteur ne rédige jamais une séance, il en sélectionne une dans un catalogue typé et en calcule les paramètres.** Tout générateur libre produira tôt ou tard une séance absurde.
2. **Espace d'actions fini, score, validateur déterministe.** Le validateur s'écrit avant le générateur.
3. **Quatre niveaux de décision. Chacun ne peut modifier que le niveau en dessous.**
4. **Une contrainte dure n'est jamais assouplie**, même si l'ensemble des candidats est vide.
5. **Reproductibilité** : deux exécutions sur le même état produisent le même plan.

---

## 1. Modèle de données

Quatre groupes, distingués par un unique test :
*si j'efface la donnée et que je rejoue l'historique des séances, est-ce que je la retrouve ?*
Oui → état dérivé. Non → observation.

### 1.1 `contexte` — déclaratif, le moteur n'écrit jamais dedans

Disponibilité : `jours_disponibles`, `duree_max_par_jour`, `jour_sortie_longue`,
`seances_max_semaine`.

Environnement : `terrain_accessible`, `d_plus_accessible`, `acces_salle`,
`altitude_residence`.

Profil sportif (démarrage à froid, remplacé par l'état après 8 semaines de données) :
`anciennete_course`, `volume_actuel_hebdo`, `plus_grosse_semaine_12m`,
`plus_longue_sortie_12m`, `d_plus_hebdo_actuel`, `force_reguliere`,
`sports_complementaires`.

Expérience (non dérivable, même avec 5 ans de données) : `courses_marquantes`
(date, distance, D+, temps, ressenti bon/correct/abandon), `experience_descente`,
`experience_nuit`, `experience_chaleur`.

Physique : `date_naissance`, `sexe`, `masse`, `suivi_cycle` (opt-in explicite).

Fragilités : `blessures_en_cours`, `zones_recidivantes`, `contre_indications`,
`sensibilite_descente`.

Intention : `objectif`, `objectifs_secondaires`, `ambition`, `preferences`.

L'objectif porte un profil dérivé du GPX, parsé une fois et mis en cache :

```yaml
objectif:
  date, distance_km, d_plus, technicite, gpx
  profil:
    source: gpx | estime
    d_moins
    plus_longue_montee: {d_plus}
    plus_longue_descente: {d_moins, pente_moyenne_pct}
    pct_distance_pente_sup_20
    temps_estime            # fourni par KAIROS
```

- Aucune politique ne lit le GPX brut, uniquement `profil`.
- `temps_estime` dimensionne le plan, pas `distance_km`.
- Le D+ de la course et le D+ des séances doivent passer par le même calcul de dénivelé.
- Changement de GPX → invalidation du cache + escalade L1.

### 1.2 `execution` — journal des séances réalisées, append-only, immuable

C'est un **input** (la mesure), à ne pas confondre avec la séance prévue qui est un
**output** du moteur (la commande). Le lien entre les deux est `seance_prevue_id`.

```yaml
seance_prevue_id     # null si statut == non_prevue
statut               # faite | faite_modifiee | sautee | non_prevue
duree, d_plus, d_moins, temps_par_zone
rpe                  # 0..10, defaut = rpe attendu de l'archetype
douleur              # {zone, 0..5}
```

- `sautee` crée quand même un enregistrement : une séance manquée est une donnée.
- `non_prevue` compte dans la charge mais n'incrémente pas `a_deja_fait` et n'entre pas dans l'adhérence.
- **Aucune politique ne lit `execution` directement.** Tout passe par l'état.

### 1.3 `etat` — dérivé des exécutions, recalculable à tout moment

```
ctl               ewma_42j(charge)
atl               ewma_7j(charge)
tsb               ctl - atl
volume_7j         somme(duree, 7j)
temps_zone_7j     somme(temps_par_zone, 7j)        # quantification en TEMPS
charge_ecc_7j     somme(cout_ecc_archetype, 7j)
jours_depuis_ecc  delta(derniere seance a cout_ecc eleve)
a_deja_fait       map[archetype_id, {n, derniere_date}]   # statut "faite" uniquement
srpe_ratio        mediane(rpe_reel / rpe_attendu, 2 dernieres seances)
srpe_ratio_7j     mediane(rpe_reel / rpe_attendu, 7j)
```

Chaque champ déclare sa dérivation. Un champ sans dérivation explicite est une
observation déguisée et n'a rien à faire ici. En particulier : **pas de
`rpe_derniere_seance`** — un RPE isolé n'est pas interprétable, seul le rapport au
coût attendu porte de l'information.

### 1.4 `readiness` — observée, bruitée, optionnelle

```yaml
si_absente: maintenir     # jamais "degrader par prudence"

mesures:
  hrv:         ln_rmssd, moyenne_7j comparee a baseline_60j
  fc_repos:    fc_min_nocturne, moyenne_3j vs baseline_30j
  sommeil:     dette_3j
  fraicheur:   1..5, declaratif matin
  courbatures: 1..5, declaratif matin
```

Règles non négociables :

- Jamais de valeur brute, uniquement un écart à la baseline individuelle glissante.
- Seuil utile ≈ 0,5 écart-type individuel. En dessous, il n'y a pas de signal.
- Jamais de déclenchement sur un point isolé.
- Le sommeil et la HRV ne remontent jamais dans `etat`.
- Le subjectif prime sur l'objectif en cas de conflit.

---

## 2. Les quatre niveaux de décision

| Niveau | Cadence | Décide | Interdit de toucher |
|---|---|---|---|
| L0 macro | à la création | phases, durée des blocs, décharges, rampe, affûtage | — |
| L1 meso | fin de bloc (3–4 sem) | budgets du bloc suivant, dosage des slots | dates de phase |
| L2 micro | hebdo | archétype + paramètres par slot | budgets du bloc |
| L3 daily | matin | maintenir / dégrader / remplacer | les autres jours |

Droits de lecture :

| | L0 | L1 | L2 | L3 |
|---|---|---|---|---|
| `contexte` | ✅ | ✅ | ✅ | ✅ |
| `etat` | ✅ | ✅ | ✅ | ✅ |
| `readiness` | ❌ | agrégats d'escalade uniquement | ❌ | ✅ |

### L0 — macro

Construit à rebours de la date de course : affûtage (2–3 sem) → spécifique (6–8) →
base 2 → base 1, puis troncature en tête selon le temps disponible.
Si le temps manque, on rogne la base, jamais le spécifique ni l'affûtage.
Ne tourne qu'une fois, sauf changement d'objectif ou blessure.

### L1 — meso

Lit le bilan du bloc écoulé : charge réalisée vs planifiée, adhérence par famille,
tendance `srpe_ratio_7j`, tendance de durabilité.
Prend **une seule décision** : le bloc suivant progresse, se répète, ou régresse.
Émet les budgets du bloc suivant.

### L2 — micro

Voir §3.

### L3 — daily

Trois actions, et trois seulement :

- **maintenir** — exécutée comme prévu.
- **dégrader** — même type, moins de répétitions ou une intensité en dessous. Jamais supprimée, allégée.
- **remplacer** — par du facile ou du repos.

Table de décision sur le nombre de drapeaux levés :

```
flag_hrv         : hrv_7j < baseline - 0.5*SD
flag_fc_repos    : fc_repos_3j > baseline + 4 bpm
flag_sommeil     : dette_3j > 90 min
flag_srpe        : srpe_ratio > 1.3          # vient de l'etat, pas d'une mesure du matin
flag_courbatures : courbatures >= 4
flag_subjectif   : fraicheur <= 2

0-1 drapeau  -> maintenir
2 drapeaux   -> degrader
3+ drapeaux  -> remplacer
```

Hystérésis : 2 jours sans drapeau avant retour au nominal.
Plafond : 2 dégradations consécutives déclenchent une décharge, pas une troisième dégradation.

### Escalade — seul canal de remontée vers L1

| Déclencheur | Action proposée |
|---|---|
| 2+ drapeaux pendant 3 jours consécutifs, ou HRV 7j sous baseline depuis 5 jours | décharge anticipée |
| 3 dégradations en 7 jours, ou adhérence < 60 % sur 2 semaines | révision des budgets du bloc |
| douleur ≥ 4 sur zone récidivante | suspension de la famille + revue manuelle |

---

## 3. Sélection des séances (L2)

### 3.1 Budgets

L1 alloue une enveloppe hebdomadaire, L2 dépense dedans, L3 n'y touche pas.

```yaml
budgets_semaine:
  duree_totale: minutes
  n_qualite:    int
  d_plus:       metres
  ecc:          points        # faible=1, modere=2, eleve=4, plafond typique 6
```

Le budget `ecc` est le mécanisme spécifique trail : la charge excentrique
n'apparaît pas dans le TSS, donc sans budget dédié le moteur empile les descentes.

**Invariant : un budget non consommé n'est jamais reporté.** Un moteur qui vise
une cible cumulée finit par empiler pour rattraper.

Budget (prospectif, ce que L1 autorise) et CTL (rétrospectif, ce qui a été encaissé)
sont deux choses distinctes. L1 utilise le second pour fixer le premier.

### 3.2 Ordre de remplissage des slots

Par contrainte décroissante, jamais par ordre chronologique :

1. sortie longue
2. slots de qualité
3. slots faciles (variable d'ajustement)

### 3.3 Filtre dur

```python
candidats = [a for a in catalogue if
    slot.type in a.slots_compatibles
    and phase in a.phases
    and objectif.categorie in a.distances_cibles
    and a.duree_min <= slot.duree_dispo
    and a.terrain <= contexte.terrain_accessible
    and prereq_ok(a, etat)                    # a_deja_fait, volume mini
    and budget.ecc_restant >= a.cout_ecc
    and etat.jours_depuis_ecc >= a.delai_ecc
    and a.famille not in contexte.contre_indications
]
```

Booléen pur, aucune pondération.
Si `candidats` est vide : fallback typé (endurance fondamentale à la durée du slot)
et log de la raison. **Jamais d'assouplissement.**
Les logs de fallback sont l'indicateur principal de trou dans le catalogue.

### 3.4 Score

```
score = 0.45*besoin + 0.25*specificite + 0.20*fraicheur + 0.10*progression
```

- **besoin** — écart entre l'exposition récente à l'intention physiologique (21 j) et la cible de la phase. Terme dominant, fait converger la distribution d'intensité sans l'imposer séance par séance.
- **specificite** — proximité avec `objectif.profil`. Poids croissant avec la phase : quasi nul en base, dominant en spécifique. Seule pondération variable dans le temps.
- **fraicheur** — pénalité décroissante depuis la dernière occurrence. Gère la monotonie.
- **progression** — bonus si l'archétype est le successeur d'un archétype maîtrisé dans sa chaîne (habituation → technique → rapide).

Argmax, puis tie-break déterministe par seed dérivée de `(athlete_id, numero_semaine)`.

### 3.5 Paramétrisation

Déterministe, aucune décision :

```
n_reps = min + (max - min) * f(ctl_normalise, n_fois_deja_fait)
```

`preferences` et `ambition` sont des termes de score, jamais des filtres.
`contre_indications` et `blessures_en_cours` sont des filtres durs.

---

## 4. Contraintes dures du plan (validateur)

Le validateur prend un plan et retourne la liste des violations. Il s'écrit avant
le générateur et se teste sur des plans écrits à la main.

- Maximum 3 séances en zone 2 ou 3 par semaine.
- ≥ 48 h entre deux séances de qualité ; ≥ 72 h entre deux séances à forte charge excentrique.
- Jamais de séance de qualité le lendemain d'une sortie longue.
- Progression de volume hebdomadaire ≤ +10 %. Jamais volume ET intensité en hausse la même semaine.
- Une semaine de décharge toutes les 3 à 4 semaines : −30 à −40 % de volume, intensité partiellement maintenue.
- Sortie longue ≤ 30–35 % du volume hebdomadaire.
- Un jour de repos complet par semaine, sauf demande explicite de l'athlète.
- Temps en zone 1 ≥ 70 % sur une semaine, ≥ 75 % sur un bloc de 4 semaines.
- Aucune nouveauté dans les 10 derniers jours avant une course.
- La descente est un slot dédié, jamais un effet de bord du parcours.

---

## 5. DecisionEvent

Émis par les quatre niveaux, un seul schéma.

```yaml
decision_id, athlete_id, timestamp
niveau: L0 | L1 | L2 | L3
policy_version, catalogue_version

contexte: {slot, phase, semaine_bloc}

etat_snapshot:            # COPIE, jamais une reference
  ctl, atl, tsb
  budget_restant: {duree, ecc, n_qualite}
  drapeaux: [...]

candidats:                # top 5
  - {id, score, termes: {besoin, spec, fraicheur, progression}}
rejetes_par_filtre:
  - {id, raison}

choisi: {archetype_id, version, parametres}
action: selection | maintenir | degrader | remplacer
raison: texte court

outcome:                  # rempli a posteriori via seance_prevue_id
  statut, adherence, rpe, srpe_ratio
```

- Le snapshot est une copie : sans elle, impossible de reconstituer pourquoi une décision a été prise.
- Logger les rejets autant que les retenus. Une contrainte qui rejette 90 % des candidats en permanence est mal calibrée.
- `outcome` est le seul lien entre une décision et sa conséquence. Sans lui, les données produites sont inexploitables rétroactivement.

---

## 6. Invariants — à implémenter comme tests, pas comme documentation

```
INV-01  aucun champ de `etat` ne depend de `readiness`
INV-02  `readiness` n'est lisible que par L3, sauf via les agregats d'escalade
INV-03  `readiness` ne peut que degrader, jamais surclasser
INV-04  `readiness` ne choisit jamais un archetype et ne modifie jamais un parametre
INV-05  le plan se genere entierement avec `readiness` vide
INV-06  le moteur n'ecrit jamais dans `contexte`
INV-07  aucun filtre dur n'est assoupli quand candidats est vide
INV-08  un budget non consomme n'est jamais reporte ; une seance sautee ne se replanifie pas
INV-09  rejouer le log d'executions reconstruit `etat` a l'identique
INV-10  deux executions sur le meme etat produisent le meme plan
```

---

## 7. Périmètre V0

À implémenter :

1. Le **validateur** (§4), en premier, testable indépendamment.
2. Le **state builder** (§1.3), backfillable sur l'historique des beta athlètes.
3. **L2** : filtre, score, paramétrisation (§3).
4. **L3** : drapeaux et table de décision (§2).
5. Le **DecisionEvent** (§5), complet dès le premier jour.

Hors périmètre V0, sans dette d'architecture :

- L0 → gabarit figé écrit à la main.
- L1 → rapport de fin de bloc lu manuellement avant relance de la génération.
- Index de durabilité, recalibration automatique des coûts, seuils réestimés, ML.

Le DecisionEvent est la seule pièce qui ne peut pas être reconstituée
rétroactivement. Elle doit être correcte dès le premier jour même si elle ne sert
à rien immédiatement.

---

## 8. Conventions

- Les `tss_par_min` du catalogue sont des placeholders tant qu'ils n'ont pas été recalibrés sur les données réelles.
- Les archétypes portent `version` et `policy_version` ; les plans déjà générés restent interprétables après modification du catalogue.
- Toute règle chiffrée de cette spécification est un paramètre nommé, jamais une constante en dur.