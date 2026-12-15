"""Rapport d'évaluation du classifieur d'intention, publié sur la pull request.

But du fichier : mettre sous les yeux de la relectrice, dans la PR qui livre un
modèle, ce qui a changé par rapport au modèle en place. Le rapport compare les
métadonnées du modèle réentraîné par la chaîne ml-intent à celles du modèle
présent sur la branche cible (lues avec `git show`). Il ne décide rien : la
barrière, ce sont les tests du modèle (docs/tests_ml.md, famille V).

Usage, depuis `backend/` :
    uv run python -m ml.rapport_evaluation \\
        --nouveau artefacts/intent_classifier_meta.json \\
        --reference reference_meta.json \\
        --sortie artefacts/rapport.md

`--reference` peut pointer vers un fichier absent (première livraison) : le
rapport affiche alors le nouveau modèle seul.
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

ABSENT = "—"


def lire_meta(chemin: Path) -> dict | None:
    """Lit un fichier de métadonnées ; None s'il n'existe pas."""
    if not chemin.exists():
        logger.warning("pas de modèle de référence : %s introuvable", chemin)
        return None
    return json.loads(chemin.read_text(encoding="utf-8"))


def _valeur(meta: dict | None, *cles: str) -> float | None:
    """Va chercher meta[cle1][cle2]… ; None si une clé manque."""
    for cle in cles:
        if not isinstance(meta, dict) or cle not in meta:
            return None
        meta = meta[cle]
    return meta


def _format(valeur: float | None) -> str:
    return ABSENT if valeur is None else f"{valeur:.3f}"


def _ecart(avant: float | None, apres: float | None) -> str:
    if avant is None or apres is None:
        return ABSENT
    return f"{apres - avant:+.3f}"


def construire_rapport(nouveau: dict, reference: dict | None) -> str:
    """Rapport Markdown : métriques comparées, puis matrice de confusion du nouveau modèle."""
    lignes = [
        "## Rapport d'évaluation du classifieur d'intention",
        "",
        (
            f"Jeu de test : {nouveau['test_size']} questions, générateur `{nouveau['test_generator']}` "
            f"(jamais vu à l'entraînement). Entraînement : {nouveau['train_size']} questions."
        ),
        "",
    ]
    if reference is None:
        lignes.append("Aucun modèle en place sur la branche cible : pas de comparaison.")
    else:
        donnees_modifiees = nouveau["dataset_sha256"] != reference.get("dataset_sha256")
        lignes.append(f"Données modifiées par rapport à la branche cible : **{'oui' if donnees_modifiees else 'non'}**.")

    lignes += [
        "",
        "| Métrique (jeu de test) | Modèle en place | Nouveau modèle | Écart |",
        "|---|---|---|---|",
    ]
    metriques = [
        ("Accuracy, modèle seul", ("metrics_test", "accuracy_model")),
        ("Accuracy, modèle + filet", ("metrics_test", "accuracy_combined")),
    ] + [
        (f"Rappel `{classe}`, modèle + filet", ("metrics_test", "recall_by_class_combined", classe))
        for classe in nouveau["classes"]
    ]
    for libelle, cles in metriques:
        avant, apres = _valeur(reference, *cles), _valeur(nouveau, *cles)
        lignes.append(f"| {libelle} | {_format(avant)} | {_format(apres)} | {_ecart(avant, apres)} |")

    matrice = _valeur(nouveau, "metrics_test", "confusion_matrix_combined")
    if matrice is not None:
        classes = nouveau["classes"]
        lignes += [
            "",
            "Matrice de confusion du nouveau modèle, avec filet (lignes = classe réelle, colonnes = classe prédite) :",
            "",
            "| Réelle \\ prédite | " + " | ".join(f"`{c}`" for c in classes) + " |",
            "|---" * (len(classes) + 1) + "|",
        ]
        for classe, ligne in zip(classes, matrice, strict=True):
            lignes.append(f"| `{classe}` | " + " | ".join(str(n) for n in ligne) + " |")

    lignes += [
        "",
        (
            "La décision revient à l'étape « Validation du modèle » de la chaîne : seuils de rappel "
            "et cohérence avec le modèle commité (docs/tests_ml.md, famille V). "
            "Le modèle réentraîné est téléchargeable dans les artefacts de l'exécution."
        ),
        "",
    ]
    return "\n".join(lignes)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Rapport d'évaluation du classifieur d'intention.")
    parser.add_argument("--nouveau", type=Path, required=True, help="meta.json du modèle réentraîné")
    parser.add_argument("--reference", type=Path, required=True, help="meta.json du modèle en place")
    parser.add_argument("--sortie", type=Path, required=True, help="fichier Markdown produit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    nouveau = lire_meta(args.nouveau)
    if nouveau is None:
        raise SystemExit(f"modèle réentraîné introuvable : {args.nouveau}")
    rapport = construire_rapport(nouveau, lire_meta(args.reference))
    args.sortie.parent.mkdir(parents=True, exist_ok=True)
    args.sortie.write_text(rapport, encoding="utf-8")
    logger.info("rapport écrit dans %s", args.sortie)


if __name__ == "__main__":
    main()
