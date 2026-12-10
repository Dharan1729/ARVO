#!/bin/sh
# Runs once, on a fresh PostGIS container (docker-entrypoint-initdb.d), after 006_integrity_security.sql:
# lets the read-only tile role log in. Password from LLW_TILES_DB_PASSWORD (compose passes it to the db service).
set -eu
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v pw="${LLW_TILES_DB_PASSWORD:-llw_tiles_dev_pw}" <<'SQL'
ALTER ROLE llw_tiles LOGIN PASSWORD :'pw';
SQL
