# ARVO public demo: ONE container with PostGIS + API + nginx, loaded with SYNTHETIC fixtures only.
#
#   docker build -f deploy/demo/Dockerfile -t arvo-demo .          # from the repo root
#   docker run --rm -p 8091:8080 arvo-demo                          # http://localhost:8091  (user demo / arvo-demo)
#
# Nothing from data/ is copied: the image contains code, config and migrations only. On every start the container
# creates a fresh database and regenerates the DEMO-* fixtures (python -m llw.api.dev_fixtures), so all state is
# ephemeral and a restart is a full reset. See deploy/demo/README.md.

# ---- 1. dashboard (static build) ----
FROM node:22-alpine AS web
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
ARG VITE_BASEMAP=osm
ENV VITE_BASEMAP=$VITE_BASEMAP
RUN npm run build

# ---- 2. runtime: PostGIS 17 (Debian bookworm, multi-arch) + Python 3.11 API + nginx ----
FROM imresamu/postgis:17-3.5
ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    MPLBACKEND=Agg PYTHONPATH=/app PATH=/opt/venv/bin:$PATH
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv nginx ca-certificates \
 && rm -rf /var/lib/apt/lists/* /etc/nginx/sites-enabled/default \
 && python3 -m venv /opt/venv
COPY deploy/requirements-api.txt /tmp/req.txt
RUN pip install -r /tmp/req.txt && rm /tmp/req.txt

WORKDIR /app
COPY llw ./llw
COPY config ./config
COPY db/migrations ./db/migrations
COPY deploy/demo/demo_users.py deploy/demo/entrypoint.sh ./deploy/demo/
COPY deploy/demo/nginx.demo.conf /etc/nginx/templates/demo.conf
COPY deploy/demo/demo_proxy.inc deploy/demo/demo-security-headers.conf /etc/nginx/templates/
COPY --from=web /src/dist /usr/share/nginx/html
# unprivileged user for the API; /data holds only the synthetic rasters, chips and chip cache
RUN useradd -r -u 10001 -d /app llw && mkdir -p /data && chown llw /data && chmod 755 deploy/demo/entrypoint.sh

ENV LLW_ENV=production LLW_DATA_DIR=/data LLW_JWT_TTL_MIN=120 LLW_MAX_UPLOAD_MB=1 \
    POSTGRES_USER=llw POSTGRES_DB=llw PORT=8080
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8080\")}/api/health').status==200 else 1)"
ENTRYPOINT ["/app/deploy/demo/entrypoint.sh"]
