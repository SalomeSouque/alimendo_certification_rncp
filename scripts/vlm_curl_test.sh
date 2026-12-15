#!/usr/bin/env bash
# Test d'inférence du VLM sur une ou plusieurs photos (compétence C8).
#
# Envoie chaque photo au VLM avec le prompt et le schéma JSON choisis, puis affiche
# la réponse du modèle, les durées et les nombres de tokens mesurés par le moteur.
# Par défaut, la requête est exactement celle du backend (vision_service.py) :
# llama-server, prompt v7 et son schéma, image avant le texte. Sert à rejouer le jeu
# de photos de contrôle après toute modification du prompt (docs/services/vlm.md).
#
# Usage :
#   scripts/vlm_curl_test.sh photo1.jpg [photo2.png ...]
#   scripts/vlm_curl_test.sh photos/*.jpg | tee resultats_vlm.txt
#
# Variables d'environnement (toutes optionnelles) :
#   VLM_API        "llamacpp" (défaut) : llama-server, API compatible OpenAI, POST /v1/chat/completions.
#                  "ollama" : POST /api/chat, pour rejouer le benchmark du 10/12/2026 (Ollama 0.40.12).
#   VLM_TEST_URL   adresse du moteur vue depuis l'hôte
#                  (défaut : http://localhost:8080 pour llamacpp, http://localhost:11434 pour ollama)
#   VLM_TIMEOUT    délai maximal d'un appel, en secondes (défaut : 120)
#   VLM_PROMPT_FICHIER fichier du prompt utilisateur (défaut : scripts/vlm_prompts/v7_final.txt,
#                  celui du backend). Les versions essayées sont dans scripts/vlm_prompts/.
#   VLM_SCHEMA_FICHIER fichier du schéma de sortie (défaut : scripts/vlm_prompts/v7_final_schema.json)
#   Mode ollama uniquement (avec llama-server, ces réglages se fixent au lancement du serveur) :
#   OLLAMA_MODEL   tag du modèle (défaut : qwen3-vl:4b-instruct-q4_K_M)
#   VLM_NUM_CTX    taille du contexte en tokens (défaut : 4096)
#   VLM_NUM_THREAD nombre de threads de calcul (défaut : vide, Ollama décide)
#
# Mesure : llama-server garde en cache une requête déjà vue et la resert en 2 s.
# Pour mesurer un temps réel, utiliser des photos jamais envoyées ou redémarrer le service.
#
# Prérequis : curl, jq, base64 ; nvidia-smi pour la mesure mémoire (facultatif).
# Aucune photo n'est conservée : le script lit le fichier et l'envoie, rien d'autre.

set -euo pipefail

DOSSIER_PROMPTS="$(cd "$(dirname "$0")" && pwd)/vlm_prompts"
OLLAMA_MODEL="${OLLAMA_MODEL:-qwen3-vl:4b-instruct-q4_K_M}"
VLM_NUM_CTX="${VLM_NUM_CTX:-4096}"
VLM_TIMEOUT="${VLM_TIMEOUT:-120}"
VLM_NUM_THREAD="${VLM_NUM_THREAD:-}"
VLM_API="${VLM_API:-llamacpp}"
case "$VLM_API" in
  llamacpp) VLM_TEST_URL="${VLM_TEST_URL:-http://localhost:8080}" ;;
  ollama) VLM_TEST_URL="${VLM_TEST_URL:-http://localhost:11434}" ;;
  *) echo "VLM_API doit valoir llamacpp ou ollama, reçu : $VLM_API" >&2; exit 1 ;;
esac
if [[ -n "$VLM_NUM_THREAD" && ! "$VLM_NUM_THREAD" =~ ^[1-9][0-9]*$ ]]; then
  echo "VLM_NUM_THREAD doit être un entier positif, reçu : $VLM_NUM_THREAD" >&2
  exit 1
fi

# Même prompt système que le backend (vision_service.PROMPT_SYSTEME).
PROMPT_SYSTEME="Tu identifies un aliment brut sur une photo, pour une application de nutrition. Tu réponds uniquement avec l'objet JSON demandé, sans aucun autre texte."

# Prompt utilisateur et schéma : ceux du backend par défaut. Un test du backend
# (test_prompt_et_schema_identiques_aux_fichiers_valides) vérifie qu'ils sont identiques.
# $(cat …) retire le saut de ligne final du fichier, comme le backend.
VLM_PROMPT_FICHIER="${VLM_PROMPT_FICHIER:-$DOSSIER_PROMPTS/v7_final.txt}"
[[ -f "$VLM_PROMPT_FICHIER" ]] || { echo "Prompt introuvable : $VLM_PROMPT_FICHIER" >&2; exit 1; }
PROMPT_UTILISATEUR="$(cat "$VLM_PROMPT_FICHIER")"

# L'ordre des propriétés du schéma compte : le modèle écrit "contenu" avant "label".
VLM_SCHEMA_FICHIER="${VLM_SCHEMA_FICHIER:-$DOSSIER_PROMPTS/v7_final_schema.json}"
[[ -f "$VLM_SCHEMA_FICHIER" ]] || { echo "Schéma introuvable : $VLM_SCHEMA_FICHIER" >&2; exit 1; }
SCHEMA="$(jq -c . "$VLM_SCHEMA_FICHIER")" || { echo "Schéma JSON invalide : $VLM_SCHEMA_FICHIER" >&2; exit 1; }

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

if [[ "$VLM_API" == "ollama" ]]; then
  echo "Moteur : ollama · modèle : $OLLAMA_MODEL · contexte : $VLM_NUM_CTX tokens · threads : ${VLM_NUM_THREAD:-auto}"
else
  echo "Moteur : llamacpp (modèle, threads et contexte fixés au lancement du serveur)"
fi
echo "Prompt : $VLM_PROMPT_FICHIER · schéma : $VLM_SCHEMA_FICHIER · timeout : ${VLM_TIMEOUT} s · $VLM_TEST_URL"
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
    # llama-server : même requête que le backend. Image en « data URL » placée avant
    # le texte, schéma JSON imposé par response_format, réflexion de Qwen3.5 coupée.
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
    echo "   échec curl (code $statut_curl) : timeout ou moteur injoignable"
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
