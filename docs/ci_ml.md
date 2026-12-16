# Chaîne de livraison continue du classifieur d'intention

Ce document décrit la chaîne `ml-intent` : ce qu'elle fait, quand elle se
déclenche, comment l'installer, la tester et s'en servir. Il sert de preuve
pour la compétence C13.

Public visé : toute personne qui modifie les données, le script
d'entraînement, le filet de sécurité ou le modèle livré du classifieur.

## Sommaire

1. [Rôle de la chaîne](#1-rôle-de-la-chaîne)
2. [Déclencheur](#2-déclencheur)
3. [Étapes](#3-étapes)
4. [Ce qui n'est pas automatisé, et pourquoi](#4-ce-qui-nest-pas-automatisé-et-pourquoi)
5. [Installation et configuration](#5-installation-et-configuration)
6. [Tester la chaîne](#6-tester-la-chaîne)
7. [Utilisation : livrer un nouveau modèle](#7-utilisation--livrer-un-nouveau-modèle)
8. [Accessibilité de ce document](#8-accessibilité-de-ce-document)

## 1. Rôle de la chaîne

Le classifieur d'intention (voir [`tests_ml.md`](tests_ml.md) § 1) est livré
sous forme de fichier dans le dépôt : `backend/app/ml/intent_classifier.pkl`
et ses métadonnées `intent_classifier_meta.json`. La chaîne garantit qu'un
modèle n'arrive sur `develop` ou `main` que s'il :

- a été produit par le code et les données du dépôt ;
- atteint les seuils de rappel fixés pour les classes de sécurité ;
- a été relu avec son rapport d'évaluation sous les yeux.

**La livraison, c'est la pull request.** Elle contient les données ou le code
modifiés, et le modèle réentraîné qui va avec. La chaîne vérifie la PR et y
joint le rapport ; la fusion reste une décision humaine.

| Élément | Emplacement |
|---|---|
| Workflow | `.github/workflows/ml-intent.yml` |
| Entraînement et évaluation | `backend/ml/train_intent_classifier.py` |
| Rapport d'évaluation | `backend/ml/rapport_evaluation.py` |
| Tests utilisés par la chaîne | `backend/tests/ml/` (plan de test : [`tests_ml.md`](tests_ml.md) § 2) |

## 2. Déclencheur

Le workflow se lance sur **chaque pull request vers `develop` ou `main`**. Son
premier job, « Classifieur (détection des changements) », lit la liste des
fichiers de la PR. La chaîne du § 3 ne tourne que si la PR modifie au moins un
de ces chemins :

| Chemin | Pourquoi il déclenche |
|---|---|
| `backend/ml/**` | données (CSV) ou code d'entraînement et de rapport |
| `backend/app/ml/**` | le modèle livré lui-même |
| `backend/app/services/intent_safety_net.py` | le filet change les prédictions combinées et le rappel sur la détresse |
| `backend/tests/ml/**` | les seuils et les règles de validation |
| `.github/workflows/ml-intent.yml` | la chaîne elle-même |

Une PR qui ne touche aucun de ces chemins ne fait pas tourner la chaîne : le
modèle n'a pas pu changer. Le job « Classifieur (données, entraînement,
rapport, validation) » apparaît alors comme sauté (« skipped »), ce que GitHub
compte comme réussi. Chaque nouveau push sur la PR relance la détection.

**Pourquoi le filtre n'est pas sur le déclencheur.** Avec un filtre `paths:`
dans `on:`, une PR qui ne touche pas le modèle n'aurait aucun contrôle
« Classifieur ». Or ce contrôle est exigé par la protection de `develop`
([`ci.md`](ci.md) § 7) : GitHub l'attendrait sans fin et bloquerait toutes les
autres PR. Le coût du job de détection est de quelques secondes par PR, sans
checkout ni installation.

## 3. Étapes

Une fois la détection passée, toutes les étapes tournent dans un seul job,
dans l'ordre. Si une étape échoue, les suivantes ne s'exécutent pas.

| N° | Étape | Ce qu'elle fait | Si elle échoue |
|---|---|---|---|
| — | Installation | Checkout, uv, Python, `uv sync --locked --group dev` (versions exactes de `uv.lock`) | problème d'environnement, ou `uv.lock` pas à jour |
| 1 | Validation des données | `tests/ml/test_donnees_intention.py` : colonnes, valeurs vides, étiquettes, équilibre, fuite train/test, doublons | dataset mal formé : on n'entraîne pas |
| 2 | Entraînement | `python -m ml.train_intent_classifier --sortie artefacts` : entraîne et évalue sur le jeu de test, écrit `.pkl` et `meta.json` dans `backend/artefacts/` | le script plante |
| 3 | Rapport d'évaluation | Récupère le `meta.json` du modèle en place sur la branche cible (`git show`), puis `python -m ml.rapport_evaluation` écrit `artefacts/rapport.md` | — |
| 4 | Publication sur la PR | `gh pr comment` publie le rapport en commentaire | droits du jeton (voir § 5) |
| 5 | Artefact | Joint `.pkl`, `meta.json` et `rapport.md` à l'exécution, sous le nom `classifieur-intention` | — |
| 6 | Validation du modèle | `tests/ml/test_modele_intention.py` : seuils de rappel (détresse avec filet = 1,00, restriction ≥ 0,50) et cohérence entre le modèle commité et le modèle réentraîné | **la PR est bloquée** |

Le rapport (étapes 3 et 4) passe **avant** la barrière (étape 6) : il est
publié même quand le modèle est refusé, pour qu'on voie pourquoi.

**Contenu du rapport :**

- la taille et le générateur du jeu de test ;
- si les données ont changé par rapport à la branche cible ;
- l'accuracy et le rappel par classe, pour le modèle en place, le nouveau modèle et l'écart entre les deux ;
- la matrice de confusion du nouveau modèle.

**Pourquoi deux workflows.** `ci.yml` teste tout le code à chaque PR, y
compris `tests/ml` et l'objectif de couverture de `ml/` : il garantit que le
code est correct. `ml-intent.yml` porte le cycle de vie du modèle :
entraînement, rapport, livraison. Les tests ML tournent donc deux fois sur les
PR concernées, ce qui coûte moins d'une seconde.

## 4. Ce qui n'est pas automatisé, et pourquoi

| Pratique courante | Choix ici | Raison |
|---|---|---|
| Réentraînement planifié (cron) | non | les données sont fixes et versionnées : réentraîner sans changement redonne le même modèle |
| Réentraînement sur dérive des données | non | aucune question étiquetée en production : les journaux ne contiennent volontairement pas le texte des questions (RGPD, une question libre peut contenir des données de santé) |
| PR de livraison créée par la chaîne | non | le modèle est commité dans la PR de l'autrice ; le test de cohérence (étape 6) vérifie qu'il correspond aux données et au code |
| Registre de modèles, DVC | non | un modèle d'environ 70 Ko et 4 CSV de 125 lignes : Git suffit (décision et seuil de bascule dans [`backend/ml/data/README.md`](../backend/ml/data/README.md#versionnement--git-plutôt-que-dvc)) |
| Déploiement automatique | non | le modèle part en production avec l'image de l'API, déployée à la main (voir [`deploiement.md`](deploiement.md)) |

## 5. Installation et configuration

La chaîne n'a rien à installer en dehors du dépôt :

- **Fichier** : `.github/workflows/ml-intent.yml`, reconnu par GitHub Actions dès qu'il est sur la branche de la PR.
- **Outils** : `uv` (action `astral-sh/setup-uv`), Python, les dépendances de `backend/uv.lock`, et `gh`, déjà présent sur les machines GitHub.
- **Secrets** : aucun. Les variables d'environnement du job sont des valeurs factices, les mêmes que dans `ci.yml`. Elles sont nécessaires parce que `tests/conftest.py` charge la configuration de l'application.
- **Droits** : `contents: read` et `pull-requests: write`, déclarés dans le workflow. Le second sert à lire la liste des fichiers de la PR (détection) et à publier le commentaire. Une PR ouverte depuis un fork n'a pas ce droit, et l'étape 4 échouerait ; le dépôt n'accepte que des branches internes.
- **Protection de branche** : sur `develop`, les deux contrôles « Classifieur (détection des changements) » et « Classifieur (données, entraînement, rapport, validation) » sont obligatoires, si bien qu'une chaîne rouge empêche la fusion. Ils ne sont pas exigés sur `main` : la seule PR vers `main` est la PR de livraison, qui ne relance pas les workflows ([`cd.md`](cd.md) § 5). Un modèle n'arrive sur `main` qu'après être passé par `develop`, donc par cette barrière. Réglages et justification : [`ci.md`](ci.md) § 7.

Pour reproduire la chaîne en local, depuis `backend/` :

```bash
uv sync --locked --group dev
uv run pytest tests/ml/test_donnees_intention.py -q
uv run python -m ml.train_intent_classifier --sortie /tmp/artefacts
uv run python -m ml.rapport_evaluation --nouveau /tmp/artefacts/intent_classifier_meta.json \
    --reference app/ml/intent_classifier_meta.json --sortie /tmp/artefacts/rapport.md
uv run pytest tests/ml/test_modele_intention.py -q
```

## 6. Tester la chaîne

| Test | Comment | Résultat attendu |
|---|---|---|
| Déclenchement | ouvrir une PR qui touche un chemin du § 2 | l'exécution apparaît dans l'onglet *Checks* de la PR |
| Pas de changement du modèle | PR qui ne touche que le frontend | détection verte, job « Classifieur (données, entraînement, rapport, validation) » sauté (« skipped »), PR fusionnable |
| Chemin nominal | PR sans changement de modèle | 6 étapes vertes, commentaire avec des écarts à `+0.000`, artefact téléchargeable |
| Barrière de cohérence | reformuler une question d'un CSV sans recommiter le modèle | étapes 1 à 5 vertes, rapport « Données modifiées : oui », étape 6 rouge, notamment sur `test_les_donnees_sont_celles_du_modele_livre` |

Le script de rapport a ses propres tests (`tests/ml/test_rapport_evaluation.py`),
lancés par `ci.yml` et pris en compte dans l'objectif de couverture de `ml/`.

## 7. Utilisation : livrer un nouveau modèle

1. Sur une branche, modifier les données (`backend/ml/data/`), le script ou le
   filet, puis ouvrir une PR vers `develop`.
2. Attendre la chaîne. Si l'étape 1 échoue, corriger les données.
3. Lire le **rapport** en commentaire de la PR : un rappel de classe de
   sécurité qui baisse se voit dans la colonne « Écart ».
4. L'étape 6 échoue tant que le modèle commité ne correspond pas aux nouvelles
   données : c'est normal. Télécharger l'artefact `classifieur-intention`
   (page de l'exécution, section *Artifacts*). Copier `intent_classifier.pkl`
   et `intent_classifier_meta.json` dans `backend/app/ml/`, puis commiter et
   pousser. Rien n'est à exécuter en local.
5. La chaîne se relance. Si l'étape 6 est verte, les seuils sont atteints et le
   modèle commité est le bon : la PR peut être relue et fusionnée.
6. Si l'étape 6 reste rouge sur un **seuil de rappel**, le modèle n'est pas
   livrable : revoir les données, ne pas baisser le seuil pour faire passer la PR.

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
