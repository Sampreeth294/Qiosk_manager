#!/usr/bin/env bash
# Restore the A1 MongoDB database from a backup made by mongo-backup.sh.
#
#   ./scripts/restore-mongo.sh backups/mongo/qiosk-mongo-<stamp>.archive.gz --yes-replace-current-data
#
# Steps: verify checksum -> safety backup of CURRENT data -> stop app and
# worker -> mongorestore --drop -> start. Pending sync operations in the
# backup are re-sent; the Sync API de-duplicates them by operationId.
set -euo pipefail
cd "$(dirname "$0")/.."

FILE=${1:-}
CONFIRM=${2:-}
if [ -z "$FILE" ] || [ ! -f "$FILE" ]; then
  echo "Usage: $0 backups/mongo/<file>.archive.gz --yes-replace-current-data"; exit 1
fi
if [ "$CONFIRM" != "--yes-replace-current-data" ]; then
  echo "Refusing: this replaces the current database. Re-run with --yes-replace-current-data"; exit 1
fi
case "$FILE" in
  backups/mongo/qiosk_cloud-mongo-*)
    echo "This is a Sync API (qiosk_cloud) backup; this script restores the qiosk database only."
    echo "Restore it with: docker compose stop sync-api && docker compose exec -T mongo-backup sh -c \\"
    echo "  'mongorestore --uri \"\$MONGO_URI\" --archive=/backups/mongo/$(basename "$FILE") --gzip --drop --nsInclude=qiosk_cloud.*'"
    exit 1 ;;
  backups/mongo/*.archive.gz) IN_CONTAINER="/backups/mongo/$(basename "$FILE")" ;;
  *) echo "Backup must be a backups/mongo/*.archive.gz file"; exit 1 ;;
esac

echo "1/5 Verifying checksum..."
(cd backups/mongo && sha256sum -c "$(basename "$FILE").sha256")

echo "2/5 Safety backup of the current database..."
docker compose exec -T mongo-backup /scripts/mongo-backup.sh

echo "3/5 Stopping frontend, worker and backend..."
docker compose stop frontend worker backend

echo "4/5 Restoring (replaces existing collections)..."
DB=$(docker compose exec -T mongo-backup sh -c 'echo $MONGO_DB_NAME' | tr -d '\r')
docker compose exec -T mongo-backup sh -c \
  "mongorestore --uri \"\$MONGO_URI\" --archive='$IN_CONTAINER' --gzip --drop --nsInclude='$DB.*'"

echo "5/5 Starting services..."
docker compose up -d
docker compose exec backend python manage.py sync_status
echo "Restore complete. Check the Server Monitor page."
