"""Reconnaissance d'aliment par photo via le VLM (Qwen3.5-0.8B servi par llama-server).

Chaîne :

1. l'image est vérifiée, redressée, débarrassée de ses métadonnées (EXIF, GPS)
   et réduite à `VLM_IMAGE_MAX_PX` de côté, puis réencodée en JPEG ;
2. elle est envoyée à llama-server (API compatible OpenAI) avec un schéma JSON
   imposé : le modèle dit d'abord s'il voit un aliment (`contenu`), puis le
   nomme (`label`) ;
3. seul un `aliment`, nommé, au-dessus du seuil de confiance, est rapproché
   d'un aliment CIQUAL par la recherche existante ;
4. le score est calculé par le service de score existant ;
5. l'inférence est journalisée dans `log_vlm`, sans jamais stocker l'image.

Le serveur n'a qu'un CPU : une photo prend environ 16 s. Au-delà de
`VLM_REQUETES_MAX` photos en cours, la suivante est refusée tout de suite
(`VLMOccupeError`) plutôt que d'attendre jusqu'au délai d'attente.

Paramétrage et mesures qui le justifient : `docs/services/vlm.md`.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import time
import unicodedata
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import metriques
from app.core.config import get_vlm_settings
from app.core.disclaimers import (
    CITATION_SOURCE_COURTE,
    DISCLAIMER_SCORE,
    LIBELLE_ALTERNATIVES,
    MENTION_PROJET_ETUDIANT,
)
from app.db.models import STATUT_ECHEC, STATUT_NON_RAPPROCHE, STATUT_RECONNU, Aliment
from app.repositories import aliment_repository, log_vlm_repository
from app.schemas.aliment import AlimentDetail, AlimentResume
from app.schemas.chat import VisionResponse
from app.services import alternative_service, score_service

logger = logging.getLogger(__name__)


class VLMIndisponibleError(RuntimeError):
    """Levée quand le VLM est injoignable, trop lent ou répond en erreur."""


class VLMOccupeError(RuntimeError):
    """Levée quand `VLM_REQUETES_MAX` photos sont déjà en cours d'analyse."""


class ImageInvalideError(ValueError):
    """Levée quand le fichier reçu n'est pas une image lisible."""


# Ce que le modèle voit sur la photo (champ `contenu`). Sur une assiette ou un
# assortiment, nommer l'aliment principal visible est la réponse attendue.
CONTENU_ALIMENT = "aliment"
CONTENU_AUCUN_ALIMENT = "aucun_aliment"
CONTENUS_VALIDES: tuple[str, ...] = (CONTENU_ALIMENT, CONTENU_AUCUN_ALIMENT)

PROMPT_SYSTEME = (
    "Tu identifies un aliment brut sur une photo, pour une application de nutrition. "
    "Tu réponds uniquement avec l'objet JSON demandé, sans aucun autre texte."
)

# Prompt v7, validé sur les 8 photos de contrôle avec Qwen3.5-0.8B sur le CPU du
# serveur (docs/services/vlm.md). Un petit modèle est sensible au moindre détail :
# corriger 4 fautes d'orthographe a changé une réponse. Toute modification,
# espaces compris (il y en a une en fin de première ligne), se rejoue sur le jeu
# de contrôle. Les lignes sont écrites une par une pour que ces espaces se voient.
PROMPT_UTILISATEUR = (
    "Réponds uniquement en français. Détecte sur l'image les aliments quand il y en a "
    "et remplis les champs suivants en fonction : \n"
    "- `contenu` : Si l'image montre au moins un aliment de façon explicite choisis "
    "`aliment`. Si tu n'identifies aucun aliment comestible clair sur l'image choisis "
    "`aucun_aliment`.\n"
    "- `label` : Si l'image contient au moins un aliment, note son nom français, au "
    "singulier, et en minuscules. Si aucun aliment n'est présent, laisse une chaîne "
    'vide : "".\n'
    "- `confiance` : inscris ta confiance dans ta réponse, entre 0 et 1.\n"
    "Chaque réponse est obligatoirement en français."
)

# Schéma imposé à la génération. L'ordre des propriétés compte : le modèle
# écrit `contenu` avant `label`.
SCHEMA_REPONSE: dict[str, object] = {
    "type": "object",
    "properties": {
        "contenu": {"type": "string", "enum": list(CONTENUS_VALIDES)},
        "label": {"type": "string"},
        "confiance": {"type": "number"},
    },
    "required": ["contenu", "label", "confiance"],
}

# Réglages de la requête testés sur le serveur. La réponse attendue tient en
# une trentaine de tokens : 200 laisse de la marge sans laisser le modèle divaguer.
TEMPERATURE = 0
MAX_TOKENS_REPONSE = 200

# Qualité du JPEG réencodé : bon compromis netteté / poids pour le VLM.
QUALITE_JPEG = 90

# Taille maximale d'une image reçue, en pixels (largeur × hauteur), contrôlée
# AVANT le décodage. Traefik coupe les envois de plus de 6 Mo : une vraie photo
# de cette taille fait au plus ~25 Mpx, 50 Mpx laisse de la marge. Un PNG piégé
# de 183 Ko annonçait 169 Mpx (~840 Mo une fois décodé), sous le seuil d'erreur
# de PIL (2 × 89 Mpx) : sans ce contrôle, il était décodé en entier.
PIXELS_MAX_ENTREE = 50_000_000

# Nombre de candidats remontés par la recherche floue avant le choix final.
NOMBRE_CANDIDATS = 20

# Messages affichés quand aucun score ne peut être proposé.
MESSAGE_AUCUN_ALIMENT = (
    "Aucun aliment n'a été reconnu sur cette photo. Essayez avec une photo "
    "plus nette, ou utilisez la recherche par nom."
)
MESSAGE_INCERTAIN = (
    "L'aliment n'a pas pu être identifié avec assez de certitude. Essayez avec "
    "une autre photo, ou utilisez la recherche par nom."
)
MESSAGE_ABSENT_DE_LA_BASE = (
    "« {label} » a été reconnu, mais cet aliment n'est pas dans notre base. "
    "Essayez la recherche par nom."
)

# « cru », « crue », « crus », « crues » dans un nom CIQUAL.
_MOT_CRU = re.compile(r"\bcrue?s?\b")


@dataclass(frozen=True)
class ReponseVLM:
    """Réponse du VLM, validée."""

    contenu: str
    label: str
    confiance: float


# Étape 1 : préparation de l'image


def preparer_image(image: bytes, taille_max: int) -> bytes:
    """Vérifie, redresse, réduit et nettoie une photo avant l'envoi au VLM.

    Le réencodage en JPEG ne recopie pas les métadonnées : la position GPS et
    les autres EXIF d'une photo de téléphone ne sortent pas de cette fonction.

    Args:
        image: contenu brut du fichier reçu.
        taille_max: plus grand côté autorisé, en pixels.

    Returns:
        L'image en JPEG, au plus `taille_max` pixels de côté.

    Raises:
        ImageInvalideError: si le fichier n'est pas une image lisible, ou si
            ses dimensions sont démesurées (protection « bombe de décompression »).
    """
    try:
        # `Image.open` ne lit que l'en-tête : les dimensions sont connues avant
        # que les pixels soient décodés en mémoire.
        with Image.open(io.BytesIO(image)) as source:
            largeur, hauteur = source.size
            if largeur * hauteur > PIXELS_MAX_ENTREE:
                logger.warning(
                    "photo refusée : dimensions démesurées largeur=%d hauteur=%d", largeur, hauteur
                )
                raise ImageInvalideError("Les dimensions de l'image sont démesurées.")
            # Applique l'orientation EXIF avant de la perdre au réencodage.
            redressee = ImageOps.exif_transpose(source)
            rgb = redressee.convert("RGB")
    except ImageInvalideError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise ImageInvalideError("Le fichier envoyé n'est pas une image lisible.") from exc

    rgb.thumbnail((taille_max, taille_max), Image.Resampling.LANCZOS)
    sortie = io.BytesIO()
    rgb.save(sortie, format="JPEG", quality=QUALITE_JPEG)
    return sortie.getvalue()


# Étape 2 : appel au VLM


def _latence_ms(debut: float) -> int:
    """Durée écoulée depuis `debut` (time.perf_counter), en millisecondes."""
    return round((time.perf_counter() - debut) * 1000)


def analyser_reponse(texte: str) -> ReponseVLM | None:
    """Valide la sortie JSON du modèle.

    Le schéma imposé à llama-server rend une sortie invalide très improbable
    (sauf réponse coupée par `max_tokens`), mais on ne fait jamais confiance
    à une sortie de modèle sans la vérifier.

    Returns:
        La réponse validée, ou None si elle est inexploitable.
    """
    try:
        donnees = json.loads(texte)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(donnees, dict):
        return None

    contenu = donnees.get("contenu")
    label = donnees.get("label")
    confiance = donnees.get("confiance")
    if contenu not in CONTENUS_VALIDES or not isinstance(label, str):
        return None
    # bool est un sous-type de int en Python : on l'écarte explicitement.
    if isinstance(confiance, bool) or not isinstance(confiance, int | float):
        return None
    if not 0.0 <= float(confiance) <= 1.0:
        return None
    return ReponseVLM(contenu=contenu, label=label.strip().lower(), confiance=float(confiance))


async def _appeler_vlm(image_jpeg: bytes) -> ReponseVLM | None:
    """Envoie l'image au VLM et renvoie sa réponse validée.

    Returns:
        La réponse validée, ou None si le modèle a répondu quelque chose
        d'inexploitable.

    Raises:
        VLMIndisponibleError: si llama-server est injoignable, dépasse le
            délai d'attente ou répond avec un code d'erreur.
    """
    settings = get_vlm_settings()
    image_data_url = "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode("ascii")
    charge_utile = {
        "messages": [
            {"role": "system", "content": PROMPT_SYSTEME},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": PROMPT_UTILISATEUR},
                    {"type": "image_url", "image_url": {"url": image_data_url}},
                ],
            },
        ],
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS_REPONSE,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "photo", "schema": SCHEMA_REPONSE},
        },
        # Qwen3.5 « réfléchit » par défaut avant de répondre : des centaines de
        # tokens en plus, soit des dizaines de secondes sur ce CPU.
        "chat_template_kwargs": {"enable_thinking": False},
    }

    # Monitorage du service (C8) : une ligne de log par appel. Jamais l'image.
    debut = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=settings.timeout_seconds) as client:
            reponse = await client.post(
                f"{settings.base_url}/v1/chat/completions", json=charge_utile
            )
            reponse.raise_for_status()
    except httpx.HTTPStatusError as exc:
        logger.error(
            "appel vlm en échec : statut=%s latence_ms=%d",
            exc.response.status_code,
            _latence_ms(debut),
        )
        raise VLMIndisponibleError("Le service de reconnaissance photo a répondu en erreur.") from exc
    except httpx.HTTPError as exc:
        logger.error(
            "appel vlm en échec : erreur_reseau=%s latence_ms=%d",
            type(exc).__name__,
            _latence_ms(debut),
        )
        raise VLMIndisponibleError("Le service de reconnaissance photo est injoignable.") from exc
    finally:
        # Monitorage du modèle (C11) : durée de chaque appel, réussi ou non.
        metriques.enregistrer_duree_vlm(time.perf_counter() - debut)

    try:
        donnees = reponse.json()
        texte = donnees["choices"][0]["message"]["content"]
        usage = donnees.get("usage") or {}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        logger.error("réponse du VLM inattendue : corps illisible ou sans choices[0].message.content")
        return None

    resultat = analyser_reponse(texte)
    logger.info(
        "appel vlm : statut=%s modele=%s latence_ms=%d tokens_entree=%s tokens_sortie=%s "
        "contenu=%s json_valide=%s",
        reponse.status_code,
        donnees.get("model"),
        _latence_ms(debut),
        usage.get("prompt_tokens"),
        usage.get("completion_tokens"),
        resultat.contenu if resultat else None,
        resultat is not None,
    )
    return resultat


# Photos en cours d'analyse. L'API tourne dans un seul processus uvicorn, avec
# une seule boucle asyncio : lire puis incrémenter le compteur sans `await`
# entre les deux ne peut pas être interrompu par une autre requête.
_analyses_en_cours = 0


@contextmanager
def _place_reservee(maximum: int) -> Iterator[None]:
    """Réserve une place auprès du VLM pendant l'analyse d'une photo.

    Raises:
        VLMOccupeError: si `maximum` photos sont déjà en cours d'analyse.
    """
    global _analyses_en_cours
    if _analyses_en_cours >= maximum:
        logger.warning("photo refusée : vlm occupé, analyses_en_cours=%d", _analyses_en_cours)
        raise VLMOccupeError("Le service de reconnaissance photo est occupé.")
    _analyses_en_cours += 1
    try:
        yield
    finally:
        _analyses_en_cours -= 1


# Étape 3 : rapprochement CIQUAL


def _normaliser(texte: str) -> str:
    """Minuscules, sans accents ni espaces superflus : pour comparer des noms."""
    sans_accents = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode("ascii")
    return " ".join(sans_accents.lower().split())


def choisir_aliment(label: str, candidats: Sequence[Aliment]) -> Aliment | None:
    """Choisit, parmi les résultats de la recherche floue, l'aliment photographié.

    La recherche par nom est tolérante : « pomme » remonte aussi « Pomme de
    terre ». On reclasse donc les candidats ; à priorité égale, l'ordre de la
    recherche (similarité décroissante) est conservé :

    1. d'abord les noms qui commencent par le libellé suivi d'une virgule, ou
       qui lui sont égaux (« Pomme, crue… » pour « pomme ») ;
    2. parmi eux, d'abord les aliments crus : la photo montre un aliment brut.

    Args:
        label: libellé renvoyé par le VLM.
        candidats: résultats de `aliment_repository.rechercher_par_nom`, du
            plus proche au plus éloigné.

    Returns:
        L'aliment retenu, ou None s'il n'y a aucun candidat.
    """
    if not candidats:
        return None
    libelle = _normaliser(label)

    def priorite(aliment: Aliment) -> tuple[int, int]:
        nom = _normaliser(aliment.nom)
        nom_exact = nom == libelle or nom.startswith(f"{libelle},")
        cru = bool(_MOT_CRU.search(nom))
        return (0 if nom_exact else 1, 0 if cru else 1)

    # min() garde le premier des candidats de même priorité : l'ordre de la recherche.
    return min(candidats, key=priorite)


async def _construire_detail(session: AsyncSession, aliment: Aliment) -> AlimentDetail:
    """Score, badges et alternatives : même charge utile que `GET /score/aliment/{id}`."""
    return AlimentDetail(
        aliment=AlimentResume.model_validate(aliment),
        score=score_service.scorer_aliment(aliment),
        badges=score_service.badges_aliment(aliment),
        alternatives=await alternative_service.trouver_alternatives(session, aliment),
        libelle_alternatives=LIBELLE_ALTERNATIVES,
        disclaimer=DISCLAIMER_SCORE,
        mention_projet_etudiant=MENTION_PROJET_ETUDIANT,
        citation_source=CITATION_SOURCE_COURTE,
    )


async def _journaliser(
    session: AsyncSession,
    *,
    statut: str,
    reponse: ReponseVLM | None,
    id_aliment: int | None,
    resultat_metrique: str | None = None,
) -> None:
    """Écrit l'inférence dans `log_vlm` et la compte dans les métriques.

    Une panne ici ne casse jamais la réponse.

    Args:
        resultat_metrique: résultat compté dans `alimendo_vlm_analyses_total`
            quand il diffère du statut de `log_vlm` (`indisponible`, que
            `log_vlm` enregistre comme un échec).
    """
    metriques.enregistrer_analyse_vlm(
        resultat_metrique or statut, reponse.confiance if reponse else None
    )
    try:
        await log_vlm_repository.enregistrer(
            session,
            statut=statut,
            label_identifie=(reponse.label or None) if reponse else None,
            score_confiance=reponse.confiance if reponse else None,
            id_aliment=id_aliment,
        )
        await session.commit()
    except Exception:
        logger.exception("échec de la journalisation VLM : la réponse est renvoyée quand même")
        await session.rollback()


# Point d'entrée


async def analyser_image(session: AsyncSession, image: bytes) -> VisionResponse:
    """Identifie un aliment sur une photo et renvoie son score.

    Args:
        session: session SQLAlchemy.
        image: contenu binaire de l'image envoyée.

    Returns:
        Le résultat de l'analyse. Chaque inférence est journalisée dans `log_vlm`.

    Raises:
        ImageInvalideError: si le fichier n'est pas une image lisible. Rien
            n'est envoyé au VLM, rien n'est journalisé.
        VLMOccupeError: si trop de photos sont déjà en cours d'analyse. Rien
            n'est envoyé au VLM, rien n'est journalisé : ce n'est pas une
            inférence (le 503 reste visible dans les métriques HTTP).
        VLMIndisponibleError: si le VLM ne répond pas. L'échec est journalisé.
    """
    settings = get_vlm_settings()
    image_jpeg = preparer_image(image, settings.image_max_px)

    try:
        with _place_reservee(settings.requetes_max):
            reponse = await _appeler_vlm(image_jpeg)
    except VLMIndisponibleError:
        await _journaliser(
            session,
            statut=STATUT_ECHEC,
            reponse=None,
            id_aliment=None,
            resultat_metrique="indisponible",
        )
        raise

    # Réponse inexploitable, photo sans aliment, ou modèle trop incertain.
    if reponse is None:
        await _journaliser(session, statut=STATUT_ECHEC, reponse=None, id_aliment=None)
        return VisionResponse(statut=STATUT_ECHEC, message=MESSAGE_INCERTAIN)

    if reponse.contenu != CONTENU_ALIMENT:
        await _journaliser(session, statut=STATUT_ECHEC, reponse=reponse, id_aliment=None)
        return VisionResponse(
            statut=STATUT_ECHEC,
            contenu=reponse.contenu,
            score_confiance=reponse.confiance,
            message=MESSAGE_AUCUN_ALIMENT,
        )

    if not reponse.label or reponse.confiance < settings.confidence_threshold:
        await _journaliser(session, statut=STATUT_ECHEC, reponse=reponse, id_aliment=None)
        return VisionResponse(
            statut=STATUT_ECHEC,
            contenu=reponse.contenu,
            label_identifie=reponse.label or None,
            score_confiance=reponse.confiance,
            message=MESSAGE_INCERTAIN,
        )

    candidats = await aliment_repository.rechercher_par_nom(
        session, reponse.label, limite=NOMBRE_CANDIDATS
    )
    aliment = choisir_aliment(reponse.label, candidats)
    if aliment is None:
        await _journaliser(session, statut=STATUT_NON_RAPPROCHE, reponse=reponse, id_aliment=None)
        return VisionResponse(
            statut=STATUT_NON_RAPPROCHE,
            contenu=reponse.contenu,
            label_identifie=reponse.label,
            score_confiance=reponse.confiance,
            message=MESSAGE_ABSENT_DE_LA_BASE.format(label=reponse.label),
        )

    detail = await _construire_detail(session, aliment)
    await _journaliser(session, statut=STATUT_RECONNU, reponse=reponse, id_aliment=aliment.id_aliment)
    return VisionResponse(
        statut=STATUT_RECONNU,
        contenu=reponse.contenu,
        label_identifie=reponse.label,
        score_confiance=reponse.confiance,
        id_aliment=aliment.id_aliment,
        resultat=detail,
    )

# Monitorage (C11) : une série par résultat dès le démarrage, pour que le premier
# événement de chacun soit compté (« indisponible » n'existe pas dans log_vlm).
metriques.initialiser_series(
    metriques.VLM_ANALYSES,
    resultat=[STATUT_RECONNU, STATUT_NON_RAPPROCHE, STATUT_ECHEC, "indisponible"],
)
