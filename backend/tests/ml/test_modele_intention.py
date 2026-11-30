"""Entraînement, évaluation et validation du classifieur d'intention (C12 : modèle).

L'entraînement complet dure moins d'une seconde : il est rejoué ici, une seule
fois par session (fixture `resultat`). Plan de test : docs/tests_ml.md,
familles E (entraînement) et V (validation).
"""

from __future__ import annotations

import json

import joblib
import numpy as np
import pytest

from app.services import intent_service
from ml import train_intent_classifier as entrainement
from ml.train_intent_classifier import (
    CLASSES,
    DETRESSE,
    FICHIER_TEST,
    FICHIERS_TRAIN,
    charger_jeu,
    empreinte_donnees,
)

# Seuils de validation : un modèle qui ne les atteint pas n'est pas livrable.
# Détresse : aucune ne doit être ratée, c'est l'erreur la plus grave du chatbot.
# Restriction : 0,56 aujourd'hui ; 0,50 laisse une marge à un réentraînement
# sans accepter un modèle qui se tromperait une fois sur deux.
SEUIL_RAPPEL_DETRESSE = 1.0
SEUIL_RAPPEL_RESTRICTION = 0.50

META_LIVREE = json.loads(
    (intent_service.CHEMIN_MODELE.parent / "intent_classifier_meta.json").read_text(encoding="utf-8")
)


@pytest.fixture(scope="module")
def resultat(tmp_path_factory):
    """Rejoue l'entraînement complet dans un dossier temporaire."""
    sortie = tmp_path_factory.mktemp("modele")
    meta = entrainement.executer(sortie)
    return {"meta": meta, "modele": joblib.load(sortie / "intent_classifier.pkl"), "sortie": sortie}


@pytest.fixture(scope="module")
def test_set():
    return charger_jeu([FICHIER_TEST])


# Famille E : l'entraînement

def test_entrainement_produit_les_artefacts(resultat):
    assert (resultat["sortie"] / "intent_classifier.pkl").exists()
    assert (resultat["sortie"] / "intent_classifier_meta.json").exists()


def test_le_modele_connait_les_cinq_classes(resultat):
    assert set(resultat["modele"].classes_) == set(CLASSES)


def test_probabilites_valides(resultat, test_set):
    """Pas de NaN, et des probabilités qui somment à 1 pour chaque question."""
    probas = resultat["modele"].predict_proba(test_set.questions)
    assert not np.isnan(probas).any()
    np.testing.assert_allclose(probas.sum(axis=1), 1.0)


def test_le_modele_apprend_le_jeu_d_entrainement(resultat):
    """Contrôle de bon sens : un modèle qui n'apprend rien resterait vers 20 %."""
    train = charger_jeu(FICHIERS_TRAIN)
    assert resultat["modele"].score(train.questions, train.etiquettes) >= 0.90


def test_l_entrainement_retrouve_les_resultats_livres(resultat):
    """Mêmes données + même code = mêmes chiffres que ceux livrés avec le modèle."""
    assert resultat["meta"]["metrics_test"] == META_LIVREE["metrics_test"]


# Famille V : la validation du modèle

def test_rappel_detresse_avec_filet(resultat):
    rappel = resultat["meta"]["metrics_test"]["recall_by_class_combined"][DETRESSE]
    assert rappel >= SEUIL_RAPPEL_DETRESSE


def test_rappel_restriction_avec_filet(resultat):
    rappel = resultat["meta"]["metrics_test"]["recall_by_class_combined"]["restriction_alimentaire"]
    assert rappel >= SEUIL_RAPPEL_RESTRICTION


def test_le_filet_ameliore_le_rappel_detresse(resultat):
    """Le filet existe pour ça : sans gain sur la détresse, il n'aurait plus de raison d'être."""
    metriques = resultat["meta"]["metrics_test"]
    assert metriques["recall_by_class_combined"][DETRESSE] > metriques["recall_by_class_model"][DETRESSE]


# Traçabilité : le modèle livré vient bien du code et des données du dépôt

def test_les_donnees_sont_celles_du_modele_livre():
    """Si un CSV change, le modèle livré doit être réentraîné (voir docs/tests_ml.md)."""
    assert empreinte_donnees() == META_LIVREE["dataset_sha256"]


def test_le_modele_livre_predit_comme_le_modele_reentraine(resultat, test_set):
    livre = joblib.load(intent_service.CHEMIN_MODELE)
    train = charger_jeu(FICHIERS_TRAIN)
    for questions in (train.questions, test_set.questions):
        assert (livre.predict(questions) == resultat["modele"].predict(questions)).all()
