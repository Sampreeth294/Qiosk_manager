#!/bin/sh
# Runs inside the db-backup container (backend image): periodic
# backup_database (PostgreSQL business data + sync queue) with a full
# restore test into a scratch database.
set -u
INTERVAL=${BACKUP_INTERVAL_SECONDS:-21600}
while true; do
  python manage.py backup_database --dir /backups/postgres --verify-restore \
    || echo "$(date -u) database backup FAILED" >&2
  sleep "$INTERVAL"
done
