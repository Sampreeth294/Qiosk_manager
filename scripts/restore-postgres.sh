#!/usr/bin/env bash
# Restore the A1 PostgreSQL database from a backup made by backup_database.
#
#   ./scripts/restore-postgres.sh backups/postgres/qiosk-pg-<stamp>.dump --yes-replace-current-data
#
# Steps: verify checksum -> safety backup of CURRENT data -> stop app + worker
# -> pg_restore --clean -> migrate -> start. Pending sync operations in the
# backup are re-sent after restart; Azure de-duplicates them by operationId.
set -euo pipefail
cd "$(dirname "$0")/.."

FILE=${1:-}
CONFIRM=${2:-}
if [ -z "$FILE" ] || [ ! -f "$FILE" ]; then
  echo "Usage: $0 backups/postgres/<file>.dump --yes-replace-current-data"; exit 1
fi
if [ "$CONFIRM" != "--yes-replace-current-data" ]; then
  echo "Refusing: this replaces the current database. Re-run with --yes-replace-current-data"; exit 1
fi
case "$FILE" in
  backups/postgres/*) IN_CONTAINER="/backups/postgres/$(basename "$FILE")" ;;
  *) echo "Backup must be under backups/postgres/ (mounted at /backups/postgres)"; exit 1 ;;
esac

echo "1/5 Verifying backup checksum and contents..."
docker compose run --rm --no-deps -e RUN_MIGRATIONS=0 backend \
  python manage.py backup_database --verify "$IN_CONTAINER"

echo "2/5 Safety backup of the current database..."
docker compose run --rm -e RUN_MIGRATIONS=0 backend \
  python manage.py backup_database --dir /backups/postgres/pre-restore

echo "3/5 Stopping backend, worker and backup jobs..."
docker compose stop frontend worker backend db-backup

echo "4/5 Restoring..."
docker compose run --rm --no-deps -e RUN_MIGRATIONS=0 backend sh -c \
  'PGPASSWORD="$DB_PASSWORD" pg_restore -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" --clean --if-exists --no-owner "$0"' \
  "$IN_CONTAINER"

echo "5/5 Applying migrations and starting services..."
docker compose up -d
docker compose exec backend python manage.py sync_status
echo "Restore complete. Check the Server Monitor page."
