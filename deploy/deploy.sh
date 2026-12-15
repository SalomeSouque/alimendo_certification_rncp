#!/usr/bin/env bash
# Déploie une version d'Alimendo sur le serveur, ou revient à une version précédente.
#
# Usage (depuis n'importe où, sur le serveur) :
#   ./deploy/deploy.sh sha-1a2b3c4   # image publiée par la CD pour ce commit
#   ./deploy/deploy.sh develop       # dernière image de la branche develop
#   ./deploy/deploy.sh local         # construit les images sur le serveur (avant la CD)
#   ./deploy/deploy.sh "$(cat ~/.alimendo-deploy/previous)"   # retour arrière
#
# Option, toujours après le tag :
#   ./deploy/deploy.sh develop --sans-front
#   Déploie tout sauf le frontend : le domaine continue d'afficher la page de
#   maintenance (503), mais l'API, le VLM et le monitorage tournent et se vérifient
#   (deploy/verif_ouverture.sh). Ouverture ensuite : docs/deploiement.md § 9.
#
# Étapes : contrôle des fichiers du VLM -> récupération (ou build) des images ->
# redémarrage -> migrations -> attente du healthcheck de l'API -> mémorisation de la
# version dans .env et dans l'historique.
# Pendant le redémarrage, la page de maintenance prend le relais toute seule.
#
# Le profil "ai" (VLM) est toujours lancé : l'API sonde le VLM en permanence, et
# sans lui l'alerte « Dépendance indisponible » sonnerait sans arrêt.
#
# ATTENTION retour arrière : revenir à des images plus anciennes ne défait pas une
# migration. Si la version annulée contenait une migration, lancer d'abord
# `alembic downgrade <révision>` AVEC la version récente encore en place.

set -euo pipefail

USAGE="usage : deploy/deploy.sh <tag> [--sans-front]  (ex. sha-1a2b3c4, develop, local)"
TAG="${1:?$USAGE}"
OPTION="${2:-}"
# Le tag finit dans .env et dans des noms d'image : on n'accepte que des caractères sûrs.
if [[ ! "$TAG" =~ ^[A-Za-z0-9._-]{1,64}$ ]]; then
  echo "Tag refusé : '$TAG'" >&2
  exit 1
fi
SANS_FRONT=false
case "$OPTION" in
  "") ;;
  --sans-front) SANS_FRONT=true ;;
  *) echo "Option inconnue : '$OPTION'. $USAGE" >&2; exit 1 ;;
esac

cd "$(dirname "$0")/.."
[[ -f .env ]] || { echo "Fichier .env absent (cp .env.prod.example .env)" >&2; exit 1; }

COMPOSE=(docker compose -f docker-compose.prod.yml --profile app --profile ai)
STATE_DIR="${HOME}/.alimendo-deploy"
mkdir -p "$STATE_DIR"
CURRENT="$(cat "$STATE_DIR/current" 2>/dev/null || echo aucune)"

# Les fichiers du modèle se posent à la main (docs/services/vlm.md, partie 3). Sans eux,
# llama-server redémarre en boucle : on s'arrête avant de toucher à quoi que ce soit.
VLM_DIR="$(sed -n 's/^VLM_MODELES_DIR=//p' .env | tr -d '"'\''[:space:]')"
VLM_DIR="${VLM_DIR:-./modeles/vlm}"
for FICHIER in Qwen3.5-0.8B-Q8_0.gguf mmproj-BF16.gguf; do
  if [[ ! -s "$VLM_DIR/$FICHIER" ]]; then
    echo "Fichier du VLM absent ou vide : $VLM_DIR/$FICHIER" >&2
    echo "Le télécharger d'abord : docs/services/vlm.md, partie 3, étape 1." >&2
    exit 1
  fi
done

echo "==> Déploiement de '$TAG' (version actuelle : $CURRENT)"
$SANS_FRONT && echo "    sans le frontend : le domaine garde la page de maintenance"
export IMAGE_TAG="$TAG"

if [[ "$TAG" == "local" ]]; then
  "${COMPOSE[@]}" build api frontend
else
  # Le frontend est récupéré même avec --sans-front : l'ouverture n'aura rien à télécharger.
  "${COMPOSE[@]}" pull api frontend
fi

if $SANS_FRONT; then
  # --scale frontend=0 arrête et supprime le conteneur du frontend s'il tournait.
  "${COMPOSE[@]}" up -d --remove-orphans --scale frontend=0
else
  "${COMPOSE[@]}" up -d --remove-orphans
fi

echo "==> Migrations"
# alembic directement, sans `uv run` : uv resynchronisait un environnement à chaque
# déploiement (138 paquets réinstallés). alembic est dans le PATH des images récentes
# (/opt/venv) comme des plus anciennes (installation système) : le retour arrière marche.
"${COMPOSE[@]}" exec -T api alembic upgrade head

echo "==> Attente du healthcheck de l'API (90 s max)"
API_ID="$("${COMPOSE[@]}" ps -q api)"
for _ in $(seq 1 30); do
  STATUS="$(docker inspect -f '{{.State.Health.Status}}' "$API_ID" 2>/dev/null || echo inconnu)"
  [[ "$STATUS" == "healthy" ]] && break
  sleep 3
done
if [[ "$STATUS" != "healthy" ]]; then
  echo "L'API n'est pas saine (état : $STATUS). Logs : docker compose -f docker-compose.prod.yml logs api" >&2
  echo "Retour arrière possible : ./deploy/deploy.sh $CURRENT" >&2
  exit 1
fi

# Information seulement : le VLM charge son modèle en arrière-plan (60 s de marge dans
# son healthcheck) et une photo indisponible ne bloque pas le site.
VLM_ID="$("${COMPOSE[@]}" ps -q vlm)"
echo "==> VLM : $(docker inspect -f '{{.State.Health.Status}}' "$VLM_ID" 2>/dev/null || echo absent)" \
  "(starting = modèle en cours de chargement ; à revoir avec deploy/verif_ouverture.sh)"

# La version déployée devient celle par défaut : un `up -d` manuel ne change pas de version.
sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=${TAG}/" .env
[[ "$CURRENT" != "aucune" && "$CURRENT" != "$TAG" ]] && echo "$CURRENT" > "$STATE_DIR/previous"
echo "$TAG" > "$STATE_DIR/current"
echo "$(date -Iseconds) $TAG (avant : $CURRENT)" >> "$STATE_DIR/history.log"

if $SANS_FRONT; then
  echo "==> OK : '$TAG' déployée, site toujours fermé (page de maintenance)."
else
  echo "==> OK : '$TAG' en ligne."
fi
