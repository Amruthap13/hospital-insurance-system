#!/usr/bin/env sh
# Back up the PostgreSQL database and the uploaded-document storage of a running deployment.
#
#   deployment/scripts/backup.sh [backup-directory]
#
# Environment (defaults match docs/deployment-guide.md):
#   COMPOSE_PROJECT  Compose project name            (default: carebridge)
#   ENV_FILE         environment file                (default: .env.production)
#   COMPOSE_FILE     Compose file                    (default: docker-compose.prod.yml)
#
# Writes db-<timestamp>.dump (pg_dump custom format), storage-<timestamp>.tar.gz and a SHA-256
# checksum file. The database is dumped consistently while the application keeps running.
# Backups contain patient data: store them encrypted and with restricted access.
set -eu
# Git Bash on Windows would otherwise rewrite container paths such as /app/storage; no effect elsewhere.
export MSYS_NO_PATHCONV=1
PROJECT=${COMPOSE_PROJECT:-carebridge}
ENV_FILE=${ENV_FILE:-.env.production}
FILE=${COMPOSE_FILE:-docker-compose.prod.yml}
OUT=${1:-backups}
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
compose() { docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f "$FILE" "$@"; }

mkdir -p "$OUT"
umask 077
compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner' > "$OUT/db-$STAMP.dump"
compose exec -T backend tar -C /app/storage -czf - . > "$OUT/storage-$STAMP.tar.gz"
( cd "$OUT" && sha256sum "db-$STAMP.dump" "storage-$STAMP.tar.gz" > "backup-$STAMP.sha256" )
echo "Backup written to $OUT: db-$STAMP.dump, storage-$STAMP.tar.gz, backup-$STAMP.sha256"
