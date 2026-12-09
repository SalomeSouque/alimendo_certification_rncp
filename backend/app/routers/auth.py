"""Routes d'authentification.

Basculer `VITE_AUTH_MOCK=false` doit suffire, sans toucher aux pages React.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limite_debit import limiter_connexion, limiter_inscription
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_session
from app.schemas.auth import (
    LoginRequest,
    RegisterRequest,
    TokenResponse,
    UtilisateurPublic,
)
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["authentification"])


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Créer un compte",
    dependencies=[Depends(limiter_inscription)],
    responses={
        409: {"description": "Un compte existe déjà avec cet email."},
        429: {"description": "Trop d'inscriptions depuis cette adresse, ou au total."},
    },
)
async def register(
    payload: RegisterRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenResponse:
    """Crée un compte et renvoie directement un jeton d'accès."""
    return await auth_service.inscrire(
        session, email=payload.email, password=payload.password
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Se connecter",
    dependencies=[Depends(limiter_connexion)],
    responses={
        401: {"description": "Email ou mot de passe incorrect."},
        429: {"description": "Trop de tentatives de connexion depuis cette adresse."},
    },
)
async def login(
    payload: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenResponse:
    """Vérifie les identifiants et renvoie un jeton d'accès."""
    return await auth_service.authentifier(
        session, email=payload.email, password=payload.password
    )


@router.get(
    "/me",
    response_model=UtilisateurPublic,
    summary="Utilisateur courant",
    responses={401: {"description": "Jeton absent, invalide ou expiré."}},
)
async def me(
    utilisateur: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> UtilisateurPublic:
    """Renvoie l'utilisateur associé au jeton fourni, relu en base.

    Le frontend appelle cette route au chargement pour savoir si le jeton
    conservé en localStorage est encore valide. Un 401 déconnecte.
    La relecture en base donne `acces_ia` à jour (validation ou révocation).
    """
    return await auth_service.profil(session, utilisateur.id)