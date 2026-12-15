"""Tests des métriques Prometheus (critères C11-CR6 et C20-CR4).

But du fichier : prouver que `/metrics` expose les métriques HTTP et métier
prévues par docs/monitoring.md, que chaque service les alimente, et
qu'aucune donnée de la question n'entre dans une métrique.

Les compteurs Prometheus sont globaux et cumulatifs : chaque test compare
la valeur avant et après l'action, jamais une valeur absolue.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app.core import metriques
from app.main import app
from app.services import intent_service, rag_service


def _valeur(nom: str, **etiquettes: str) -> float:
    """Valeur courante d'une série, 0 si elle n'existe pas encore."""
    return REGISTRY.get_sample_value(nom, etiquettes) or 0.0


# Route /metrics


def test_metrics_expose_les_metriques_http_par_route():
    client = TestClient(app)
    client.get("/health")

    reponse = client.get("/metrics")

    assert reponse.status_code == 200
    assert 'http_requests_total{handler="/health",method="GET",status="2xx"}' in reponse.text
    assert "http_request_duration_seconds_bucket" in reponse.text


def test_tranches_de_duree_contiennent_les_seuils_d_alerte():
    client = TestClient(app)
    client.get("/health")

    texte = client.get("/metrics").text

    for seuil in ("0.5", "2.5", "5.0", "15.0", "30.0"):
        assert f'handler="/health",le="{seuil}",method="GET"' in texte


def test_metrics_absente_de_la_documentation_openapi():
    schema = TestClient(app).get("/openapi.json").json()

    assert "/metrics" not in schema["paths"]


def test_metrics_ne_se_compte_pas_elle_meme():
    client = TestClient(app)
    client.get("/metrics")

    assert 'handler="/metrics"' not in client.get("/metrics").text


# Classifieur d'intention


def test_routage_par_le_filet_compte_sans_confiance():
    avant = _valeur(
        "alimendo_intent_predictions_total", intent="detresse_urgence", source="safety_net"
    )
    observations_avant = _valeur("alimendo_intent_confidence_count")

    intent_service.router("au secours je ne sais plus quoi faire")

    assert _valeur(
        "alimendo_intent_predictions_total", intent="detresse_urgence", source="safety_net"
    ) == avant + 1
    # La confiance n'est suivie que pour les décisions du modèle.
    assert _valeur("alimendo_intent_confidence_count") == observations_avant


def test_routage_par_le_modele_compte_et_observe_la_confiance():
    if not intent_service.modele_est_charge():
        pytest.skip("classifieur absent : le repli heuristique décide")
    observations_avant = _valeur("alimendo_intent_confidence_count")

    resultat = intent_service.router("Est-ce que le curcuma est anti-inflammatoire ?")

    assert resultat.source == "model"
    assert _valeur("alimendo_intent_confidence_count") == observations_avant + 1


def test_aucune_question_dans_les_metriques():
    question = "Question tres personnelle sur ma sante"
    intent_service.router(question)

    texte = TestClient(app).get("/metrics").text

    assert question not in texte
    assert "personnelle" not in texte


# RAG


def test_repli_du_rag_compte(monkeypatch):
    avant = _valeur("alimendo_rag_reponses_total", resultat="repli")
    in_scope = intent_service.Intention.IN_SCOPE
    monkeypatch.setattr(
        rag_service.intent_service,
        "router",
        lambda q: intent_service.ResultatRoutage(
            question=q,
            intent=in_scope,
            source="model",
            confidence=0.9,
            routage=intent_service.ROUTING[in_scope],
        ),
    )
    monkeypatch.setattr(rag_service.embedding_service, "encoder_question", lambda q: [0.0])
    monkeypatch.setattr(
        rag_service.chroma_service,
        "rechercher",
        lambda v: {"documents": [[]], "metadatas": [[]], "distances": [[]]},
    )

    asyncio.run(rag_service.repondre("Quels aliments sont riches en oméga-3 ?"))

    assert _valeur("alimendo_rag_reponses_total", resultat="repli") == avant + 1


# État des dépendances


def test_dependance_en_panne_ou_en_erreur_vaut_zero():
    async def repond() -> bool:
        return True

    async def ne_repond_pas() -> bool:
        return False

    async def plante() -> bool:
        raise ConnectionError("injoignable")

    asyncio.run(
        metriques.verifier_dependances({"a": repond, "b": ne_repond_pas, "c": plante})
    )

    assert _valeur("alimendo_dependance_disponible", dependance="a") == 1
    assert _valeur("alimendo_dependance_disponible", dependance="b") == 0
    assert _valeur("alimendo_dependance_disponible", dependance="c") == 0


@pytest.mark.parametrize(("statut", "attendu"), [(200, True), (503, False)])
def test_vlm_repond_selon_le_statut(monkeypatch, statut, attendu):
    """/health de llama-server : 200 quand le modèle est chargé, 503 pendant le chargement."""
    import httpx

    vrai_client = httpx.AsyncClient
    requetes: list[httpx.Request] = []

    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        requetes.append(requete)
        return httpx.Response(statut, json={"status": "ok"})

    transport = httpx.MockTransport(gestionnaire)
    monkeypatch.setattr(
        metriques.httpx,
        "AsyncClient",
        lambda **options: vrai_client(transport=transport, **options),
    )

    assert asyncio.run(metriques.vlm_repond("http://vlm-test:8080")) is attendu
    assert str(requetes[0].url) == "http://vlm-test:8080/health"


@pytest.mark.parametrize(
    ("valeur", "attendu"),
    [("250000", 250000), ("", 0), ("beaucoup", 0), ("-5", 0)],
)
def test_budget_tokens_lu_dans_l_environnement(monkeypatch, valeur, attendu):
    monkeypatch.setenv("MISTRAL_BUDGET_TOKENS_JOUR", valeur)

    assert metriques.lire_budget_tokens() == attendu


def test_series_metier_existent_a_zero_des_le_demarrage():
    texte = TestClient(app).get("/metrics").text

    for serie in (
        'alimendo_intent_predictions_total{intent="in_scope",source="heuristique_provisoire"}',
        'alimendo_rag_reponses_total{resultat="repli"}',
        'alimendo_llm_requetes_total{statut="erreur"}',
        'alimendo_vlm_analyses_total{resultat="indisponible"}',
    ):
        assert serie in texte
