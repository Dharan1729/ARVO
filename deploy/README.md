# Deploying Lake & Land Watch (API + dashboard)

## Single VM (pilot): 2 vCPU / 4 GB RAM / 100 GB disk, Ubuntu 24.04, Docker Engine + compose plugin

```
                       ┌──────────── VM ─────────────────────────────────────────┐
 officials ── HTTPS ──▶│ Caddy (host, :443, auto TLS) ──▶ web (nginx :8080)     │
                       │                                   ├─ /        dist/    │
                       │                                   ├─ /api/  ─▶ api :8000 (uvicorn ×2)
                       │                                   └─ /tiles/ ─▶ tiles (Martin) [auth_request → /api/auth/check]
                       │ db (PostGIS 17)  ◀── api, tiles, pipeline jobs          │
                       │ ./data  (ARD, products, evidence, field photos, chip cache) │
                       └──────────────────────────────────────────────────────────┘
```

Memory budget (measured order of magnitude): PostGIS 1–1.5 GB (shared_buffers 512 MB), api 2 workers ≈ 2×180 MB,
Martin ≈ 50 MB, nginx ≈ 10 MB. Pipeline batch jobs (imagery/ML) run on a separate worker host or off-hours.

### 1. Configure
```bash
git clone … /opt/llw && cd /opt/llw
cat > .env <<EOF
LLW_DB_PASSWORD=$(openssl rand -base64 24)
LLW_JWT_SECRET=$(python3 -c "import secrets;print(secrets.token_urlsafe(48))")
LLW_ENV=production
LLW_COOKIE_SECURE=true          # served via HTTPS
LLW_WEB_PORT=127.0.0.1:8080     # only Caddy talks to nginx
LLW_BASEMAP=osm                 # or esri (visual reference only)
EOF
chmod 600 .env
```
| Variable | Meaning |
|---|---|
| `LLW_DB_URL` | set by compose for the api service |
| `LLW_JWT_SECRET` | HS256 signing key, ≥ 32 chars, **required** in production (api refuses to start otherwise) |
| `LLW_ENV` | `production` disables the dev secret and the demo-user seeder |
| `LLW_COOKIE_SECURE` | `true` behind HTTPS |
| `LLW_CORS_ORIGINS` | only needed if the UI is served from another origin |
| `LLW_JWT_TTL_MIN` | token lifetime (default 720) |
| `LLW_MAX_UPLOAD_MB` | per field photo (default 15) |

### 2. Start
```bash
docker compose up -d db
docker compose exec -T db psql -U llw -d llw -f /docker-entrypoint-initdb.d/004_api.sql   # existing DBs only
docker compose up -d --build api web tiles
curl -s localhost:8080/api/health
```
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
published/anchored externally so truncation of the newest audit rows is detectable.

### 5. Operations
* Logs: api writes one JSON line per request (`rid`, `path`, `status`, `ms`, `user`) — ship with Vector/Fluent Bit.
* Health: `GET /api/health` (DB + data freshness: latest observation date, latest alert month).
* Upgrades: `git pull && docker compose up -d --build api web`; schema changes are idempotent `db/migrations/0NN_*.sql`.

## Scaling out — same images, no code changes

| Pressure | Change |
|---|---|
| More users | `docker compose up -d --scale api=4` (nginx `upstream` round-robins; API is stateless: JWT auth, no sessions, chip cache is a pure function of inputs) or run api as a Kubernetes Deployment + HPA |
| Read load / dashboards | Add a PostgreSQL streaming **read replica**; point a second api pool (`LLW_DB_URL` → replica) at GET traffic via the ingress, keep writes (transitions, inspections) on the primary |
| Evidence / imagery volume | Move `data/` to object storage (MinIO / S3-compatible, object-lock): mount via s3fs/rclone or set `LLW_DATA_DIR` to the mount; evidence URIs are relative paths so rows don't change |
| Tiles | Martin is stateless — scale replicas; put a CDN/cache in front of `/tiles` (responses are per-user-private only because of auth) |
| Auth / SSO | Replace `llw.api.security._principal_from_token` with OIDC (Keycloak federated to state SSO / Parichay): verify RS256 via JWKS, map IdP role & jurisdiction claims → `Principal`. Every route already depends on the single `current_user` |
| Heavy PDFs | Dossier/monthly PDFs are generated in-request (≈ 0.5 s); move to a worker queue if they grow |

Kubernetes mapping: `api` Deployment (2+ replicas, readiness `/health`), `web` Deployment, `tiles` Deployment,
managed PostgreSQL/PostGIS (primary + replica), object storage, Keycloak; Ingress with WAF in the DMZ (docs/04 §4.12).
