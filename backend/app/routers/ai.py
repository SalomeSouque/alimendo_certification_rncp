"""Routes des features IA : JWT obligatoire et accès validé par une admin.

Ce sont les deux seules features derrière un mur de connexion. L'accès est
ouvert compte par compte (`acces_ia`) : la clé Mistral est payante.

"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limite_debit import limiter_chat, limiter_photo
from app.core.security import CurrentUser, get_current_user, require_acces_ia
from app.db.session import get_session
from app.schemas.chat import ChatRequest, ChatResponse, VisionResponse
from app.services import (
    chroma_service,
    embedding_service,
    llm_mistral,
    rag_service,
    vision_service,
)

router = APIRouter(
    prefix="/ai",
    tags=["intelligence artificielle"],
    dependencies=[Depends(require_acces_ia)],
    responses={
        401: {"description": "Jeton absent, invalide ou expiré."},
        403: {"description": "Accès IA pas encore validé par une admin."},
        429: {"description": "Limite de demandes du compte atteinte (par minute ou sur 24 h)."},
        503: {"description": "Service IA (index, embeddings, Mistral ou VLM) indisponible ou occupé."},
    },
)

# Taille maximale acceptée pour une photo d'aliment (5 Mo).
TAILLE_MAX_IMAGE = 5 * 1024 * 1024

# Photo refusée parce que le VLM analyse déjà d'autres photos. 503 et non 429 :
# c'est tout le service qui est saturé, pas ce compte qui abuse. Retry-After
# indique au client quand réessayer (une photo prend environ 16 s).
MESSAGE_VLM_OCCUPE = (
    "Le service photo est très sollicité en ce moment : votre photo n'a pas été "
    "analysée. Réessayez dans une minute, ou utilisez la recherche par nom."
)
DELAI_NOUVEL_ESSAI_SECONDES = 30

# Types d'images acceptés.
TYPES_IMAGE_AUTORISES = frozenset({"image/jpeg", "image/png", "image/webp"})


@router.post(
    "/chat",
    response_model=ChatResponse,
    summary="Poser une question au chatbot",
    dependencies=[Depends(limiter_chat)],
)
async def chat(payload: ChatRequest) -> ChatResponse:
    """Répond à une question à partir du corpus documentaire.

    Raises:
        HTTPException: 503 si l'index vectoriel, le modèle d'embeddings ou le
            service de génération est indisponible. On renvoie un message
            explicite plutôt qu'une 500 brute.
    """
    try:
        return await rag_service.repondre(payload.question)
    except chroma_service.IndexIndisponibleError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="La base documentaire est temporairement indisponible.",
        ) from exc
    except embedding_service.EmbeddingIndisponibleError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Le service de recherche documentaire est temporairement indisponible.",
        ) from exc
    except llm_mistral.LLMIndisponibleError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Le service de réponse est temporairement indisponible, réessayez dans un instant.",
        ) from exc


@router.post(
    "/vision",
    response_model=VisionResponse,
    summary="Identifier un aliment sur une photo",
    dependencies=[Depends(limiter_photo)],
    responses={
        413: {"description": "Image de plus de 5 Mo."},
        415: {"description": "Format non supporté (JPEG, PNG ou WebP attendu)."},
        422: {"description": "Fichier illisible : ce n'est pas une image valide."},
    },
)
async def vision(
    session: Annotated[AsyncSession, Depends(get_session)],
    utilisateur: Annotated[CurrentUser, Depends(get_current_user)],
    image: Annotated[UploadFile, File(description="Photo d'un aliment brut")],
) -> VisionResponse:
    """Identifie un aliment brut à partir d'une photo et renvoie son score.

    La réponse est toujours un 200 quand le VLM a répondu, même si aucun
    aliment n'est reconnu : `statut` et `message` décrivent alors l'issue.
    L'image n'est jamais stockée.

    Raises:
        HTTPException: 415 si le type de fichier n'est pas une image autorisée,
            413 si l'image dépasse la taille maximale,
            422 si le fichier n'est pas une image lisible,
            503 si le VLM est déjà occupé par d'autres photos (avec
            l'en-tête Retry-After), injoignable, trop lent ou en erreur.
    """
    if image.content_type not in TYPES_IMAGE_AUTORISES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Format d'image non supporté. Utilisez JPEG, PNG ou WebP.",
        )

    contenu = await image.read()
    if len(contenu) > TAILLE_MAX_IMAGE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Image trop volumineuse (5 Mo maximum).",
        )

    try:
        return await vision_service.analyser_image(session, contenu)
    except vision_service.ImageInvalideError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Le fichier envoyé n'est pas une image lisible.",
        ) from exc
    except vision_service.VLMOccupeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=MESSAGE_VLM_OCCUPE,
            headers={"Retry-After": str(DELAI_NOUVEL_ESSAI_SECONDES)},
        ) from exc
    except vision_service.VLMIndisponibleError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Le service de reconnaissance photo est temporairement "
                "indisponible, essayez la recherche textuelle."
            ),
        ) from exc