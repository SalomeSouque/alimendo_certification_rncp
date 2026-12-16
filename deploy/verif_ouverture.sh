#!/usr/bin/env bash
# Checklist technique d'ouverture du site (lots 39 et 40), à lancer sur le serveur.
#
# Usage (racine du dépôt, application déployée) :
#   ./deploy/verif_ouverture.sh | tee ~/verif_ouverture_$(date +%Y%m%d).txt
#
# Les tests passent par le domaine public, donc par Traefik, comme une visiteuse.
# Ils marchent aussi pendant que le frontend est arrêté (page de maintenance affichée) :
# l'API reste routée sous /api.
#
# Le compte de test créé pour vérifier le 403 est supprimé à la fin.
# Le dernier test bloque la connexion depuis l'IP du serveur pendant une minute :
# attendre une minute avant de relancer le script.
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

echo "-- Monitorage (docs/monitoring.md)"
verifier "/api/metrics non public"           503 "$(code "$API/metrics")"

lire_env() { sed -n "s/^$1=//p" .env | tr -d '"'\''[:space:]'; }
GRAFANA_PORT="$(lire_env GRAFANA_PORT)"; GRAFANA_PORT="${GRAFANA_PORT:-3001}"
if ! ECOUTE="$(ss -Htln 2>/dev/null | awk '{print $4}')" || [[ -z "$ECOUTE" ]]; then
  echo "ÉCHEC  ss indisponible : ports d'écoute non vérifiés (paquet iproute2)"
  ECHECS=$((ECHECS + 1))
elif grep -qE ":${GRAFANA_PORT}\$" <<<"$ECOUTE" && ! grep -E ":${GRAFANA_PORT}\$" <<<"$ECOUTE" | grep -qvE '^(127\.0\.0\.1|\[::1\]):'; then
  echo "OK     Grafana n'écoute que sur la boucle locale (port $GRAFANA_PORT)"
else
  echo "ÉCHEC  Grafana absent ou exposé hors de la boucle locale (ss -tln, port $GRAFANA_PORT)"
  ECHECS=$((ECHECS + 1))
fi
if [[ -z "$ECOUTE" ]]; then
  :
elif grep -qE ':9090$' <<<"$ECOUTE"; then
  echo "ÉCHEC  un port 9090 est ouvert sur le serveur : Prometheus ne doit publier aucun port"
  ECHECS=$((ECHECS + 1))
else
  echo "OK     Prometheus ne publie aucun port"
fi
verifier "Grafana répond par la boucle locale"   200 "$(code "http://127.0.0.1:${GRAFANA_PORT}/api/health")"

CIBLES="$("${DC[@]}" exec -T prometheus wget -qO- http://localhost:9090/api/v1/targets 2>/dev/null)"
if grep -q '"job":"api"' <<<"$CIBLES" && grep -q '"health":"up"' <<<"$CIBLES"; then
  echo "OK     Prometheus collecte l'API (cible api UP)"
else
  echo "ÉCHEC  cible api absente ou DOWN dans Prometheus (Status > Targets)"
  ECHECS=$((ECHECS + 1))
fi

# Lu sur le réseau interne, comme Prometheus : /metrics n'est pas joignable depuis le domaine.
METRIQUES="$("${DC[@]}" exec -T api python -c \
  "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/metrics').read().decode())" 2>/dev/null)"
if [[ -z "$METRIQUES" ]]; then
  echo "ÉCHEC  /metrics illisible depuis le conteneur api"
  ECHECS=$((ECHECS + 1))
else
  # RGPD : aucune adresse email ni adresse IP dans les étiquettes des métriques.
  ETIQUETTES="$(grep -v '^#' <<<"$METRIQUES" | grep -oE '\{[^}]*\}')"
  if grep -qE '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|([0-9]{1,3}\.){3}[0-9]{1,3}' <<<"$ETIQUETTES"; then
    echo "ÉCHEC  une étiquette de métrique contient une adresse email ou IP (RGPD)"
    ECHECS=$((ECHECS + 1))
  else
    echo "OK     aucune adresse email ni IP dans les étiquettes des métriques (RGPD)"
  fi
  BUDGET="$(sed -n 's/^alimendo_llm_budget_tokens_jour \([0-9.e+]*\)$/\1/p' <<<"$METRIQUES")"
  if awk -v b="${BUDGET:-0}" 'BEGIN { exit !(b > 0) }'; then
    echo "OK     budget journalier de tokens exposé ($BUDGET)"
  else
    echo "ÉCHEC  budget de tokens absent : MISTRAL_BUDGET_TOKENS_JOUR dans .env, puis redémarrer l'API"
    ECHECS=$((ECHECS + 1))
  fi
fi

WEBHOOK="$(lire_env DISCORD_WEBHOOK_URL)"
if [[ "$WEBHOOK" == https://discord.com/api/webhooks/* ]]; then
  echo "OK     webhook Discord renseigné (alerte de test à faire depuis Grafana)"
else
  echo "ÉCHEC  DISCORD_WEBHOOK_URL absent ou invalide dans .env"
  ECHECS=$((ECHECS + 1))
fi

echo "-- Éco-conception du front (lot 28, C17-CR7)"
# Fichier JavaScript du bundle actuel, lu dans la page d'accueil (son nom change à chaque build).
JS="$(curl -s "https://${DOMAIN}/" | grep -oE '/assets/index-[A-Za-z0-9_-]+\.js' | head -1)"
if [[ -z "$JS" ]]; then
  echo "ÉCHEC  bundle introuvable dans la page d'accueil (frontend arrêté, page de maintenance ?)"
  ECHECS=$((ECHECS + 1))
else
  ENTETES="$(curl -s -o /dev/null -D - -H 'Accept-Encoding: gzip' "https://${DOMAIN}${JS}" | tr -d '\r')"
  grep -qi '^content-encoding: gzip' <<<"$ENTETES" \
    && echo "OK     bundle JavaScript compressé (gzip)" \
    || { echo "ÉCHEC  bundle JavaScript non compressé (frontend/nginx.conf)"; ECHECS=$((ECHECS + 1)); }
  grep -qi '^cache-control: max-age=31536000' <<<"$ENTETES" \
    && echo "OK     bundle JavaScript gardé un an en cache" \
    || { echo "ÉCHEC  pas de cache long sur le bundle JavaScript"; ECHECS=$((ECHECS + 1)); }
  grep -qi '^x-content-type-options: nosniff' <<<"$ENTETES" \
    && echo "OK     en-têtes de sécurité conservés sur les fichiers en cache" \
    || { echo "ÉCHEC  en-têtes de sécurité perdus sur /assets (add_header dans une location ?)"; ECHECS=$((ECHECS + 1)); }
fi
grep -qi '^cache-control: no-cache' <<<"$(curl -s -o /dev/null -D - "https://${DOMAIN}/" | tr -d '\r')" \
  && echo "OK     page d'accueil revérifiée à chaque visite (no-cache)" \
  || { echo "ÉCHEC  la page d'accueil peut rester en cache après un déploiement"; ECHECS=$((ECHECS + 1)); }

echo "-- VLM (docs/services/vlm.md)"
VLM_ID="$("${DC[@]}" --profile ai ps -q vlm 2>/dev/null)"
VLM_ETAT="$(docker inspect -f '{{.State.Health.Status}}' "$VLM_ID" 2>/dev/null || echo absent)"
if [[ "$VLM_ETAT" == "healthy" ]]; then
  echo "OK     service vlm sain (modèle chargé)"
else
  echo "ÉCHEC  service vlm : état '$VLM_ETAT' (logs : ${DC[*]} --profile ai logs vlm)"
  ECHECS=$((ECHECS + 1))
fi
grep -qw avx /proc/cpuinfo && echo "INFO   le CPU a les instructions AVX" || echo "INFO   le CPU n'a pas les instructions AVX"

# En dernier : après ce test, l'IP du serveur ne peut plus se connecter pendant une minute.
echo "-- Limite de débit et vraie IP du client (incident #56, lot 25)"
# Onze connexions ratées, chacune avec une fausse IP différente dans X-Forwarded-For.
# Attendu : dix 401 puis un 429. Traefik remplace l'en-tête par la vraie IP, donc les
# onze essais comptent pour la même adresse (limite : 10 connexions par minute et par IP).
# Onze 401 : l'API croit l'IP envoyée par le client, la limite par IP se contourne.
CODES=()
for i in $(seq 1 11); do
  CODES+=("$(code -X POST "$API/auth/login" -H "X-Forwarded-For: 203.0.113.$i" \
    -H 'Content-Type: application/json' \
    -d '{"email":"verif-limite@example.com","password":"mauvais-mot-de-passe"}')")
done
echo "       codes obtenus : ${CODES[*]}"
if [[ "${CODES[0]}" == "429" ]]; then
  echo "ÉCHEC  IP déjà bloquée par un lancement récent : relancer le script dans une minute"
  ECHECS=$((ECHECS + 1))
elif [[ "${CODES[*]:0:10}" == "401 401 401 401 401 401 401 401 401 401" && "${CODES[10]}" == "429" ]]; then
  echo "OK     10 connexions ratées acceptées puis 429, fausses IP sans effet"
elif [[ "${CODES[10]}" == "401" ]]; then
  echo "ÉCHEC  aucun 429 : fausses IP prises en compte, voir le réglage forwardedHeaders de Traefik avec la personne qui gère le proxy"
  ECHECS=$((ECHECS + 1))
else
  echo "ÉCHEC  réponses inattendues (API arrêtée ou erreur) : docker compose logs api"
  ECHECS=$((ECHECS + 1))
fi

echo "== $ECHECS point(s) en échec"
[[ "$ECHECS" -eq 0 ]]
