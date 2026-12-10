#!/bin/sh
# Run SQL against the isolated llw_e2e database (never the real llw DB).
exec docker exec -i arvo-db-1 psql -U llw -d llw_e2e "$@"
