# CRONOS

Moteur de génération et de pilotage de plans d'entraînement **marathon route**.

> La spécification définit CRONOS comme le moteur *trail* de PeakFlow. Le
> périmètre a été ramené au marathon route : le catalogue ne contient plus
> d'archétype de côte, de descente ni de renforcement. L'architecture, elle, est
> inchangée — le relief revient par le YAML, pas par le code. Voir
> `HYPOTHESES.md` (H-09).

CRONOS répond à une question : *quelle séance, aujourd'hui, pour cet athlète ?*
Et il y répond de façon reproductible, traçable, et sans jamais improviser.

---

## L'idée en une phrase

**CRONOS ne rédige jamais une séance. Il en sélectionne une dans un catalogue typé
et en calcule les paramètres.**

Tout ce qui est génératif libre produit tôt ou tard une séance absurde — 3000 m de
D- dans une semaine de décharge, une séance de descente rapide à quelqu'un qui n'en
a jamais fait, un rattrapage qui empile trois séances de qualité en quatre jours.
Le catalogue rend ces sorties structurellement impossibles plutôt que peu probables.

D'où l'architecture : un espace d'actions fini, un score, un validateur déterministe.

---

## Le modèle mental

Deux idées portent tout le reste.

### 1. Quatre niveaux de décision, et chacun ne peut modifier que celui du dessous

```
L0  macro    1 fois        phases, blocs, décharges, affûtage
              │
L1  meso      3-4 semaines  budgets de charge du bloc suivant
              │
L2  micro     1 semaine     quel archétype dans quel slot
              │
L3  daily     1 jour        maintenir / dégrader / remplacer
```

Un moteur de plan qui échoue est presque toujours un moteur où la décision
quotidienne peut réécrire la structure du bloc. Une mauvaise nuit ne doit pas
pouvoir déplacer une phase. Une semaine chargée au boulot ne doit pas raboter
l'affûtage.

L1 contraint L2 par des **budgets**, pas par des séances imposées : une enveloppe
hebdomadaire (durée, nombre de séances de qualité, D+, charge excentrique) que L2
dépense librement. Quand c'est vide, c'est vide — et un budget non consommé n'est
jamais reporté.

### 2. Ce qui décide QUOI et ce qui décide SI sont deux choses différentes

L'**état d'entraînement** (charge, compétences acquises, distribution d'intensité)
décide *quoi* programmer. Il est dérivé de l'historique, donc recalculable et
testable.

La **readiness du matin** (HRV, sommeil, ressenti) décide seulement *si on exécute
aujourd'hui*. Elle ne choisit jamais une séance, ne modifie jamais un paramètre, et
ne peut que dégrader — jamais surclasser. Une bonne HRV n'est pas une autorisation
d'en faire plus.

---

## Les quatre groupes de données

Le classement suit un seul test : *si j'efface la donnée et que je rejoue
l'historique des séances, est-ce que je la retrouve ?*

| Groupe | Nature | Rejouable | Qui l'écrit |
|---|---|---|---|
| `contexte` | déclaratif | non | l'athlète, jamais le moteur |
| `execution` | journal brut, append-only | non — c'est la source de vérité | l'ingestion |
| `etat` | dérivé de `execution` | oui | le state builder |
| `readiness` | observation quotidienne | non, trous autorisés | la montre + 3 sliders |

Deux conséquences pratiques :

- **`execution` n'est jamais lu par une politique.** Tout passe par `etat`. Sinon la
  même logique se retrouve dupliquée à cinq endroits avec cinq fenêtres différentes.
- **Le moteur tourne sans `readiness`.** Absence de mesure → `maintenir`, jamais
  « dégrader par prudence ». Une partie des athlètes ne portera pas la montre la nuit.

Attention au piège de vocabulaire : la séance **prévue** est un *output* du moteur
(la commande), la séance **réalisée** est un *input* (la mesure). Elles portent le
même nom et partagent `seance_prevue_id`, mais n'ont ni la même direction ni le même
auteur.

---

## La boucle

```
                    ┌──────────────┐
   contexte ───────►│              │
                    │  L0 → L1     │──── budgets ────┐
                    └──────────────┘                 │
                            ▲                        ▼
                            │                 ┌─────────────┐
                    escalade│                 │     L2      │
                            │                 │  filtre     │
                    ┌───────┴──────┐          │  score      │
                    │     etat     │◄─────────│  paramètres │
                    └───────▲──────┘          └──────┬──────┘
                            │                        │ séance prévue
                    state   │                        ▼
                    builder │                 ┌─────────────┐
                            │   readiness ───►│     L3      │
                            │                 └──────┬──────┘
                    ┌───────┴──────┐                 │
                    │  execution   │◄────────────────┘
                    └──────────────┘   séance réalisée + RPE
```

Après chaque séance, dans l'ordre :

1. **Réconciliation** prévu / réalisé → `statut` et `adherence`
2. **Écart de coût** → `srpe_ratio` (RPE réel / RPE attendu)
3. **Mise à jour de l'état** → charges, budgets consommés, `a_deja_fait`
4. **Recalcul de la readiness** pour J+1, et uniquement J+1
5. **Évaluation d'un déclencheur de replanification** — par défaut : rien

La replanification est un événement rare, avec des déclencheurs explicites. Une
séance manquée n'est jamais rattrapée.

---

## La sélection, en trois temps

**Filtrer**, puis **scorer**, puis **paramétrer**. Jamais de mélange.

Le filtre est booléen pur : phase, prérequis, durée disponible, terrain accessible,
budget excentrique restant, contre-indications. Si aucun candidat ne passe, on
**n'assouplit rien** — fallback typé et log de la raison. Les logs de fallback sont
le meilleur indicateur de trou dans le catalogue.

Le score a quatre termes seulement :

| Terme | Poids | Rôle |
|---|---|---|
| besoin | 0.45 | écart à la cible de distribution de la phase |
| spécificité | 0.25 | proximité au profil de la course cible |
| fraîcheur | 0.20 | anti-monotonie |
| progression | 0.10 | successeur naturel d'un archétype maîtrisé |

La paramétrisation ne décide rien : elle interpole entre les bornes déclarées par
l'archétype selon le niveau de l'athlète.

---

## Traçabilité

Chaque décision des quatre niveaux émet un **DecisionEvent** : snapshot de l'état
(une copie, pas une référence), candidats avec leurs scores, candidats rejetés avec
la raison du rejet, choix retenu, version de la politique et du catalogue. Le champ
`outcome` est rempli plus tard, quand la séance remonte.

C'est la seule pièce du système qui ne peut pas être reconstituée rétroactivement.
Elle doit être correcte dès le premier jour, même si elle ne sert à rien
immédiatement.

---

## Périmètre V0

À construire, dans cet ordre :

1. le **validateur** — il s'écrit avant le générateur et se teste sur des plans écrits à la main
2. le **state builder** — backfillable sur l'historique existant
3. **L2** — filtre, score, paramétrisation
4. **L3** — drapeaux et table de décision
5. le **DecisionEvent** — complet

Hors périmètre, sans dette d'architecture : L0 est un gabarit figé écrit à la main,
L1 est un rapport de fin de bloc lu manuellement avant relance de la génération.
L'index de durabilité, la recalibration automatique des coûts et le ML viennent
après.

---

## Démarrer

```bash
uv venv && uv pip install -e ".[dev]"
.venv/bin/python demo.py        # génère un plan, le valide, pilote une journée
.venv/bin/python simulation.py   # 28 semaines simulees, jour par jour
.venv/bin/python -m pytest -q
```

```python
from cronos import charger_catalogue, generer_plan, valider, vue_athlete

resultat = generer_plan(contexte, charger_catalogue(), date(2026, 3, 2))
resultat.violations   # []  — contraintes dures de §4
resultat.fallbacks    # trous de catalogue, motif par motif
resultat.journal      # selection + reparation, par séance

# Au-delà du bloc en cours, le plan est une fiction à adhérence 100 % que L1
# contredira. On n'en expose que la forme macro.
vue = vue_athlete(resultat.plan, semaine_courante=0, params=params_defaut())
vue.bloc_courant      # détail des séances
vue.horizon           # phases, volume cible, décharges

texte(seance, catalogue, allures_de(contexte, params_defaut()))
# "Seuil en blocs continus — 75 min — 2 x 8 min en seuil a 4:16–4:41/km, recup 3 min"
# Les seances a allure de course affichent celle de l'objectif : temps estime / distance.
```

Les allures ne sont prescrites que pour une séance **sans dénivelé**, et seulement si
l'athlète a déclaré une VMA. Ailleurs la vitesse dépend de la pente et pas de
l'intensité : une allure y serait faussement précise.

`replanifier()` refait L1 et L2 à partir d'une semaine **sans rejouer L0** :
§2 dit que le macro ne tourne qu'une fois. `simulation.py N` fait vivre une
saison de N semaines à un athlète synthétique, avec readiness, adhérence
imparfaite et décisions de bloc — c'est elle qui a trouvé la moitié des défauts
corrigés jusqu'ici.

## Où lire quoi

| Document | Contenu |
|---|---|
| `HYPOTHESES.md` | **ce que la spec ne dit pas, et ce qui a été décidé à sa place** |
| `inputs.yaml` | registre des inputs, groupe par groupe |
| `cronos/params.yaml` | toute valeur chiffrée, nommée — aucune constante en dur |
| `cronos/archetypes.yaml` | le catalogue de séances (12 archétypes, marathon route) |

Les renvois « § » du code visent la spécification d'origine, qui n'est pas dans
ce dépôt.

| Module | Rôle | Spec |
|---|---|---|
| `cronos/validator.py` | contraintes dures du plan | §4 |
| `cronos/state_builder.py` | `execution` → `etat` | §1.3 |
| `cronos/l2.py` | filtre, score, paramétrisation | §3 |
| `cronos/l3.py` | drapeaux, table de décision, escalade | §2 |
| `cronos/decision_event.py` | traçabilité | §5 |
| `cronos/rendu.py` | mise en phrase des séances | — |
| `cronos/l0.py`, `cronos/l1.py` | gabarits, hors périmètre V0 | §7 |

Les dix invariants de §6 sont dans `tests/test_invariants.py`. Ceux qui sont
architecturaux (INV-01, INV-02, INV-04, INV-07) sont vérifiés **statiquement**,
sur l'AST : un invariant testé seulement à l'exécution ne prouve rien, la
violation vivrait dans une branche non parcourue.

## À savoir avant de toucher au code

- **Lire `HYPOTHESES.md` d'abord.** Il liste ce qui n'est pas dans la spec et
  demande un arbitrage — dont le tableau des blessures et les derniers jours
  avant la course (H-12), à faire relire par un entraîneur ou un médecin.
- Toute valeur chiffrée est une **hypothèse à calibrer**, pas une vérité. Elles
  vivent dans `cronos/params.yaml` ; celles que la spec ne donne pas sont marquées
  `[INVENTE]`.
- Les `tss_par_min` du catalogue sont des placeholders. Le budget de charge est
  faux jusqu'à recalibration, donc `ctl`, `atl` et `tsb` sont faux **en valeur
  absolue** — leurs variations sont exploitables, pas leurs niveaux.
- Le D+ de la course et le D+ des séances passent par le même espace
  (`ProfilObjectif` / `ProfilSpecifique`), sinon le score de spécificité
  comparerait deux échelles.
- Le générateur n'est **pas** garanti sans violation : §7 demande un validateur,
  pas une boucle de réparation. Ce qui est garanti — toutes les contraintes de
  sécurité de §4, sur tous les profils — et ce qui ne l'est pas est écrit dans
  `HYPOTHESES.md` (H-05) et figé dans `tests/test_engine.py`.
- Zéro violation ne veut pas dire bon plan. `tests/test_marathon.py` juge le
  résultat : progression, derniers jours, blessures, allure de course.
- Cinq règles (`R11` exposition à la descente, `R12` rampe de D+, `R13`
  affûtage, `R14` derniers jours avant la course, `R15` cumul d'intensité sur la
  semaine) **ne viennent pas de §4** :
  elles comblent un angle mort. Elles sont listées dans
  `validator.REGLES_HORS_SPEC` pour qu'on puisse toujours affirmer sans ambiguïté
  « ce plan respecte la spécification ».
- Une réparation n'écrase jamais la trace : le `DecisionEvent` de sélection garde
  l'argmax et son classement, un second événement `action: reparation` porte le
  choix réel et `remplace`. Compter les réparations par règle dit quelle
  contrainte est systématiquement en conflit avec le score.