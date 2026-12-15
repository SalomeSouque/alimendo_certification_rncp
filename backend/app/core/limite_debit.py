"""Limitation de débit en mémoire (incident #56, OWASP API4).

Principe : pour chaque clé (une adresse IP ou un compte), on garde les instants
des requêtes acceptées pendant la fenêtre. Quand la fenêtre est pleine, la
requête est refusée en 429, avec l'en-tête `Retry-After` et un message en
français. Une requête refusée n'est pas comptée : la personne retrouve l'accès
dès que la plus ancienne requête sort de la fenêtre.

Pourquoi en mémoire, sans bibliothèque ni Redis : l'API tourne en un seul
processus (un worker uvicorn), donc toutes les requêtes voient les mêmes
compteurs. Limites connues :
- les compteurs repartent à zéro au redémarrage de l'API ;
- le jour où l'API passe à plusieurs workers ou plusieurs serveurs, il faudra
  un stockage partagé (Redis, par exemple).

Pourquoi aucun verrou n'est nécessaire : la vérification et l'enregistrement
ne contiennent aucun `await`. La boucle d'événements ne peut donc pas passer à
une autre requête entre les deux.

Valeurs décidées le 08/12/2026 (issue #56). Objectif : une personne qui abuse
ne bloque qu'elle-même, et ne vide pas le budget Mistral commun (10 € par mois,
environ 550 questions par jour pour tout le monde).
"""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from app.core.security import CurrentUser, get_current_user

logger = logging.getLogger(__name__)

MINUTE = 60.0
JOUR = 24 * 60 * MINUTE

# Inscription et connexion : par adresse IP. Limites larges, pour qu'une IP
# partagée (box familiale, réseau d'entreprise) ne gêne personne.
INSCRIPTIONS_PAR_IP_PAR_MINUTE = 5
CONNEXIONS_PAR_IP_PAR_MINUTE = 10
# Plafond global des inscriptions : tient même si un bot change d'IP ou en
# falsifie une, et borne le nombre de faux comptes créés.
INSCRIPTIONS_PAR_MINUTE_TOUTES_IP = 30

# Routes IA : par compte (le compte est connu, l'accès a été validé).
QUESTIONS_PAR_MINUTE = 10
QUESTIONS_PAR_JOUR = 150
PHOTOS_PAR_MINUTE = 5
PHOTOS_PAR_JOUR = 40

# Au-delà de ce nombre de clés suivies, on retire celles dont la fenêtre est
# vide. Borne la mémoire si un bot envoie des milliers d'IP différentes.
MAX_CLES_SUIVIES = 10_000

# Une ligne de log au plus par limite et par minute. Un bot refusé peut envoyer
# des centaines de requêtes par seconde : une ligne par refus remplirait les
# 30 Mo de logs de Docker en quelques minutes et effacerait les logs utiles.
INTERVALLE_LOG_SECONDES = 60.0

MESSAGE_TROP_RAPIDE = "Trop de demandes en peu de temps. Réessayez dans {attente}."


def formater_attente(secondes: float) -> str:
    """Durée d'attente lisible : « 40 secondes », « 3 minutes », « environ 5 heures »."""
    secondes = max(1, math.ceil(secondes))
    if secondes < 60:
        return f"{secondes} seconde{'s' if secondes > 1 else ''}"
    if secondes < 3600:
        minutes = math.ceil(secondes / 60)
        return f"{minutes} minute{'s' if minutes > 1 else ''}"
    heures = math.ceil(secondes / 3600)
    return f"environ {heures} heure{'s' if heures > 1 else ''}"


class LimiteDebit:
    """Au plus `maximum` requêtes par clé sur une fenêtre glissante."""

    def __init__(
        self,
        nom: str,
        maximum: int,
        fenetre_secondes: float,
        message: str = MESSAGE_TROP_RAPIDE,
        horloge: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        Args:
            nom: nom court, écrit dans les logs quand la limite est atteinte.
            maximum: nombre de requêtes acceptées par clé sur la fenêtre.
            fenetre_secondes: durée de la fenêtre glissante.
            message: message du 429 ; `{attente}` est remplacé par la durée.
            horloge: source du temps, remplaçable dans les tests.
        """
        self.nom = nom
        self.maximum = maximum
        self.fenetre = fenetre_secondes
        self.message = message
        self.horloge = horloge
        self._instants: dict[str, deque[float]] = {}
        self._refus_non_signales = 0
        self._dernier_log: float | None = None

    def attente(self, cle: str) -> float:
        """Secondes à attendre avant que `cle` puisse passer (0 si elle peut passer)."""
        instants = self._purger(cle, self.horloge())
        if len(instants) < self.maximum:
            return 0.0
        return instants[0] + self.fenetre - self.horloge()

    def enregistrer(self, cle: str) -> None:
        """Compte une requête acceptée pour `cle`."""
        maintenant = self.horloge()
        self._instants.setdefault(cle, deque()).append(maintenant)
        if len(self._instants) > MAX_CLES_SUIVIES:
            for autre in list(self._instants):
                self._purger(autre, maintenant)

    def signaler_refus(self) -> None:
        """Journalise les refus, en une ligne par minute au plus.

        Ni IP ni identifiant de compte dans les logs : seulement le nom de la
        limite et le nombre de refus.
        """
        self._refus_non_signales += 1
        maintenant = self.horloge()
        if (
            self._dernier_log is None
            or maintenant - self._dernier_log >= INTERVALLE_LOG_SECONDES
        ):
            logger.warning(
                "limite de débit atteinte : %s (%d refus depuis le dernier message)",
                self.nom,
                self._refus_non_signales,
            )
            self._refus_non_signales = 0
            self._dernier_log = maintenant

    def vider(self) -> None:
        """Oublie toutes les requêtes comptées (utilisé par les tests)."""
        self._instants.clear()
        self._refus_non_signales = 0
        self._dernier_log = None

    def _purger(self, cle: str, maintenant: float) -> deque[float]:
        """Retire les instants sortis de la fenêtre ; oublie la clé si plus rien."""
        instants = self._instants.get(cle, deque())
        while instants and instants[0] <= maintenant - self.fenetre:
            instants.popleft()
        if not instants:
            self._instants.pop(cle, None)
        return instants


INSCRIPTION_PAR_IP = LimiteDebit(
    "inscription_par_ip", INSCRIPTIONS_PAR_IP_PAR_MINUTE, MINUTE
)
INSCRIPTION_TOUTES_IP = LimiteDebit(
    "inscription_toutes_ip",
    INSCRIPTIONS_PAR_MINUTE_TOUTES_IP,
    MINUTE,
    message="Les inscriptions sont momentanément très nombreuses. Réessayez dans {attente}.",
)
CONNEXION_PAR_IP = LimiteDebit("connexion_par_ip", CONNEXIONS_PAR_IP_PAR_MINUTE, MINUTE)
QUESTIONS_PAR_COMPTE_MINUTE = LimiteDebit(
    "chat_par_minute", QUESTIONS_PAR_MINUTE, MINUTE
)
QUESTIONS_PAR_COMPTE_JOUR = LimiteDebit(
    "chat_par_jour",
    QUESTIONS_PAR_JOUR,
    JOUR,
    message=(
        f"Vous avez atteint la limite de {QUESTIONS_PAR_JOUR} questions sur 24 heures. "
        "Réessayez dans {attente}."
    ),
)
PHOTOS_PAR_COMPTE_MINUTE = LimiteDebit("photo_par_minute", PHOTOS_PAR_MINUTE, MINUTE)
PHOTOS_PAR_COMPTE_JOUR = LimiteDebit(
    "photo_par_jour",
    PHOTOS_PAR_JOUR,
    JOUR,
    message=(
        f"Vous avez atteint la limite de {PHOTOS_PAR_JOUR} photos sur 24 heures. "
        "En attendant, la recherche par nom reste disponible. Réessayez dans {attente}."
    ),
)

TOUTES_LES_LIMITES = (
    INSCRIPTION_PAR_IP,
    INSCRIPTION_TOUTES_IP,
    CONNEXION_PAR_IP,
    QUESTIONS_PAR_COMPTE_MINUTE,
    QUESTIONS_PAR_COMPTE_JOUR,
    PHOTOS_PAR_COMPTE_MINUTE,
    PHOTOS_PAR_COMPTE_JOUR,
)


def appliquer(*controles: tuple[LimiteDebit, str]) -> None:
    """Vérifie toutes les limites, puis compte la requête dans chacune.

    On vérifie tout avant d'enregistrer quoi que ce soit : une requête refusée
    par une limite n'est comptée dans aucune autre.

    Raises:
        HTTPException: 429 avec `Retry-After` si une limite est atteinte. Le
            message est celui de la limite qui impose l'attente la plus longue.
    """
    attentes = [(limite.attente(cle), limite) for limite, cle in controles]
    attente, limite = max(attentes, key=lambda paire: paire[0])
    if attente > 0:
        limite.signaler_refus()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=limite.message.format(attente=formater_attente(attente)),
            headers={"Retry-After": str(math.ceil(attente))},
        )
    for limite, cle in controles:
        limite.enregistrer(cle)


def _adresse_ip(request: Request) -> str:
    """IP du client. En production, uvicorn la lit dans `X-Forwarded-For` posé par Traefik."""
    return request.client.host if request.client else "inconnue"


async def limiter_inscription(request: Request) -> None:
    """Dépendance de `/auth/register` : par IP, et pour toutes les IP ensemble."""
    appliquer(
        (INSCRIPTION_PAR_IP, _adresse_ip(request)), (INSCRIPTION_TOUTES_IP, "toutes")
    )


async def limiter_connexion(request: Request) -> None:
    """Dépendance de `/auth/login` : par IP (freine aussi les essais de mots de passe)."""
    appliquer((CONNEXION_PAR_IP, _adresse_ip(request)))


async def limiter_chat(
    utilisateur: Annotated[CurrentUser, Depends(get_current_user)],
) -> None:
    """Dépendance de `/ai/chat` : par compte, par minute et sur 24 heures."""
    cle = str(utilisateur.id)
    appliquer((QUESTIONS_PAR_COMPTE_MINUTE, cle), (QUESTIONS_PAR_COMPTE_JOUR, cle))


async def limiter_photo(
    utilisateur: Annotated[CurrentUser, Depends(get_current_user)],
) -> None:
    """Dépendance de `/ai/vision` : par compte, par minute et sur 24 heures."""
    cle = str(utilisateur.id)
    appliquer((PHOTOS_PAR_COMPTE_MINUTE, cle), (PHOTOS_PAR_COMPTE_JOUR, cle))
