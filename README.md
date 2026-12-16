# Alimendo

> **Projet étudiant à but pédagogique**, réalisé dans le cadre de la certification
> *Développeur en intelligence artificielle* (RNCP37827). Ce service n'a pas vocation
> à être utilisé comme outil de santé et ne remplace en aucun cas l'avis d'un
> professionnel. Aucun régime alimentaire spécifique ne peut à ce jour être
> recommandé dans l'endométriose.

Alimendo est une application web destinée aux personnes atteintes d'endométriose.
Elle attribue à chaque aliment un **score d'inflammation indicatif**, inspiré du
*Dietary Inflammatory Index* (Shivappa et al., 2014), et met à disposition un
**chatbot documentaire (RAG)** qui répond uniquement à partir d'un corpus restreint
de sources sélectionnées.

## Sommaire

- [Stack technique](#stack-technique)
- [Architecture du backend](#architecture-du-backend)
- [Prérequis](#prérequis)
- [Installation](#installation)
- [Migrations de base de données](#migrations-de-base-de-données)
- [Import des données](#import-des-données)
- [Tests et qualité](#tests-et-qualité)
- [Déploiement en production](#déploiement-en-production)
- [Variables d'environnement](#variables-denvironnement)
- [Dépannage](#dépannage)
- [Accessibilité de la documentation](#accessibilité-de-la-documentation)
- [Sources et références](#sources-et-références)

## Stack technique

| Couche | Technologie |
|---|---|
| Frontend | React (Vite), servi par nginx en conteneur |
| Backend | FastAPI, Python ≥ 3.13, gestion des dépendances avec `uv` |
| Base de données | PostgreSQL 17 (extension `pg_trgm` pour la recherche floue) |
| ORM / migrations | SQLAlchemy 2.0 (async, driver psycopg 3) + Alembic |
| Base vectorielle | ChromaDB 1.5.9 (service conteneurisé, accès HTTP) |
| Embeddings | `intfloat/multilingual-e5-base` |
| LLM (chatbot RAG) | Mistral Small (`mistral-small-2603`), via l'API Mistral |
| Routage d'intention | Classifieur scikit-learn (TF-IDF + régression logistique), 5 classes, avec filet de sécurité déterministe |
| Qualité | `ruff`, `pytest`, CI GitHub Actions (frontend + backend) |
| Monitorage | Prometheus et Grafana (profil `monitoring`), alertes sur Discord |
| VLM (reconnaissance photo) | Qwen3.5-0.8B servi par llama-server (llama.cpp), en local sur CPU (service `vlm`, profil `ai`). Fichiers du modèle à poser une fois : [`docs/services/vlm.md`](docs/services/vlm.md) § 3. Choix : [ADR 0002](docs/adr/0002-vlm-llama-server-qwen35.md) |

## Architecture du backend

Quatre couches, des routes vers le domaine métier pur :

```
routers -> services -> repositories -> domain
```

Autrement dit, dans l'ordre : les routes (`routers`), les services, les accès aux
données (`repositories`), puis le domaine métier (`domain`).

Le SQL reste dans les `repositories` ; le `domain` (calcul du score, badges) ne
dépend ni de la base, ni du réseau, ni de FastAPI, ce qui le rend testable sans
infrastructure. Le score est **recalculé à la volée et jamais stocké** : seule
la règle (référentiel v1.0) est figée, et chaque réponse expose
`version_referentiel`. Toutes les formulations à caractère médical sont
centralisées dans `app/core/disclaimers.py` (transcription littérale des
guidelines) et ne sont jamais générées par le code ni par le LLM.

### Endpoints IA

Les deux routes IA exigent un jeton JWT (`Authorization: Bearer <jeton>`, obtenu
via `POST /auth/login`) : sans jeton ou avec un jeton invalide, réponse `401`.
Elles exigent aussi que l'accès IA du compte ait été validé par une admin
(colonne `acces_ia`, relue en base à chaque appel) : sinon, réponse `403`.
L'accès se gère depuis la page `/admin` du site ou avec le script
`python -m app.cli` (voir [`docs/deploiement.md`](docs/deploiement.md)).

| Route | Modèle(s) | Comportement |
|---|---|---|
| `POST /ai/chat` | Filet de sécurité + classifieur d'intention + Mistral (RAG) | La question passe d'abord par le filet de sécurité (détresse), puis par le classifieur (`backend/app/ml/intent_classifier.pkl`). Seule l'intention `in_scope` interroge ChromaDB et Mistral ; les quatre autres renvoient un texte validé des guidelines. `422` si la question fait moins de 3 ou plus de 1000 caractères, `503` si un service dépendant est indisponible. |
| `POST /ai/vision` | Qwen3.5-0.8B via llama-server (local, CPU) | Identifie un aliment sur une photo et renvoie son score (`200`). Une photo sans aliment renvoie `200` avec un message vers la recherche par nom. `415` si le fichier n'est pas une image JPEG, PNG ou WebP, `413` au-delà de 5 Mo, `422` si l'image est illisible, `503` si le VLM est indisponible, ou occupé par d'autres photos (avec `Retry-After`). Voir [`docs/services/vlm.md`](docs/services/vlm.md). |

Le classifieur est l'artefact produit par le notebook `02_classifieur.ipynb`
(dépôt `alimendo_data_science`), versionné avec ses métadonnées dans
`backend/app/ml/`. scikit-learn est figé à la version d'entraînement (1.9.0).
Si le fichier `.pkl` manque, le routage bascule sur une heuristique par
mots-clés et `GET /health/detail` affiche `"classifieur_intention": "repli_heuristique"`.

## Prérequis

- Docker et Docker Compose
- (optionnel, pour travailler le backend hors conteneur) `uv`

## Installation

```bash
# 1. Cloner le dépôt
git clone https://github.com/SalomeSouque/alimendo_certification_rncp.git
cd alimendo_certification_rncp

# 2. Créer le fichier d'environnement et le compléter
cp .env.example .env
#   Renseigner au minimum : JWT_SECRET_KEY (chaîne longue et aléatoire)
#                           MISTRAL_API_KEY

# 3. Construire et démarrer la stack applicative
#     Le profil « app » est nécessaire : sans lui, seuls db et chromadb
#    démarrent (api et frontend sont sous profils).
docker compose --profile app up --build -d

# 4. Appliquer les migrations (création du schéma dans PostgreSQL)
docker compose exec api uv run alembic upgrade head
```

Services disponibles une fois la stack démarrée :

| Service | URL par défaut |
|---|---|
| API (FastAPI) | http://localhost:8000 — documentation : http://localhost:8000/docs |
| Santé détaillée | http://localhost:8000/health/detail |
| Frontend | http://localhost:3000 |

## Migrations de base de données

```bash
# Appliquer les migrations
docker compose exec api uv run alembic upgrade head

# Générer une nouvelle migration après modification des modèles ORM
docker compose exec api uv run alembic revision --autogenerate -m "description"

# Vérifier la réversibilité (down puis up)
docker compose exec api uv run alembic downgrade base
docker compose exec api uv run alembic upgrade head
```

## Import des données

Remplit PostgreSQL (tables `categorie` et `aliment`) avec la table CIQUAL 2020 nettoyée.
Les spécifications de toutes les sources sont dans [`docs/specs_extraction.md`](docs/specs_extraction.md),
le détail des règles de nettoyage dans [`scripts/README.md`](scripts/README.md).

### Prérequis

| Élément | Détail |
|---|---|
| Python | 3.13 ou plus (`.python-version`) |
| Gestionnaire | [`uv`](https://docs.astral.sh/uv/) |
| Bibliothèques | groupe `data` du `pyproject.toml` racine : `pandas`, `numpy`, `xlrd`, `openpyxl`, `requests` ; dépendances principales : `sqlalchemy`, `psycopg`, `python-dotenv` |
| Base | service `db` du `docker-compose.yml` démarré, migrations appliquées jusqu'à `0002` |
| Configuration | fichier `.env` à la racine : `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT` |
| Réseau | accès à data.gouv.fr (téléchargement de CIQUAL au premier lancement) |

### Commandes

Depuis la racine du dépôt :

```bash
# 1. Installer les dépendances des scripts
uv sync --group data --group dev

# 2. Démarrer la stack et appliquer les migrations (jusqu'à 0002)
docker compose --profile app up -d --build   # --build : embarque la migration 0002
docker compose exec api uv run alembic upgrade head

# 3. Produire le jeu nettoyé (télécharge CIQUAL si absent)
uv run --group data python scripts/ciqual_clean.py

# 4. Importer dans PostgreSQL (relançable sans créer de doublon)
uv run --group data python scripts/import_aliments.py

# 5. Vérifier les comptages (utilisateur et base du .env)
docker compose exec db psql -U alimendo -d alimendo -c "SELECT count(*) FROM aliment;"
```

| Option de `import_aliments.py` | Défaut | Effet |
|---|---|---|
| `--csv` | `data/ciqual/clean/aliments_ciqual_2020_clean.csv` | Fichier à importer |
| `--host` | `localhost` | Hôte PostgreSQL vu depuis ta machine |
| `--port` | `POSTGRES_PORT` du `.env` | Port publié par Docker |

**Fonctionnement** : une seule transaction (en cas d'erreur, rien n'est écrit) ; catégories insérées
avant les aliments (clé étrangère) ; aliments insérés ou mis à jour selon `code_ciqual`
(`INSERT ... ON CONFLICT DO UPDATE`), donc une relance ne crée aucun doublon. Le log affiche les
comptages avant et après. Codes de sortie : `0` succès, `1` erreur (CSV absent ou invalide, base
injoignable, migration manquante).

Résultat attendu sur CIQUAL 2020 : **3 184 aliments** et **11 catégories**.

### Requêtes d'extraction

Les requêtes SQL d'extraction (aliments, journal du VLM) sont dans `sql/`, exécutées par
`scripts/run_extractions.py`. Choix, optimisations et mesures : [`docs/requetes.md`](docs/requetes.md).

```bash
uv run python scripts/run_extractions.py
```

### Open Food Facts

Open Food Facts n'est pas importé : le backend interroge l'API à la demande, par code-barre
(`backend/app/services/openfoodfacts_service.py`). Voir [`docs/specs_extraction.md`](docs/specs_extraction.md), § 5.

## Tests et qualité

```bash
# Lint (depuis backend/, sans installer tout le projet)
uvx ruff check

# Tests en local, depuis backend/ (l'image Docker n'embarque pas les tests)
cd backend
uv sync --group dev
uv run pytest tests -q
```

La CI GitHub Actions (`.github/workflows/ci.yml`) exécute lint + tests pour le
frontend et le backend à chaque push et pull request vers `develop` ou `main` ;
une PR rouge ne peut pas être fusionnée. Étapes, déclencheurs, protection des
branches et débogage : [`docs/ci.md`](docs/ci.md). Les tests du backend
portent sur le domaine métier pur (score, badges), le routage d'intention à 5
classes, la conformité des formulations médicales et le contrôle d'accès — aucun
ne nécessite de base de données.
Une seconde chaîne, `.github/workflows/ml-intent.yml`, valide les données,
réentraîne le classifieur d'intention et publie son rapport d'évaluation sur
chaque PR qui le concerne : voir [`docs/ci_ml.md`](docs/ci_ml.md).

Le monitorage de l'application et des modèles (métriques, seuils, alertes,
installation) est décrit dans [`docs/monitoring.md`](docs/monitoring.md) :
`docker compose --profile app --profile monitoring up -d`, puis Grafana sur
http://localhost:3001.

Le service Mistral (chatbot) a sa propre documentation et ses tests de
validation sur le vrai service : [`docs/services/mistral.md`](docs/services/mistral.md).

## Déploiement en production

La production tourne sur un serveur Linux, derrière le reverse proxy Traefik de
l'hébergeur, qui gère le HTTPS. Elle utilise ses propres fichiers :

| Fichier | Rôle |
|---|---|
| `docker-compose.prod.yml` | Stack de production : réseau privé pour les bases, routage Traefik (`/api` → API, `/` → frontend), page de maintenance de repli |
| `.env.prod.example` | Modèle du `.env` du serveur (jamais versionné) |
| `deploy/deploy.sh <tag> [--sans-front]` | Déploiement, mise à jour et retour arrière ; `--sans-front` garde la page de maintenance |
| `deploy/verif_ouverture.sh` | Checklist technique d'ouverture, à lancer sur le serveur |
| `deploy/backup_db.sh`, `deploy/restore_db.sh` | Sauvegarde quotidienne et restauration de la base |
| `deploy/maintenance/` | Page 503 affichée automatiquement quand l'application est arrêtée |

À chaque push sur `develop` ou `main`, une fois les tests passés, la CI publie
les images `alimendo-api` et `alimendo-frontend` sur GHCR, taguées
`sha-<commit>` : c'est ce tag qu'on déploie. Procédure complète :
[`docs/deploiement.md`](docs/deploiement.md).

## Variables d'environnement

Toutes les variables sont décrites dans `.env.example`. Les principales :

| Variable | Rôle |
|---|---|
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | Accès PostgreSQL |
| `POSTGRES_PORT` | Port **hôte** de PostgreSQL (le conteneur reste sur 5432) |
| `JWT_SECRET_KEY` | Clé de signature des jetons JWT (secret, jamais commité) |
| `MISTRAL_API_KEY` | Clé de l'API Mistral (chatbot RAG) |
| `BCRYPT_ROUNDS` | Coût du hachage bcrypt |
| `CHROMADB_PORT`, `FRONTEND_PORT`, `FASTAPI_PORT`, `VLM_PORT` | Ports hôte des services |
| `VLM_*` | Appel au VLM par l'API et lancement de llama-server : voir `.env.example` et `docs/services/vlm.md` § 4 |
| `GRAFANA_PORT`, `GRAFANA_ADMIN_PASSWORD`, `DISCORD_WEBHOOK_URL`, `MISTRAL_BUDGET_TOKENS_JOUR` | Monitorage : voir `docs/monitoring.md` § 8.2 |

Aucun secret ne doit figurer dans le code ou les commits : seul `.env.example`
(sans valeurs sensibles) est versionné.

## Dépannage

**`docker compose up` ne démarre que `db` et `chromadb`.** C'est normal : `api`
et `frontend` sont sous le profil `app`. Utilise `docker compose --profile app up`.
Le VLM est sous le profil `ai` : `docker compose --profile app --profile ai up`.

**`[Errno 98] address already in use` sur le port 8000.** Le conteneur `api`
occupe déjà ce port. Inutile de lancer `uvicorn` en local en plus — l'API tourne
dans Docker. Pour un `uvicorn` local, arrête d'abord la stack ou choisis un autre
port (`--port 8010`).

**`Bind for 0.0.0.0:5432 failed: port is already allocated`.** Un autre
PostgreSQL (autre projet) occupe le port. Change `POSTGRES_PORT` dans `.env` ; le
port interne du conteneur, lui, reste 5432.

**`psql: role "root" does not exist`.** Les variables `$POSTGRES_USER` /
`$POSTGRES_DB` doivent être évaluées **dans** le conteneur, pas dans ton shell :

```bash
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\dt"'
```

## Accessibilité de la documentation

La documentation technique (ce README et le dossier [`docs/`](docs/)) suit les
recommandations de l'association Valentin Haüy et du guide AcceDe d'Atalan : titres
hiérarchisés et sommaire avec liens, tableaux simples avec une ligne d'en-tête, schémas
dessinés en caractères toujours suivis d'une description en texte, intitulés de lien
explicites, aucune information transmise par la couleur seule. Chaque document principal
se termine par une section « Accessibilité de ce document » qui détaille son cas.

La structure est vérifiée automatiquement, depuis la racine du dépôt :

```bash
npx markdownlint-cli2
```

La configuration, [`.markdownlint-cli2.jsonc`](.markdownlint-cli2.jsonc), n'active que les
règles liées à l'accessibilité : niveaux de titres, faux titres en gras, liens du sommaire,
intitulés de lien, textes alternatifs, régularité des tableaux. Les règles de style
(longueur des lignes, espaces dans les tableaux) sont volontairement désactivées : elles ne
changent rien pour un lecteur d'écran. Ce qu'un outil ne peut pas juger (clarté des
intitulés, fidélité de la description des schémas) est relu à la main.

## Sources et références

- Score : approche inspirée du *Dietary Inflammatory Index* (Shivappa N. et al.,
  *Public Health Nutrition*, 2014). Les coefficients officiels du DII étant
  propriétaires, ce score n'en est pas une reproduction.
- Données de composition : table **CIQUAL 2020** (ANSES) et base **Open Food Facts**.
- Badges nutritionnels fer et magnésium : seuils du Règlement **UE 1169/2011**
  (annexe XIII).