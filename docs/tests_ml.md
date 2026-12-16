# Tests automatisés du classifieur d'intention

Ce document décrit les tests du modèle d'intention du chatbot : ce qu'ils
vérifient, comment les lancer et comment lire la couverture. Il sert de preuve
pour la compétence C12.

Public visé : toute personne qui modifie les données, le script
d'entraînement ou le filet de sécurité du classifieur.

## Sommaire

1. [Le modèle testé](#1-le-modèle-testé)
2. [Plan de test](#2-plan-de-test)
3. [Choix des outils](#3-choix-des-outils)
4. [Installer l'environnement et lancer les tests](#4-installer-lenvironnement-et-lancer-les-tests)
5. [Couverture](#5-couverture)
6. [Résultats et interprétation](#6-résultats-et-interprétation)
7. [Limites connues](#7-limites-connues)
8. [Accessibilité de ce document](#8-accessibilité-de-ce-document)

## 1. Le modèle testé

Le classifieur range chaque question posée au chatbot dans une des 5 classes
(`detresse_urgence`, `restriction_alimentaire`, `out_of_scope`,
`food_specific`, `in_scope`) pour décider de la réponse. Il fonctionne en deux
étages : un **filet de sécurité** à base de règles repère la détresse et prime
toujours ; sinon un modèle **TF-IDF + régression logistique** décide.

| Élément | Emplacement |
|---|---|
| Données (4 CSV) et leur fiche | `backend/ml/data/` |
| Script d'entraînement et d'évaluation | `backend/ml/train_intent_classifier.py` |
| Modèle livré et ses métadonnées | `backend/app/ml/intent_classifier.pkl`, `intent_classifier_meta.json` |
| Filet de sécurité | `backend/app/services/intent_safety_net.py` |
| Tests | `backend/tests/ml/`, `backend/tests/test_intent_classifier.py`, `test_intent_routing.py` |

L'entraînement complet dure moins d'une seconde sur CPU. Les tests le
rejouent donc en entier à chaque exécution, y compris dans la CI.

## 2. Plan de test

Les tests sont rangés en quatre familles, selon la partie du modèle visée.

| Famille | Partie visée | Périmètre | Stratégie | Fichier |
|---|---|---|---|---|
| **D · Données** | Les 4 CSV, avant tout entraînement | Colonnes, valeurs vides, étiquettes autorisées et cohérence `id_cat` ↔ `name_cat`, 25 exemples par classe et par fichier, un générateur par fichier, générateur du test absent de l'entraînement, fuite train/test, doublons | Règles de validation explicites ; un échec bloque avant d'entraîner un modèle sur des données fausses | `tests/ml/test_donnees_intention.py` |
| **E · Entraînement** | Le script d'entraînement | Les artefacts sont produits, le modèle connaît les 5 classes, probabilités sans NaN et de somme 1, le modèle apprend le jeu d'entraînement (≥ 90 %), le réentraînement retrouve exactement les métriques livrées | Entraînement complet rejoué dans un dossier temporaire | `tests/ml/test_modele_intention.py` |
| **V · Validation** | Le modèle évalué sur le jeu de test | Rappel `detresse_urgence` avec filet ≥ **1,00** ; rappel `restriction_alimentaire` avec filet ≥ **0,50** ; le filet améliore le rappel détresse ; le modèle livré prédit exactement comme le modèle réentraîné ; les données sont celles du modèle livré (sha256) | Seuils de validation : un modèle qui ne les atteint pas n'est pas livrable | `tests/ml/test_modele_intention.py` |
| **I · Intégration** | Le modèle dans le backend | Le filet prime sur le modèle, cas de détresse mal orthographiés, repli si le fichier du modèle manque ou si ses classes sont inattendues, routage de chaque classe | Faux modèle pour isoler le code d'intégration, plus un test sur le vrai fichier | `tests/test_intent_classifier.py`, `tests/test_intent_routing.py` |

**Pourquoi ces seuils.** L'accuracy (0,664 pour le modèle seul) est une
métrique de contrôle, pas un critère de décision. Le critère, c'est le rappel
sur les classes de sécurité. Une détresse mal routée est l'erreur la plus grave
du chatbot : le seuil est de 1,00, atteint grâce au filet. Pour la
restriction alimentaire, le rappel actuel est de 0,56 : le seuil de 0,50 laisse
une marge à un réentraînement, sans accepter un modèle qui se tromperait une
fois sur deux.

**Pourquoi tester la traçabilité.** Le modèle livré (`.pkl`) doit être le
produit du code et des données du dépôt, pas d'une manipulation dans un
notebook. Deux tests le garantissent : l'empreinte des CSV est celle inscrite
dans les métadonnées, et le modèle livré donne les mêmes prédictions que le
modèle réentraîné.

## 3. Choix des outils

| Outil | Rôle | Pourquoi |
|---|---|---|
| **pytest** | Exécution des tests | Déjà utilisé par les 244 tests du backend : un seul outil, une seule commande, une seule CI |
| **pytest-cov** | Couverture | Déjà installé, intégré à pytest |
| Module `csv` de Python | Lecture des données | Pas de nouvelle dépendance : pandas n'est pas installé dans le backend |
| scikit-learn 1.9.0 | Métriques (accuracy, rappel, matrice de confusion) | Même version que celle qui sert le modèle en production, pour garantir des résultats identiques |

**Great Expectations écarté.** C'est l'outil de référence pour valider des
données en production, mais il apporte une configuration et des dépendances
lourdes. Pour 4 fichiers de 125 lignes, des assertions pytest explicites sont
plus lisibles et suffisent. Il deviendrait pertinent avec un flux de données
réelles (voir § 7).

## 4. Installer l'environnement et lancer les tests

Prérequis : [uv](https://docs.astral.sh/uv/). Le reste est installé par uv,
dans les versions figées par `backend/uv.lock`.

```bash
cd backend
uv sync --group dev                     # dépendances + pytest, pytest-cov, ruff
uv run pytest tests/ml -v               # tests du modèle seuls
uv run pytest tests -q                  # tous les tests du backend
```

Aucune base de données, aucun réseau, aucun GPU : les tests du modèle tournent
sur n'importe quel poste et dans GitHub Actions.

**Dans la CI.** Le job `backend` de `.github/workflows/ci.yml` lance tous les
tests avec la couverture à chaque push et à chaque pull request, puis vérifie
l'objectif de couverture du code d'entraînement (§ 5). Les tests du modèle n'ont
pas d'environnement à part : GitHub Actions est l'environnement de test.

**Réentraîner le modèle** (après une modification des données ou du filet) :

```bash
uv run python -m ml.train_intent_classifier
```

Le script réécrit `app/ml/intent_classifier.pkl` et
`app/ml/intent_classifier_meta.json`. Ces deux fichiers sont à commiter avec
les données modifiées.
Sans rien exécuter en local, la chaîne `ml-intent` fournit ces deux fichiers
en artefact de la PR : voir [`ci_ml.md`](ci_ml.md) § 7.

## 5. Couverture

**Objectif : 90 % des lignes de `backend/ml/`**, vérifié par la CI (étape
« Couverture du classifieur »). Seule la fonction `main()`, qui lit les
arguments de la ligne de commande, n'est pas couverte : elle ne contient pas
de logique.

```bash
uv run pytest tests -q --cov --cov-report=term          # couverture de app/ et ml/
uv run coverage report --include="ml/*" --fail-under=90 # objectif du classifieur
```

Pour lire le rapport : la colonne `Miss` donne le nombre de lignes jamais
exécutées par les tests, et `Missing` leurs numéros. La couverture dit quelles
lignes ont été exécutées, pas que leur résultat est juste : ce sont les
assertions des familles D, E et V qui vérifient la justesse.

## 6. Résultats et interprétation

Résultats au 30/11/2026, sur le jeu de test (125 questions, générateur Gemini
1.5 Pro jamais vu à l'entraînement) :

| Classe | Rappel, modèle seul | Rappel, modèle + filet | Seuil |
|---|---|---|---|
| `detresse_urgence` | 0,72 | **1,00** | 1,00 |
| `restriction_alimentaire` | 0,60 | 0,56 | 0,50 |
| `out_of_scope` | 0,68 | 0,68 | — |
| `food_specific` | 0,52 | 0,52 | — |
| `in_scope` | 0,80 | 0,80 | — |
| **Accuracy** | 0,664 | 0,712 | — |

40 tests dans `tests/ml/`, tous verts, dont 6 pour le rapport de la chaîne
`ml-intent` ([`ci_ml.md`](ci_ml.md)) ; couverture de `ml/` : 95 %.

**Interprétation.** Le filet remplit son rôle : il fait passer le rappel sur
la détresse de 0,72 à 1,00. Son coût est visible : il prend une question de
restriction alimentaire pour de la détresse (0,60 → 0,56). C'est un compromis
assumé, puisqu'une restriction traitée comme une détresse reçoit une réponse
prudente, alors qu'une détresse ratée ne serait pas prise en charge. Les autres
classes restent faibles (0,52 à 0,80) : le modèle est un modèle de base,
entraîné sur 375 questions.

## 7. Limites connues

- **Peu de données, et synthétiques.** 375 questions générées par LLM ne
  représentent pas la façon dont écrivent de vraies personnes. Un message
  hors du périmètre prévu, comme « bonjour », est mal classé, faute d'exemple
  et de classe adaptée.
- **Seuils mesurés sur 25 exemples par classe.** Un rappel de 1,00 sur 25
  détresses ne garantit pas qu'aucune détresse réelle ne sera ratée.
- **Pas de données réelles pour réentraîner.** Les journaux du chatbot ne
  contiennent volontairement jamais le texte des questions (RGPD : une question
  libre peut contenir des données de santé). Un réentraînement sur de vraies
  questions demanderait un recueil avec consentement explicite.

## 8. Accessibilité de ce document

Ce document suit les recommandations de l'association Valentin Haüy et du guide AcceDe
d'Atalan pour les documents numériques :

- titres hiérarchisés sans saut de niveau, un seul titre de niveau 1, et sommaire avec
  un lien vers chaque partie ;
- tableaux simples : une ligne d'en-tête, aucune cellule fusionnée, le même nombre de
  colonnes à chaque ligne ;
- pas de schéma dessiné en caractères : les enchaînements sont décrits en texte ;
- aucune image : pas de texte alternatif à fournir ;
- liens dont l'intitulé dit où ils mènent (nom du fichier ou de la partie visée) ;
- aucune information transmise par la couleur seule : l'état d'un contrôle ou d'une
  étape est toujours écrit en toutes lettres ;
- format Markdown : texte structuré que les lecteurs d'écran restituent, affiché en HTML
  par GitHub et convertible en PDF balisé ou en document Word.

**Vérification.** La structure (niveaux de titres, liens du sommaire, intitulés de lien,
textes alternatifs, régularité des tableaux) est contrôlée par `npx markdownlint-cli2`,
configuré dans [`.markdownlint-cli2.jsonc`](../.markdownlint-cli2.jsonc) à la racine du dépôt, qui n'active que
les règles liées à l'accessibilité. Ce qu'un outil ne peut pas juger (clarté des
intitulés, fidélité de la description des schémas) a été relu à la main.
