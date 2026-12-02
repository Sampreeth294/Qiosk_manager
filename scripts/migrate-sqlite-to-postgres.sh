#!/usr/bin/env bash
# One-time move of the existing SQLite data (backend/db.sqlite3) into the
# Docker PostgreSQL database. Safe to re-run: it refuses to load into a
# PostgreSQL database that already contains restaurants, and it never
# modifies or deletes the SQLite file.
#
# Usage (from the repository root, after `docker compose up -d db redis mongo`):
#   ./scripts/migrate-sqlite-to-postgres.sh
set -euo pipefail
cd "$(dirname "$0")/.."

SQLITE=backend/db.sqlite3
EXPORT_DIR=backups/migration
EXPORT=/backups/migration/sqlite-export-$(date -u +%Y%m%dT%H%M%SZ).json

[ -f "$SQLITE" ] || { echo "No $SQLITE found - nothing to migrate."; exit 0; }
[ -f .env ] || { echo "Create .env first (cp .env.example .env)."; exit 1; }
mkdir -p "$EXPORT_DIR"

echo "1/4 Exporting SQLite data (read-only)..."
docker compose run --rm --no-deps \
  -e DB_NAME= -e DB_USER= -e DB_PASSWORD= \
  -e SQLITE_PATH=/import/db.sqlite3 -e RUN_MIGRATIONS=0 -e MONGO_ENABLED=false \
  -v "$PWD/$SQLITE:/import/db.sqlite3:ro" \
  backend python manage.py dumpdata \
    --natural-foreign --natural-primary \
    -e contenttypes -e auth.permission -e sessions -e admin.logentry \
    -o "$EXPORT"

echo "2/4 Preparing PostgreSQL schema..."
docker compose run --rm backend python manage.py migrate --noinput

echo "3/4 Checking PostgreSQL is empty..."
if ! docker compose run --rm -e RUN_MIGRATIONS=0 backend python manage.py shell -v0 -c \
  "import sys; from core.models import Restaurant; sys.exit(1 if Restaurant.objects.exists() else 0)"; then
  echo "PostgreSQL already contains restaurant data. Refusing to load over it."
  echo "Export kept at ./$EXPORT_DIR for manual inspection."
  exit 1
fi

echo "4/4 Loading data into PostgreSQL..."
docker compose run --rm -e RUN_MIGRATIONS=0 backend python manage.py loaddata "$EXPORT"
docker compose run --rm -e RUN_MIGRATIONS=0 backend python manage.py register_device

echo
echo "Done. backend/db.sqlite3 was left untouched as a fallback copy."
echo "Optional next steps:"
echo "  docker compose exec backend python sync_to_mongo.py          # rebuild the Mongo mirror"
echo "  docker compose exec backend python manage.py sync_snapshot   # queue a full baseline for Azure"
