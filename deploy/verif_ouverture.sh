#!/usr/bin/env bash
# Checklist technique d'ouverture du site (lot 39), à lancer sur le serveur.
#
# Usage (racine du dépôt, application déployée) :
#   ./deploy/verif_ouverture.sh | tee ~/verif_ouverture_$(date +%Y%m%d).txt
#
# Les tests passent par le domaine public, donc par Traefik, comme une visiteuse.
# Ils marchent aussi pendant que le frontend est arrêté (page de maintenance affichée) :
# l'API reste routée sous /api.
#
# Le compte de test créé pour vérifier le 403 est supprimé à la fin.
# Sortie : une ligne OK / ÉCHEC par point, code de retour 1 si un point échoue.

set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

DOMAIN="$(sed -n 's/^APP_DOMAIN=//p' .env | tr -d '"'\''[:space:]')"
[[ -n "$DOMAIN" ]] || { echo "APP_DOMAIN absent du .env" >&2; exit 1; }
API="https://${DOMAIN}/api"
DC=(docker compose -f docker-compose.prod.yml)
ECHECS=0

# Affiche OK ou ÉCHEC selon que le code HTTP obtenu est celui attendu.
verifier() {
  local libelle="$1" attendu="$2" obtenu="$3"
  if [[ "$obtenu" == "$attendu" ]]; then
    echo "OK     $libelle ($obtenu)"
  else
    echo "ÉCHEC  $libelle (attendu $attendu, obtenu $obtenu)"
    ECHECS=$((ECHECS + 1))
  fi
}
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

echo "== Checklist d'ouverture : $DOMAIN, $(date -Iseconds)"

echo "-- Réglages de production"
verifier "/api/health public"               200 "$(code "$API/health")"
verifier "/api/docs coupé"                  404 "$(code "$API/docs")"
verifier "/api/openapi.json coupé"          404 "$(code "$API/openapi.json")"
verifier "/api/health/detail non public"    503 "$(code "$API/health/detail")"

TMP="$(mktemp)"
head -c 7000000 /dev/zero > "$TMP"
verifier "upload de 7 Mo refusé par Traefik" 413 "$(code -F "image=@${TMP};type=image/jpeg" "$API/ai/vision")"
rm -f "$TMP"

echo "-- Accès IA d'un compte qui vient de s'inscrire (lot 36)"
EMAIL="verif-ouverture-$(date +%s)@example.com"
PASS="$(openssl rand -hex 12)"
REPONSE="$(curl -s -X POST "$API/auth/register" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$EMAIL\",\"password\":\"$PASS\",\"consentement\":true}")"
TOKEN="$(sed -n 's/.*"access_token":"\([^"]*\)".*/\1/p' <<<"$REPONSE")"
if [[ -z "$TOKEN" ]]; then
  echo "ÉCHEC  inscription du compte de test : $REPONSE"
  ECHECS=$((ECHECS + 1))
else
  verifier "/ai/chat refusé sans validation" 403 "$(code -X POST "$API/ai/chat" \
    -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -d '{"question":"Quels aliments éviter ?"}')"
  PNG="$(mktemp --suffix=.png)"
  printf '\x89PNG\r\n\x1a\n' > "$PNG"
  verifier "/ai/vision refusé sans validation" 403 "$(code -X POST "$API/ai/vision" \
    -H "Authorization: Bearer $TOKEN" -F "image=@${PNG};type=image/png")"
  rm -f "$PNG"
fi
# Suppression du compte de test (RGPD : aucune donnée de test ne reste en production).
"${DC[@]}" exec -T db sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tAc \
  \"DELETE FROM utilisateur WHERE email = '$EMAIL';\"" >/dev/null \
  && echo "OK     compte de test supprimé" \
  || { echo "ÉCHEC  suppression du compte de test $EMAIL : à faire à la main"; ECHECS=$((ECHECS + 1)); }

echo "-- Sauvegardes"
BACKUP_DIR="${BACKUP_DIR:-$HOME/backups/alimendo}"
DERNIER="$(ls -1t "$BACKUP_DIR"/alimendo_*.dump 2>/dev/null | head -1)"
if [[ -n "$DERNIER" && -n "$(find "$DERNIER" -mtime -1)" ]]; then
  echo "OK     sauvegarde de moins de 24 h : $(basename "$DERNIER")"
else
  echo "ÉCHEC  aucune sauvegarde de moins de 24 h dans $BACKUP_DIR"
  ECHECS=$((ECHECS + 1))
fi
echo "       $(ls -1 "$BACKUP_DIR"/alimendo_*.dump 2>/dev/null | wc -l) dump(s) présents, plus ancien : $(ls -1tr "$BACKUP_DIR"/alimendo_*.dump 2>/dev/null | head -1 | xargs -r basename)"
crontab -l 2>/dev/null | grep -q backup_db.sh \
  && echo "OK     cron de sauvegarde en place" \
  || { echo "ÉCHEC  cron de sauvegarde absent (crontab -l)"; ECHECS=$((ECHECS + 1)); }

echo "-- Matériel, pour la décision VLM"
grep -qw avx /proc/cpuinfo && echo "INFO   le CPU a les instructions AVX" || echo "INFO   le CPU n'a pas les instructions AVX"

echo "== $ECHECS point(s) en échec"
[[ "$ECHECS" -eq 0 ]]
