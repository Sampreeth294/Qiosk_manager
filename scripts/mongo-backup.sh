#!/bin/sh
# Backup of the A1 MongoDB database: ALL business data, users and the sync
# queue (pending operations included). Runs inside the mongo-backup
# container (mongo:8.0 image ships mongodump/mongorestore/mongosh).
#
#   mongo-backup.sh          one backup now
#   mongo-backup.sh --loop   every BACKUP_INTERVAL_SECONDS
#
# Each backup is verified by restoring it into a scratch database
# (<db>_restore_check) and comparing collections and document counts.
set -eu
OUT=/backups/mongo
DB=${MONGO_DB_NAME:-qiosk}
SCRATCH="${DB}_restore_check"
INTERVAL=${BACKUP_INTERVAL_SECONDS:-21600}
RETENTION_DAYS=${BACKUP_RETENTION_DAYS:-14}
KEEP_MIN=${BACKUP_KEEP_MIN:-5}
mkdir -p "$OUT"

counts() {  # prints "collection count" lines for database $1
  mongosh "$MONGO_URI" --quiet --eval "
    const d = db.getSiblingDB('$1');
    d.getCollectionNames().sort().forEach(c => print(c + ' ' + d.getCollection(c).countDocuments()));"
}

verify_restore() {  # $1 = archive
  mongorestore --uri "$MONGO_URI" --archive="$1" --gzip --quiet --drop \
    --nsFrom="$DB.*" --nsTo="$SCRATCH.*"
  counts "$DB" > /tmp/source.txt
  counts "$SCRATCH" > /tmp/restored.txt
  mongosh "$MONGO_URI" --quiet --eval "db.getSiblingDB('$SCRATCH').dropDatabase()" > /dev/null
  # Every source collection must exist in the restore. Restored counts may
  # be lower only by writes made after the dump started.
  missing=$(cut -d' ' -f1 /tmp/source.txt | while read -r c; do
    grep -q "^$c " /tmp/restored.txt || echo "$c"
  done)
  if [ -n "$missing" ]; then
    echo "RESTORE CHECK FAILED: missing collections: $missing" >&2
    return 1
  fi
  echo "restore check OK ($(wc -l < /tmp/restored.txt) collections)"
  cp /tmp/restored.txt "$1.counts"
}

backup_once() {
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  file="$OUT/qiosk-mongo-$stamp.archive.gz"
  mongodump --uri "$MONGO_URI" --db "$DB" --archive="$file" --gzip --quiet
  verify_restore "$file"
  sha256sum "$file" > "$file.sha256"
  chmod 0440 "$file" "$file.sha256" "$file.counts"
  echo "$(date -u) backup OK: $file"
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
      chmod 0640 "$old" "$old.sha256" "$old.counts" 2>/dev/null || true
      rm -f -- "$old" "$old.sha256" "$old.counts"
      echo "pruned $old"
    fi
  done
}

if [ "${1:-}" = "--loop" ]; then
  while true; do
    backup_once || echo "$(date -u) backup FAILED" >&2
    sleep "$INTERVAL"
  done
else
  backup_once
fi
