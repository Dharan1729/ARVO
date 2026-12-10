# Hosting the public ARVO demo (synthetic data only)

This folder packages a **read-only public demo** of the dashboard and API. It runs as **one container** with
PostGIS, the API and nginx inside. The only data is the synthetic fixture set from `llw.api.dev_fixtures`: six
fake lakes (`DEMO-0001…6`), six alerts in different lifecycle states and generated Sentinel-2-like imagery. **No
real registry data, imagery, evidence or field photos are copied into the image, and nothing from `data/` is
mounted.**

Visitors sign in as **`demo` / `arvo-demo`** (change it with `DEMO_USER` / `DEMO_PASSWORD`).

| File | Purpose |
|---|---|
| `Dockerfile` | Two-stage build: the dashboard (`npm run build`), then PostGIS 17 + Python 3.11 API + nginx |
| `Dockerfile.dockerignore` | Keeps `data/`, `research/`, `e2e/`, venvs and `node_modules` out of the build context (BuildKit) |
| `entrypoint.sh` | On every start: PostGIS on loopback → load fixtures → lock down accounts → API → nginx |
| `demo_users.py` | Leaves one active account, the read-only `demo` user; deactivates the development users |
| `nginx.demo.conf`, `demo_proxy.inc`, `demo-security-headers.conf` | Read-only `/api` proxy with rate limits, security headers and no vector tiles |
| `docker-compose.demo.yml` | Runs the container on a single host (project name `arvo-demo`, port 8091) |

## What makes it safe for the public internet

- **Synthetic data only.** The image contains code, config and migrations. The container creates a fresh database
  (`llw_demo`) and regenerates the fixtures every time it starts, so a restart is a full reset and nothing a
  visitor does persists. `demo_users.py` refuses to run if the database holds any non-`DEMO-*` asset.
- **Read-only in two layers.**
  1. *Roles:* the only active account has `SENIOR_VIEWER` + `AUDITOR`. No lifecycle, review, inspection or
     link-decision endpoint accepts these roles, and the dashboard hides those buttons. The account still sees the
     queue, map, before/after viewer, overview, monthly report, dossier PDFs and the audit log with hash-chain
     verification.
  2. *Proxy:* nginx only lets `GET`/`HEAD` through to `/api`, plus `POST` to `/api/auth/login` and
     `/api/auth/logout`. Every other write gets a 403 before it reaches the API, whatever the role.
- **The development accounts are disabled.** The fixture loader creates the eight development users (`officer`,
  `admin`, …) with the published password `LLW-demo-2026`. `demo_users.py` deactivates them and replaces their
  password hashes with random ones.
- **Production settings.** `LLW_ENV=production`, a random `LLW_JWT_SECRET` and database password generated on
  every boot (restarting signs everyone out), `LLW_COOKIE_SECURE=true`, 2-hour tokens, the API running as an
  unprivileged user, and PostGIS and the API listening on `127.0.0.1` only. Only nginx's port is exposed.
- **Abuse limits.** Per-IP rate limits: 15 API requests/s (burst 60), 10 logins/min, 6 PDFs/min (PDFs are rendered
  per request), at most 30 connections. Request bodies are capped at 16 KB. The API also throttles failed logins.
  Responses carry CSP, `X-Frame-Options: DENY`, `nosniff` and `X-Robots-Tag: noindex`.
- **Small footprint.** One API worker, PostGIS tuned for about 64 MB of shared buffers, `fsync` off (the data is
  disposable). The compose file adds a 1 GB memory cap, `no-new-privileges` and a reduced capability set.

## Run it locally (or test before hosting)

From the repo root:

```bash
docker compose -f deploy/demo/docker-compose.demo.yml -p arvo-demo up -d --build
docker compose -f deploy/demo/docker-compose.demo.yml -p arvo-demo logs -f     # wait for "starting nginx"
open http://localhost:8091                                                     # demo / arvo-demo
docker compose -f deploy/demo/docker-compose.demo.yml -p arvo-demo down        # discards all demo state
```

Without compose: `docker build -f deploy/demo/Dockerfile -t arvo-demo . && docker run --rm -p 8091:8080 arvo-demo`.

The first build takes several minutes (npm install, Python wheels); the image is about 370 MB. Measured on an
Apple M4 laptop: a start takes about 18 seconds (PostGIS initialisation, then fixture generation) and the running
container uses about 230 MB of RAM after some browsing and PDF exports. Expect a slower start on a shared
fractional CPU.

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | Port nginx listens on inside the container. PaaS platforms set this for you |
| `DEMO_USER`, `DEMO_PASSWORD` | `demo`, `arvo-demo` | The single read-only account. These are published; they protect nothing real |
| `DEMO_REAL_IP_HEADER` | unset | Header with the client IP when a proxy is in front: `X-Forwarded-For` (Render, Railway, Caddy), `Fly-Client-IP` (Fly.io). Leave unset when the container is exposed directly, otherwise clients can spoof it to dodge rate limits |
| `LLW_COOKIE_SECURE` | `true` | Session cookie only over HTTPS (and `http://localhost`). Set `false` only to test over plain HTTP via an IP |
| `LLW_JWT_SECRET`, `POSTGRES_PASSWORD` | random per boot | Set them only if you need sessions to survive restarts |
| `API_WORKERS` | `1` | Uvicorn workers. Each needs about 150–200 MB |
| build arg `VITE_BASEMAP` | `osm` | `osm` or `esri` (see the basemap caveat below) |

## Hosting options

Whichever you choose, **deploy from a fresh `git clone`**, not from a working copy. A fresh clone has no
`data/` directory, and some PaaS uploaders ignore `Dockerfile.dockerignore` and send the whole folder as build
context.

Prices are approximate list prices as of late 2025 and change often: check the provider's pricing page before you
commit. The demo used about **230 MB of RAM** in local testing; 512 MB works, 1 GB gives comfortable headroom.

### Option A: a small VM (most control, cheapest always-on)

Any 1–2 GB Linux VM works, for example a Hetzner CX22 (2 vCPU, 4 GB, about €4–5/month), a DigitalOcean or Vultr
1 GB droplet (about $6/month) or an Oracle Cloud "Always Free" Ampere instance (the image is multi-arch).

```bash
# Ubuntu 24.04, as a sudo user
curl -fsSL https://get.docker.com | sudo sh
sudo apt-get install -y caddy                     # or follow https://caddyserver.com/docs/install
git clone https://github.com/Dharan1729/ARVO.git /opt/arvo-demo && cd /opt/arvo-demo

# bind to loopback only; Caddy terminates TLS in front
sudo DEMO_BIND=127.0.0.1:8091 DEMO_REAL_IP_HEADER=X-Forwarded-For \
  docker compose -f deploy/demo/docker-compose.demo.yml -p arvo-demo up -d --build

# /etc/caddy/Caddyfile  (DNS A/AAAA record for demo.example.org must point at the VM)
#   demo.example.org {
#     encode gzip
#     header Strict-Transport-Security "max-age=31536000"
#     reverse_proxy 127.0.0.1:8091
#   }
sudo systemctl reload caddy

# optional: nightly reset (fresh fixtures with current dates, clears accumulated sign-in audit rows)
echo '30 3 * * * root docker restart arvo-demo-demo-1' | sudo tee /etc/cron.d/arvo-demo-reset
```

Open only ports 22, 80 and 443 in the firewall (`sudo ufw allow OpenSSH && sudo ufw allow 80,443/tcp && sudo ufw
enable`). Docker publishes ports past `ufw`, which is why the compose port is bound to `127.0.0.1`.
Update with `git pull && docker compose -f deploy/demo/docker-compose.demo.yml -p arvo-demo up -d --build`.

### Option B: Fly.io (global edge, scale to zero)

Fly builds the Dockerfile and runs it as a Firecracker VM. Fly has no general free tier for new organisations; a
`shared-cpu-1x` machine with 1 GB costs about $6/month if it runs all the time. With auto-stop you pay only while
it is running, and idle demos cost close to nothing. A woken machine needs about 30–60 s before the first page
loads, because the fixtures are regenerated on start.

```bash
git clone https://github.com/Dharan1729/ARVO.git && cd ARVO
fly auth login
fly launch --no-deploy --copy-config=false --name arvo-demo --dockerfile deploy/demo/Dockerfile
```

Edit the generated `fly.toml` so it contains:

```toml
[build]
  dockerfile = "deploy/demo/Dockerfile"

[env]
  DEMO_REAL_IP_HEADER = "Fly-Client-IP"

[http_service]
  internal_port = 8080
  force_https = true
  auto_stop_machines = "stop"
  auto_start_machines = true
  min_machines_running = 0

  [[http_service.checks]]
    grace_period = "90s"
    interval = "30s"
    timeout = "5s"
    method = "GET"
    path = "/api/health"

[[vm]]
  size = "shared-cpu-1x"
  memory = "1gb"
```

Then `fly deploy` and `fly open`. Keep a single machine (`fly scale count 1`): each machine has its own
database, so several machines would give visitors different sessions.

### Option C: Render (simplest UI, free tier with cold starts)

1. *New → Web Service*, connect the GitHub repository, runtime **Docker**.
2. *Dockerfile path*: `deploy/demo/Dockerfile`; *Docker build context*: `.` (the repo root).
3. Environment variable `DEMO_REAL_IP_HEADER=X-Forwarded-For`. Render sets `PORT` itself and the container
   listens on it.
4. *Health check path*: `/api/health`.
5. Instance type: **Free** works for a showcase. It has 512 MB RAM, 0.1 CPU, sleeps after 15 minutes without
   traffic and takes a minute or more to wake (longer here, because PostGIS initialises and the fixtures are
   generated on each start). **Starter** (about $7/month, 512 MB, 0.5 CPU, always on) is the realistic minimum;
   if you see out-of-memory restarts, move to an instance with 1 GB or more.

### Option D: Railway

1. *New Project → Deploy from GitHub repo*.
2. Service variables: `RAILWAY_DOCKERFILE_PATH=deploy/demo/Dockerfile` and `DEMO_REAL_IP_HEADER=X-Forwarded-For`.
   Railway sets `PORT`.
3. *Settings → Networking → Generate Domain*. Optionally set the health-check path to `/api/health`.

Railway bills by usage: about $10 per GB of RAM per month plus CPU time, on top of the $5/month Hobby plan, which
includes $5 of usage. An idle demo at about 0.5 GB stays roughly within that. New accounts get a one-off trial
credit.

## Caveats

- **Basemap tiles.** The dashboard loads OpenStreetMap's public tile servers by default. Their
  [tile usage policy](https://operations.osmfoundation.org/policies/tiles/) allows light use with attribution
  (shown), but a popular public demo should switch to a commercial or self-hosted tile service. The `esri` basemap
  has its own terms and is labelled "visual reference only".
- **Dates move.** Fixture dates are computed relative to the day the container starts. A container left running
  for months shows "old" alerts until it restarts, so schedule a restart (the cron line above, or let a PaaS
  instance sleep).
- **Sign-ins and PDF exports are audited.** This is by design, so the audit log of a long-running instance grows by
  one row per sign-in or dossier export. A restart resets it.
- **`/api/docs` (Swagger UI) does not render** behind the demo's strict Content-Security-Policy, which blocks the
  CDN scripts Swagger UI loads. `/api/openapi.json` works.
- **No vector tiles.** Martin is not part of the demo; the map uses the API's GeoJSON boundaries (`/map/boundaries`),
  which is plenty for six lakes.
- **One instance only.** Each container has its own database. Do not scale horizontally; scale up instead.
- **Not a production template.** For a real deployment with real data, follow [`deploy/README.md`](../README.md):
  persistent volumes, backups, TLS, real accounts or SSO, and no demo user.
- **Do not create extra accounts in a running demo** with `llw.api.seed`: it would re-enable the development users
  with the published password.
