"""Rapport d'évaluation publié par la chaîne ml-intent (C13 : rapport joint à la livraison).

Le rapport est construit à partir des métadonnées livrées avec le modèle :
les tests partent du vrai `intent_classifier_meta.json`, pas d'un faux.
"""

from __future__ import annotations

import copy
import json

import pytest

from app.services import intent_service
from ml.rapport_evaluation import construire_rapport, main

CHEMIN_META = intent_service.CHEMIN_MODELE.parent / "intent_classifier_meta.json"
META = json.loads(CHEMIN_META.read_text(encoding="utf-8"))


def test_sans_reference_le_rapport_montre_le_nouveau_modele_seul():
    rapport = construire_rapport(META, None)
    assert "pas de comparaison" in rapport
    assert "| Accuracy, modèle seul | — | 0.664 | — |" in rapport


def test_la_comparaison_donne_l_ecart_avec_le_modele_en_place():
    reference = copy.deepcopy(META)
    reference["metrics_test"]["accuracy_model"] = 0.600
    rapport = construire_rapport(META, reference)
    assert "| Accuracy, modèle seul | 0.600 | 0.664 | +0.064 |" in rapport
    assert "Données modifiées par rapport à la branche cible : **non**" in rapport


def test_des_donnees_modifiees_sont_signalees():
    reference = copy.deepcopy(META)
    reference["dataset_sha256"] = {}
    assert "**oui**" in construire_rapport(META, reference)


def test_la_matrice_de_confusion_a_une_ligne_par_classe():
    rapport = construire_rapport(META, None)
    for classe in META["classes"]:
        assert f"| `{classe}` | " in rapport


def test_main_ecrit_le_rapport(tmp_path):
    sortie = tmp_path / "artefacts" / "rapport.md"
    main(["--nouveau", str(CHEMIN_META), "--reference", str(tmp_path / "absent.json"), "--sortie", str(sortie)])
    assert sortie.read_text(encoding="utf-8").startswith("## Rapport d'évaluation")


def test_main_echoue_sans_modele_reentraine(tmp_path):
    with pytest.raises(SystemExit):
        main(["--nouveau", str(tmp_path / "absent.json"), "--reference", str(CHEMIN_META), "--sortie", str(tmp_path / "r.md")])
