#!/usr/bin/env bash
# ARVO public demo entrypoint: PostGIS (localhost only) -> synthetic fixtures -> read-only demo user -> API -> nginx.
# Every start is a clean slate: fresh database, fresh synthetic rasters, fresh random secrets.
set -euo pipefail

log() { echo "[demo] $*"; }
rand() { python -c 'import secrets; print(secrets.token_urlsafe(36))'; }

# Secrets: random per boot unless provided. A new JWT secret on restart simply signs everyone out.
export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-$(rand)}"
export LLW_JWT_SECRET="${LLW_JWT_SECRET:-$(rand)}"
export LLW_COOKIE_SECURE="${LLW_COOKIE_SECURE:-true}"      # set false only for plain-HTTP testing on non-localhost
export DEMO_USER="${DEMO_USER:-demo}" DEMO_PASSWORD="${DEMO_PASSWORD:-arvo-demo}"
PORT="${PORT:-8080}"
DB_URL="postgresql+psycopg://llw:${POSTGRES_PASSWORD}@127.0.0.1:5432/llw_demo"

# 1. PostGIS, listening on loopback only, sized for a small VM / PaaS instance
log "starting PostGIS"
docker-entrypoint.sh postgres -c listen_addresses=127.0.0.1 -c max_connections=40 -c shared_buffers=64MB \
  -c work_mem=8MB -c maintenance_work_mem=64MB -c effective_cache_size=256MB -c fsync=off -c synchronous_commit=off \
  -c full_page_writes=off -c log_min_messages=warning &
PG_PID=$!
for i in $(seq 1 120); do
  pg_isready -q -h 127.0.0.1 -U llw -d llw && break
  kill -0 "$PG_PID" 2>/dev/null || { log "PostGIS exited during start-up"; exit 1; }
  sleep 1
done
pg_isready -q -h 127.0.0.1 -U llw -d llw || { log "PostGIS did not become ready"; exit 1; }

# 2. Synthetic fixtures into a separate database llw_demo (created with every migration applied). SYNTHETIC ONLY.
log "loading synthetic fixtures"
#    (the loader prints the DB URL; redact the password before it reaches platform logs)
gosu llw env LLW_DB_URL="$DB_URL" python -m llw.api.dev_fixtures --db-url "$DB_URL" 2>&1 \
  | sed -E 's#(postgresql[+a-z]*://[^:/@]+:)[^@]+@#\1***@#g'

# 3. Keep exactly one active account: the read-only demo user. The fixture loader also creates the 8 development
#    users with the published password; they are deactivated and given random password hashes.
gosu llw env LLW_DB_URL="$DB_URL" python /app/deploy/demo/demo_users.py

# 4. API (one worker is plenty for a demo), loopback only, behind nginx under /api
log "starting API"
gosu llw env LLW_DB_URL="$DB_URL" uvicorn llw.api.main:app --app-dir /app --host 127.0.0.1 --port 8000 \
  --workers "${API_WORKERS:-1}" --proxy-headers --forwarded-allow-ips 127.0.0.1 --root-path /api --no-server-header &
API_PID=$!

# 5. nginx: static dashboard + read-only /api proxy with rate limits
REAL_IP=""
case "${DEMO_REAL_IP_HEADER:-}" in
  "") ;;                                  # directly exposed: trust nobody's forwarding headers
  X-Forwarded-For|Fly-Client-IP|X-Real-IP|CF-Connecting-IP|True-Client-IP)
    REAL_IP="set_real_ip_from 0.0.0.0/0; set_real_ip_from ::/0; real_ip_header ${DEMO_REAL_IP_HEADER};" ;;
  *) log "unsupported DEMO_REAL_IP_HEADER=${DEMO_REAL_IP_HEADER}"; exit 1 ;;
esac
sed -e "s|__PORT__|${PORT}|g" -e "s|__REAL_IP__|${REAL_IP}|" /etc/nginx/templates/demo.conf > /etc/nginx/conf.d/demo.conf
nginx -t -q
for i in $(seq 1 60); do
  python -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/health")' 2>/dev/null && break
  kill -0 "$API_PID" 2>/dev/null || { log "API exited during start-up"; exit 1; }
  sleep 1
done
log "starting nginx on :${PORT}  (sign in as ${DEMO_USER})"
nginx -g 'daemon off;' &
NGINX_PID=$!

trap 'kill -TERM $NGINX_PID $API_PID $PG_PID 2>/dev/null; wait' TERM INT
wait -n "$PG_PID" "$API_PID" "$NGINX_PID"
log "a service exited; stopping the container"
kill -TERM "$NGINX_PID" "$API_PID" "$PG_PID" 2>/dev/null || true
exit 1
