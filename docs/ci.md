# Intégration continue (CI)

Ce document décrit la chaîne d'intégration continue d'Alimendo : l'outil choisi, ce qui
la déclenche, ses étapes, la protection des branches qui s'appuie sur elle, et comment
l'installer, la configurer, la tester et la déboguer (critère C18).

Documents voisins :

- [`cd.md`](cd.md) : la livraison continue (images Docker, PR `develop → main`), qui
  démarre après cette chaîne ;
- [`ci_ml.md`](ci_ml.md) : la chaîne `ml-intent` du classifieur d'intention (C13) ;
- [`tests_api.md`](tests_api.md), [`tests_frontend.md`](tests_frontend.md) et
  [`tests_ml.md`](tests_ml.md) : le contenu des tests que la chaîne exécute.

Public visé : toute personne qui pousse du code sur le dépôt ou qui doit comprendre
pourquoi une pull request est bloquée.

## Sommaire

1. [Rôle de la chaîne](#1-rôle-de-la-chaîne)
2. [Choix de l'outil](#2-choix-de-loutil)
3. [Vue d'ensemble](#3-vue-densemble)
4. [Fichiers de configuration](#4-fichiers-de-configuration)
5. [Déclencheurs](#5-déclencheurs)
6. [Jobs, étapes et tâches](#6-jobs-étapes-et-tâches)
7. [Protection des branches](#7-protection-des-branches)
8. [Installation et configuration](#8-installation-et-configuration)
9. [Reproduire la CI en local](#9-reproduire-la-ci-en-local)
10. [Tester la chaîne](#10-tester-la-chaîne)
11. [Utilisation au quotidien](#11-utilisation-au-quotidien)
12. [Débogage](#12-débogage)
13. [Mesure : torch en version CPU](#13-mesure--torch-en-version-cpu)
14. [Limites connues](#14-limites-connues)
15. [Accessibilité de ce document](#15-accessibilité-de-ce-document)

## 1. Rôle de la chaîne

À chaque push et à chaque pull request vers `develop` ou `main`, la chaîne vérifie
automatiquement que le code du frontend et du backend :

- respecte les règles de style et de qualité (lint) ;
- passe tous ses tests automatisés ;
- se construit (build du frontend) ;
- garde la couverture de tests visée sur le code d'entraînement du classifieur (90 %).

Une pull request dont la chaîne est rouge ne peut pas être fusionnée (§ 7). Le code qui
arrive sur `develop`, puis sur `main`, a donc toujours été vérifié.

## 2. Choix de l'outil

L'outil retenu est **GitHub Actions**.

| Critère | GitHub Actions |
|---|---|
| Cohérence avec le projet | Le dépôt est sur GitHub : la chaîne est déclarée dans le dépôt lui-même (`.github/workflows/`), sans miroir ni service à relier. |
| Coût | Gratuit pour un dépôt public sur les machines standard de GitHub. |
| Intégration | Résultats affichés dans chaque pull request, utilisés par la protection de branche (§ 7) ; publication des images sur GHCR par la même plateforme (`cd.md`). |
| Secrets | Aucun secret à créer : la chaîne utilise des valeurs factices et le jeton temporaire fourni par GitHub. |
| Environnement | Machines Ubuntu jetables, actions officielles pour Node.js (`actions/setup-node`) et uv (`astral-sh/setup-uv`), les deux outils du projet. |
| Maintenance | Rien à héberger ni à mettre à jour. |

Solutions écartées :

| Outil | Raison |
|---|---|
| GitLab CI | Imposerait de déplacer le dépôt sur GitLab ou d'en tenir un miroir. |
| Jenkins | Serveur à installer, sécuriser et mettre à jour. Le seul serveur disponible est prêté par un particulier et héberge déjà la production. |
| CircleCI, Travis CI | Service tiers de plus, avec son propre compte, ses quotas et ses accès au dépôt, pour le même résultat. |

Côté sobriété, les deux jobs tournent en parallèle sur des machines partagées et
jetables, les dépendances sont mises en cache entre deux exécutions, et torch est installé
dans sa version CPU (§ 13).

## 3. Vue d'ensemble

```
push ou pull request vers develop ou main
  ├─ ci.yml ─ job frontend : installation → lint → tests → build      ┐ en parallèle
  │           job backend  : installation → lint → tests → couverture ┘
  │               │ les deux verts, et seulement sur un push
  │               ▼
  │           job images : appelle cd.yml (packaging et livraison, voir cd.md)
  │
  └─ ml-intent.yml (pull requests seulement) : détection des fichiers du classifieur,
                  puis chaîne du modèle si besoin (voir ci_ml.md)
```

Description du schéma : un push ou une pull request vers `develop` ou `main` lance le
workflow `ci.yml`. Ses jobs frontend et backend tournent en parallèle ; chacun installe
ses dépendances, lance le lint puis les tests, et le frontend se construit. Sur un push,
et seulement si les deux jobs sont verts, le job `images` lance la livraison continue.
Sur une pull request, le workflow `ml-intent.yml` tourne aussi : il vérifie d'abord si la
PR modifie le classifieur, et ne lance sa chaîne que dans ce cas.

## 4. Fichiers de configuration

Tous ces fichiers sont versionnés dans le dépôt, avec le code de l'application.

| Fichier | Rôle dans la chaîne |
|---|---|
| `.github/workflows/ci.yml` | La chaîne d'intégration continue : déclencheurs, jobs, étapes |
| `.github/workflows/ml-intent.yml` | Chaîne du classifieur, sur les pull requests (`ci_ml.md`) |
| `.github/workflows/cd.yml` | Livraison continue, appelée par le job `images` (`cd.md`) |
| `frontend/package.json`, `frontend/package-lock.json` | Scripts `lint`, `test`, `build` ; versions exactes des dépendances (`npm ci`) |
| `frontend/eslint.config.js` | Règles du lint frontend |
| `frontend/vite.config.js` | Build et configuration des tests Vitest |
| `backend/pyproject.toml`, `backend/uv.lock` | Dépendances du backend et versions exactes (`uv sync --locked`) ; sources mesurées par la couverture |
| `backend/.python-version` | Version de Python (3.13), lue par `uv python install` |
| `backend/tests/conftest.py` | Configuration commune des tests backend |

## 5. Déclencheurs

| Événement | `ci.yml` | `ml-intent.yml` |
|---|---|---|
| Push sur `develop` | Frontend, backend, puis `images` (CD) | — |
| Push sur `main` | Frontend, backend, puis `images` (CD) | — |
| Pull request vers `develop` ou `main` (ouverture, nouveau push) | Frontend, backend ; `images` est sauté | Détection, puis chaîne du modèle si la PR le modifie |
| Push sur une autre branche | — | — |

Une branche de fonctionnalité (`feature/xxx`, `fix/xxx`) n'est vérifiée qu'à
l'ouverture de sa pull request : c'est là que la vérification compte, et cela évite une
exécution à chaque push intermédiaire.

Pas de déclenchement manuel ni planifié : le code ne change que par un push.

## 6. Jobs, étapes et tâches

Les deux jobs démarrent en même temps, chacun sur une machine Ubuntu neuve. Les étapes
d'un job s'exécutent dans l'ordre ; si l'une échoue, les suivantes ne tournent pas et
le job est rouge.

### Job `frontend` : « Frontend (lint, test, build) »

Dossier de travail : `frontend/`.

| N° | Étape | Tâche |
|---|---|---|
| 1 | Checkout du code | Récupère le commit à vérifier |
| 2 | Installer Node.js | Node 24, cache npm indexé sur `package-lock.json` |
| 3 | Installer les dépendances | `npm ci` : versions exactes du lock, échec si le lock ne correspond pas à `package.json` |
| 4 | Lint | `npm run lint` (ESLint) |
| 5 | Tests | `npm run test` (Vitest, composants et services, appels à l'API simulés) |
| 6 | Build | `npm run build` (Vite) : le build de production doit passer |

### Job `backend` : « Backend (lint, tests) »

Dossier de travail : `backend/`.

| N° | Étape | Tâche |
|---|---|---|
| 1 | Checkout du code | Récupère le commit à vérifier |
| 2 | Installer uv | Action `astral-sh/setup-uv`, cache des paquets téléchargés |
| 3 | Installer Python | `uv python install` (version de `.python-version`) |
| 4 | Installer les dépendances | `uv sync --locked --group dev` : versions exactes de `uv.lock`, les mêmes que l'image Docker ; échec si le lock n'est plus à jour |
| 5 | Lint | `uv run ruff check app tests ml` |
| 6 | Tests | `uv run pytest tests -q --cov --cov-report=term` : tous les tests du backend, couverture de `app/` et `ml/` |
| 7 | Couverture du classifieur | `uv run coverage report --include="ml/*" --fail-under=90` : rouge sous 90 % ([`tests_ml.md`](tests_ml.md) § 5) |

**Variables d'environnement des tests.** L'application lit sa configuration au
chargement, et les tests l'importent. L'étape 6 fournit donc des valeurs factices :

| Variable | Valeur en CI | Pourquoi |
|---|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | `alimendo_ci`, `ci`, `alimendo_ci` | Requises par la configuration ; aucun test ne se connecte à une base |
| `JWT_SECRET_KEY` | valeur de test | Signer et vérifier les jetons dans les tests d'authentification |
| `MISTRAL_API_KEY` | `cle-factice-ci` | Les appels à Mistral sont simulés |
| `BCRYPT_ROUNDS` | `4` | Hachage rapide en test. En production : 12 tours |

Aucune n'est un vrai secret, d'où leur présence en clair dans le fichier.

**Ce qui est préparé avant les tests.** Les étapes 1 à 4 de chaque job construisent
tout l'environnement que les tests supposent : code, environnement d'exécution (Node,
Python), dépendances aux versions exactes, variables de configuration. Les tests du
backend n'ont besoin ni de base de données ni de réseau : la session PostgreSQL est
remplacée par une doublure (`tests/conftest.py`), et ChromaDB, Mistral et le VLM sont
simulés test par test. La chaîne reste donc rapide et ne dépend d'aucun service externe.

### Job `images` : « Images Docker et livraison (CD) »

Ne tourne que sur un push, et seulement si `frontend` et `backend` sont verts
(`needs: [frontend, backend]`). Il appelle `cd.yml` : voir [`cd.md`](cd.md). Sur une pull
request, il apparaît comme sauté.

## 7. Protection des branches

La chaîne ne protège vraiment que si son résultat est obligatoire pour fusionner. Les
règles sont réglées dans GitHub (Settings → Branches) ; elles ne sont pas dans un
fichier du dépôt.

### `develop`

| Réglage | Valeur | Raison |
|---|---|---|
| Pull request obligatoire avant de fusionner | oui | Plus de push direct : tout passe par la CI |
| Nombre d'approbations | 0 | Projet mené seule : GitHub interdit d'approuver sa propre PR |
| Contrôles obligatoires | `Frontend (lint, test, build)`, `Backend (lint, tests)`, `Classifieur (détection des changements)`, `Classifieur (données, entraînement, rapport, validation)` | Une PR rouge sur l'un d'eux ne peut pas être fusionnée |
| Branche à jour avant fusion | non | Une seule personne fusionne : obliger à remettre chaque branche à jour relancerait la CI sans rien apporter |
| Appliquer aux administrateurs | oui | Sinon la propriétaire du dépôt, seule contributrice, pourrait toujours passer outre |

**Pourquoi la chaîne du classifieur a deux contrôles.** Un contrôle obligatoire doit
apparaître sur chaque PR. Le job du classifieur ne tourne que si la PR modifie le
modèle ; sinon il est sauté (« skipped »), et GitHub compte un job sauté comme réussi.
Le job de détection, lui, tourne toujours : s'il échoue, la PR est bloquée au lieu de
passer sans vérification du modèle. Détails : [`ci_ml.md`](ci_ml.md) § 2.

### `main`

| Réglage | Valeur | Raison |
|---|---|---|
| Pull request obligatoire avant de fusionner | oui | `main` ne reçoit que la PR de livraison |
| Nombre d'approbations | 0 | Même raison que `develop` |
| Contrôles obligatoires | `Frontend (lint, test, build)`, `Backend (lint, tests)` | Ce sont les contrôles du push sur `develop`, présents sur le commit livré |
| Branche à jour avant fusion | non | La PR de livraison part toujours du dernier commit de `develop` |
| Appliquer aux administrateurs | oui | Même raison que `develop` |

Les contrôles du classifieur ne sont pas exigés sur `main`. La PR de livraison est
créée par GitHub Actions, et GitHub ne relance pas de workflow pour une PR créée ainsi
([`cd.md`](cd.md) § 5). Seuls s'y affichent les contrôles du push sur `develop`, qui
portent sur le même commit. Un contrôle qui n'existe que sur les pull requests n'y
apparaîtrait jamais et bloquerait la fusion. Ce n'est pas une brèche : tout modèle est
passé par la barrière de `develop` avant d'arriver dans la PR de livraison.

## 8. Installation et configuration

La chaîne tourne sur les machines de GitHub : rien à installer sur un poste.

**Mise en place (une fois par dépôt) :**

1. Vérifier que GitHub Actions est activé : Settings → Actions → General → « Allow all
   actions and reusable workflows ».
2. Pousser `.github/workflows/ci.yml` sur `develop` : GitHub reconnaît le fichier et
   lance la première exécution.
3. Une fois que chaque contrôle a tourné au moins une fois (sinon GitHub ne propose pas
   son nom), créer les règles du § 7 : Settings → Branches → Add branch protection rule
   (ou Rules → Rulesets), une règle par branche.

**Modifier la chaîne :**

| Besoin | Où |
|---|---|
| Ajouter une étape | Nouvelle entrée `- name:` dans le job concerné de `ci.yml`, dans une PR : la PR teste sa propre version de la chaîne |
| Changer de version de Node | `node-version` dans `ci.yml` |
| Changer de version de Python | `backend/.python-version`, puis `uv lock` |
| Ajouter une dépendance Python | `backend/pyproject.toml`, puis `uv lock` dans `backend/`, et versionner les deux fichiers ensemble |
| Ajouter une dépendance JavaScript | `npm install <paquet>` dans `frontend/`, et versionner `package.json` et `package-lock.json` ensemble |
| Ajouter une variable d'environnement aux tests | Bloc `env:` de l'étape « Tests (pytest) », avec une valeur factice. Un vrai secret irait dans Settings → Secrets, jamais dans le fichier |
| Renommer un job | Mettre à jour aussi les contrôles obligatoires du § 7 : le nom du job est le nom du contrôle |

## 9. Reproduire la CI en local

Les mêmes commandes, dans le même ordre, avant de pousser :

```bash
# Frontend
cd frontend
npm ci
npm run lint
npm run test
npm run build

# Backend
cd ../backend
uv sync --locked --group dev
uv run ruff check app tests ml
BCRYPT_ROUNDS=4 uv run pytest tests -q --cov --cov-report=term
uv run coverage report --include="ml/*" --fail-under=90
```

En local, les variables de configuration viennent du fichier `.env` ; seule
`BCRYPT_ROUNDS=4` est utile pour aller aussi vite qu'en CI.

## 10. Tester la chaîne

| Test | Comment | Résultat attendu |
|---|---|---|
| Déclenchement sur PR | Ouvrir une PR vers `develop` | Les contrôles frontend, backend et classifieur apparaissent dans l'onglet Checks de la PR |
| Déclenchement sur push | Fusionner une PR dans `develop` | Une exécution du workflow CI sur `develop`, avec le job `images` |
| Pas de déclenchement | Pousser sur une branche sans PR | Aucune exécution |
| Échec bloquant | PR jetable avec un test volontairement faux (par exemple `assert False` dans un nouveau fichier de test) | Job `backend` rouge, bouton de fusion bloqué ; fermer la PR sans la fusionner |
| PR sans changement du modèle | PR qui ne touche que la documentation ou le frontend | Détection verte, job du classifieur sauté, PR fusionnable |
| Lock oublié | Modifier `backend/pyproject.toml` sans relancer `uv lock` | Étape « Installer les dépendances » rouge, message demandant de mettre `uv.lock` à jour |
| Couverture | Ajouter dans `ml/` du code non testé | Étape « Couverture du classifieur » rouge sous 90 % |

## 11. Utilisation au quotidien

1. Créer une branche depuis `develop` (`feature/xxx` ou `fix/xxx`), coder, lancer en
   local les commandes du § 9.
2. Pousser la branche et ouvrir une PR vers `develop`.
3. Suivre les contrôles dans l'onglet Checks de la PR, ou dans l'onglet Actions.
4. Contrôle rouge : cliquer sur « Details », ouvrir l'étape en échec, lire le message
   (§ 12), corriger et pousser sur la même branche. La chaîne se relance seule.
5. Tous les contrôles verts : fusionner. Le push sur `develop` relance la chaîne, puis la
   livraison continue (`cd.md`).

Relancer une exécution sans changer le code (incident côté GitHub) : page de
l'exécution → « Re-run failed jobs ».

## 12. Débogage

| Symptôme | Cause probable | Solution |
|---|---|---|
| `npm ci` : `package.json` et `package-lock.json` ne sont pas synchronisés | Dépendance ajoutée sans versionner le lock | `npm install` dans `frontend/`, versionner `package-lock.json` |
| `uv sync --locked` : le lock doit être mis à jour | `pyproject.toml` modifié sans relancer `uv lock` | `cd backend && uv lock`, versionner `uv.lock` |
| Ruff ou ESLint rouge | Règle de style non respectée | Même commande en local (§ 9) ; `uv run ruff check --fix` corrige une partie des cas |
| Tests verts en local, rouges en CI | Variable lue dans le `.env` local, absente de la CI ; ou test qui dépend du réseau | Ajouter une valeur factice au bloc `env:` ; simuler l'appel externe |
| `ConfigurationError` au chargement des tests | Nouvelle variable de configuration obligatoire, ou valeur au mauvais format | Ajouter une valeur factice au bloc `env:` de l'étape « Tests » |
| « Couverture du classifieur » rouge | Code ajouté dans `ml/` sans test | Ajouter le test ; le rapport `--cov-report=term` indique les lignes non couvertes |
| PR bloquée sur « Expected — Waiting for status to be reported » | Contrôle obligatoire renommé ou qui ne tourne pas sur cette PR | Vérifier que les noms du § 7 correspondent aux noms des jobs |
| Paquets `nvidia-*` téléchargés, installation très longue | torch résolu depuis PyPI (version CUDA) | Vérifier `[tool.uv.sources]` dans `backend/pyproject.toml`, relancer `uv lock` (§ 13) |

## 13. Mesure : torch en version CPU

torch est une dépendance de sentence-transformers (embeddings du chatbot). Résolu depuis
PyPI, il arrive en version CUDA, avec ses bibliothèques GPU. Ni la CI ni le serveur n'ont
de GPU. Depuis la PR #62, `backend/pyproject.toml` le prend sur l'index CPU de PyTorch
(`[tool.uv.sources]`), et `uv.lock` a été regénéré.

**Volume à télécharger pour l'installation du backend** (Linux x86_64, Python 3.13),
calculé à partir des tailles inscrites dans `uv.lock` avant et après la PR #62 :

| | Avant (torch CUDA) | Après (torch CPU) |
|---|---|---|
| Paquets | 140 | 121 |
| Bibliothèques `nvidia-*` et `triton` | 19 paquets, environ 2,45 Go | aucune |
| torch | 2.14.1, environ 555 Mo | 2.15.0+cpu, taille non inscrite dans `uv.lock` |
| Total hors torch CPU | environ 3,2 Go | environ 0,2 Go |

**Durée de l'étape « Installer les dépendances » du job backend**, relevée dans l'onglet
Actions :

| Exécution | Cache uv restauré ? | Durée de l'étape | Durée du job backend |
|---|---|---|---|
| Avant : push de la PR #61 sur `develop` (11/12) | À COMPLÉTER | À COMPLÉTER | À COMPLÉTER |
| Après : push de la PR #62 sur `develop` (15/12), premier passage avec le nouveau lock | À COMPLÉTER | À COMPLÉTER | À COMPLÉTER |
| Après : push suivant sur `develop` | À COMPLÉTER | À COMPLÉTER | À COMPLÉTER |

La colonne « Cache uv restauré ? » se lit dans le log de l'étape « Installer uv ». La
comparaison qui compte est celle de deux exécutions dont le cache a été restauré : la
première exécution après un changement de `pyproject.toml` ne trouve pas de cache,
télécharge tout et le refait.

## 14. Limites connues

- Les tests de bout en bout (Playwright, `npm run test:e2e`) ne tournent pas en CI : ils
  demandent l'application complète et un navigateur. Ils sont lancés en local.
- Aucun test backend ne parle à une vraie base PostgreSQL. Les migrations Alembic sont
  exclues de la couverture et vérifiées à la main, par `alembic upgrade` et `downgrade`
  sur une vraie base ([`tests_api.md`](tests_api.md) § 6).
- La couverture du frontend (`npm run test:coverage`) est mesurée en local, pas en CI.
- Les règles de protection du § 7 sont des réglages de GitHub, non versionnés : ce
  document en est la seule trace écrite.

## 15. Accessibilité de ce document

Ce document suit les recommandations de l'association Valentin Haüy et du guide AcceDe
d'Atalan pour les documents numériques :

- titres hiérarchisés sans saut de niveau, un seul titre de niveau 1, et sommaire avec
  un lien vers chaque partie ;
- tableaux simples : une ligne d'en-tête, aucune cellule fusionnée, le même nombre de
  colonnes à chaque ligne ;
- le schéma du § 3 est dessiné en caractères, que les lecteurs d'écran restituent mal :
  il est suivi d'une description en texte qui suffit à le comprendre seule ;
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
