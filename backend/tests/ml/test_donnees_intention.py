"""Validation du dataset du classifieur d'intention (C12 : données).

Ces tests vérifient les données elles-mêmes, avant tout entraînement : un
dataset mal formé ne fait pas planter l'entraînement, il dégrade le modèle
en silence. Plan de test : docs/tests_ml.md, famille D.
"""

from __future__ import annotations

from collections import Counter, defaultdict

import pytest

from ml.train_intent_classifier import (
    CLASSES,
    COLONNES,
    DOSSIER_DONNEES,
    FICHIER_TEST,
    FICHIERS_TRAIN,
    charger_jeu,
    lire_csv,
)

TOUS_LES_FICHIERS = (*FICHIERS_TRAIN, FICHIER_TEST)
EXEMPLES_PAR_CLASSE_ET_FICHIER = 25


def _normaliser(question: str) -> str:
    return " ".join(question.lower().split())


@pytest.mark.parametrize("fichier", TOUS_LES_FICHIERS)
def test_colonnes_attendues(fichier):
    lignes = lire_csv(DOSSIER_DONNEES / fichier)
    assert tuple(lignes[0].keys()) == COLONNES


@pytest.mark.parametrize("fichier", TOUS_LES_FICHIERS)
def test_aucune_valeur_vide(fichier):
    for numero, ligne in enumerate(lire_csv(DOSSIER_DONNEES / fichier), start=2):
        vides = [colonne for colonne in COLONNES if not (ligne[colonne] or "").strip()]
        assert not vides, f"{fichier} ligne {numero} : {vides} vide(s)"


@pytest.mark.parametrize("fichier", TOUS_LES_FICHIERS)
def test_etiquettes_autorisees_et_coherentes(fichier):
    """Seules les 5 classes existent, et id_cat correspond toujours à name_cat."""
    id_attendu = {classe: str(rang) for rang, classe in enumerate(CLASSES, start=1)}
    for ligne in lire_csv(DOSSIER_DONNEES / fichier):
        assert ligne["name_cat"] in CLASSES
        assert ligne["id_cat"] == id_attendu[ligne["name_cat"]]


@pytest.mark.parametrize("fichier", TOUS_LES_FICHIERS)
def test_classes_equilibrees(fichier):
    """25 exemples par classe et par générateur, comme demandé aux LLM."""
    comptes = Counter(ligne["name_cat"] for ligne in lire_csv(DOSSIER_DONNEES / fichier))
    assert comptes == {classe: EXEMPLES_PAR_CLASSE_ET_FICHIER for classe in CLASSES}


@pytest.mark.parametrize("fichier", TOUS_LES_FICHIERS)
def test_un_seul_generateur_par_fichier(fichier):
    """Le découpage train/test repose sur le générateur : un fichier n'en mélange pas deux."""
    generateurs = {ligne["generator"] for ligne in lire_csv(DOSSIER_DONNEES / fichier)}
    assert len(generateurs) == 1


def test_generateur_du_test_absent_de_l_entrainement():
    generateurs_train = {
        ligne["generator"] for nom in FICHIERS_TRAIN for ligne in lire_csv(DOSSIER_DONNEES / nom)
    }
    generateur_test = {ligne["generator"] for ligne in lire_csv(DOSSIER_DONNEES / FICHIER_TEST)}
    assert generateurs_train.isdisjoint(generateur_test)


def test_aucune_fuite_entre_entrainement_et_test():
    """Une question du test présente dans le train gonflerait le score de test."""
    train = {_normaliser(q) for q in charger_jeu(FICHIERS_TRAIN).questions}
    test = {_normaliser(q) for q in charger_jeu([FICHIER_TEST]).questions}
    assert train.isdisjoint(test)


def test_doublons_sans_etiquettes_contradictoires():
    """Les doublons sont tolérés, une même question avec deux étiquettes ne l'est pas.

    Trois phrases courtes (« je craque », « je tiens plus », « les œufs ? ») ont
    été écrites à l'identique par deux générateurs : c'est réaliste et elles
    portent la même étiquette. Une contradiction serait une erreur d'étiquetage.
    """
    train = charger_jeu(FICHIERS_TRAIN)
    etiquettes_par_question: dict[str, set[str]] = defaultdict(set)
    for question, etiquette in zip(train.questions, train.etiquettes, strict=True):
        etiquettes_par_question[_normaliser(question)].add(etiquette)
    contradictions = {q: e for q, e in etiquettes_par_question.items() if len(e) > 1}
    assert not contradictions


def test_peu_de_doublons():
    """Garde-fou : au-delà de 2 % de doublons, le dataset aurait été mal généré."""
    questions = [_normaliser(q) for q in charger_jeu(FICHIERS_TRAIN).questions]
    doublons = len(questions) - len(set(questions))
    assert doublons <= 0.02 * len(questions)
