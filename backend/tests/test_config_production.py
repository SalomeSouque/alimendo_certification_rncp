"""Réglages propres à la production : la documentation de l'API n'est pas publique.

OWASP API8 / API9 : en production, ni /docs ni /openapi.json ne doivent révéler
la liste des routes. En local, les deux restent disponibles pour le développement.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_app_settings
from app.main import creer_application


@pytest.fixture
def client_selon_environnement(monkeypatch):
    """Fabrique un client sur une application neuve, pour l'environnement demandé."""

    def _fabriquer(environnement: str) -> TestClient:
        monkeypatch.setenv("ENVIRONMENT", environnement)
        get_app_settings.cache_clear()
        return TestClient(creer_application())

    yield _fabriquer
    # Les autres tests retrouvent les réglages par défaut.
    get_app_settings.cache_clear()


@pytest.mark.parametrize("chemin", ["/docs", "/openapi.json"])
def test_documentation_coupee_en_production(client_selon_environnement, chemin):
    client = client_selon_environnement("prod")
    assert client.get(chemin).status_code == 404


@pytest.mark.parametrize("chemin", ["/docs", "/openapi.json"])
def test_documentation_disponible_en_local(client_selon_environnement, chemin):
    client = client_selon_environnement("local")
    assert client.get(chemin).status_code == 200
