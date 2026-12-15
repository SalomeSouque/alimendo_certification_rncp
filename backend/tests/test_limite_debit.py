"""Limites de débit (incident #56, OWASP API4).

Deux niveaux :
- la classe `LimiteDebit` seule, avec une fausse horloge : fenêtre glissante,
  clés indépendantes, message et `Retry-After`, mémoire bornée ;
- les routes : 429 en français sur `/auth/register`, `/auth/login`, `/ai/chat`
  et `/ai/vision`, sans gêner une autre adresse IP ou un autre compte.

Les compteurs sont remis à zéro avant chaque test (fixture de conftest.py).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core import limite_debit
from app.core.limite_debit import LimiteDebit, appliquer, formater_attente
from app.core.security import create_access_token
from app.main import app
from app.repositories import user_repository
from app.services import intent_service
from tests.test_intent_classifier import FauxModele


class FausseHorloge:
    """Horloge que le test fait avancer à la main."""

    def __init__(self) -> None:
        self.instant = 1000.0

    def __call__(self) -> float:
        return self.instant

    def avancer(self, secondes: float) -> None:
        self.instant += secondes


@pytest.fixture
def horloge() -> FausseHorloge:
    return FausseHorloge()


# --- La classe seule ---------------------------------------------------------


def test_accepte_jusqu_au_maximum_puis_refuse(horloge):
    limite = LimiteDebit("essai", maximum=3, fenetre_secondes=60, horloge=horloge)

    for _ in range(3):
        appliquer((limite, "ip-1"))

    with pytest.raises(HTTPException) as erreur:
        appliquer((limite, "ip-1"))
    assert erreur.value.status_code == 429
    assert erreur.value.headers == {"Retry-After": "60"}
    assert (
        erreur.value.detail
        == "Trop de demandes en peu de temps. Réessayez dans 1 minute."
    )


def test_la_fenetre_glisse(horloge):
    """La plus ancienne requête sort de la fenêtre : une place se libère, une seule."""
    limite = LimiteDebit("essai", maximum=2, fenetre_secondes=60, horloge=horloge)
    appliquer((limite, "ip-1"))
    horloge.avancer(30)
    appliquer((limite, "ip-1"))

    horloge.avancer(29)
    assert limite.attente("ip-1") == pytest.approx(1)

    horloge.avancer(1)
    appliquer((limite, "ip-1"))
    with pytest.raises(HTTPException):
        appliquer((limite, "ip-1"))


def test_une_requete_refusee_n_est_pas_comptee(horloge):
    """Insister pendant le blocage ne prolonge pas l'attente."""
    limite = LimiteDebit("essai", maximum=1, fenetre_secondes=60, horloge=horloge)
    appliquer((limite, "ip-1"))
    for _ in range(5):
        horloge.avancer(10)
        with pytest.raises(HTTPException):
            appliquer((limite, "ip-1"))

    horloge.avancer(10)  # 60 s après la seule requête acceptée
    appliquer((limite, "ip-1"))


def test_les_cles_sont_independantes(horloge):
    limite = LimiteDebit("essai", maximum=1, fenetre_secondes=60, horloge=horloge)
    appliquer((limite, "ip-1"))

    appliquer((limite, "ip-2"))  # une autre IP n'est pas gênée


def test_plusieurs_limites_rien_n_est_compte_si_l_une_refuse(horloge):
    """Le plafond global refuse : la requête ne consomme pas le quota de l'IP."""
    par_ip = LimiteDebit("par_ip", maximum=5, fenetre_secondes=60, horloge=horloge)
    globale = LimiteDebit("globale", maximum=1, fenetre_secondes=60, horloge=horloge)
    appliquer((par_ip, "ip-1"), (globale, "toutes"))

    with pytest.raises(HTTPException):
        appliquer((par_ip, "ip-2"), (globale, "toutes"))

    # Le refus n'a rien consommé : ip-2 dispose encore de ses 5 requêtes.
    for _ in range(5):
        appliquer((par_ip, "ip-2"))


def test_message_de_la_limite_la_plus_longue(horloge):
    """Limite par minute et limite par jour atteintes : on annonce la plus longue attente."""
    minute = LimiteDebit("minute", maximum=1, fenetre_secondes=60, horloge=horloge)
    jour = LimiteDebit(
        "jour",
        maximum=1,
        fenetre_secondes=86_400,
        message="Limite du jour. Réessayez dans {attente}.",
        horloge=horloge,
    )
    appliquer((minute, "compte-1"), (jour, "compte-1"))

    with pytest.raises(HTTPException) as erreur:
        appliquer((minute, "compte-1"), (jour, "compte-1"))
    assert erreur.value.detail == "Limite du jour. Réessayez dans environ 24 heures."
    assert erreur.value.headers == {"Retry-After": "86400"}


def test_les_refus_sont_journalises_une_fois_par_minute(horloge, caplog):
    """Un bot refusé en rafale ne remplit pas les logs ; ni IP ni compte n'y figurent."""
    limite = LimiteDebit("essai", maximum=1, fenetre_secondes=3600, horloge=horloge)
    appliquer((limite, "10.0.0.9"))

    with caplog.at_level("WARNING", logger="app.core.limite_debit"):
        for _ in range(500):
            with pytest.raises(HTTPException):
                appliquer((limite, "10.0.0.9"))
        horloge.avancer(60)
        with pytest.raises(HTTPException):
            appliquer((limite, "10.0.0.9"))

    messages = [r.getMessage() for r in caplog.records]
    assert messages == [
        "limite de débit atteinte : essai (1 refus depuis le dernier message)",
        "limite de débit atteinte : essai (500 refus depuis le dernier message)",
    ]
    assert not any("10.0.0.9" in m for m in messages)


@pytest.mark.parametrize(
    ("secondes", "attendu"),
    [
        (0.2, "1 seconde"),
        (40, "40 secondes"),
        (60, "1 minute"),
        (61, "2 minutes"),
        (3600, "environ 1 heure"),
        (3601, "environ 2 heures"),
    ],
)
def test_formater_attente(secondes, attendu):
    assert formater_attente(secondes) == attendu


def test_la_memoire_reste_bornee(horloge, monkeypatch):
    """Des milliers d'IP différentes : les clés expirées sont oubliées."""
    monkeypatch.setattr(limite_debit, "MAX_CLES_SUIVIES", 100)
    limite = LimiteDebit("essai", maximum=1, fenetre_secondes=60, horloge=horloge)
    for numero in range(100):
        appliquer((limite, f"ip-{numero}"))

    horloge.avancer(61)
    appliquer((limite, "ip-nouvelle"))  # 101 clés : purge des 100 expirées

    assert len(limite._instants) == 1


# --- Les routes ----------------------------------------------------------------


def _client(ip: str) -> TestClient:
    return TestClient(app, client=(ip, 50000))


@pytest.fixture
def inscription_simulee(session_factice, monkeypatch):
    compte = SimpleNamespace(
        id_utilisateur=7,
        email="lea@example.com",
        role=SimpleNamespace(libelle="user"),
        acces_ia=False,
    )
    monkeypatch.setattr(user_repository, "get_by_email", AsyncMock(return_value=None))
    monkeypatch.setattr(user_repository, "creer", AsyncMock(return_value=compte))


def _inscrire(client: TestClient, numero: int):
    return client.post(
        "/auth/register",
        json={
            "email": f"lea{numero}@example.com",
            "password": "motdepasse-correct",
            "consentement": True,
        },
    )


def test_inscription_limitee_par_ip(inscription_simulee):
    client = _client("10.0.0.1")
    for numero in range(limite_debit.INSCRIPTIONS_PAR_IP_PAR_MINUTE):
        assert _inscrire(client, numero).status_code == 201

    reponse = _inscrire(client, 99)

    assert reponse.status_code == 429
    assert reponse.headers["Retry-After"]
    assert reponse.json()["detail"].startswith("Trop de demandes en peu de temps.")
    # Une autre adresse n'est pas gênée.
    assert _inscrire(_client("10.0.0.2"), 100).status_code == 201


def test_inscription_plafond_toutes_ip(inscription_simulee):
    """Un bot qui change d'IP à chaque requête est arrêté par le plafond global."""
    for numero in range(limite_debit.INSCRIPTIONS_PAR_MINUTE_TOUTES_IP):
        assert _inscrire(_client(f"10.1.0.{numero}"), numero).status_code == 201

    reponse = _inscrire(_client("10.2.0.1"), 999)

    assert reponse.status_code == 429
    assert "inscriptions sont momentanément très nombreuses" in reponse.json()["detail"]


def test_connexion_limitee_par_ip(session_factice, monkeypatch):
    """Les mauvais mots de passe comptent aussi : freine les essais en série."""
    monkeypatch.setattr(user_repository, "get_by_email", AsyncMock(return_value=None))
    client = _client("10.0.0.3")
    corps = {"email": "lea@example.com", "password": "motdepasse-faux"}
    for _ in range(limite_debit.CONNEXIONS_PAR_IP_PAR_MINUTE):
        assert client.post("/auth/login", json=corps).status_code == 401

    assert client.post("/auth/login", json=corps).status_code == 429


def _entetes(utilisateur_id: int) -> dict[str, str]:
    jeton = create_access_token(
        utilisateur_id=utilisateur_id, email="test@example.com", role="user"
    )
    return {"Authorization": f"Bearer {jeton}"}


def test_chat_limite_par_compte(compte_valide, session_factice, monkeypatch):
    monkeypatch.setattr(
        intent_service, "charger_modele", lambda: FauxModele("out_of_scope")
    )
    client = TestClient(app)
    question = {"question": "Quel traitement hormonal choisir ?"}
    for _ in range(limite_debit.QUESTIONS_PAR_MINUTE):
        assert (
            client.post("/ai/chat", json=question, headers=_entetes(1)).status_code
            == 200
        )

    reponse = client.post("/ai/chat", json=question, headers=_entetes(1))

    assert reponse.status_code == 429
    assert reponse.headers["Retry-After"]
    # Un autre compte garde l'accès : un abus ne bloque que son auteur.
    assert (
        client.post("/ai/chat", json=question, headers=_entetes(2)).status_code == 200
    )


def test_chat_limite_sur_24_heures(compte_valide, session_factice, monkeypatch):
    """Quota du jour épuisé : message dédié, même si la minute est libre."""
    monkeypatch.setattr(
        intent_service, "charger_modele", lambda: FauxModele("out_of_scope")
    )
    for _ in range(limite_debit.QUESTIONS_PAR_JOUR):
        limite_debit.QUESTIONS_PAR_COMPTE_JOUR.enregistrer("1")

    reponse = TestClient(app).post(
        "/ai/chat",
        json={"question": "Quel traitement hormonal choisir ?"},
        headers=_entetes(1),
    )

    assert reponse.status_code == 429
    assert reponse.json()["detail"].startswith(
        f"Vous avez atteint la limite de {limite_debit.QUESTIONS_PAR_JOUR} questions sur 24 heures."
    )


def test_compte_sans_acces_ia_recoit_403_et_ne_consomme_rien(
    compte_valide, session_factice
):
    """Le contrôle d'accès passe avant la limite : un 403 ne compte pas."""
    compte_valide.acces_ia = False
    client = TestClient(app)
    for _ in range(limite_debit.QUESTIONS_PAR_MINUTE + 1):
        reponse = client.post(
            "/ai/chat", json={"question": "Une question ?"}, headers=_entetes(1)
        )
        assert reponse.status_code == 403

    assert limite_debit.QUESTIONS_PAR_COMPTE_MINUTE.attente("1") == 0


def test_photo_limitee_par_compte(compte_valide, session_factice):
    """Chaque envoi compte, même refusé ensuite (ici : format non supporté, 415)."""
    client = TestClient(app)
    fichier = {"image": ("note.txt", b"pas une image", "text/plain")}
    for _ in range(limite_debit.PHOTOS_PAR_MINUTE):
        assert (
            client.post("/ai/vision", files=fichier, headers=_entetes(1)).status_code
            == 415
        )

    reponse = client.post("/ai/vision", files=fichier, headers=_entetes(1))

    assert reponse.status_code == 429
