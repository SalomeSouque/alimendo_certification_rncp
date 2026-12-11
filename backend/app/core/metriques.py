"""Métriques Prometheus de l'API (monitorage C20 et C11).

Deux familles, décrites dans docs/monitoring.md :

- métriques HTTP (requêtes, statuts, temps de réponse par route), produites
  par `prometheus-fastapi-instrumentator` ;
- métriques métier : état des dépendances, classifieur d'intention, RAG,
  Mistral et VLM, définies ici et alimentées par les services.

Règle de confidentialité : les étiquettes n'ont que des valeurs fixes et en
petit nombre. Jamais de texte de question, d'image, d'email, d'identifiant ni
d'adresse IP dans une métrique.

Les métriques sont créées une seule fois, à l'import du module : le registre
Prometheus refuse deux métriques du même nom.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable

import httpx
from fastapi import FastAPI
from prometheus_client import Counter, Gauge, Histogram
from prometheus_fastapi_instrumentator import Instrumentator, metrics

logger = logging.getLogger(__name__)

# Tranches des histogrammes de durée HTTP. Elles contiennent les seuils
# d'alerte (0,5 · 2,5 · 5 · 15 · 30 s) : sans cela, le p95 ne peut pas être
# comparé aux seuils (docs/monitoring.md § 3.1).
TRANCHES_DUREE_HTTP: tuple[float, ...] = (0.1, 0.25, 0.5, 1, 2.5, 5, 10, 15, 30, 60)

# Tranches des durées d'inférence (Mistral, VLM), plus longues que les requêtes HTTP.
TRANCHES_DUREE_MODELE: tuple[float, ...] = (0.5, 1, 2.5, 5, 10, 15, 20, 30, 45, 60)

# Tranches des confiances (entre 0 et 1). 0,3 est la valeur de référence du
# classifieur (docs/monitoring.md § 4.2).
TRANCHES_CONFIANCE: tuple[float, ...] = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)

# Intervalle de vérification des dépendances, aligné sur la collecte de Prometheus.
INTERVALLE_VERIFICATION_SECONDES = 30
DELAI_VERIFICATION_SECONDES = 5.0

# --- État des dépendances (C20) ------------------------------------------------

DEPENDANCE_DISPONIBLE = Gauge(
    "alimendo_dependance_disponible",
    "1 si la dépendance répond, 0 sinon.",
    ["dependance"],
)

# --- Classifieur d'intention (C11) ----------------------------------------------

INTENT_PREDICTIONS = Counter(
    "alimendo_intent_predictions_total",
    "Questions routées, par intention et par étage de décision.",
    ["intent", "source"],
)
INTENT_CONFIANCE = Histogram(
    "alimendo_intent_confidence",
    "Probabilité de la classe retenue par le modèle (étage « model » seulement).",
    buckets=TRANCHES_CONFIANCE,
)

# --- RAG (C11) -------------------------------------------------------------------

RAG_REPONSES = Counter(
    "alimendo_rag_reponses_total",
    "Réponses du RAG : avec sources, ou repli faute d'extrait pertinent.",
    ["resultat"],
)

# --- Mistral (C11, coût en C20) ---------------------------------------------------

LLM_REQUETES = Counter(
    "alimendo_llm_requetes_total",
    "Appels à Mistral, réussis ou en échec.",
    ["statut"],
)
LLM_DUREE = Histogram(
    "alimendo_llm_duree_secondes",
    "Durée d'un appel à Mistral.",
    buckets=TRANCHES_DUREE_MODELE,
)
LLM_TOKENS = Counter(
    "alimendo_llm_tokens_total",
    "Tokens consommés par les appels à Mistral.",
    ["type"],
)
# Exposé comme métrique parce que Grafana ne lit pas les variables
# d'environnement dans ses règles d'alerte (docs/monitoring.md § 3.2).
LLM_BUDGET_TOKENS_JOUR = Gauge(
    "alimendo_llm_budget_tokens_jour",
    "Budget journalier de tokens Mistral (MISTRAL_BUDGET_TOKENS_JOUR), 0 s'il n'est pas défini.",
)

# --- VLM (C11) ----------------------------------------------------------------------

VLM_ANALYSES = Counter(
    "alimendo_vlm_analyses_total",
    "Analyses de photo, par résultat.",
    ["resultat"],
)
VLM_DUREE = Histogram(
    "alimendo_vlm_duree_secondes",
    "Durée d'un appel au VLM.",
    buckets=TRANCHES_DUREE_MODELE,
)
VLM_CONFIANCE = Histogram(
    "alimendo_vlm_confiance",
    "Confiance déclarée par le VLM (non calibrée : suivre son évolution).",
    buckets=TRANCHES_CONFIANCE,
)



def initialiser_series(compteur: Counter, **valeurs: list[str]) -> None:
    """Crée à 0 chaque combinaison d'étiquettes connue d'avance.

    Sans cela, une série n'apparaît qu'à son premier événement, et
    `increase()` ne compte pas ce premier événement : le premier repli du
    classifieur, par exemple, ne déclencherait jamais son alerte.
    """
    noms = list(valeurs)

    def parcourir(index: int, etiquettes: dict[str, str]) -> None:
        if index == len(noms):
            compteur.labels(**etiquettes)
            return
        for valeur in valeurs[noms[index]]:
            parcourir(index + 1, {**etiquettes, noms[index]: valeur})

    parcourir(0, {})


initialiser_series(RAG_REPONSES, resultat=["sources", "repli"])
initialiser_series(LLM_REQUETES, statut=["succes", "erreur"])
initialiser_series(LLM_TOKENS, type=["entree", "sortie"])


# --- Fonctions appelées par les services -----------------------------------------


def enregistrer_routage(intent: str, source: str, confiance: float) -> None:
    """Compte une question routée ; la confiance n'est suivie que pour le modèle."""
    INTENT_PREDICTIONS.labels(intent=intent, source=source).inc()
    if source == "model":
        INTENT_CONFIANCE.observe(confiance)


def enregistrer_reponse_rag(*, avec_sources: bool) -> None:
    """Compte une réponse du RAG, avec sources ou en repli."""
    RAG_REPONSES.labels(resultat="sources" if avec_sources else "repli").inc()


def enregistrer_appel_llm(
    *,
    succes: bool,
    duree_secondes: float,
    tokens_entree: int | None = None,
    tokens_sortie: int | None = None,
) -> None:
    """Compte un appel à Mistral, sa durée et ses tokens quand ils sont connus."""
    LLM_REQUETES.labels(statut="succes" if succes else "erreur").inc()
    LLM_DUREE.observe(duree_secondes)
    if tokens_entree:
        LLM_TOKENS.labels(type="entree").inc(tokens_entree)
    if tokens_sortie:
        LLM_TOKENS.labels(type="sortie").inc(tokens_sortie)


def enregistrer_duree_vlm(duree_secondes: float) -> None:
    """Enregistre la durée d'un appel au VLM, réussi ou non."""
    VLM_DUREE.observe(duree_secondes)


def enregistrer_analyse_vlm(resultat: str, confiance: float | None = None) -> None:
    """Compte une analyse de photo et, si le VLM l'a donnée, sa confiance.

    Args:
        resultat: `reconnu`, `non_rapproche`, `echec` ou `indisponible`.
        confiance: confiance déclarée par le VLM, absente s'il n'a pas répondu.
    """
    VLM_ANALYSES.labels(resultat=resultat).inc()
    if confiance is not None:
        VLM_CONFIANCE.observe(confiance)


# --- Instrumentation HTTP et vérification des dépendances --------------------------


def instrumenter(application: FastAPI) -> None:
    """Ajoute les métriques HTTP et la route `/metrics` à l'application.

    `/metrics` n'apparaît pas dans la documentation OpenAPI et n'est pas
    comptée dans ses propres métriques. En production, elle n'est pas
    publiée par le proxy (docker-compose.prod.yml).
    """
    instrumentateur = Instrumentator(excluded_handlers=["/metrics"])
    instrumentateur.add(metrics.default(latency_lowr_buckets=TRANCHES_DUREE_HTTP))
    instrumentateur.instrument(application).expose(application, include_in_schema=False)
    LLM_BUDGET_TOKENS_JOUR.set(lire_budget_tokens())


def lire_budget_tokens() -> int:
    """Lit le budget journalier de tokens Mistral ; 0 s'il est absent ou invalide.

    À 0, l'alerte de coût reste muette au lieu de se déclencher à tort.
    """
    brut = os.getenv("MISTRAL_BUDGET_TOKENS_JOUR", "").strip()
    if not brut:
        return 0
    try:
        budget = int(brut)
    except ValueError:
        logger.warning("MISTRAL_BUDGET_TOKENS_JOUR n'est pas un entier : alerte de coût désactivée")
        return 0
    return max(budget, 0)


Verification = Callable[[], Awaitable[bool]]


async def verifier_dependances(verifications: dict[str, Verification]) -> None:
    """Met à jour l'état de chaque dépendance. Une vérification qui lève compte comme une panne."""
    for nom, verifier in verifications.items():
        try:
            disponible = await verifier()
        except Exception:  # noqa: BLE001, une dépendance en panne ne doit pas arrêter la boucle
            disponible = False
        DEPENDANCE_DISPONIBLE.labels(dependance=nom).set(1 if disponible else 0)


async def boucle_verification(verifications: dict[str, Verification]) -> None:
    """Vérifie les dépendances à intervalle régulier, jusqu'à l'arrêt de l'API."""
    while True:
        await verifier_dependances(verifications)
        await asyncio.sleep(INTERVALLE_VERIFICATION_SECONDES)


async def vlm_repond(base_url: str) -> bool:
    """Indique si llama-server est prêt, sans lancer d'inférence.

    `/health` répond 503 tant que le modèle se charge, 200 ensuite.
    """
    async with httpx.AsyncClient(timeout=DELAI_VERIFICATION_SECONDES) as client:
        reponse = await client.get(f"{base_url}/health")
    return reponse.status_code == 200
