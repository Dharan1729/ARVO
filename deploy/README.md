# Deploying Lake & Land Watch (API + dashboard)

## Single VM (pilot): 2 vCPU / 4 GB RAM / 100 GB disk, Ubuntu 24.04, Docker Engine + compose plugin

```
                       ┌──────────── VM ─────────────────────────────────────────┐
 officials ── HTTPS ──▶│ Caddy (host, :443, auto TLS) ──▶ web (nginx :8080)     │
                       │                                   ├─ /        dist/    │
                       │                                   ├─ /api/  ─▶ api :8000 (uvicorn ×2)
                       │                                   └─ /tiles/ ─▶ tiles (Martin) [auth_request → /api/auth/check]
                       │ db (PostGIS 17)  ◀── api (owner role llw), tiles (read-only role llw_tiles), pipeline jobs │
                       │ ./data  (ARD, products, evidence, field photos, chip cache) │
                       └──────────────────────────────────────────────────────────┘
```

Memory budget (measured order of magnitude): PostGIS 1–1.5 GB (shared_buffers 512 MB), api 2 workers ≈ 2×180 MB,
Martin ≈ 50 MB, nginx ≈ 10 MB. Pipeline batch jobs (imagery/ML) run on a separate worker host or off-hours.

### 1. Configure
```bash
git clone … /opt/llw && cd /opt/llw
cat > .env <<EOF
LLW_DB_PASSWORD=$(openssl rand -base64 24 | tr -d '/+=')
LLW_TILES_DB_PASSWORD=$(openssl rand -base64 24 | tr -d '/+=')
LLW_JWT_SECRET=$(python3 -c "import secrets;print(secrets.token_urlsafe(48))")
LLW_ENV=production
LLW_BIND=127.0.0.1              # published ports listen on loopback only; Caddy on the host talks to nginx
LLW_WEB_PORT=8080
LLW_BASEMAP=osm                 # or esri (visual reference only)
EOF
chmod 600 .env
```
| Variable | Meaning |
|---|---|
| `LLW_DB_URL` | set by compose for the api service |
| `LLW_JWT_SECRET` | HS256 signing key, ≥ 32 chars, **required** in production (api refuses to start otherwise) |
| `LLW_ENV` | `production`: requires `LLW_JWT_SECRET`, refuses the development DB password `llw_dev_pw`, secure cookies by default, disables the demo-user seeder. In `dev` without a secret the API uses a random per-process secret (sessions end on restart) |
| `LLW_DB_PASSWORD` | PostGIS password of the owner role `llw` (compose passes it to db and api). Default `llw_dev_pw` is for laptops only |
| `LLW_TILES_DB_PASSWORD` | password of the read-only `llw_tiles` role Martin uses (set on first container start by `006b_tiles_role_login.sh`) |
| `LLW_BIND` | host address for published ports (db, web). Default `127.0.0.1`; do not change to `0.0.0.0` unless a firewall restricts access |
| `LLW_COOKIE_SECURE` | default: `true` when `LLW_ENV=production`, else `false`. Set `false` only for a plain-HTTP test deployment |
| `LLW_LOGIN_MAX_FAILURES` / `LLW_LOGIN_USER_MAX_FAILURES` / `LLW_LOGIN_WINDOW_S` | failed-login limits: per username+IP (in-process, default 8) and per username across all IPs and workers (DB table `login_failure`, default 25) within the window (default 300 s) |
| `LLW_CORS_ORIGINS` | only needed if the UI is served from another origin |
| `LLW_JWT_TTL_MIN` | token lifetime (default 720) |
| `LLW_MAX_UPLOAD_MB` | per field photo (default 15) |

### 2. Start
```bash
docker compose up -d db
# existing databases only (a fresh volume applies every migration on first start):
for f in 004_api 005_change 006_integrity_security; do
  docker compose exec -T db psql -U llw -d llw -v ON_ERROR_STOP=1 -f /docker-entrypoint-initdb.d/$f.sql
done
docker compose exec -T db psql -U llw -d llw -c "ALTER ROLE llw_tiles LOGIN PASSWORD '$LLW_TILES_DB_PASSWORD'"
docker compose up -d --build api web tiles
curl -s localhost:8080/api/health
```

**Ports.** Only `web` (nginx) is meant to be reached, through TLS. `db` is published on `LLW_BIND` (loopback)
for backups and pipeline jobs on the host; `tiles` (Martin) has no host port. For `npm run dev` on a laptop,
`docker compose -f docker-compose.yml -f deploy/compose.dev-tiles.yml up -d tiles` publishes Martin on
`127.0.0.1:3001`; the Vite dev proxy checks the session (`/auth/check`) before forwarding `/tiles`.

**Tiles.** Martin runs from `deploy/martin.yaml` with `auto_publish: false` and serves only the
`llw_boundary_tiles` view (registry boundaries; no alerts, inspections, reviews or users). It connects as
`llw_tiles`, which has `SELECT` on that view and nothing else (migration 006). nginx requires a signed-in user
(`auth_request`). The boundary layer is the same reference layer for every role, so tiles are not filtered by
jurisdiction; jurisdiction-scoped data (alerts, evidence) never goes through Martin.

**Client addresses.** nginx overwrites `X-Forwarded-For` with `$remote_addr`, and the realip module accepts a
forwarded client address only from private/loopback peers (Caddy on the host reaches nginx through Docker's
private gateway). That is safe because the web port listens on loopback only; if you ever expose nginx directly,
delete the `set_real_ip_from` lines in `deploy/nginx.conf`. uvicorn trusts forwarding headers only from private
networks (`FORWARDED_ALLOW_IPS` in `deploy/Dockerfile.api`).

**Database roles.** The API and the pipeline connect as the database owner `llw`. The append-only guards in
migration 006 (audit chain, `alert_transition`) therefore stop application bugs and SQL injection through the
app, but not someone holding the owner's password, who can disable triggers. For stronger separation, create a
non-owner application role with `INSERT`/`SELECT` on `audit_event` and `alert_transition` (no `UPDATE`,
`DELETE`, `TRUNCATE`, `TRIGGER`) and point `LLW_DB_URL` at it; keep the owner for migrations only. On a managed
PostgreSQL where the migration user lacks `CREATEROLE`, create `llw_tiles` yourself and grant it `SELECT` on
`llw_boundary_tiles` only.
Users: production identities come from the state IdP (see "Auth" below). For a closed pilot without SSO,
create accounts with `docker compose exec api python -m llw.api.seed --force --password '<strong>'`, then change
roles/jurisdictions in `app_user` / `user_jurisdiction`.

### 3. TLS
Either Caddy on the host (`deploy/Caddyfile.example`, automatic Let's Encrypt), or nginx + certbot
(`certbot --nginx -d llw.example.gov.in`) proxying to `127.0.0.1:8080`. HSTS on; port 8080 not exposed publicly.

### 4. Backups
`deploy/backup.sh` (cron 02:15): `pg_dump -Fc` of the database + tarball of `data/evidence`, 14-day local
retention. Ship copies off-site to object storage with object-lock (evidence retention ≥ 10 years, NFR-12).
Restore: `pg_restore -U llw -d llw --clean llw_YYYYMMDD.dump`. Test restores monthly.

The audit chain head (`GET /api/audit/verify` → `head_hash`) should be exported with each backup and
published/anchored externally so truncation of the newest audit rows is detectable. `verify` also compares the
walked head with the `audit_chain_head` row. Databases that ran the pre-006 trigger may contain forks caused by a
race between concurrent pipeline inserts; migration 006 recorded each such row in a hash-chained `REANCHOR`
audit event, and `verify` reports them as `legacy_race_forks_acknowledged` instead of failing. Any other fork,
hash mismatch or dangling link still fails verification.

### 5. Operations
* Logs: api writes one JSON line per request (`rid`, `path`, `status`, `ms`, `user`) — ship with Vector/Fluent Bit.
* Health: `GET /api/health` (DB + data freshness: latest observation date, latest alert month).
* Upgrades: `git pull && docker compose up -d --build api web`; schema changes are idempotent `db/migrations/0NN_*.sql`.

## Scaling out — same images, no code changes

| Pressure | Change |
|---|---|
| More users | `docker compose up -d --scale api=4` (nginx `upstream` round-robins; API is stateless: JWT auth, logout denylist and login-failure counters live in the DB, chip cache is a pure function of inputs) or run api as a Kubernetes Deployment + HPA |
| Read load / dashboards | Add a PostgreSQL streaming **read replica**; point a second api pool (`LLW_DB_URL` → replica) at GET traffic via the ingress, keep writes (transitions, inspections) on the primary |
| Evidence / imagery volume | Move `data/` to object storage (MinIO / S3-compatible, object-lock): mount via s3fs/rclone or set `LLW_DATA_DIR` to the mount; evidence URIs are relative paths so rows don't change |
| Tiles | Martin is stateless — scale replicas; put a CDN/cache in front of `/tiles` (responses are per-user-private only because of auth) |
| Auth / SSO | Replace `llw.api.security._principal_from_token` with OIDC (Keycloak federated to state SSO / Parichay): verify RS256 via JWKS, map IdP role & jurisdiction claims → `Principal`. Every route already depends on the single `current_user` |
| Heavy PDFs | Dossier/monthly PDFs are generated in-request (≈ 0.5 s); move to a worker queue if they grow |

Kubernetes mapping: `api` Deployment (2+ replicas, readiness `/health`), `web` Deployment, `tiles` Deployment,
managed PostgreSQL/PostGIS (primary + replica), object storage, Keycloak; Ingress with WAF in the DMZ (docs/04 §4.12).
