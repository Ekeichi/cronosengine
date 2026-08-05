# Hypothèses et écarts à la spécification

La spec dit : *« Tout comportement non spécifié doit être signalé, jamais
improvisé. »* Ce fichier est ce signalement. Rien de ce qui suit n'est dans
`cronos_spec_prompt.md` — ce sont des décisions d'implémentation qui demandent
un arbitrage.

Trois catégories :

| | Sens |
|---|---|
| **Gap** | la spec nomme la règle mais pas le mécanisme. Il a fallu en choisir un. |
| **Extension** | il a fallu ajouter quelque chose que la spec n'a pas prévu. |
| **[INVENTÉ]** | la spec donne la règle, pas le nombre. Tous dans `params.yaml`, marqués. |

---

## H-01 — Qui réconcilie un choix par slot avec une contrainte de plan ? *(gap)*

§3 fait choisir **une séance par slot** par argmax. §4 contraint **le plan**
(48 h entre qualités, plancher de zone 1, part de la sortie longue…). La spec ne
dit nulle part qui arbitre quand le meilleur choix pour un slot casse une règle
de la semaine.

**Choix retenu** — une passe de réparation, dans `engine._reparer_semaine` :
après remplissage, on échange un choix contre un autre candidat **déjà retenu par
le filtre**, tant que cela fait *strictement baisser* le nombre de violations.

- Le filtre n'est ni rejoué ni relâché : l'ensemble des candidats est identique,
  on descend seulement dans un classement existant. **INV-07 est intact.**
- La descente est stricte et le compte de violations est un entier positif : la
  boucle termine.
- Si aucun échange n'améliore, la semaine sort telle quelle et la violation
  remonte au validateur. **Mieux vaut un plan signalé non conforme qu'un plan
  silencieusement retouché.**

**À arbitrer** : accepte-t-on cette boucle en V0, ou veut-on que L2 émette
l'argmax brut et que les violations soient traitées à la main ?

---

## H-02 — Comment générer 28 semaines quand L2 tourne à la semaine ? *(gap)*

§2 donne à L2 une cadence **hebdomadaire** : il lit l'état du moment. Mais un
plan se génère d'un coup, sur 28 semaines. Générer avec un état figé fait que
`fraîcheur`, `besoin` et `progression` ne bougent jamais — le plan répète la même
séance vingt-huit fois. C'est ce que faisait la première version.

**Choix retenu** — une **projection** : après chaque semaine, ses séances sont
converties en exécutions « faites comme prévu » dans un journal *séparé*, et
l'état est reconstruit par le vrai `state_builder`.

- Le journal de projection ne touche jamais `execution`, qui reste la seule
  source de vérité (§1.2).
- La projection réutilise le state builder : le plan converge comme la réalité
  convergerait à adhérence parfaite.

**Conséquence assumée** : un plan à 28 semaines suppose une adhérence de 100 %.
C'est le rôle de L1 (rapport de fin de bloc) de corriger la dérive.

---

## H-03 — « La descente est un slot dédié » : dédié à quoi ? *(gap)*

§4 dit *« la descente est un slot dédié, jamais un effet de bord du parcours »*
sans donner de critère mesurable.

**Première version, abandonnée** : un plafond de D− hors slot de descente. Testée,
elle s'est révélée inutilisable — toute séance de trail descend ce qu'elle monte.
À 400 m elle déclenchait sur chaque sortie en montagne ; au-delà de 2 000 m elle
ne déclenchait jamais. Un seuil qui ne discrimine rien n'est pas une contrainte.

**Choix retenu** — la règle porte sur l'**intention** de l'archétype, pas sur le
dénivelé brut : un archétype dont l'intention est `descente` ne peut occuper
qu'un slot `descente`. Aucun seuil, donc rien à calibrer.

---

## H-04 — Un coût excentrique nul *(extension)*

§3.1 énumère trois niveaux : `faible=1, modere=2, eleve=4`, plafond typique 6.
Il n'y a pas de zéro. Avec 5 à 6 séances par semaine, une sortie plate à 1 point
consommait le budget avant même d'arriver aux slots faciles, qui tombaient tous
en fallback (**99 fallbacks sur un plan de 138 séances**).

**Choix retenu** — un quatrième niveau `nul = 0` (`CoutEcc.NUL`), réservé aux
séances sans contenu excentrique réel : sortie plate, seuil sur piste, intervalles,
renforcement. Le budget rationne alors ce pour quoi il existe — les descentes —
et non l'endurance fondamentale.

**À arbitrer** : garder les trois niveaux et relever le plafond à ~12, ou garder
le plancher à zéro.

---

## H-05 — Ce que le générateur garantit, et ce qu'il ne garantit pas

§7 demande un **validateur**, pas un générateur infaillible. Le contrat réel,
figé dans `tests/test_engine.py` :

- **Jamais violées, sur tous les profils testés** — espacement des qualités
  (48 h) et des charges excentriques (72 h), pas de qualité le lendemain d'une
  sortie longue, plafond de séances Z2/Z3, jour de repos, planchers de zone 1,
  part de la sortie longue, aucune nouveauté avant la course, descente en slot
  dédié, prérequis et contre-indications.
- **Peuvent rester en écart, et sont alors signalées** — l'amplitude d'une
  décharge (`R05b`), l'intensité maintenue en décharge (`R05c`), la hausse
  simultanée volume/intensité (`R04b`).

Ces trois-là portent sur des grandeurs **continues** que la granularité du
catalogue ne permet pas toujours de faire atterrir dans la fourchette : un
athlète à 2 h 30 par semaine ne peut pas viser −35 % de volume quand la séance
la plus courte du catalogue fait 25 min.

Sur cinq profils × 28 semaines, l'état actuel :

| profil | violations | fallbacks |
|---|---|---|
| référence (5 j/sem, montagne) | **0** | 13 / 135 |
| 3 jours/semaine | **0** | 28 / 83 |
| 7 jours/semaine | 1 | 8 / 161 |
| faible volume (2 h 30/sem) | 2 | 28 / 128 |
| terrain plat uniquement | 4 | 21 / 136 |

Les taux de fallback élevés sur les profils contraints sont **le signal attendu**
(§3.3) : le catalogue n'a pas de séance pour ces créneaux. C'est un travail de
catalogue, pas de moteur.

---

## H-06 — Décisions plus petites

**Volume de référence des prérequis** — le filtre lit `volume_max_12sem`, pas
`volume_7j`. Un prérequis de volume est une question de *capacité*, pas de
fraîcheur : mesuré sur 7 jours, la semaine qui suit une décharge retirait à
l'athlète l'accès à ses propres séances spécifiques. `inputs.yaml` nommait déjà
le champ (`plus_grosse_semaine_12m → remplace_par: etat.max_volume_12sem`).

**Démarrage à froid** — sous 8 semaines d'historique, le profil déclaré du
contexte remplace l'état (§1.1). Sans cette bascule, un athlète sans historique
échoue *tous* les prérequis et ne reçoit que des fallbacks.

**Budgets et filtre** — §3.3 ne fait figurer que `budget.ecc` dans le filtre, et
c'est délibéré : `duree_totale` borne `slot.duree_dispo`, `n_qualite` borne le
nombre de slots ouverts, `d_plus` est une dimension de suivi. Une première version
les filtrait tous les quatre et affamait les slots faciles, remplis en dernier.

**`blessures_en_cours`** — §3.5 en fait un filtre dur, mais `contre_indications`
désigne des *familles* et `blessures_en_cours` des *zones anatomiques*. La
traduction n'est nulle part. Elle est explicite dans
`params.yaml: zones_a_familles_interdites`. **À faire relire par un clinicien
avant mise en service.**

**Plafond de 2 dégradations (§2)** — « déclenchent une décharge, pas une
troisième dégradation ». Une décharge est une décision L1, que L3 n'a pas le
droit de prendre. L3 applique donc `remplacer` (la seule action à sa main qui ne
soit pas une troisième dégradation) **et** émet une escalade demandant la
décharge.

**Horodatage** — les `DecisionEvent` d'une génération portent un timestamp fixe
et des `decision_id` déterministes. Une horloge réelle ou un `uuid4` rendrait
deux générations incomparables et casserait INV-10.

---

## Ce qui reste faux et le restera jusqu'à calibration

- **`tss_par_min`** : placeholders (§8). Le budget de charge est faux, donc `ctl`,
  `atl` et `tsb` sont faux **en valeur absolue**. Leurs *variations* sont
  exploitables, pas leurs niveaux.
- **`cibles_phase`** : la spec impose le mécanisme du terme `besoin` (écart à la
  cible de phase), pas les cibles. Celles de `params.yaml` sont plausibles, pas
  mesurées.
- **Métrique de spécificité** : la spec impose le terme, pas la distance. Quatre
  composantes normalisées, poids et échelles inventés.
- **`f(ctl_normalise, n_fois_deja_fait)`** : la spec donne la forme
  `n_reps = min + (max-min) * f`, pas `f`. Combinaison linéaire, poids inventés.
