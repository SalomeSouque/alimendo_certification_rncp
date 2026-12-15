# Image backend Alimendo.
#
# Reproductible : les dépendances viennent de uv.lock, le même fichier que celui de la CI.
# L'image livrée contient donc exactement les versions testées (docs/cd.md § 4).

FROM python:3.13-slim AS base

# UV_PROJECT_ENVIRONMENT : l'environnement virtuel est créé hors de /app, pour ne pas
#   avoir à le passer à l'utilisateur alimendo (un chown -R recopierait torch dans une
#   nouvelle couche de l'image).
# UV_PYTHON_DOWNLOADS=never : uv utilise le Python de l'image, il n'en télécharge pas.
# PATH : python, uvicorn et alembic sont ceux de l'environnement virtuel.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    HF_HOME=/opt/hf-cache \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# uv installé depuis son image officielle
COPY --from=ghcr.io/astral-sh/uv:0.12.2 /uv /usr/local/bin/uv

# libpq nécessaire à psycopg (nettoie cache apt dans la même couche).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*

# Dépendances (couche mise en cache tant que pyproject.toml et uv.lock ne changent pas).
# uv.lock est obligatoire : sans lui, le build échoue au lieu d'installer d'autres versions.
COPY pyproject.toml uv.lock ./

# --locked : échoue si uv.lock ne correspond plus à pyproject.toml (lock oublié après
#   un ajout de dépendance) au lieu d'installer en silence des versions non testées.
# --no-dev : ni pytest ni ruff dans l'image de production.
# --no-install-project : le projet n'est pas un paquet, son code est copié plus bas.
RUN uv sync --locked --no-dev --no-install-project --no-cache

# Après l'installation : un `uv run ...` lancé dans le conteneur (commandes du README)
# utilise l'environnement tel quel, sans tenter de le resynchroniser (pas de
# réinstallation, pas d'écriture dans /opt/venv).
ENV UV_NO_SYNC=1

# Pré-téléchargement modèle embeddings
RUN python -c "from sentence_transformers import SentenceTransformer; \
SentenceTransformer('intfloat/multilingual-e5-base')"

# Code
COPY alembic.ini ./
COPY app ./app

# L'application ne tourne pas en root.
RUN useradd --create-home --uid 1000 alimendo \
    && chown -R alimendo:alimendo /app /opt/hf-cache
USER alimendo

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
