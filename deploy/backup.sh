#!/usr/bin/env sh
# Nightly logical backup of the PostGIS database + evidence files. Cron (host):
#   15 2 * * *  /opt/llw/deploy/backup.sh >> /var/log/llw-backup.log 2>&1
set -eu
cd "$(dirname "$0")/.."
TS=$(date +%Y%m%d_%H%M)
DEST=${LLW_BACKUP_DIR:-/var/backups/llw}
mkdir -p "$DEST"
docker compose exec -T db pg_dump -U llw -d llw -Fc > "$DEST/llw_$TS.dump"
tar -czf "$DEST/evidence_$TS.tgz" -C data evidence
# keep 14 daily copies locally; ship off-site (object storage with object-lock) in production
find "$DEST" -name 'llw_*.dump' -mtime +14 -delete
find "$DEST" -name 'evidence_*.tgz' -mtime +14 -delete
echo "backup ok $TS"
