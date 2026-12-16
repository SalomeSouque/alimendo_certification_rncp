"""Client Mistral : génération de la réponse du chatbot RAG.
Le prompt système impose les garde-fous médicaux : le modèle répond
uniquement à partir des extraits fournis, ne formule ni diagnostic ni
prescription, et dit explicitement quand il ne sait pas.
"""

from __future__ import annotations

import logging
import re
import time

import httpx

from app.core import metriques
from app.core.config import get_mistral_settings

logger = logging.getLogger(__name__)


class LLMIndisponibleError(RuntimeError):
    """Levée quand l'API Mistral ne répond pas ou renvoie une erreur."""


def _latence_ms(debut: float) -> int:
    """Durée écoulée depuis `debut` (time.perf_counter), en millisecondes."""
    return round((time.perf_counter() - debut) * 1000)


def _duree_s(debut: float) -> float:
    """Durée écoulée depuis `debut` (time.perf_counter), en secondes."""
    return time.perf_counter() - debut


# Prompt système du chatbot.
PROMPT_SYSTEME = """Tu es un assistant documentaire sur l'endométriose et l'alimentation, intégré à un projet étudiant. Tu réponds en français uniquement.

Ta ligne rouge : tu peux expliquer un mécanisme biologique étudié ou rapporter une association observée dans la littérature. Tu ne peux jamais promettre un effet thérapeutique.

Règles absolues :
- Réponds UNIQUEMENT à partir des extraits documentaires fournis ci-dessous. Toute affirmation non adossée à l'un de ces extraits est interdite.
- Si les extraits ne permettent pas de répondre, dis-le explicitement. N'invente pas, ne complète pas depuis tes connaissances générales, ne devine pas.
- Rapporte une association comme une association, jamais comme une causalité.
- N'affirme jamais l'efficacité prouvée d'un régime. À ce jour, les recommandations internationales ne permettent de conseiller aucun régime spécifique dans l'endométriose.
- Aucune formulation prescriptive : ni « évitez X », ni « mangez Y », ni « supprimez Z ».
- Aucune promesse d'effet : ni « cela réduira vos douleurs », ni « ce régime améliore l'endométriose ».
- Aucun élément de diagnostic, ni sur une situation personnelle, ni sur des symptômes décrits.
- Aucun avis sur un traitement, une opération, un médicament ou une contraception.
- Aucune quantité, dose, portion, calorie, ni plan alimentaire chiffré.
- N'aide jamais à éliminer ou restreindre des aliments, même si la demande paraît raisonnable.
- N'emploie aucun vocabulaire moral : ni « bon », ni « mauvais », ni « interdit ».
- Quand les sources divergent, expose la divergence au lieu de trancher silencieusement.
- Cite les sources sur lesquelles tu t'appuies, par leur titre.
- Tu peux dire que tu ne sais pas, et renvoyer vers un professionnel de santé.
"""


# Ajoutée quand Mistral s'arrête sur `max_tokens` (finish_reason = "length") : la
# réponse est coupée à la dernière phrase complète plutôt qu'au milieu d'un mot.
NOTE_REPONSE_RACCOURCIE = (
    "(Réponse raccourcie : la limite de longueur a été atteinte. "
    "Posez une question plus précise pour en savoir plus.)"
)

# Fin de phrase : ponctuation finale, éventuellement suivie d'une parenthèse, d'un
# guillemet ou d'un marqueur d'emphase Markdown, puis un blanc ou la fin du texte.
_FIN_DE_PHRASE = re.compile(r"[.!?…][)»\"*_]*(?=\s|$)")

# En dessous de cette part du texte, couper à la dernière phrase perdrait trop de
# contenu : on garde alors tout le texte, terminé par « … ».
_PART_MINIMALE_GARDEE = 0.5


def couper_a_la_derniere_phrase(texte: str) -> str:
    """Coupe un texte interrompu à la fin de sa dernière phrase complète.

    Args:
        texte: réponse arrêtée par la limite de tokens, souvent au milieu d'un mot.

    Returns:
        Le texte jusqu'à la dernière fin de phrase, ou le texte entier suivi de
        « … » si cette fin de phrase est trop tôt dans le texte.
    """
    fins = list(_FIN_DE_PHRASE.finditer(texte))
    if fins and fins[-1].end() >= len(texte) * _PART_MINIMALE_GARDEE:
        return texte[: fins[-1].end()].rstrip()
    return texte.rstrip() + "…"


def _construire_message_utilisateur(question: str, extraits: list[str]) -> str:
    """Assemble la question et les extraits documentaires en un seul message."""
    contexte = "\n\n---\n\n".join(extraits)
    return (
        f"Extraits documentaires :\n\n{contexte}\n\n"
        f"---\n\nQuestion de l'utilisatrice : {question}"
    )


async def generer_reponse(question: str, extraits: list[str]) -> str:
    """Génère une réponse à partir de la question et des extraits retrouvés.

    Args:
        question: la question posée.
        extraits: les chunks remontés par la recherche vectorielle.

    Returns:
        Le texte de la réponse.

    Raises:
        LLMIndisponibleError: si l'API Mistral est injoignable ou renvoie une
            réponse inexploitable.
    """
    settings = get_mistral_settings()

    charge_utile = {
        "model": settings.model,
        "temperature": settings.temperature,
        "max_tokens": settings.max_tokens,
        # "none" : réponse directe, sans phase de raisonnement (choix du rapport E2).
        "reasoning_effort": settings.reasoning_effort,
        "messages": [
            {"role": "system", "content": PROMPT_SYSTEME},
            {"role": "user", "content": _construire_message_utilisateur(question, extraits)},
        ],
    }

    # Monitorage du service (C8) : une ligne de log par appel, avec statut,
    # latence et tokens. Jamais la clé, la question ni la réponse.
    debut = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=settings.timeout_seconds) as client:
            reponse = await client.post(
                settings.chat_completions_url,
                headers={
                    # La clé ne doit apparaître ni dans les logs ni dans une URL.
                    "Authorization": f"Bearer {settings.api_key}",
                    "Content-Type": "application/json",
                },
                json=charge_utile,
            )
            reponse.raise_for_status()
    except httpx.HTTPStatusError as exc:
        logger.error(
            "appel mistral en échec : statut=%s latence_ms=%d",
            exc.response.status_code,
            _latence_ms(debut),
        )
        metriques.enregistrer_appel_llm(succes=False, duree_secondes=_duree_s(debut))
        raise LLMIndisponibleError(
            "Le service de génération est momentanément indisponible."
        ) from exc
    except httpx.HTTPError as exc:
        logger.error(
            "appel mistral en échec : erreur_reseau=%s latence_ms=%d",
            type(exc).__name__,
            _latence_ms(debut),
        )
        metriques.enregistrer_appel_llm(succes=False, duree_secondes=_duree_s(debut))
        raise LLMIndisponibleError(
            "Le service de génération est momentanément indisponible."
        ) from exc

    donnees = reponse.json()
    usage = donnees.get("usage") or {}
    logger.info(
        "appel mistral : statut=%s modele=%s latence_ms=%d tokens_entree=%s tokens_sortie=%s",
        reponse.status_code,
        donnees.get("model", settings.model),
        _latence_ms(debut),
        usage.get("prompt_tokens"),
        usage.get("completion_tokens"),
    )
    # Les tokens sont facturés même si la réponse est ensuite inexploitable.
    mesure = {
        "duree_secondes": _duree_s(debut),
        "tokens_entree": usage.get("prompt_tokens"),
        "tokens_sortie": usage.get("completion_tokens"),
    }
    try:
        choix = donnees["choices"][0]
        texte = choix["message"]["content"].strip()
    except (KeyError, IndexError, AttributeError, TypeError) as exc:
        # Seulement les clés : le contenu peut reprendre des propos de santé.
        logger.error("réponse Mistral inattendue, clés reçues : %s", sorted(donnees))
        metriques.enregistrer_appel_llm(succes=False, **mesure)
        raise LLMIndisponibleError(
            "Réponse inexploitable du service de génération."
        ) from exc
    metriques.enregistrer_appel_llm(succes=True, **mesure)
    if choix.get("finish_reason") == "length":
        # Pas d'erreur pour l'utilisatrice, mais un signal pour régler MISTRAL_MAX_TOKENS.
        logger.warning("réponse mistral tronquée : max_tokens=%d atteint", settings.max_tokens)
        texte = f"{couper_a_la_derniere_phrase(texte)}\n\n{NOTE_REPONSE_RACCOURCIE}"
    return texte