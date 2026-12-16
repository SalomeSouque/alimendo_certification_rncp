"""Tests du service de reconnaissance photo (lot VLM, critères C8-CR2, C9-CR2, C12).

But du fichier : prouver, sans réseau ni GPU, que `vision_service` :

- prépare l'image (réduction, redressement, suppression des EXIF/GPS) ;
- envoie à llama-server le prompt, le schéma JSON et les options validés ;
- décide correctement dans les familles de cas du lot : reconnu, non reconnu,
  image invalide, service indisponible, service occupé ;
- choisit le bon aliment CIQUAL quand la recherche floue est ambiguë ;
- journalise chaque inférence dans `log_vlm`, sans jamais l'image.

llama-server est remplacé par `httpx.MockTransport`, la base par des doublures.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import zlib
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from app.core.config import get_vlm_settings
from app.db.models import STATUT_ECHEC, STATUT_NON_RAPPROCHE, STATUT_RECONNU
from app.repositories import aliment_repository, log_vlm_repository
from app.services import alternative_service, vision_service

NOM_LOGGER = "app.services.vision_service"


# Fabriques


def _image(largeur: int = 64, hauteur: int = 48, fmt: str = "PNG", exif: Image.Exif | None = None) -> bytes:
    """Fabrique une vraie image en mémoire."""
    sortie = io.BytesIO()
    options = {"exif": exif} if exif is not None else {}
    Image.new("RGB", (largeur, hauteur), (200, 30, 30)).save(sortie, format=fmt, **options)
    return sortie.getvalue()


def _aliment(id_aliment: int, nom: str) -> SimpleNamespace:
    """Aliment minimal : profil vide, donc score « indisponible » mais calculé."""
    return SimpleNamespace(
        id_aliment=id_aliment,
        nom=nom,
        source="CIQUAL",
        url_image=None,
        id_categorie=None,
        profil_nutritionnel=dict,
    )


def _reponse_vlm(contenu: dict | str) -> dict:
    """Corps type de `POST /v1/chat/completions` de llama-server."""
    texte = contenu if isinstance(contenu, str) else json.dumps(contenu)
    return {
        "model": "Qwen3.5-0.8B-Q8_0.gguf",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": texte},
            }
        ],
        "usage": {"prompt_tokens": 357, "completion_tokens": 24, "total_tokens": 381},
    }


def _brancher_faux_vlm(monkeypatch, gestionnaire: Callable[[httpx.Request], httpx.Response]) -> None:
    """Remplace llama-server par un gestionnaire local, sans réseau."""
    vrai_client = httpx.AsyncClient
    transport = httpx.MockTransport(gestionnaire)
    monkeypatch.setattr(
        vision_service.httpx,
        "AsyncClient",
        lambda **options: vrai_client(transport=transport, **options),
    )


def _vlm_repond(monkeypatch, contenu: dict | str, statut: int = 200) -> list[httpx.Request]:
    """Le VLM répond toujours la même chose ; renvoie la liste des requêtes reçues."""
    requetes: list[httpx.Request] = []

    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        requetes.append(requete)
        return httpx.Response(statut, json=_reponse_vlm(contenu))

    _brancher_faux_vlm(monkeypatch, gestionnaire)
    return requetes


# Fixtures


@pytest.fixture(autouse=True)
def config_vlm(monkeypatch):
    """Configuration connue et cache vidé avant et après chaque test."""
    monkeypatch.setenv("VLM_BASE_URL", "http://vlm-test:8080")
    monkeypatch.setenv("VLM_CONFIDENCE_THRESHOLD", "0.5")
    monkeypatch.setenv("VLM_IMAGE_MAX_PX", "512")
    monkeypatch.setenv("VLM_REQUETES_MAX", "2")
    get_vlm_settings.cache_clear()
    yield
    get_vlm_settings.cache_clear()


@pytest.fixture
def journal(monkeypatch) -> AsyncMock:
    """Remplace l'écriture dans log_vlm et permet de vérifier ce qui y est écrit."""
    enregistrer = AsyncMock()
    monkeypatch.setattr(log_vlm_repository, "enregistrer", enregistrer)
    return enregistrer


@pytest.fixture
def recherche(monkeypatch) -> AsyncMock:
    """Recherche CIQUAL simulée : par défaut, une tomate crue."""
    rechercher = AsyncMock(return_value=[_aliment(42, "Tomate, crue")])
    monkeypatch.setattr(aliment_repository, "rechercher_par_nom", rechercher)
    monkeypatch.setattr(alternative_service, "trouver_alternatives", AsyncMock(return_value=[]))
    return rechercher


def _analyser(image: bytes):
    return asyncio.run(vision_service.analyser_image(AsyncMock(), image))


# Préparation de l'image


def test_grande_photo_reduite_a_1024_px_et_reencodee_en_jpeg():
    """Une photo de téléphone non réduite dépassait le contexte (4186 tokens > 4096)."""
    sortie = vision_service.preparer_image(_image(4000, 3000), 1024)

    with Image.open(io.BytesIO(sortie)) as image:
        assert image.format == "JPEG"
        assert max(image.size) == 1024
        assert image.size == (1024, 768)  # proportions conservées


def test_petite_photo_jamais_agrandie():
    sortie = vision_service.preparer_image(_image(300, 200), 1024)

    with Image.open(io.BytesIO(sortie)) as image:
        assert image.size == (300, 200)


def test_metadonnees_exif_et_gps_supprimees():
    exif = Image.Exif()
    exif[0x010F] = "Fabricant du téléphone"  # Make
    exif[0x8825] = {2: (48.0, 51.0, 24.0)}   # GPSInfo : latitude
    photo = _image(800, 600, fmt="JPEG", exif=exif)
    with Image.open(io.BytesIO(photo)) as originale:
        assert len(originale.getexif()) > 0  # le test part bien d'une photo avec EXIF

    sortie = vision_service.preparer_image(photo, 1024)

    with Image.open(io.BytesIO(sortie)) as image:
        assert len(image.getexif()) == 0


def test_orientation_exif_appliquee_avant_suppression():
    """Une photo prise en portrait (orientation 6) doit arriver debout au VLM."""
    exif = Image.Exif()
    exif[0x0112] = 6  # rotation de 90° à appliquer à l'affichage
    photo = _image(400, 300, fmt="JPEG", exif=exif)

    sortie = vision_service.preparer_image(photo, 1024)

    with Image.open(io.BytesIO(sortie)) as image:
        assert image.size == (300, 400)


@pytest.mark.parametrize(
    "contenu",
    [b"", b"du texte qui n'est pas une image", b"\x89PNG\r\n\x1a\n tronque"],
    ids=["vide", "texte", "png_tronque"],
)
def test_fichier_illisible_refuse(contenu):
    with pytest.raises(vision_service.ImageInvalideError):
        vision_service.preparer_image(contenu, 1024)


def _png_aux_dimensions_annoncees(largeur: int, hauteur: int) -> bytes:
    """PNG de quelques octets dont l'en-tête annonce des dimensions démesurées.

    Reproduit l'image piégée du 08/12 sans allouer sa mémoire dans le test :
    on part d'un vrai PNG 1 × 1 et on réécrit la largeur, la hauteur et le CRC
    du bloc IHDR.
    """
    png = bytearray(_image(1, 1))
    # Signature (8 octets), longueur (4), « IHDR » (4), puis largeur et hauteur.
    png[16:20] = largeur.to_bytes(4, "big")
    png[20:24] = hauteur.to_bytes(4, "big")
    png[29:33] = zlib.crc32(bytes(png[12:29])).to_bytes(4, "big")
    return bytes(png)


def test_image_aux_dimensions_demesurees_refusee_avant_decodage(monkeypatch):
    """60 Mpx annoncés : refus sur l'en-tête, sans jamais décoder les pixels."""
    def decodage_interdit(self, *args, **kwargs):
        raise AssertionError("les pixels ne doivent pas être décodés")

    piegee = _png_aux_dimensions_annoncees(10_000, 6_000)
    monkeypatch.setattr(Image.Image, "convert", decodage_interdit)
    monkeypatch.setattr(Image.Image, "load", decodage_interdit)

    with pytest.raises(vision_service.ImageInvalideError, match="démesurées"):
        vision_service.preparer_image(piegee, 1024)


def test_image_juste_sous_la_limite_acceptee(monkeypatch):
    """La limite porte sur largeur × hauteur : 64 × 48 = 3 072 px passe à 3 072."""
    monkeypatch.setattr(vision_service, "PIXELS_MAX_ENTREE", 64 * 48)
    sortie = vision_service.preparer_image(_image(64, 48), 1024)

    with Image.open(io.BytesIO(sortie)) as image:
        assert image.size == (64, 48)


def test_image_juste_au_dessus_de_la_limite_refusee(monkeypatch):
    monkeypatch.setattr(vision_service, "PIXELS_MAX_ENTREE", 64 * 48 - 1)

    with pytest.raises(vision_service.ImageInvalideError):
        vision_service.preparer_image(_image(64, 48), 1024)


def test_image_piegee_n_appelle_pas_le_vlm_et_ne_journalise_rien(monkeypatch, journal, recherche):
    requetes = _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "tomate", "confiance": 0.98})

    with pytest.raises(vision_service.ImageInvalideError):
        _analyser(_png_aux_dimensions_annoncees(10_000, 6_000))

    assert requetes == []
    journal.assert_not_called()


# Requête envoyée au VLM


def _image_envoyee(requete: httpx.Request) -> str:
    """Data URL de l'image dans le message utilisateur (format OpenAI)."""
    parties = json.loads(requete.content)["messages"][1]["content"]
    return next(p["image_url"]["url"] for p in parties if p["type"] == "image_url")


def test_requete_vlm_porte_le_prompt_le_schema_et_les_options(monkeypatch, journal, recherche):
    requetes = _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "tomate", "confiance": 0.98})

    _analyser(_image(2000, 1500))

    assert len(requetes) == 1
    requete = requetes[0]
    assert str(requete.url) == "http://vlm-test:8080/v1/chat/completions"
    corps = json.loads(requete.content)
    assert corps["temperature"] == 0
    assert corps["max_tokens"] == 200
    # Sans cela, Qwen3.5 « réfléchit » avant de répondre : des dizaines de secondes de plus.
    assert corps["chat_template_kwargs"] == {"enable_thinking": False}
    assert corps["response_format"]["type"] == "json_schema"
    schema = corps["response_format"]["json_schema"]["schema"]
    assert schema == vision_service.SCHEMA_REPONSE
    assert list(schema["properties"]) == ["contenu", "label", "confiance"]
    assert schema["properties"]["contenu"]["enum"] == ["aliment", "aucun_aliment"]
    assert corps["messages"][0] == {"role": "system", "content": vision_service.PROMPT_SYSTEME}
    texte = corps["messages"][1]["content"][0]
    assert texte == {"type": "text", "text": vision_service.PROMPT_UTILISATEUR}
    # L'image envoyée est bien la version réduite, en JPEG.
    url = _image_envoyee(requete)
    assert url.startswith("data:image/jpeg;base64,")
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as image:
        assert image.format == "JPEG"
        assert max(image.size) == 512


# Cas « reconnu »


def test_aliment_reconnu_renvoie_le_score_et_journalise(monkeypatch, journal, recherche):
    _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "Tomate", "confiance": 0.98})

    resultat = _analyser(_image())

    assert resultat.statut == STATUT_RECONNU
    assert resultat.contenu == "aliment"
    assert resultat.label_identifie == "tomate"  # normalisé en minuscules
    assert resultat.id_aliment == 42
    assert resultat.resultat is not None
    assert resultat.resultat.aliment.nom == "Tomate, crue"
    assert resultat.resultat.score is not None
    # Conformité médicale : le score part toujours avec son disclaimer.
    assert resultat.resultat.disclaimer
    assert resultat.resultat.mention_projet_etudiant
    assert resultat.message is None

    recherche.assert_awaited_once()
    assert recherche.await_args.args[1] == "tomate"
    journal.assert_awaited_once()
    assert journal.await_args.kwargs == {
        "statut": STATUT_RECONNU,
        "label_identifie": "tomate",
        "score_confiance": 0.98,
        "id_aliment": 42,
    }


# Cas « non reconnu »


def test_photo_sans_aliment_ni_recherche_ni_score(monkeypatch, journal, recherche):
    """Cas réels du jeu de contrôle : souris d'ordinateur, photo très floue."""
    _vlm_repond(monkeypatch, {"contenu": "aucun_aliment", "label": "", "confiance": 0.9})

    resultat = _analyser(_image())

    assert resultat.statut == STATUT_ECHEC
    assert resultat.contenu == "aucun_aliment"
    assert resultat.resultat is None
    assert "Aucun aliment" in resultat.message
    assert "recherche par nom" in resultat.message
    recherche.assert_not_awaited()
    assert journal.await_args.kwargs["statut"] == STATUT_ECHEC
    assert journal.await_args.kwargs["label_identifie"] is None


def test_confiance_sous_le_seuil_traitee_comme_non_reconnue(monkeypatch, journal, recherche):
    _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "pomme", "confiance": 0.3})

    resultat = _analyser(_image())

    assert resultat.statut == STATUT_ECHEC
    assert resultat.label_identifie == "pomme"
    assert "certitude" in resultat.message
    recherche.assert_not_awaited()


def test_aliment_sans_label_traite_comme_non_reconnu(monkeypatch, journal, recherche):
    _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "  ", "confiance": 0.9})

    resultat = _analyser(_image())

    assert resultat.statut == STATUT_ECHEC
    recherche.assert_not_awaited()


def test_aliment_reconnu_mais_absent_de_la_base(monkeypatch, journal, recherche):
    _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "durian", "confiance": 0.9})
    recherche.return_value = []

    resultat = _analyser(_image())

    assert resultat.statut == STATUT_NON_RAPPROCHE
    assert resultat.label_identifie == "durian"
    assert resultat.resultat is None
    assert "« durian »" in resultat.message
    assert journal.await_args.kwargs["statut"] == STATUT_NON_RAPPROCHE


@pytest.mark.parametrize(
    "sortie_modele",
    [
        "ceci n'est pas du JSON",
        '["tomate", 0.9]',
        '{"contenu": "fruit", "label": "tomate", "confiance": 0.9}',
        '{"contenu": "aliment", "label": "tomate", "confiance": 1.7}',
        '{"contenu": "aliment", "label": "tomate", "confiance": true}',
        '{"contenu": "aliment", "confiance": 0.9}',
        # Anciens noms (prompt v2) : refusés, pour qu'un retour en arrière se voie.
        '{"contenu": "aliment", "label": "tomate", "confidence": 0.9}',
        '{"contenu": "aliment_unique", "label": "tomate", "confiance": 0.9}',
    ],
    ids=[
        "pas_json",
        "liste",
        "contenu_inconnu",
        "confiance_hors_bornes",
        "confiance_bool",
        "sans_label",
        "ancien_champ_confidence",
        "ancienne_categorie",
    ],
)
def test_sortie_inexploitable_traitee_comme_echec(monkeypatch, journal, recherche, sortie_modele):
    """Le schéma rend ces cas improbables, mais une sortie de modèle se vérifie toujours."""
    _vlm_repond(monkeypatch, sortie_modele)

    resultat = _analyser(_image())

    assert resultat.statut == STATUT_ECHEC
    assert resultat.contenu is None
    recherche.assert_not_awaited()
    assert journal.await_args.kwargs["statut"] == STATUT_ECHEC


# Cas « image invalide »


def test_image_invalide_n_appelle_pas_le_vlm_et_ne_journalise_rien(monkeypatch, journal, recherche):
    requetes = _vlm_repond(monkeypatch, {"contenu": "aucun_aliment", "label": "", "confiance": 1})

    with pytest.raises(vision_service.ImageInvalideError):
        _analyser(b"pas une image")

    assert requetes == []
    journal.assert_not_awaited()


# Cas « service indisponible »


@pytest.mark.parametrize(
    "panne",
    [
        httpx.ConnectError("connexion refusée"),
        httpx.ReadTimeout("délai dépassé"),
    ],
    ids=["injoignable", "timeout"],
)
def test_vlm_injoignable_ou_trop_lent(monkeypatch, journal, recherche, panne):
    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        raise panne

    _brancher_faux_vlm(monkeypatch, gestionnaire)

    with pytest.raises(vision_service.VLMIndisponibleError):
        _analyser(_image())

    # L'échec est journalisé : c'est ce qui permet de mesurer la disponibilité.
    assert journal.await_args.kwargs["statut"] == STATUT_ECHEC
    recherche.assert_not_awaited()


@pytest.mark.parametrize("statut", [400, 500, 503])
def test_vlm_en_erreur_http(monkeypatch, journal, recherche, statut):
    """400 : requête refusée (contexte dépassé) ; 500 : erreur interne ; 503 : modèle en cours de chargement."""
    _vlm_repond(monkeypatch, {"error": "..."}, statut=statut)

    with pytest.raises(vision_service.VLMIndisponibleError):
        _analyser(_image())


# Monitorage


def test_chaque_appel_laisse_une_ligne_de_log_sans_l_image(monkeypatch, journal, recherche, caplog):
    requetes = _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "tomate", "confiance": 0.98})

    with caplog.at_level(logging.INFO, logger=NOM_LOGGER):
        _analyser(_image())

    assert "appel vlm : statut=200" in caplog.text
    assert "modele=Qwen3.5-0.8B-Q8_0.gguf" in caplog.text
    assert "latence_ms=" in caplog.text
    assert "tokens_entree=357" in caplog.text
    assert "tokens_sortie=24" in caplog.text
    assert "contenu=aliment" in caplog.text
    image_envoyee = _image_envoyee(requetes[0]).split(",", 1)[1]
    assert image_envoyee[:40] not in caplog.text


def test_corps_de_reponse_inattendu_traite_comme_echec(monkeypatch, journal, recherche):
    """Un corps sans `choices` (changement d'API, proxy intermédiaire) ne doit pas planter."""

    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "inattendu"})

    _brancher_faux_vlm(monkeypatch, gestionnaire)

    resultat = _analyser(_image())

    assert resultat.statut == STATUT_ECHEC
    recherche.assert_not_awaited()


def test_panne_de_journalisation_ne_casse_pas_la_reponse(monkeypatch, recherche):
    _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "tomate", "confiance": 0.98})
    monkeypatch.setattr(
        log_vlm_repository, "enregistrer", AsyncMock(side_effect=RuntimeError("base indisponible"))
    )

    resultat = _analyser(_image())

    assert resultat.statut == STATUT_RECONNU


# Cas « service occupé »


def test_vlm_occupe_refuse_sans_appel_ni_journal(monkeypatch, journal, recherche):
    """Au-delà de VLM_REQUETES_MAX photos en cours, la suivante est refusée tout de suite."""
    monkeypatch.setattr(vision_service, "_analyses_en_cours", 2)
    requetes = _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "tomate", "confiance": 0.98})

    with pytest.raises(vision_service.VLMOccupeError):
        _analyser(_image())

    assert requetes == []
    journal.assert_not_awaited()
    assert vision_service._analyses_en_cours == 2  # rien réservé, rien libéré


def test_place_liberee_apres_succes_et_apres_panne(monkeypatch, journal, recherche):
    """Une panne ne doit pas laisser de place réservée : le service resterait « occupé »."""
    monkeypatch.setattr(vision_service, "_analyses_en_cours", 0)
    en_panne = False

    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        if en_panne:
            raise httpx.ReadTimeout("délai dépassé")
        return httpx.Response(
            200, json=_reponse_vlm({"contenu": "aliment", "label": "tomate", "confiance": 0.98})
        )

    _brancher_faux_vlm(monkeypatch, gestionnaire)

    _analyser(_image())
    assert vision_service._analyses_en_cours == 0

    en_panne = True
    with pytest.raises(vision_service.VLMIndisponibleError):
        _analyser(_image())
    assert vision_service._analyses_en_cours == 0


def test_deux_photos_simultanees_acceptees_la_troisieme_refusee(monkeypatch, journal, recherche):
    """Trois photos envoyées en même temps : deux passent (une en calcul, une en attente)."""
    monkeypatch.setattr(vision_service, "_analyses_en_cours", 0)

    async def scenario() -> list[object]:
        liberer = asyncio.Event()
        arrivees: list[httpx.Request] = []

        async def gestionnaire(requete: httpx.Request) -> httpx.Response:
            arrivees.append(requete)
            await liberer.wait()  # le VLM « calcule » jusqu'à ce que la 3e photo soit refusée
            return httpx.Response(
                200, json=_reponse_vlm({"contenu": "aliment", "label": "tomate", "confiance": 0.9})
            )

        _brancher_faux_vlm(monkeypatch, gestionnaire)
        taches = [
            asyncio.create_task(vision_service.analyser_image(AsyncMock(), _image()))
            for _ in range(3)
        ]
        while len(arrivees) < 2:
            await asyncio.sleep(0)
        liberer.set()
        return await asyncio.gather(*taches, return_exceptions=True)

    resultats = asyncio.run(scenario())

    refus = [r for r in resultats if isinstance(r, vision_service.VLMOccupeError)]
    reussites = [r for r in resultats if getattr(r, "statut", None) == STATUT_RECONNU]
    assert len(refus) == 1
    assert len(reussites) == 2
    assert vision_service._analyses_en_cours == 0


# Rapprochement CIQUAL


def test_pomme_ne_donne_pas_pomme_de_terre():
    """La recherche floue remonte « Pomme de terre » pour « pomme » : on doit l'écarter."""
    candidats = [
        _aliment(1, "Pomme de terre, cuite à l'eau"),
        _aliment(2, "Pomme, cuite"),
        _aliment(3, "Pomme, crue, pulpe et peau"),
    ]

    choisi = vision_service.choisir_aliment("pomme", candidats)

    assert choisi.id_aliment == 3


def test_accents_et_casse_ignores():
    candidats = [_aliment(1, "Céleri-rave, cuit"), _aliment(2, "Céleri branche, cru")]

    assert vision_service.choisir_aliment("celeri branche", candidats).id_aliment == 2


def test_sans_nom_exact_l_ordre_de_la_recherche_est_conserve():
    candidats = [_aliment(1, "Tomate cerise, crue"), _aliment(2, "Tomate, séchée")]

    # Aucun nom ne commence par « tomates, » : on garde le premier cru.
    assert vision_service.choisir_aliment("tomates", candidats).id_aliment == 1


def test_aucun_candidat():
    assert vision_service.choisir_aliment("tomate", []) is None


# Métriques Prometheus (C11) : chaque analyse comptée par résultat.


def _valeur(nom: str, **etiquettes: str) -> float:
    from prometheus_client import REGISTRY

    return REGISTRY.get_sample_value(nom, etiquettes) or 0.0


def test_aliment_reconnu_compte_et_observe_confiance_et_duree(monkeypatch, journal, recherche):
    _vlm_repond(monkeypatch, {"contenu": "aliment", "label": "Tomate", "confiance": 0.98})
    reconnus = _valeur("alimendo_vlm_analyses_total", resultat=STATUT_RECONNU)
    confiances = _valeur("alimendo_vlm_confiance_count")
    durees = _valeur("alimendo_vlm_duree_secondes_count")

    _analyser(_image())

    assert _valeur("alimendo_vlm_analyses_total", resultat=STATUT_RECONNU) == reconnus + 1
    assert _valeur("alimendo_vlm_confiance_count") == confiances + 1
    assert _valeur("alimendo_vlm_duree_secondes_count") == durees + 1


def test_vlm_injoignable_compte_indisponible_et_pas_echec(monkeypatch, journal, recherche):
    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connexion refusée")

    _brancher_faux_vlm(monkeypatch, gestionnaire)
    indisponibles = _valeur("alimendo_vlm_analyses_total", resultat="indisponible")
    echecs = _valeur("alimendo_vlm_analyses_total", resultat=STATUT_ECHEC)
    durees = _valeur("alimendo_vlm_duree_secondes_count")

    with pytest.raises(vision_service.VLMIndisponibleError):
        _analyser(_image())

    assert _valeur("alimendo_vlm_analyses_total", resultat="indisponible") == indisponibles + 1
    assert _valeur("alimendo_vlm_analyses_total", resultat=STATUT_ECHEC) == echecs
    # La durée d'un appel en échec est mesurée aussi : un délai dépassé doit se voir.
    assert _valeur("alimendo_vlm_duree_secondes_count") == durees + 1
