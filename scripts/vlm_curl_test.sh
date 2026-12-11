#!/usr/bin/env bash
# Test d'inférence du VLM (Qwen3-VL via Ollama) sur une ou plusieurs photos.
#
# Envoie chaque photo à l'API Ollama avec le prompt et le format JSON candidats,
# puis affiche la réponse du modèle, les durées mesurées et la mémoire GPU occupée.
# Sert à fixer le prompt, le format de sortie et le timeout avant de brancher
# backend/app/services/vision_service.py (compétence C8, lot VLM).
#
# Usage :
#   scripts/vlm_curl_test.sh photo1.jpg [photo2.png ...]
#   scripts/vlm_curl_test.sh photos/*.jpg | tee docs/services/resultats_vlm_brut.txt
#
# Variables d'environnement (toutes optionnelles) :
#   VLM_TEST_URL   adresse d'Ollama vue depuis l'hôte (défaut : http://localhost:11434)
#   OLLAMA_MODEL   tag du modèle (défaut : qwen3-vl:4b-instruct-q4_K_M)
#   VLM_NUM_CTX    taille du contexte en tokens (défaut : 4096)
#   VLM_TIMEOUT    délai maximal d'un appel, en secondes (défaut : 120)
#   VLM_PROMPT_FICHIER fichier texte remplaçant le prompt utilisateur ci-dessous (essais de
#                  prompt sans toucher au backend, ex. scripts/vlm_prompts/v3_sans_exemples.txt)
#   VLM_SCHEMA_FICHIER fichier JSON remplaçant le schéma de sortie ci-dessous (même usage
#                  que VLM_PROMPT_FICHIER, ex. scripts/vlm_prompts/v4_schema.json)
#   VLM_API        "ollama" (défaut, POST /api/chat) ou "llamacpp" : llama-server de llama.cpp
#                  (API compatible OpenAI, POST /v1/chat/completions). Même prompt, même schéma,
#                  pour comparer les deux moteurs sur un même modèle (lot 40).
#   VLM_NUM_THREAD nombre de threads de calcul d'Ollama (défaut : vide, Ollama décide).
#                  Serveur sans GPU (lot 40) : nombre de cœurs réservés au conteneur.
#
# Prérequis : curl, jq, base64 ; nvidia-smi pour la mesure mémoire (facultatif).
# Aucune photo n'est conservée : le script lit le fichier et l'envoie, rien d'autre.

set -euo pipefail

VLM_TEST_URL="${VLM_TEST_URL:-http://localhost:11434}"
OLLAMA_MODEL="${OLLAMA_MODEL:-qwen3-vl:4b-instruct-q4_K_M}"
VLM_NUM_CTX="${VLM_NUM_CTX:-4096}"
VLM_TIMEOUT="${VLM_TIMEOUT:-120}"
VLM_NUM_THREAD="${VLM_NUM_THREAD:-}"
VLM_API="${VLM_API:-ollama}"
case "$VLM_API" in
  ollama|llamacpp) ;;
  *) echo "VLM_API doit valoir ollama ou llamacpp, reçu : $VLM_API" >&2; exit 1 ;;
esac
if [[ -n "$VLM_NUM_THREAD" && ! "$VLM_NUM_THREAD" =~ ^[1-9][0-9]*$ ]]; then
  echo "VLM_NUM_THREAD doit être un entier positif, reçu : $VLM_NUM_THREAD" >&2
  exit 1
fi

# Prompt candidat, version 2. Il sera recopié dans vision_service.py une fois validé.
# v1 (label + confidence seuls) : un assortiment de légumes donnait "laitue" et un
# plat cuisiné "riz", tous deux à 0,95. La v2 fait d'abord classer la photo
# (champ "contenu"), avant de nommer l'aliment.
PROMPT_SYSTEME="Tu identifies un aliment brut sur une photo, pour une application de nutrition. Tu réponds uniquement avec l'objet JSON demandé, sans aucun autre texte."

PROMPT_UTILISATEUR="Décris le contenu de cette photo selon ces règles.
- contenu : choisis exactement une valeur.
  \"aliment_unique\" : un seul aliment brut, ou plusieurs exemplaires du même aliment (trois pommes, une grappe de raisin).
  \"plusieurs_aliments\" : des aliments bruts différents, sans qu'un seul occupe l'essentiel de la photo.
  \"plat_prepare\" : un plat cuisiné, une assiette composée, un produit transformé.
  \"aucun_aliment\" : pas d'aliment visible.
- label : si contenu vaut \"aliment_unique\", nom générique de l'aliment en français, au singulier, en minuscules, sans marque ni préparation (exemples : \"tomate\", \"pomme\", \"brocoli\", \"saumon\", \"lentille\"). Sinon, chaîne vide \"\".
- confidence : ta confiance dans ta réponse, entre 0 et 1."

# Essai d'un autre prompt utilisateur, sans modifier celui du backend (lot 40).
VLM_PROMPT_FICHIER="${VLM_PROMPT_FICHIER:-}"
if [[ -n "$VLM_PROMPT_FICHIER" ]]; then
  [[ -f "$VLM_PROMPT_FICHIER" ]] || { echo "Prompt introuvable : $VLM_PROMPT_FICHIER" >&2; exit 1; }
  PROMPT_UTILISATEUR="$(cat "$VLM_PROMPT_FICHIER")"
fi

# Schéma imposé à la sortie (sorties structurées d'Ollama : champ "format").
# L'ordre des propriétés compte : le modèle écrit "contenu" avant "label".
# Volontairement simple : l'intervalle [0, 1] de confidence est revérifié côté backend.
SCHEMA='{
  "type": "object",
  "properties": {
    "contenu": {
      "type": "string",
      "enum": ["aliment_unique", "plusieurs_aliments", "plat_prepare", "aucun_aliment"]
    },
    "label": {"type": "string"},
    "confidence": {"type": "number"}
  },
  "required": ["contenu", "label", "confidence"]
}'

VLM_SCHEMA_FICHIER="${VLM_SCHEMA_FICHIER:-}"
if [[ -n "$VLM_SCHEMA_FICHIER" ]]; then
  [[ -f "$VLM_SCHEMA_FICHIER" ]] || { echo "Schéma introuvable : $VLM_SCHEMA_FICHIER" >&2; exit 1; }
  SCHEMA="$(jq -c . "$VLM_SCHEMA_FICHIER")" || { echo "Schéma JSON invalide : $VLM_SCHEMA_FICHIER" >&2; exit 1; }
fi

for outil in curl jq base64; do
  command -v "$outil" >/dev/null || { echo "Outil manquant : $outil" >&2; exit 1; }
done

if [[ $# -eq 0 ]]; then
  echo "Usage : $0 photo1.jpg [photo2.png ...]" >&2
  exit 1
fi

memoire_gpu() {
  # Mémoire GPU occupée (Mio), ou "n/a" si nvidia-smi est absent.
  if command -v nvidia-smi >/dev/null; then
    nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -n1
  else
    echo "n/a"
  fi
}

echo "Moteur : $VLM_API · modèle : $OLLAMA_MODEL · contexte : $VLM_NUM_CTX tokens · threads : ${VLM_NUM_THREAD:-auto} · prompt : ${VLM_PROMPT_FICHIER:-backend (v2)} · schéma : ${VLM_SCHEMA_FICHIER:-backend (v2)} · timeout : ${VLM_TIMEOUT} s · $VLM_TEST_URL"
echo "Mémoire GPU avant le premier appel : $(memoire_gpu) Mio"
echo

for photo in "$@"; do
  if [[ ! -f "$photo" ]]; then
    echo "== $photo : fichier introuvable, ignoré" >&2
    continue
  fi

  taille_ko=$(( $(stat -c %s "$photo") / 1024 ))
  corps=$(mktemp)
  reponse=$(mktemp)

  # --rawfile plutôt que --arg : une photo encodée en base64 dépasse vite la
  # taille maximale d'un argument de commande sous Linux (128 Kio).
  if [[ "$VLM_API" == "ollama" ]]; then
    chemin="/api/chat"
    jq -n \
      --arg model "$OLLAMA_MODEL" \
      --arg systeme "$PROMPT_SYSTEME" \
      --arg question "$PROMPT_UTILISATEUR" \
      --rawfile image <(base64 -w0 "$photo") \
      --argjson schema "$SCHEMA" \
      --argjson num_ctx "$VLM_NUM_CTX" \
      --arg num_thread "$VLM_NUM_THREAD" \
      '{
        model: $model,
        stream: false,
        format: $schema,
        options: ({temperature: 0, num_ctx: $num_ctx}
          + (if $num_thread == "" then {} else {num_thread: ($num_thread | tonumber)} end)),
        messages: [
          {role: "system", content: $systeme},
          {role: "user", content: $question, images: [$image]}
        ]
      }' > "$corps"
  else
    # llama-server : image en « data URL », schéma JSON imposé par response_format.
    # Le modèle et les threads sont fixés au lancement du serveur, pas dans la requête.
    chemin="/v1/chat/completions"
    jq -n \
      --arg systeme "$PROMPT_SYSTEME" \
      --arg question "$PROMPT_UTILISATEUR" \
      --rawfile image <(base64 -w0 "$photo") \
      --argjson schema "$SCHEMA" \
      '{
        stream: false,
        temperature: 0,
        max_tokens: 200,
        chat_template_kwargs: {enable_thinking: false},
        response_format: {type: "json_schema", json_schema: {name: "photo", schema: $schema}},
        messages: [
          {role: "system", content: $systeme},
          {role: "user", content: [
            {type: "image_url", image_url: {url: ("data:image/jpeg;base64," + $image)}},
            {type: "text", text: $question}
          ]}
        ]
      }' > "$corps"
  fi

  set +e
  code_http=$(curl -sS -o "$reponse" -w "%{http_code} %{time_total}" \
    --max-time "$VLM_TIMEOUT" \
    -H "Content-Type: application/json" \
    --data-binary @"$corps" \
    "$VLM_TEST_URL$chemin")
  statut_curl=$?
  set -e

  echo "== $photo (${taille_ko} Kio)"
  if [[ $statut_curl -ne 0 ]]; then
    echo "   échec curl (code $statut_curl) : timeout ou Ollama injoignable"
  else
    read -r http duree_totale <<<"$code_http"
    if [[ "$http" != "200" ]]; then
      echo "   HTTP $http : $(head -c 300 "$reponse")"
    else
      if [[ "$VLM_API" == "ollama" ]]; then
        contenu=$(jq -r '.message.content' "$reponse")
      else
        contenu=$(jq -r '.choices[0].message.content' "$reponse")
      fi
      echo "   sortie brute : $contenu"
      if echo "$contenu" | jq -e --argjson s "$SCHEMA" \
           '. as $o | type == "object" and (($s.required // []) | all(. as $k | $o | has($k)))' >/dev/null 2>&1; then
        echo "   JSON valide  : $(echo "$contenu" | jq -c .)"
      else
        echo "   JSON INVALIDE"
      fi
      if [[ "$VLM_API" == "ollama" ]]; then
        # Durées renvoyées par Ollama, en nanosecondes, converties en secondes.
        jq -r --arg total "$duree_totale" '
          "   durées (s)   : curl=\($total) total=\(.total_duration/1e9*100|round/100) chargement=\(.load_duration/1e9*100|round/100) image+prompt=\(.prompt_eval_duration/1e9*100|round/100) génération=\(.eval_duration/1e9*100|round/100)",
          "   tokens       : entrée=\(.prompt_eval_count) sortie=\(.eval_count)"
        ' "$reponse"
      else
        # Durées renvoyées par llama-server (champ timings), en millisecondes.
        jq -r --arg total "$duree_totale" '
          "   durées (s)   : curl=\($total) image+prompt=\(.timings.prompt_ms/1000*100|round/100) génération=\(.timings.predicted_ms/1000*100|round/100)",
          "   tokens       : entrée=\(.timings.prompt_n) sortie=\(.timings.predicted_n) (entrée = tokens recalculés, hors cache)"
        ' "$reponse"
      fi
    fi
  fi
  echo "   mémoire GPU  : $(memoire_gpu) Mio"
  echo

  rm -f "$corps" "$reponse"
done
