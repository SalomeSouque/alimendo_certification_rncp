"""Tests de la configuration du VLM (critère C8-CR2 : paramétrage du VLM).

But du fichier : prouver que le paramétrage de l'appel au VLM vient bien du
`.env` (aucune valeur en dur dans le code), que les valeurs par défaut sont
celles mesurées sur le serveur, et qu'une valeur absurde est refusée au
démarrage plutôt que de provoquer une erreur obscure au premier appel.

Le modèle, les threads et le contexte se règlent au lancement de llama-server
(docker-compose) : ils ne sont pas lus par l'API.

Aucun appel réseau : on ne teste que la lecture de la configuration.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.core.config import ConfigurationError, get_vlm_settings

VARIABLES_VLM = (
    "VLM_BASE_URL",
    "VLM_TIMEOUT_SECONDS",
    "VLM_CONFIDENCE_THRESHOLD",
    "VLM_IMAGE_MAX_PX",
    "VLM_REQUETES_MAX",
)


@pytest.fixture(autouse=True)
def config_vierge(monkeypatch) -> Iterator[None]:
    """Part d'un environnement sans variable VLM et d'un cache vide.

    `get_vlm_settings` est mis en cache (lru_cache) : sans `cache_clear`,
    un test lirait la configuration construite par le test précédent.
    """
    for nom in VARIABLES_VLM:
        monkeypatch.delenv(nom, raising=False)
    get_vlm_settings.cache_clear()
    yield
    get_vlm_settings.cache_clear()


def test_valeurs_par_defaut():
    settings = get_vlm_settings()

    assert settings.base_url == "http://vlm:8080"
    # 15,6 à 17,1 s par photo sur le serveur, une photo en attente au plus,
    # et moins que le délai du front (57 s).
    assert settings.timeout_seconds == 50.0
    assert settings.confidence_threshold == 0.5
    assert settings.image_max_px == 512
    assert settings.requetes_max == 2


def test_valeurs_lues_depuis_l_environnement(monkeypatch):
    monkeypatch.setenv("VLM_BASE_URL", "http://localhost:8080/")
    monkeypatch.setenv("VLM_TIMEOUT_SECONDS", "45")
    monkeypatch.setenv("VLM_CONFIDENCE_THRESHOLD", "0.7")
    monkeypatch.setenv("VLM_IMAGE_MAX_PX", "384")
    monkeypatch.setenv("VLM_REQUETES_MAX", "1")

    settings = get_vlm_settings()

    # La barre finale est retirée : on construit ensuite base_url + "/v1/chat/completions".
    assert settings.base_url == "http://localhost:8080"
    assert settings.timeout_seconds == 45.0
    assert settings.confidence_threshold == 0.7
    assert settings.image_max_px == 384
    assert settings.requetes_max == 1


@pytest.mark.parametrize(
    ("variable", "valeur"),
    [
        ("VLM_TIMEOUT_SECONDS", "0"),
        ("VLM_TIMEOUT_SECONDS", "-5"),
        ("VLM_TIMEOUT_SECONDS", "deux minutes"),
        ("VLM_CONFIDENCE_THRESHOLD", "1.5"),
        ("VLM_CONFIDENCE_THRESHOLD", "-0.1"),
        ("VLM_IMAGE_MAX_PX", "-1"),
        ("VLM_REQUETES_MAX", "0"),
        ("VLM_REQUETES_MAX", "1.5"),
    ],
)
def test_valeur_invalide_refusee(monkeypatch, variable, valeur):
    monkeypatch.setenv(variable, valeur)

    with pytest.raises(ConfigurationError, match=variable):
        get_vlm_settings()
