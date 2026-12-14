#!/usr/bin/env bash
# One-time copy of the Azure sync data to A1 (private cloud).
#
#   Cosmos DB  qiosk_cloud (operations = sync history, counters = cloudSequence,
#              nonces)                -> A1 MongoDB 127.0.0.1:27018, database qiosk_cloud
#   Blob       menu-media (menu images, named by SHA-256)
#                                     -> $MEDIA_DIR (default ./cloud-media), in the
#                                        Sync API's local format: <sha256> + <sha256>.type
#
# Copying cloudSequence numbers unchanged keeps every device's inbound cursor
# valid, so A1 and A2 continue syncing without a reset.
#
# Run on A1 after `az login`. No secrets are pasted or written to disk: the
# Cosmos connection string is read from Key Vault into a variable and handed to
# the mongo container through the environment only.
#
# Safe to re-run: it refuses to write into a non-empty local database/folder.
# Usage:  ./scripts/migrate_from_azure.sh
set -euo pipefail

RG=qiosk-sync-rg
KV=qiosk-kv-9ddd8f
STORAGE=qiosksyncst9ddd8f
CONTAINER=menu-media
APP=qiosk-sync-api
DB=qiosk_cloud
MONGO_IMG=mongo:8.0
LOCAL_URI="mongodb://127.0.0.1:27018/?directConnection=true"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
MEDIA_DIR="${MEDIA_DIR:-$REPO/cloud-media}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

say() { printf '\n==> %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

# mongosh in a throwaway container on the host network (reaches 127.0.0.1:27018).
local_sh() { docker run --rm --network host "$MONGO_IMG" mongosh "$LOCAL_URI" --quiet --eval "$1"; }
cosmos_sh() { docker run --rm -e COSMOS_URI "$MONGO_IMG" sh -c 'mongosh "$COSMOS_URI" --quiet --eval "$0"' "$1"; }

# Prints {"collection": count, ...} sorted, plus the highest cloudSequence.
COUNT_JS='const d=db.getSiblingDB("'$DB'"); const o={};
for (const c of d.getCollectionNames().sort()) o[c]=d.getCollection(c).countDocuments({});
const top=d.operations.find({},{cloudSequence:1}).sort({cloudSequence:-1}).limit(1).toArray();
o["max(operations.cloudSequence)"]=top.length?top[0].cloudSequence:null;
const ctr=d.counters.findOne({_id:"cloudSequence"}); o["counters.cloudSequence"]=ctr?ctr.value:null;
print(EJSON.stringify(o));'

# ---------------------------------------------------------------- 0. checks
say "0/5 Pre-flight checks"
az account show --query name -o tsv >/dev/null || die "run 'az login' first"
docker info >/dev/null 2>&1 || die "docker is not usable"
local_sh 'quit(db.hello().isWritablePrimary ? 0 : 1)' || die "A1 MongoDB (127.0.0.1:27018) is not up"
existing="$(local_sh "print(db.getSiblingDB('$DB').getCollectionNames().length)")"
[ "$existing" = "0" ] || die "local database $DB already has $existing collections; not overwriting"
if [ -d "$MEDIA_DIR" ] && [ -n "$(ls -A "$MEDIA_DIR")" ]; then die "$MEDIA_DIR is not empty; not overwriting"; fi
active="$(az containerapp revision list -n "$APP" -g "$RG" --query "length([?properties.active])" -o tsv 2>/dev/null || echo 0)"
[ "$active" = "0" ] || die "the Azure Sync API still has $active active revision(s); deactivate it first so data stops changing"
echo "ok: Azure Sync API is paused, local targets are empty"

# ---------------------------------------------------------------- 1. dump
say "1/5 Dumping Cosmos $DB (connection string read from Key Vault, never shown)"
COSMOS_URI="$(az keyvault secret show --vault-name "$KV" -n mongo-uri --query value -o tsv)"
[ -n "$COSMOS_URI" ] || die "could not read mongo-uri from Key Vault $KV"
export COSMOS_URI
docker run --rm -e COSMOS_URI "$MONGO_IMG" \
  sh -c 'mongodump --uri "$COSMOS_URI" --db '"$DB"' --archive --quiet' > "$WORK/$DB.archive"
echo "archive: $(du -h "$WORK/$DB.archive" | cut -f1)"

# ---------------------------------------------------------------- 2. restore
say "2/5 Restoring into A1 MongoDB ($DB); indexes are created by the Sync API itself"
docker run --rm -i --network host "$MONGO_IMG" \
  mongorestore --uri "$LOCAL_URI" --archive --nsInclude "$DB.*" --noIndexRestore --quiet \
  < "$WORK/$DB.archive"

# ---------------------------------------------------------------- 3. verify DB
say "3/5 Verifying document counts (Azure vs A1)"
azure_counts="$(cosmos_sh "$COUNT_JS")"
local_counts="$(local_sh "$COUNT_JS")"
unset COSMOS_URI
echo "Azure: $azure_counts"
echo "A1:    $local_counts"
[ "$azure_counts" = "$local_counts" ] || die "counts differ: database copy NOT verified"
echo "ok: database copy verified"

# ---------------------------------------------------------------- 4. images
say "4/5 Copying menu images from Blob container $CONTAINER"
# Shared-key access is disabled on this account, so use your Azure AD login.
# Grant yourself read access to the one container (no-op if you already have it).
ME="$(az ad signed-in-user show --query id -o tsv)"
SCOPE="$(az storage account show -g "$RG" -n "$STORAGE" --query id -o tsv)/blobServices/default/containers/$CONTAINER"
az role assignment create --assignee-object-id "$ME" --assignee-principal-type User \
  --role "Storage Blob Data Reader" --scope "$SCOPE" --only-show-errors -o none || true

list_blobs() {
  az storage blob list --auth-mode login --account-name "$STORAGE" -c "$CONTAINER" --num-results '*' \
    --query "[].[name, properties.contentSettings.contentType]" -o tsv --only-show-errors
}
for i in 1 2 3 4 5 6 7 8 9 10; do   # a new role assignment can take a few minutes to apply
  if list_blobs > "$WORK/blobs.tsv" 2>"$WORK/blobs.err"; then break; fi
  [ "$i" = 10 ] && { cat "$WORK/blobs.err" >&2; die "cannot list blobs (role not active yet? re-run in 5 minutes)"; }
  echo "waiting for the role assignment to apply ($i/10)..."; sleep 30
done
blob_count="$(grep -c . "$WORK/blobs.tsv" || true)"
echo "blobs in Azure: $blob_count"

mkdir -p "$MEDIA_DIR"
while IFS=$'\t' read -r name ctype; do
  [ -n "$name" ] || continue
  [[ "$name" =~ ^[0-9a-f]{64}$ ]] || { echo "skipping unexpected blob name: $name"; continue; }
  az storage blob download --auth-mode login --account-name "$STORAGE" -c "$CONTAINER" \
    -n "$name" -f "$MEDIA_DIR/$name" --no-progress --only-show-errors -o none
  printf '%s' "${ctype:-application/octet-stream}" > "$MEDIA_DIR/$name.type"
done < "$WORK/blobs.tsv"

# ---------------------------------------------------------------- 5. verify images
say "5/5 Verifying images (count + SHA-256 of every file)"
local_count=0; bad=0
for f in "$MEDIA_DIR"/*; do
  case "$f" in *.type) continue;; esac
  [ -e "$f" ] || continue
  local_count=$((local_count + 1))
  [ "$(sha256sum "$f" | cut -d' ' -f1)" = "$(basename "$f")" ] || { echo "hash mismatch: $f"; bad=$((bad + 1)); }
done
echo "Azure: $blob_count images   A1: $local_count images   hash mismatches: $bad"
[ "$blob_count" = "$local_count" ] && [ "$bad" = 0 ] || die "image copy NOT verified"
chmod -R a+rX "$MEDIA_DIR"

say "DONE: database and images copied and verified."
echo "Nothing in Azure was deleted. Keep Azure until A1 and A2 sync through A1."
