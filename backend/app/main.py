"""Point d'entrée de l'API Alimendo.

Lancement en développement :
    uv run uvicorn app.main:app --reload --port 8000
Documentation interactive : http://localhost:8000/docs
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.core import metriques
from app.core.config import get_app_settings, get_ollama_settings
from app.core.logging_config import configurer_logging
from app.db.session import dispose_engine, init_engine
from app.domain.score import referentiel_est_pret
from app.routers import admin, ai, auth, health, score, search
from app.services import chroma_service, embedding_service

logger = logging.getLogger(__name__)

# Description de chaque groupe de routes dans la documentation OpenAPI.
TAGS_OPENAPI = [
    {"name": "santé", "description": "Sondes de monitoring. Public."},
    {
        "name": "authentification",
        "description": "Inscription et connexion (publiques), utilisateur courant (JWT).",
    },
    {"name": "recherche", "description": "Aliments CIQUAL stockés en base. Public."},
    {
        "name": "score",
        "description": (
            "Score d'un aliment CIQUAL ou d'un produit Open Food Facts "
            "(interrogé à la demande). Public."
        ),
    },
    {
        "name": "intelligence artificielle",
        "description": (
            "Chatbot RAG et reconnaissance photo. JWT obligatoire et accès "
            "validé par une admin (403 sinon)."
        ),
    },
    {
        "name": "admin",
        "description": "Validation de l'accès IA des comptes. Rôle admin obligatoire.",
    },
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Gère le démarrage et l'arrêt propres de l'application.

    Au démarrage : création du pool de connexions, vérification que le
    référentiel de score est exploitable et chargement du modèle d'embeddings
    en arrière-plan.
    """
    settings = get_app_settings()
    configurer_logging(settings.log_level)
    logger.info("démarrage de l'API Alimendo (environnement=%s)", settings.environment)

    init_engine()

    if not referentiel_est_pret():
        logger.warning(
            "Les repères de normalisation du score sont absents ou incomplets : "
            "les routes de score renverront une erreur tant que "
            "app/domain/score/reperes_v1_0.json n'est pas renseigné."
        )

    # Thread séparé : l'API répond (et passe son healthcheck) pendant les
    # quelques secondes de chargement, au lieu de les faire payer à la
    # première question posée au chatbot.
    threading.Thread(
        target=_prechauffer_embeddings, name="prechauffage-embeddings", daemon=True
    ).start()

    # Monitorage (C20) : état des dépendances, relu toutes les 30 secondes.
    verification = asyncio.create_task(
        metriques.boucle_verification(_verifications_dependances()),
        name="verification-dependances",
    )

    yield

    logger.info("arrêt de l'API Alimendo")
    verification.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await verification
    await dispose_engine()


def _verifications_dependances() -> dict[str, metriques.Verification]:
    """Vérifications des dépendances suivies par `alimendo_dependance_disponible`.

    Ce sont les mêmes contrôles que `/health/detail`, plus Ollama. Le client
    de ChromaDB est synchrone : il tourne dans un thread pour ne pas bloquer
    la boucle d'événements.
    """

    async def base_de_donnees() -> bool:
        async with init_engine().connect() as connexion:
            await asyncio.wait_for(
                connexion.execute(text("SELECT 1")),
                timeout=metriques.DELAI_VERIFICATION_SECONDES,
            )
        return True

    async def index_vectoriel() -> bool:
        return await asyncio.to_thread(chroma_service.est_disponible)

    async def ollama() -> bool:
        return await metriques.ollama_repond(get_ollama_settings().base_url)

    return {
        "base_de_donnees": base_de_donnees,
        "index_vectoriel": index_vectoriel,
        "ollama": ollama,
    }


def _prechauffer_embeddings() -> None:
    """Charge le modèle d'embeddings sans jamais faire échouer le démarrage.

    En cas d'échec, le chatbot reste disponible : le chargement sera retenté
    à la première question, qui recevra un 503 s'il échoue encore.
    """
    try:
        embedding_service.prechauffer()
        logger.info("modèle d'embeddings préchargé")
    except Exception:  # un échec ici ne doit pas arrêter l'API
        logger.exception("préchargement du modèle d'embeddings impossible")


def creer_application() -> FastAPI:
    """Construit l'application FastAPI.

    Passer par une fabrique plutôt que par un objet global facilite les tests :
    on peut instancier une application neuve par scénario.
    """
    settings = get_app_settings()

    application = FastAPI(
        title="Alimendo : API",
        description=(
            "API du projet étudiant Alimendo. Score inflammatoire des aliments "
            "et assistant documentaire sur l'endométriose.\n\n"
            "Projet étudiant à but pédagogique, sans expertise médicale.\n\n"
            "Règles d'accès : la santé, l'inscription, la connexion, la recherche "
            "et le score sont publics. `/auth/me`, `/ai` et `/admin` exigent un "
            "jeton JWT (`Authorization: Bearer <jeton>`), obtenu par `/auth/login` "
            "ou `/auth/register` et valable 60 minutes par défaut. `/ai` exige "
            "en plus un accès validé par une admin, `/admin` le rôle admin. "
            "Détail : docs/api.md."
        ),
        version="0.1.0",
        openapi_tags=TAGS_OPENAPI,
        lifespan=lifespan,
        # Documentation désactivée hors développement : elle expose la cartographie
        # complète de l'API. openapi_url aussi : sans lui, /openapi.json resterait public.
        docs_url="/docs" if settings.is_local else None,
        openapi_url="/openapi.json" if settings.is_local else None,
        redoc_url=None,
    )

    # CORS restreint aux origines déclarées : le frontend appelle l'API depuis
    # un autre port (et un autre domaine en production).
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    application.include_router(health.router)
    application.include_router(auth.router)
    application.include_router(search.router)
    application.include_router(score.router)
    application.include_router(ai.router)
    application.include_router(admin.router)

    # Métriques HTTP et route /metrics (docs/monitoring.md).
    metriques.instrumenter(application)

    return application


app = creer_application()