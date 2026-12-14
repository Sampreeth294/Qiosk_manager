#!/usr/bin/env bash
# Creates .env.sync-api (git-ignored, chmod 600) for the Sync API on A1:
#   SYNC_DEVICES=A1,A2
#   DEVICE_SECRET_A1 = SYNC_DEVICE_SECRET from A1's own .env
#   DEVICE_SECRET_A2 = A2's existing secret, read once from Azure Key Vault
# Keeping A2's existing secret means A2 needs no new secret, only the new URL.
# Run once on A1 after `az login`, BEFORE deleting the Azure resource group.
# No secret is printed.
set -euo pipefail
cd "$(dirname "$0")/.."
KV=qiosk-kv-9ddd8f
OUT=.env.sync-api

[ ! -e "$OUT" ] || { echo "$OUT already exists; not overwriting"; exit 1; }
a1="$(grep -E '^SYNC_DEVICE_SECRET=' .env | head -1 | cut -d= -f2- | sed -E 's/^"(.*)"$/\1/')"
[ "${#a1}" -ge 32 ] || { echo "SYNC_DEVICE_SECRET in .env is missing or too short"; exit 1; }
a2="$(az keyvault secret show --vault-name "$KV" -n device-secret-a2 --query value -o tsv)"
[ "${#a2}" -ge 32 ] || { echo "could not read device-secret-a2 from Key Vault"; exit 1; }
kv_a1="$(az keyvault secret show --vault-name "$KV" -n device-secret-a1 --query value -o tsv)"
if [ "$kv_a1" = "$a1" ]; then echo "check: A1 secret in .env matches Key Vault"; else
  echo "WARNING: A1 secret in .env differs from Key Vault; using the one in .env"; fi

umask 077
cat > "$OUT" <<EOF
# Sync API secrets (A1 private cloud). Never commit. Created by scripts/make_sync_api_env.sh.
SYNC_DEVICES=A1,A2
DEVICE_SECRET_A1=$a1
DEVICE_SECRET_A2=$a2
EOF
chmod 600 "$OUT"
echo "wrote $OUT (chmod 600, git-ignored)"
