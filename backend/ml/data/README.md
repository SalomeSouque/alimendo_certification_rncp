# Dataset du classifieur d'intention

Ce dossier contient les données qui servent à entraîner et à évaluer le
classifieur d'intention du chatbot (`backend/ml/train_intent_classifier.py`).
C'est la seule copie de référence : le notebook `02_classifieur.ipynb` du dépôt
`alimendo_data_science` a servi à les explorer, mais il n'en est plus la source.

## Contenu

| Fichier | Rôle | Générateur | Lignes |
|---|---|---|---|
| `dataset_train_CLAUDE_opus5.csv` | Entraînement | Claude Opus 5 | 125 |
| `dataset_train_CLAUDE_opus48.csv` | Entraînement | Claude Opus 4.8 | 125 |
| `dataset_train_GPT_luna.csv` | Entraînement | GPT Luna | 125 |
| `dataset_test_GEMINI_15pro.csv` | Test | Gemini 1.5 Pro | 125 |

Colonnes : `id_cat` (1 à 5), `name_cat` (classe), `question`, `generator`.

Les 5 classes, dans l'ordre de priorité en cas d'ambiguïté :
`detresse_urgence`, `restriction_alimentaire`, `out_of_scope`, `food_specific`,
`in_scope`. Chaque fichier contient 25 questions par classe.

## Provenance

Les questions sont **synthétiques** : chaque LLM a reçu la même consigne
(définition des 5 classes, registres variés, des messages très courts aux longs
témoignages, fautes d'orthographe et langage SMS compris). Aucune question ne
vient d'une vraie personne : le dataset ne contient **aucune donnée
personnelle** et peut être publié dans un dépôt public.

Le jeu de test vient d'un générateur **absent de l'entraînement**. Le score de
test mesure donc la capacité du modèle à comprendre des formulations qu'il n'a
jamais vues, et pas seulement le style d'un LLM.

## Particularités connues

- **3 doublons** dans l'entraînement (« je craque », « je tiens plus », « les
  œufs ? ») : deux générateurs ont écrit la même phrase courte, avec la même
  étiquette. Ils sont gardés : ils sont réalistes et ne se contredisent pas.
  Le test `test_doublons_sans_etiquettes_contradictoires` refuse toute
  question présente avec deux étiquettes différentes.
- `dataset_train_GPT_luna.csv` commence par un BOM (export de tableur) : le
  script le lit en `utf-8-sig`.
- Les fins de ligne ne sont jamais converties par Git (`.gitattributes`) : le
  modèle livré enregistre l'empreinte sha256 de chaque fichier.

## Versionnement : Git plutôt que DVC

Les données sont versionnées directement dans Git. La pratique courante en
MLOps est d'utiliser DVC, qui garde dans Git une simple empreinte et stocke les
fichiers ailleurs. Elle répond à un problème de taille que ce dataset n'a pas :

- 4 fichiers texte, 68 Ko au total, modifiés rarement. Git gère bien les
  petits fichiers texte, et un changement d'étiquette reste lisible dans le
  diff d'une pull request ;
- DVC demanderait un stockage distant et des identifiants dans la CI, pour
  aucun gain à cette taille.

La traçabilité, qui est le vrai but du versionnement des données, est assurée
autrement : `intent_classifier_meta.json` enregistre l'empreinte sha256 des
fichiers qui ont produit le modèle, et un test vérifie qu'elles correspondent
aux données du dépôt.

**Passage à DVC** si le dataset dépasse quelques Mo, s'il contient des fichiers
binaires (images, audio), ou s'il intègre un jour de vraies questions
d'utilisatrices (il faudrait alors aussi le sortir du dépôt public).

## Modifier les données

1. Modifier le ou les CSV.
2. Réentraîner : `cd backend && uv run python -m ml.train_intent_classifier`.
3. Lancer les tests : `uv run pytest tests/ml`.
4. Commiter les CSV **avec** `app/ml/intent_classifier.pkl` et
   `app/ml/intent_classifier_meta.json`. Sinon les tests de traçabilité
   échouent dans la CI.
