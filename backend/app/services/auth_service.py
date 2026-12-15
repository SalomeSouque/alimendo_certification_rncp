"""Service d'authentification : inscription, connexion, émission du jeton."""

from __future__ import annotations

import asyncio
import logging

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, hash_password, verify_password
from app.db.models import Utilisateur
from app.repositories import user_repository
from app.schemas.auth import TokenResponse, UtilisateurPublic

logger = logging.getLogger(__name__)


def _vers_public(utilisateur: Utilisateur) -> UtilisateurPublic:
    """Projette un utilisateur ORM vers sa représentation publique."""
    return UtilisateurPublic(
        id=utilisateur.id_utilisateur,
        email=utilisateur.email,
        role=utilisateur.role.libelle,
        acces_ia=utilisateur.acces_ia,
    )


async def inscrire(
    session: AsyncSession, *, email: str, password: str
) -> TokenResponse:
    """Crée un compte et connecte immédiatement l'utilisatrice.

    Raises:
        HTTPException: 409 si l'email est déjà utilisé.
    """
    email_normalise = email.strip().lower()

    if await user_repository.get_by_email(session, email_normalise):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Un compte existe déjà avec cet email.",
        )

    # bcrypt prend environ 200 ms et ne contient aucun await : appelé ici
    # directement, il figerait toute l'API pendant ce temps (incident #56).
    # to_thread le confie à un fil à part ; bcrypt relâche le GIL pendant le calcul.
    password_hash = await asyncio.to_thread(hash_password, password)
    utilisateur = await user_repository.creer(
        session,
        email=email_normalise,
        password_hash=password_hash,
    )
    await session.commit()

    logger.info("inscription réussie", extra={"utilisateur_id": utilisateur.id_utilisateur})
    return _emettre_jeton(utilisateur)


async def authentifier(
    session: AsyncSession, *, email: str, password: str
) -> TokenResponse:
    """Vérifie les identifiants et émet un jeton d'accès.

    Message d'erreur identique pour email inconnu ou mdp faux (OWASP A07).

    Raises:
        HTTPException: 401 si les identifiants sont invalides.
    """
    utilisateur = await user_repository.get_by_email(session, email)

    # Même raison qu'à l'inscription : la vérification bcrypt sort de la boucle (#56).
    mot_de_passe_valide = utilisateur is not None and await asyncio.to_thread(
        verify_password, password, utilisateur.password
    )
    if not mot_de_passe_valide:
        # Ni l'email saisi, ni le mot de passe, ni le hash : l'email est une
        # donnée personnelle et finirait dans les logs JSON (Loki).
        logger.warning("échec d'authentification")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email ou mot de passe incorrect.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Date de dernière connexion : sert à repérer les comptes inactifs (RGPD).
    await user_repository.enregistrer_connexion(session, utilisateur)
    await session.commit()

    return _emettre_jeton(utilisateur)


async def profil(session: AsyncSession, utilisateur_id: int) -> UtilisateurPublic:
    """Relit le compte en base pour `/auth/me` (rôle et accès IA à jour).

    Raises:
        HTTPException: 401 si le compte n'existe plus.
    """
    utilisateur = await user_repository.get_by_id(session, utilisateur_id)
    if utilisateur is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Compte introuvable, reconnectez-vous.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _vers_public(utilisateur)


def _emettre_jeton(utilisateur: Utilisateur) -> TokenResponse:
    """Fabrique la réponse attendue par le frontend."""
    public = _vers_public(utilisateur)
    token = create_access_token(
        utilisateur_id=public.id, email=public.email, role=public.role
    )
    return TokenResponse(access_token=token, user=public)