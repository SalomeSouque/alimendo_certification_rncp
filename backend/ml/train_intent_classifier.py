"""Entraîne et évalue le classifieur d'intention du chatbot.

But du fichier : rejouer, en une commande, l'entraînement fait dans le notebook
`02_classifieur.ipynb` (dépôt alimendo_data_science), pour que le modèle livré
dans `app/ml/` soit toujours le produit du code et des données de ce dépôt.

Usage, depuis `backend/` :
    uv run python -m ml.train_intent_classifier            # écrit dans app/ml/
    uv run python -m ml.train_intent_classifier --sortie /tmp/modele

Le découpage train/test se fait par générateur : 3 LLM pour l'entraînement,
un 4e jamais vu pour le test, pour mesurer la généralisation à d'autres
formulations. Le filet de sécurité n'est pas recopié : il est importé depuis
le backend, une seule version des règles existe.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path

import joblib
import numpy as np
import sklearn
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, confusion_matrix, recall_score
from sklearn.pipeline import Pipeline

from app.services.intent_safety_net import VERSION_FILET, est_detresse

logger = logging.getLogger(__name__)

DOSSIER_DONNEES = Path(__file__).resolve().parent / "data"
DOSSIER_MODELE = Path(__file__).resolve().parents[1] / "app" / "ml"

FICHIERS_TRAIN = (
    "dataset_train_CLAUDE_opus5.csv",
    "dataset_train_CLAUDE_opus48.csv",
    "dataset_train_GPT_luna.csv",
)
FICHIER_TEST = "dataset_test_GEMINI_15pro.csv"
COLONNES = ("id_cat", "name_cat", "question", "generator")

# Ordre canonique = ordre de priorité en cas d'ambiguïté : les deux classes de
# sécurité d'abord, comme dans la matrice de confusion du notebook.
CLASSES = (
    "detresse_urgence",
    "restriction_alimentaire",
    "out_of_scope",
    "food_specific",
    "in_scope",
)
DETRESSE = "detresse_urgence"


@dataclass(frozen=True)
class Jeu:
    """Questions et étiquettes d'un jeu de données."""

    questions: list[str]
    etiquettes: list[str]


@dataclass(frozen=True)
class Evaluation:
    """Résultats du modèle seul et du modèle combiné au filet, sur le jeu de test."""

    accuracy_modele: float
    accuracy_combine: float
    rappel_modele: dict[str, float]
    rappel_combine: dict[str, float]
    matrice_combine: list[list[int]]


def lire_csv(chemin: Path) -> list[dict[str, str]]:
    """Lit un CSV du dataset en liste de lignes (dictionnaires)."""
    # utf-8-sig : un des CSV commence par un BOM (export d'un tableur).
    with chemin.open(encoding="utf-8-sig", newline="") as fichier:
        return list(csv.DictReader(fichier))


def charger_jeu(fichiers: tuple[str, ...] | list[str], dossier: Path = DOSSIER_DONNEES) -> Jeu:
    """Concatène un ou plusieurs CSV, dans l'ordre donné."""
    lignes = [ligne for nom in fichiers for ligne in lire_csv(dossier / nom)]
    return Jeu(
        questions=[ligne["question"] for ligne in lignes],
        etiquettes=[ligne["name_cat"] for ligne in lignes],
    )


def empreinte_donnees(dossier: Path = DOSSIER_DONNEES) -> dict[str, str]:
    """Empreinte sha256 de chaque CSV : relie un modèle aux données exactes qui l'ont produit."""
    return {
        nom: hashlib.sha256((dossier / nom).read_bytes()).hexdigest()
        for nom in (*FICHIERS_TRAIN, FICHIER_TEST)
    }


def construire_pipeline() -> Pipeline:
    """TF-IDF + régression logistique, avec les réglages justifiés dans le notebook.

    Pas de mots vides retirés : « pas », « plus », « sans », « éviter » portent
    le signal des classes restriction et détresse.
    """
    return Pipeline([
        ("tfidf", TfidfVectorizer(
            lowercase=True,
            strip_accents="unicode",
            ngram_range=(1, 2),
            min_df=2,
            sublinear_tf=True,
        )),
        ("clf", LogisticRegression(max_iter=1000, class_weight="balanced")),
    ])


def entrainer(train: Jeu) -> Pipeline:
    """Entraîne le pipeline sur le jeu d'entraînement."""
    pipeline = construire_pipeline()
    pipeline.fit(train.questions, train.etiquettes)
    return pipeline


def predire_combine(modele: Pipeline, questions: list[str]) -> np.ndarray:
    """Prédiction telle qu'en production : le filet prime, sinon le modèle décide."""
    predictions = modele.predict(questions)
    filet = np.array([est_detresse(q) for q in questions])
    return np.where(filet, DETRESSE, predictions)


def _rappels(vrai: list[str], predit: np.ndarray) -> dict[str, float]:
    valeurs = recall_score(vrai, predit, labels=list(CLASSES), average=None, zero_division=0)
    return {classe: round(float(v), 3) for classe, v in zip(CLASSES, valeurs, strict=True)}


def evaluer(modele: Pipeline, test: Jeu) -> Evaluation:
    """Évalue le modèle seul et le modèle combiné au filet de sécurité."""
    pred_modele = modele.predict(test.questions)
    pred_combine = predire_combine(modele, test.questions)
    return Evaluation(
        accuracy_modele=round(float(accuracy_score(test.etiquettes, pred_modele)), 3),
        accuracy_combine=round(float(accuracy_score(test.etiquettes, pred_combine)), 3),
        rappel_modele=_rappels(test.etiquettes, pred_modele),
        rappel_combine=_rappels(test.etiquettes, pred_combine),
        matrice_combine=confusion_matrix(test.etiquettes, pred_combine, labels=list(CLASSES)).tolist(),
    )


def construire_meta(train: Jeu, test: Jeu, evaluation: Evaluation, dossier: Path) -> dict:
    """Métadonnées livrées avec le modèle : réglages, données, résultats."""
    return {
        "model": "TfidfVectorizer(ngram 1-2) + LogisticRegression",
        "classes": list(CLASSES),
        "train_size": len(train.questions),
        "test_size": len(test.questions),
        "train_generators": ["claude_opus_5", "claude_opus_4.8", "gpt_luna"],
        "test_generator": "gemini_1.5_pro",
        "metrics_test": {
            "accuracy_model": evaluation.accuracy_modele,
            "accuracy_combined": evaluation.accuracy_combine,
            "recall_detresse_combined": evaluation.rappel_combine[DETRESSE],
            "recall_by_class_model": evaluation.rappel_modele,
            "recall_by_class_combined": evaluation.rappel_combine,
            # Lignes = classe réelle, colonnes = classe prédite, dans l'ordre de `classes`.
            "confusion_matrix_combined": evaluation.matrice_combine,
        },
        "safety_net_version": VERSION_FILET,
        "sklearn_version": sklearn.__version__,
        "dataset_sha256": empreinte_donnees(dossier),
        "date": datetime.datetime.now(tz=datetime.UTC).date().isoformat(),
    }


def executer(sortie: Path = DOSSIER_MODELE, dossier: Path = DOSSIER_DONNEES) -> dict:
    """Entraîne, évalue et écrit `intent_classifier.pkl` + `intent_classifier_meta.json`."""
    train = charger_jeu(FICHIERS_TRAIN, dossier)
    test = charger_jeu([FICHIER_TEST], dossier)
    modele = entrainer(train)
    evaluation = evaluer(modele, test)
    meta = construire_meta(train, test, evaluation, dossier)

    sortie.mkdir(parents=True, exist_ok=True)
    joblib.dump(modele, sortie / "intent_classifier.pkl")
    (sortie / "intent_classifier_meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    logger.info(
        "classifieur entraîné : accuracy %.3f (avec filet %.3f), rappel détresse avec filet %.3f",
        evaluation.accuracy_modele, evaluation.accuracy_combine, evaluation.rappel_combine[DETRESSE],
    )
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="Entraîne le classifieur d'intention.")
    parser.add_argument("--sortie", type=Path, default=DOSSIER_MODELE, help="dossier du modèle produit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    executer(args.sortie)


if __name__ == "__main__":
    main()
