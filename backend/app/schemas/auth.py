"""Schémas Pydantic de l'authentification.


* `POST /auth/login` -> `{ "access_token": ..., "user": { "id", "email", "role", "acces_ia" } }`
* `GET  /auth/me`    -> `{ "id", "email", "role", "acces_ia" }`

Ne pas modifier ces noms de champs sans mettre à jour `services/auth.js` côté
React : permet de basculer `VITE_AUTH_MOCK=false` sans toucher aux pages.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

# bcrypt ne prend en compte que les 72 premiers octets d'un mot de passe, et la
# version 5 lève ValueError au-delà (erreur 500 à l'inscription avant ce contrôle).
# La limite est en octets UTF-8 : une lettre accentuée en compte 2.
PASSWORD_MAX_OCTETS = 72


class UtilisateurPublic(BaseModel):
    """Représentation d'un utilisateur exposée par l'API.

    Ne contient jamais le hash du mot de passe.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    role: str
    # Vrai quand une admin a validé l'accès aux routes /ai/*.
    acces_ia: bool = False


class LoginRequest(BaseModel):
    """Corps de `POST /auth/login`."""

    email: EmailStr
    password: str = Field(min_length=1)


class RegisterRequest(BaseModel):
    """Corps de `POST /auth/register`.

    La longueur minimale de 8 caractères (OWASP A07)
    Aucune règle de complexité imposée (déconseillées au profit de la longueur.)
    Longueur maximale : 72 octets UTF-8, la limite de bcrypt (`PASSWORD_MAX_OCTETS`).
    Au-delà, refus 422 plutôt qu'une troncature silencieuse.

    `consentement` doit valoir `true` : consentement explicite (RGPD art. 9.2.a),
    car un compte sur un service dédié à l'endométriose peut révéler une
    information de santé (CJUE, 1er août 2022, C-184/20). Toute autre valeur,
    ou son absence, renvoie 422 : aucun compte ne peut exister sans consentement,
    la date de création du compte (`created_at`) vaut donc date du consentement.
    """

    email: EmailStr
    password: str = Field(min_length=8, max_length=PASSWORD_MAX_OCTETS)
    consentement: Literal[True] = Field(
        description="Consentement explicite au traitement (RGPD art. 9.2.a). Doit valoir true."
    )

    @field_validator("password")
    @classmethod
    def _password_au_plus_72_octets(cls, valeur: str) -> str:
        """Refuse un mot de passe que bcrypt ne pourrait pas hacher en entier."""
        if len(valeur.encode("utf-8")) > PASSWORD_MAX_OCTETS:
            raise ValueError(
                f"Le mot de passe dépasse {PASSWORD_MAX_OCTETS} octets "
                "(une lettre accentuée en compte 2)."
            )
        return valeur


class TokenResponse(BaseModel):
    """Réponse de `POST /auth/login`"""

    access_token: str
    token_type: str = "bearer"
    user: UtilisateurPublic