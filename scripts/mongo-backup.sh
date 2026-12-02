#!/bin/sh
# Runs inside the mongo-backup container (mongo:8.0 image has mongodump).
# Usage: mongo-backup.sh [--loop]
set -eu
OUT=/backups/mongo
INTERVAL=${BACKUP_INTERVAL_SECONDS:-21600}
RETENTION_DAYS=${BACKUP_RETENTION_DAYS:-14}
KEEP_MIN=${BACKUP_KEEP_MIN:-5}
mkdir -p "$OUT"

backup_once() {
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  file="$OUT/qiosk-mongo-$stamp.archive.gz"
  mongodump --uri "$MONGO_URI" --db "$MONGO_DB_NAME" --archive="$file" --gzip --quiet
  # Verify the archive is readable end to end without writing anything.
  mongorestore --uri "$MONGO_URI" --archive="$file" --gzip --dryRun --quiet
  sha256sum "$file" > "$file.sha256"
  chmod 0440 "$file" "$file.sha256"
  echo "$(date -u) mongo backup OK: $file"
  prune
}

# Delete archives older than RETENTION_DAYS, always keeping the newest KEEP_MIN.
prune() {
  ls -1t "$OUT"/qiosk-mongo-*.archive.gz 2>/dev/null | tail -n +$((KEEP_MIN + 1)) | while read -r old; do
    case "$old" in
      "$OUT"/qiosk-mongo-*.archive.gz) ;;
      *) continue ;;
    esac
    if [ -n "$(find "$old" -mtime +"$RETENTION_DAYS")" ]; then
      chmod 0640 "$old" "$old.sha256" 2>/dev/null || true
      rm -f -- "$old" "$old.sha256"
      echo "pruned $old"
    fi
  done
}

if [ "${1:-}" = "--loop" ]; then
  while true; do
    backup_once || echo "$(date -u) mongo backup FAILED" >&2
    sleep "$INTERVAL"
  done
else
  backup_once
fi
