# Hypothèses et écarts à la spécification

La spec dit : *« Tout comportement non spécifié doit être signalé, jamais
improvisé. »* Ce fichier est ce signalement. Rien de ce qui suit n'est dans la
spec d'origine (hors de ce dépôt) — ce sont des décisions d'implémentation qui
demandent un arbitrage.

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
le filtre**, tant que cela fait *strictement baisser* les violations : leur
nombre d'abord, leur ampleur à nombre égal (H-12).

- Le filtre n'est ni rejoué ni relâché : l'ensemble des candidats est identique,
  on descend seulement dans un classement existant. **INV-07 est intact.**
- La descente est stricte sur un nombre fini de choix : la boucle termine.
- Si aucun échange n'améliore, la semaine sort telle quelle et la violation
  remonte au validateur. **Mieux vaut un plan signalé non conforme qu'un plan
  silencieusement retouché.**

**Arbitré : accepté en V0, sous trois conditions, toutes tenues.**

1. **Deux événements, jamais un amendé.** Le slot émet son `selection` avec
   l'argmax réel et son classement complet ; si le plan retient autre chose, un
   second événement `action: reparation` porte `remplace: <decision_id>` et la
   raison. Les deux coexistent — sans le premier on ignore ce que le score
   voulait, sans le second le log ne décrit pas le plan.

   Ce que ça permet, tout de suite : compter les réparations par règle.

   | contrainte | réparations |
   |---|---|
   | doublon intra-semaine | 12 |
   | R04b volume et intensité | 8 |
   | R06 part de la sortie longue | 5 |
   | R10 descente hors slot dédié | 2 |

   R04b en tête a directement motivé sa reformulation (H-05).

2. **Ordre d'exploration déterministe** : les slots sont triés (ordre de
   remplissage, puis date, puis `slot_id`), les candidats par score puis
   tie-break `sha256`. INV-10 en dépend et le teste.

3. **Plafond d'itérations** : `generation.passes_de_reparation`, malgré la
   terminaison prouvée.

**Coût, mesuré.** Ce n'est pas un essai-erreur aveugle, et la borne théorique
n'est jamais approchée :

| | 16 sem | 28 sem | 52 sem |
|---|---|---|---|
| génération | 32 ms | 53 ms | 122 ms |
| pire cas (règle insatisfiable) | 39 ms | 72 ms | 173 ms |
| appels au validateur, pire cas | 13/sem | 10/sem | 9/sem |

La borne théorique est `passes_dosage × passes_réparation × slots × candidats`,
soit **1440 appels par semaine**. L'observé est de 9 à 13, un facteur 100 à 150
en dessous. Trois choses l'expliquent, la troisième étant la vraie :

1. les candidats viennent du classement **déjà produit** par le filtre — on
   n'explore pas le catalogue ;
2. le nombre de passes est plafonné par un paramètre ;
3. un échange n'est retenu que s'il fait **strictement baisser** le compte. Dès
   qu'une passe n'améliore rien, la boucle sort. Une règle insatisfiable coûte
   donc *une* passe, pas quatre.

Le contrôle de budget agit en plus comme pré-filtre bon marché : il écarte un
candidat avant de payer une validation complète.

Ce qui coûtait vraiment, c'était ailleurs : `valider` revalide le préfixe entier
du plan à chaque essai, et les agrégats de `SemainePlan` — volume, temps par
zone — se recalculaient à chaque accès. **122 000 appels à `sum` sur un plan de
52 semaines**, pour une centaine de valeurs distinctes. La semaine étant
immuable, ils sont désormais en cache : 52 semaines passent de 297 ms à 122 ms.

À l'échelle visée : **53 ms par athlète**, soit 2,6 s pour 50 plans de 28
semaines.

**Limite connue, non corrigée en V0** : la passe n'échange qu'à l'intérieur d'un
slot. Elle ne peut pas déplacer une séance d'un jour à l'autre, donc elle ne
résoudra jamais un problème d'espacement 48 h. Le placement de L1 prévient ce
cas en amont plutôt que de le réparer en aval.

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

**Ce qui n'est donc pas exposé à l'athlète.** Au-delà du bloc en cours, ce plan
est une fiction que L1 contredira toutes les quatre semaines. Affiché en détail
sur 28 semaines, il serait vécu comme de l'instabilité plutôt que comme du
coaching. `engine.vue_athlete()` retourne le détail du bloc courant et la seule
forme macro au-delà — phases, volume cible, semaines de décharge. La projection
continue de tourner en interne, elle n'est simplement pas montrée.

**Piège à ne pas laisser découvrir plus tard** : la projection pose
`rpe = rpe_attendu` sur chaque séance. Donc `srpe_ratio` y vaut invariablement 1,
donc `flag_srpe` ne se lève jamais, donc **L3 est neutre sur un plan projeté**.
C'est cohérent — on ne simule pas la fatigue de quelqu'un qui n'a rien couru —
mais il ne faut surtout pas en conclure que le plan a été « validé par L3 ».
Brancher la readiness sur la projection ne produirait que du bruit. Écrit dans la
docstring de `_projeter` et testé par `test_l3_est_neutre_sur_un_plan_projete`.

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

**Réciproque ajoutée (R11).** R10 était purement négative : elle empêchait la
descente d'arriver par accident, elle ne garantissait pas qu'elle arrive. Un plan
pour une course à 3800 m de D− pouvait n'ouvrir aucun slot descente et rester
valide. R11 la complète, en ordinal pour ne pas réintroduire un seuil arbitraire :
en phase spécifique, dès que `objectif.profil.d_moins > 0`, au moins **une séance
de descente réelle** par fenêtre glissante. Le budget `ecc` plafonne par le haut,
R11 plancher par le bas.

Deux détails qui comptent :

- R11 compte le **travail** de descente, pas le slot. Un slot descente tombé en
  fallback sur de l'endurance n'expose à aucune descente.
- la fenêtre est de **14 jours**, pas 10 : une semaine de décharge ne porte
  jamais de descente (stimulus trop traumatisant à budget réduit, et elle
  siphonnait le budget excentrique de la séance de qualité), donc la fenêtre doit
  pouvoir l'enjamber. Elle garantit au moins une descente par bloc.

R11 est aujourd'hui la seule violation dure qui subsiste, sur trois profils
contraints — et elle y dit vrai : **l'objectif n'est pas préparable sous les
contraintes déclarées**. Terrain plat pour une course à 3800 m de D−, ou trois
jours par semaine qui ne laissent pas de place à un slot descente une fois la
sortie longue et la qualité posées. Ce signal doit remonter à l'athlète au moment
de fixer l'objectif, pas être absorbé par le générateur.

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

**Arbitré : plancher à zéro conservé.** Relever le plafond à ~12 aurait fait
mesurer au budget autre chose que ce qu'il prétend mesurer : si l'endurance
fondamentale le consomme, le plafond devient fonction du nombre de séances
hebdomadaires, donc incomparable entre athlètes.

**Garde-fou ajouté** : un archétype dont l'intention est `descente` ou dont le
terrain inclut `descente_longue` ne peut pas porter `cout_ecc: nul`. C'est le
seul mésusage plausible du nouveau niveau ; il lève à la construction du
catalogue plutôt que de dépendre de la vigilance.

L'échelle 0/1/2/4 reste non linéaire, ce qui est voulu : la charge excentrique ne
s'additionne pas linéairement.

---

## H-05 — Ce que le générateur garantit, et ce qu'il ne garantit pas

§7 demande un **validateur**, pas un générateur infaillible.

**Reformulation ordinale.** Trois règles étaient exprimées en bande de
pourcentage et restaient inatteignables à certaines échelles de volume. Une règle
qu'on sait ne pas pouvoir tenir n'est pas une violation, c'est une cible mal
formulée — et son compteur devient un bruit de fond qu'on apprend à ignorer.

| règle | avant | après |
|---|---|---|
| **R05b** décharge | « −30 à −40 % » | volume **strictement inférieur** à celui des 3 semaines de charge précédentes |
| **R04b** volume/intensité | pas de hausse simultanée, en **minutes** | le **nombre** de séances de qualité ne peut pas augmenter une semaine où le volume augmente |
| **R05c** intensité en décharge | bande | bande, mais **nommée comme telle** : `Violation.tolerance = True` |

R04b comptée en minutes se déclenchait sur du bruit : changer d'archétype fait
bouger le temps intense de quelques minutes sans que la charge ait augmenté.
Comptée en séances, elle est discrète, donc vérifiable exactement.

La fourchette en pourcentage de R05b reste la **cible de L1**
(`budgets_l1.decharge_volume_pct`), elle n'est plus une contrainte dure.

**Effet mesuré** sur cinq profils × 28 semaines : de 4 violations à **0 violation
de §4**. Les seules qui subsistent sont R11 (objectif hors de portée, voir H-03),
une tolérance R05c sur terrain plat, et une R12 (rampe de D+, hors spec).

**Trois bugs réels trouvés en chemin**, tous invisibles avant cette reformulation :

- **`jours_depuis_ecc` évalué au mauvais jour.** L2 tourne à la semaine, donc
  l'état date du dimanche précédent. Une séance excentrique le samedi bloquait
  tout le slot descente de la semaine suivante, même placé le mercredi — quatre
  jours plus tard. Le délai de §3.3 est une contrainte de *récupération* : il se
  compte au jour de la séance. Correction : fallbacks de 13 à 5 sur le profil de
  référence.
- **R04b s'auto-verrouillait.** Le mécanisme de dosage réduisait la *taille* des
  slots intenses ; en dessous du plancher le dernier se fermait, la semaine
  tombait à zéro qualité, et cette semaine dégénérée devenait la référence de la
  suivante — dont toute reprise d'intensité paraissait être une hausse. Le plan
  n'en ressortait plus. Le plafond est maintenant un **entier ≥ 1**, comme la
  règle — sauf à petit volume (H-12).
- **Charge excentrique confondue avec intensité.** Le facteur d'intensité fermait
  aussi le slot de descente, or `descente_habituation` est à 100 % de zone 1.
  §3.1 leur donne deux budgets distincts ; les confondre supprimait la descente
  dès que le volume progressait.

**Le noyau incompressible**, figé dans `test_aucune_contrainte_de_securite_n_est_jamais_violee` :
espacement des qualités et des charges excentriques, pas de qualité le lendemain
d'une sortie longue, plafond de séances Z2/Z3, jour de repos, planchers de zone 1,
part de la sortie longue, progression de volume, cadence des décharges, aucune
nouveauté avant la course, descente en slot dédié, prérequis et
contre-indications. Aucune de celles-là ne cède, sur aucun profil.

| profil | §4 | hors §4 | fallbacks |
|---|---|---|---|
| référence (5 j/sem, montagne) | **0** | 1 × R12 | 5 / 135 |
| 7 jours/semaine | **0** | — | 4 / 161 |
| faible volume (2 h 30/sem) | **0** | 1 × R11 | 28 / 132 |
| 3 jours/semaine | **0** | 1 × R11 | 29 / 83 |
| terrain plat | **0** | 1 × R11, 3 × R05c *(tolérance)* | 25 / 136 |

Les taux de fallback élevés sur les profils contraints sont **le signal attendu**
(§3.3) : le catalogue n'a pas de séance pour ces créneaux. Travail de catalogue,
pas de moteur.

---

## H-07 — La séance prescrite et la séance comptée doivent être la même *(gap)*

`distribution_zones` était une **fraction fixe** du catalogue, alors que `n_reps`
varie avec la durée du slot et le niveau de l'athlète. Les deux ne pouvaient pas
rester d'accord : **57 séances sur 135** décrivaient deux séances différentes,
12,6 min d'écart en moyenne, jusqu'à 24.

| archétype | prescrit | compté (avant) |
|---|---|---|
| `descente_technique` | 4 × 7 min = 28 min | 11 min |
| `cote_force_lente` | 6 × 2 min = 12 min | 30 min |
| `seuil_continu` | 2 × 8 min = 16 min | 30 min |

Ça rendait le plan **trompeur**, pas seulement imprécis : tout l'aval — plancher
de zone 1 de §4, compteur de séances Z2/Z3, `temps_zone_7j`, `srpe_ratio` — se
calculait sur la distribution déclarée pendant que l'athlète exécutait les
répétitions. Un plan « valide » pouvait être un plan que personne ne faisait.

**Choix retenu** — `temps_par_zone` est **dérivé** de la paramétrisation pour les
séances à intervalles : le travail vaut `n_reps × duree_rep`, il se répartit entre
les zones hors Z1 dans les proportions déclarées, et tout le reste
(échauffement, récupérations, retour au calme) est en Z1. Les deux descriptions
ne peuvent plus diverger — c'est une propriété de construction, pas un invariant
à surveiller.

Deux cas conservent les fractions déclarées, et c'est correct :

- les séances **continues** (`duree_rep == 0`) — une sortie longue progressive
  n'a pas de séries ;
- les séances à séries **sans zone hors Z1** — les séries de `renfo_general` sont
  du travail de force, pas de l'intensité cardiaque.

La même correction s'appliquait à `l3.degrader`, qui retirait une répétition sans
retirer le temps intense correspondant.

**Effet mesuré** : 0 séance incohérente, aucune violation nouvelle, planchers de
zone 1 tenus partout (72 % au minimum hebdomadaire, pour un seuil à 70 %).

---

## H-08 — Le moteur n'est pas spécifique au trail, le catalogue l'est *(gap)*

Testé en générant une préparation **marathon route** (42,2 km, 120 m de D+).
L'architecture transfère telle quelle : phases, budgets, filtre, score, L3,
invariants. Aucun code n'a eu à changer pour ça.

Le terme de spécificité fait même le travail tout seul : sur un profil plat, il
écarte l'intégralité du catalogue montagne sans qu'aucun filtre ne s'en mêle.

Trois choses ont dû être corrigées, et **deux d'entre elles touchaient aussi le
trail** :

**R05a échouait selon la longueur du plan.** L'affûtage ne porte jamais de
décharge, donc le compteur de semaines de charge consécutives courait jusqu'à la
course. Un plan de 26 ou 30 semaines violait la cadence ; celui de 28 passait
*par chance*, selon l'alignement des blocs. L'affûtage en est maintenant exempté
— c'est déjà une réduction continue, il n'y a aucune accumulation à rompre.

L'exemption est **conditionnelle** : R13 vérifie que l'affûtage descend
réellement. Sans cette contrepartie, l'exemption masquerait un vrai défaut.

**Des archétypes déclarés plats fabriquaient du dénivelé.** `sl_plate` déclarait
3 m/min, soit 435 m de D+ sur 145 min — ce n'est plus une « sortie longue
roulante ». Sur un plan route entièrement plat, ça suffisait à faire échouer la
rampe de dénivelé. Tout archétype dont le terrain est explicitement `plat` ou
`piste` porte désormais un dénivelé nul, et un test le verrouille.

**R11 exigeait de la descente pour une course plate.** Elle se déclenchait dès
`d_moins > 0` — 120 m sur 42 km, c'est du bruit de terrain. Un plancher a été
ajouté.

Ce qui ne transfère pas, c'est le **catalogue**, et c'est exactement ce que la
spec prévoit : un espace d'actions fini, qu'on étend par le YAML et pas par le
code. Il manquait quatre archétypes route, dont la séance à allure de course —
la plus importante d'une préparation marathon.

| | avant | après |
|---|---|---|
| marathon — violations | 4 | **0** |
| marathon — replis | 16 % | **6 %** |
| trail 65 km — violations | 1 | **0** |
| trail 65 km — replis | 4 % | **3 %** |

Le dernier trou identifié et comblé : **en base 1, aucune séance de qualité sur
plat n'existait**. Les seules disponibles à cette phase étaient des côtes.

---

## H-09 — Périmètre ramené au marathon route *(décision produit)*

Décision d'Antoine, 8 août 2026 : « il faut passer le modèle sur marathon
seulement, le trail va perturber la suite. »

**La spec contredit ce choix** — elle définit CRONOS comme le générateur *trail*
de PeakFlow. C'est signalé, et le choix reste celui du produit.

Treize archétypes retirés : les trois de côte, les trois de descente, les deux
sorties longues à dénivelé, la technique de sentier, le seuil en côte, le VO2 en
côte, et **les deux de renforcement** — ceux-là parce qu'ils occupaient un
créneau *facile* et entraient en concurrence avec de l'endurance. Du
renforcement n'est pas une séance de course, il n'a rien à faire dans le même
slot.

Il reste douze archétypes, tous sur plat ou piste.

**Ce qui n'a pas été touché : le moteur.** Aucune ligne de politique n'a changé.
Les mécanismes de relief deviennent simplement dormants, et se coupent d'eux-mêmes :

| mécanisme | état |
|---|---|
| budget excentrique | tous les archétypes sont à coût nul — le budget ne contraint plus rien |
| délai de récupération excentrique | jamais atteint |
| slot de descente | `placer_slots` ne l'ouvre pas : aucun archétype compatible |
| R10, R11 | ne se déclenchent jamais : aucune intention `descente` |
| chaîne de progression descente | disparue avec ses archétypes |

**Ces mécanismes restent testés**, sur un catalogue synthétique défini dans
`tests/fixtures.py` (`catalogue_relief`). Deux raisons : du code non testé est du
code mort qui pourrit, et le retour du trail devient bon marché — il ne
manquerait que les archétypes.

**Deux bugs trouvés en faisant le tri :**

- Une semaine de décharge en base 1 recevait **deux** créneaux de qualité alors
  qu'une semaine de charge n'en a qu'un. `n_qualite_decharge` était appliqué sans
  être borné par le nominal de la phase. Une décharge maintient partiellement
  l'intensité, elle ne l'augmente pas.
- `seuil_continu` exigeait 55 min minimum, alors que 2 × 8 min de travail tiennent
  en 48. Sur un créneau de décharge, plus aucune séance de qualité ne rentrait.

Après correction, sur le profil de référence : **0 violation, 6 replis sur 136**,
aucun archétype servi deux fois dans la même semaine.

Les profils contraints restent chers en replis — 25 % à faible volume, 34 % sur
trois jours par semaine. C'est le signal attendu : douze archétypes couvrent mal
les créneaux courts.

---

## H-10 — Le validateur chiffre l'erreur, il ne la constate pas

**Statut : extension. La spec §4 ne dit pas ce qu'une violation doit contenir.**

`valider()` renvoyait des violations dont l'amplitude n'existait que dans le
`message`, en clair. Un humain lisait « part = 0.42, max 0.35 » ; un programme,
lui, ne pouvait que **compter** les violations. La réparation n'avait donc rien à
viser : elle essayait tous les créneaux dans l'ordre de la semaine.

`Violation` porte maintenant la mesure elle-même :

| champ | rôle |
|---|---|
| `mesure`, `limite`, `unite` | le chiffre constaté et le seuil |
| `sens` | `plafond` (ne pas dépasser) ou `plancher` (ne pas descendre sous) |
| `seance_ids` | les séances mises en cause, quand la règle en désigne |
| `ecart` | de combien la règle est enfreinte — positif dans les deux sens |
| `depassement` | `ecart / limite`, **comparable d'une règle à l'autre** |

`depassement` est ce qui rend deux règles hétérogènes ordonnables : un écart brut
mélange des minutes, des heures et des parts, et ne se compare pas.

Seize règles sur dix-sept sont instrumentées. Un test échoue si une règle
quantitative oublie son amplitude, faute de quoi elle deviendrait invisible au
tri par gravité.

**Ce que la réparation en fait.** `_slots_mis_en_cause()` remonte des violations
vers les créneaux, en retenant pour chacun la pire infraction. La passe essaie
**d'abord** ces créneaux-là, du plus fautif au moins fautif — puis ne balaie le
reste que si le tir ciblé n'a rien donné. Ce second rideau n'est pas optionnel :
certaines règles portent sur la semaine entière sans désigner de séance, et la
correction peut passer par un créneau que le validateur n'a pas montré du doigt.

**Mesuré, sur trois profils, à plan strictement identique :**

| profil | balayage | ciblé | gain |
|---|---:|---:|---:|
| référence | 135 | 123 | 9 % |
| faible volume | 122 | 122 | 0 % |
| 7 jours | 133 | 129 | 3 % |

Le gain est modeste, et il faut dire pourquoi : la plupart des semaines sortent
propres du premier coup, et le ciblage ne fait rien là où il n'y a rien à
réparer. **Le plan produit est identique** dans les trois cas — le ciblage change
l'ordre d'exploration, pas le résultat. C'était la condition à tenir : INV-10
(déterminisme) interdit qu'une optimisation déplace un argmax.

**Ce qui n'a pas été fait.** Chaque essai revalide tout le préfixe du plan, pas
seulement la semaine touchée. Mesuré : 0,012 ms à une semaine, 0,104 ms à seize,
linéaire — environ **16 % du temps de génération** (40 ms pour 16 semaines).
Réduire la fenêtre suppose de prouver, règle par règle, laquelle survit à la
troncature ; R09 (nouveauté) et R08b (progression sur quatre semaines) lisent
l'historique. Le gain ne justifie pas ce risque aujourd'hui. À reprendre si la
génération devient un coût réel.

---

## H-11 — Le glouton de L2 : où le risque est réel, où il ne l'est pas

**Statut : constat sur le code existant. La spec impose l'argmax (§3.3) et
l'ordre de remplissage (§3.2) — ce qui suit ne les change pas, il les mesure.**

Un algorithme glouton peut faire le meilleur choix local pour un créneau, et
laisser des miettes aux suivants. La question est de savoir quels budgets sont
exposés à cette famine.

**Trois budgets sur quatre ne le sont pas.** `duree_totale`, `n_qualite` et
`d_plus` sont partitionnés par L1 *avant* que L2 ne voie le premier créneau :
L1 dimensionne les slots, L2 choisit *dans* une enveloppe déjà fixée.
`parametrer()` reçoit le budget mais ne le lit jamais — la durée vaut
`min(slot.duree_dispo, archetype.duree_max)`. Le mardi ne peut donc pas manger
les minutes du samedi : elles étaient réservées avant. Un test le verrouille
(`test_seul_le_budget_ecc_se_depense_sequentiellement`).

**Le quatrième, `ecc`, l'est.** C'est le seul budget du filtre dur (§3.3), et il
se dépense au premier arrivé dans l'ordre `sortie_longue → descente → qualite →
facile`. Le mécanisme a été reproduit : sur un catalogue à relief, forcer une
descente à 4 points d'ecc fait tomber le créneau qualité en repli
(`budget_ecc_insuffisant`), et le score de la semaine passe de 2,628 à 1,967
(**−25 %**).

**Ce qui protège aujourd'hui, et ce que ça vaut :**

- Sur le catalogue marathon, tous les `cout_ecc` valent `nul`. Le canal est
  **dormant, pas corrigé** — un test échoue si un archétype route se met à
  coûter de l'ecc.
- Le filtre refuse ce qui n'est pas finançable, donc la famine ne peut pas
  produire de dépassement — seulement un repli.
- Sur le catalogue relief, le glouton évite le piège **par chance** : l'archétype
  cher se trouve moins bien noté que le doux. Aucun des quatre termes de score ne
  regarde ce qu'une séance laisse au reste de la semaine. À 0,001 point près dans
  l'autre sens, la semaine perdait sa séance de qualité.

**La passe de réparation ne rattrape pas ça.** Les classements L2 sont figés au
premier passage, et `_reparer_semaine` saute les créneaux en repli
(`if resultat.fallback: continue`). Rendre la descente moins chère ne relancerait
pas la sélection du créneau qualité affamé.

**Écart au vrai optimum, mesuré.** Recherche exhaustive sur le produit des
classements, budget réellement décrémenté à chaque niveau, comparée à l'argmax :

| profil | semaines sous-optimales | manque à gagner |
|---|---:|---:|
| référence | 0 / 16 | 0,00 % |
| faible volume | 0 / 16 | 0,00 % |
| 3 jours/semaine | 0 / 16 | 0,00 % |
| relief | 0 / 16 | 0,00 % |

Il faut lire ce tableau avec la taille de l'espace de recherche : **1 à 144
combinaisons admissibles** par semaine, et exactement **1** sur les profils
contraints. Le glouton n'est pas optimal parce qu'il choisit bien — il est
optimal parce que le filtre dur ne lui laisse presque rien à choisir. C'est le
même fait que les taux de repli élevés (25 % à faible volume, 34 % sur trois
jours) : **le catalogue est trop maigre pour le filtre**. Élargir le catalogue
rendra le glouton faillible ; c'est à ce moment-là qu'il faudra y revenir.

**Si le canal ecc se rouvre**, la correction la moins intrusive est un
regret-check : après remplissage, si un créneau est en repli pour
`budget_ecc_insuffisant`, rejouer la sélection en plafonnant l'ecc des créneaux
déjà servis, et garder le résultat s'il supprime le repli. Cela reste un argmax
par créneau — donc conforme à §3.3 — avec un second passage. Non implémenté :
inutile tant que tous les coûts valent zéro.

---

## H-12 — Un plan conforme n'est pas forcément un bon plan

**Statut : extension. Tous les tests passaient, et le plan de référence culminait
en semaine 0 puis plaçait une sortie longue la veille d'un marathon couru le
dimanche.** `tests/test_marathon.py` juge désormais le résultat.

**À faire relire par un entraîneur ou un médecin** — valeurs de bon sens, pas
sourcées :

| décision | valeur | où |
|---|---|---|
| ni sortie longue ni qualité avant la course (R14) | 7 jours | `validateur.jours_faciles_avant_course` |
| footing maximal dans cette fenêtre | 60 min | `placement_slots.duree_max_facile_avant_course` |
| repos complet avant la course | 1 jour | `placement_slots.jours_repos_avant_course` |
| genou, quadriceps, hanche, pied blessés | ni VO2 ni seuil | `zones_a_familles_interdites` |
| dos blessé | pas de VO2 | `zones_a_familles_interdites` |
| temps hors du bloc de répétitions | 15 min | `parametrisation.hors_bloc_min` |

**Volume.** Trois causes l'empêchaient de monter. Une récupération de 45 min
gagnait un créneau facile de 70 : le filtre écarte maintenant ce qui ne remplit
pas le créneau. Une décharge retirait les prérequis de volume : on lit la plus
grosse semaine sur 12. À petit volume, le gel « pas de volume et d'intensité
ensemble » bloquait les deux à vie : le volume monte seul une semaine, la qualité
entre la suivante.

**Régresser** est une marche de 15 % en début de bloc. Appliquée chaque semaine,
la baisse se composait.

**Replanifier** repart de la dernière charge *planifiée*, plus du volume déclaré
en début de saison. Le volume *réalisé* n'est toujours pas pris en compte : après
un bloc manqué, c'est la décision humaine de fin de bloc (`regresse`) qui baisse
la charge.

**Douleur ≥ 4 sur une zone non récidivante** : alerte (`DOULEUR_FORTE`), alors que
la spec la réserve aux récidives. L3 ne change pas la séance du jour pour autant :
suspendre une famille d'archétypes reste une décision de L1.

**Score.** `cibles_phase` compte en part de séance entière, comme l'état la
mesure. Une composante `allure_course` rejoint la spécificité : les quatre autres
mesurent du relief et ne départagent rien sur route.

| créneaux de qualité départagés par | avant | après |
|---|---:|---:|
| besoin | 4 / 29 | 12 / 31 |
| spécificité | 0 / 29 | 31 / 31 |

**Réparation.** Un échange est retenu s'il réduit l'ampleur à nombre égal de
violations. Une semaine à 63 % de zone 1 demandait deux échanges ; le premier
arrivait à 69,97 % et était jeté.

**Départ en milieu de semaine** : le plan commence le lundi suivant. Une première
semaine tronquée servirait de base trop basse à toute la progression.

---

## H-13 — Ce qu'un humain voit en lisant le plan

**Statut : extension.** Quatre défauts qu'aucune règle ne signalait, trouvés en
relisant un plan de 16 semaines. Valeurs de bon sens, **à faire relire par un
entraîneur**.

**L'intensité se cumulait (R15).** Seuil 3 × 15, allure course 3 × 15 et 48 min
d'allure course en sortie longue dans la même semaine : 138 min, 26 % du volume.
§4 tolère 30 %. R15 demande 80 % de zone 1 par semaine
(`validateur.plancher_zone_1_cumul`). Si aucun échange ne suffit, une séance de
qualité redevient facile.

Le score choisit créneau par créneau et ne voit pas ce cumul : au profil de
référence, les réparations passent de 4 à 13 sur 138 séances. C'est le prix d'une
règle de semaine sur un choix par créneau (H-01).

**La séance clé passe en dernier.** La réparation échange d'abord les autres
séances ; elle ne retire la dernière allure course de la semaine que si rien
d'autre n'améliore. À petit volume cela arrive encore : 20 % de 277 min font 55 min,
trop peu pour VO2, tempo et allure course ensemble. Sur 560 plans, 37 % des
semaines spécifiques chargées n'ont pas d'allure course, contre 32 % avant R15.

**À nombre égal, §4 l'emporte.** Une semaine ne viole pas une règle de la spec pour
satisfaire R15 : en décharge, R15 peut donc rester manquée de peu.

**L'allure course ne progressait pas** : 3 × 15 min, neuf fois. Deux causes.

- La durée d'un bloc était fixe et le créneau de 75 min bloquait le nombre de
  répétitions. `duree_rep_max` laisse la durée progresser, par pas de 5 min :
  jusqu'à 2 × 25 en semaine et 3 × 15 en sortie longue au profil de référence. En
  affûtage la durée visée perd un pas : le record ne doit pas tomber à J-10.
- `n_fois_pour_familiarite_max` valait 4 : tout saturait en un mois. Il passe à 8,
  **pour toutes les séances à blocs** : seuil, tempo et VO2 progressent aussi plus
  lentement.

**Les footings portaient 4 m de D+ par minute**, reste du trail : 440 m affichés à
un coureur sur plat, et aucune allure. Tout le catalogue est désormais sans
dénivelé, et l'allure dépend du dénivelé déclaré, plus d'un terrain non vide.

---

## Ce qui reste faux et le restera jusqu'à calibration

- **`tss_par_min`** : placeholders (§8). Le budget de charge est faux, donc `ctl`,
  `atl` et `tsb` sont faux **en valeur absolue**. Leurs *variations* sont
  exploitables, pas leurs niveaux.
- **`cibles_phase`** : la spec impose le mécanisme du terme `besoin` (écart à la
  cible de phase), pas les cibles. Celles de `params.yaml` sont plausibles, pas
  mesurées.
- **Métrique de spécificité** : la spec impose le terme, pas la distance. Cinq
  composantes normalisées, poids et échelles inventés.
- **`f(ctl_normalise, n_fois_deja_fait)`** : la spec donne la forme
  `n_reps = min + (max-min) * f`, pas `f`. Combinaison linéaire, poids inventés.
