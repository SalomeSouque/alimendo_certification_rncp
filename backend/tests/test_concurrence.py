"""Incident E5 : une rafale d'inscriptions ou de connexions fige toute l'API.

Ces tests reproduisent l'incident sans base de données ni réseau : ils
vérifient que la sonde `/health` reste rapide pendant que plusieurs hachages
de mot de passe sont en cours.

Pourquoi forcer un hachage lent ? Les tests tournent avec `BCRYPT_ROUNDS=4`
(conftest.py) : un hachage dure alors environ 1 ms, et le blocage passe
inaperçu. En production, avec 12 tours, il dure environ 300 ms. On remplace
donc `bcrypt.hashpw` et `bcrypt.checkpw` par des versions qui attendent
300 ms avec `time.sleep`. Comme bcrypt, `time.sleep` bloque le fil qui
l'appelle sans occuper le GIL. La durée ne dépend pas de la machine, ce qui
rend le test stable en CI.

Principe de la mesure : on lance plusieurs requêtes en même temps, puis on
prévoit un appel à `/health` 50 ms plus tard. On mesure le retard de sa
réponse par rapport à l'instant prévu. Si la boucle d'événements est bloquée,
la sonde attend la fin de tous les hachages (5 × 300 ms ≈ 1,5 s). Sinon, elle
répond en quelques millisecondes.

`httpx.ASGITransport` appelle l'application dans la même boucle d'événements
que le test, sans lancer le lifespan : ni base, ni modèle d'embeddings.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import bcrypt
import httpx
import pytest

from app.main import app
from app.repositories import user_repository

# Durée d'un hachage bcrypt à 12 tours, mesurée par l'audit du 08/12 (240 à 310 ms).
DUREE_HACHAGE_SIMULEE = 0.3

# Nombre de requêtes lancées en même temps.
REQUETES_SIMULTANEES = 5

# Délai entre le lancement de la rafale et l'appel prévu à /health.
DELAI_SONDE = 0.05

# Retard maximal accepté pour la sonde : moins d'un seul hachage.
# Avec la boucle bloquée, on mesure environ 1,45 s ; débloquée, quelques ms.
RETARD_MAX_SONDE = 0.25

MOT_DE_PASSE = "motdepasse-correct"

# Hash calculé une fois, avec le vrai bcrypt (4 tours), avant tout ralentissement.
HASH_DU_COMPTE = bcrypt.hashpw(MOT_DE_PASSE.encode(), bcrypt.gensalt(rounds=4)).decode()


@pytest.fixture
def hachage_lent(monkeypatch) -> None:
    """Rend bcrypt aussi lent qu'en production, sans dépendre du processeur."""
    hashpw_original = bcrypt.hashpw
    checkpw_original = bcrypt.checkpw

    def hashpw_lent(mot_de_passe: bytes, sel: bytes) -> bytes:
        time.sleep(DUREE_HACHAGE_SIMULEE)
        return hashpw_original(mot_de_passe, sel)

    def checkpw_lent(mot_de_passe: bytes, hache: bytes) -> bool:
        time.sleep(DUREE_HACHAGE_SIMULEE)
        return checkpw_original(mot_de_passe, hache)

    monkeypatch.setattr(bcrypt, "hashpw", hashpw_lent)
    monkeypatch.setattr(bcrypt, "checkpw", checkpw_lent)


def _faux_compte() -> SimpleNamespace:
    """Compte minimal lu par le service d'authentification."""
    return SimpleNamespace(
        id_utilisateur=7,
        email="flood@flood.example",
        password=HASH_DU_COMPTE,
        role=SimpleNamespace(libelle="user"),
        last_login=None,
        acces_ia=False,
    )


async def _retard_de_la_sonde(route: str, corps: dict[str, object]) -> float:
    """Lance la rafale sur `route` et renvoie le retard de /health, en secondes."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        debut = time.perf_counter()
        instant_prevu = debut + DELAI_SONDE

        async def sonde() -> float:
            await asyncio.sleep(DELAI_SONDE)
            reponse = await client.get("/health")
            assert reponse.status_code == 200
            return time.perf_counter() - instant_prevu

        rafale = [client.post(route, json=corps) for _ in range(REQUETES_SIMULTANEES)]
        *reponses, retard = await asyncio.gather(*rafale, sonde())

    # La rafale doit vraiment avoir haché : sinon le test ne prouverait rien.
    assert all(r.status_code in (200, 201) for r in reponses), [
        r.status_code for r in reponses
    ]
    return retard


@pytest.mark.parametrize(
    ("route", "corps"),
    [
        (
            "/auth/register",
            {
                "email": "flood@flood.example",
                "password": MOT_DE_PASSE,
                "consentement": True,
            },
        ),
        ("/auth/login", {"email": "flood@flood.example", "password": MOT_DE_PASSE}),
    ],
    ids=["inscription", "connexion"],
)
def test_health_reste_rapide_pendant_une_rafale(
    session_factice, hachage_lent, monkeypatch, route, corps
):
    """/health répond en moins d'un hachage pendant 5 inscriptions ou connexions."""
    compte = _faux_compte()
    if route == "/auth/register":
        monkeypatch.setattr(
            user_repository, "get_by_email", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(user_repository, "creer", AsyncMock(return_value=compte))
    else:
        monkeypatch.setattr(
            user_repository, "get_by_email", AsyncMock(return_value=compte)
        )
        monkeypatch.setattr(user_repository, "enregistrer_connexion", AsyncMock())

    retard = asyncio.run(_retard_de_la_sonde(route, corps))

    assert retard < RETARD_MAX_SONDE, (
        f"/health a répondu avec {retard * 1000:.0f} ms de retard pendant "
        f"{REQUETES_SIMULTANEES} requêtes sur {route} (maximum accepté : "
        f"{RETARD_MAX_SONDE * 1000:.0f} ms). Le hachage bcrypt bloque la boucle "
        "d'événements : toutes les autres requêtes attendent."
    )
