#!/usr/bin/env sh
# Restore a backup made by backup.sh. This REPLACES the current database and document storage.
#
#   deployment/scripts/restore.sh <backup-directory> <timestamp> --yes
#
# Uses the same COMPOSE_PROJECT / ENV_FILE / COMPOSE_FILE variables as backup.sh. The API and
# worker are stopped during the restore and started again afterwards. Verify the checksums first.
set -eu
# Git Bash on Windows would otherwise rewrite container paths such as /app/storage; no effect elsewhere.
export MSYS_NO_PATHCONV=1
DIR=${1:?backup directory}
STAMP=${2:?backup timestamp, e.g. 20261205T101500Z}
[ "${3:-}" = "--yes" ] || { echo "This replaces the current database and storage. Re-run with --yes to confirm." >&2; exit 2; }
PROJECT=${COMPOSE_PROJECT:-carebridge}
ENV_FILE=${ENV_FILE:-.env.production}
FILE=${COMPOSE_FILE:-docker-compose.prod.yml}
compose() { docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f "$FILE" "$@"; }

( cd "$DIR" && sha256sum -c "backup-$STAMP.sha256" )
compose stop backend document-worker
compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --exit-on-error' < "$DIR/db-$STAMP.dump"
compose run --rm --no-deps -T --entrypoint sh backend -c 'find /app/storage -mindepth 1 -delete && tar -xzf - -C /app/storage' < "$DIR/storage-$STAMP.tar.gz"
compose start backend document-worker
echo "Restored $STAMP. Check: curl -fsS http://127.0.0.1:\${HTTP_PORT:-8080}/api/v1/health"
