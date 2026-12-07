#!/usr/bin/env bash
# Deploy the Qiosk Azure Sync API (run on this laptop, after `az login`).
#
#   ./azure/deploy/deploy.sh            first deployment, or update to new code
#
# Creates (in one resource group):
#   Cosmos DB for MongoDB (free tier)   operations store
#   Key Vault                           device secrets + database connection string
#   Container Registry (Basic)          the Sync API image (built in Azure, no local docker)
#   User-assigned managed identity      lets the app read Key Vault, pull the image
#                                       and read/write menu images
#   Storage account (Standard LRS)      private Blob container for menu images
#   Container Apps environment + app    HTTPS endpoint, scales to zero when idle
#
# Secrets are never printed, written to disk, or put on a command line:
#   device secrets are typed at a hidden prompt; the Cosmos connection string
#   goes straight from Azure into Key Vault.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SERVICE_DIR="$(cd "$HERE/../sync-api" && pwd)"
NAMES_FILE="$HERE/names.env"   # resource names only (no secrets)

# ---- names (globally unique ones get a random suffix, kept in names.env) ----
if [[ -f "$NAMES_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$NAMES_FILE"
else
  SUFFIX="$(openssl rand -hex 3)"
  cat > "$NAMES_FILE" <<EOF
LOCATION=${LOCATION:-centralindia}
RG=qiosk-sync-rg
COSMOS=qiosk-sync-db-$SUFFIX
KV=qiosk-kv-$SUFFIX
ACR=qiosksync$SUFFIX
IDENTITY=qiosk-sync-id
ENVIRONMENT=qiosk-sync-env
APP=qiosk-sync-api
DB_NAME=qiosk_cloud
DEVICES=A1,A2
EOF
  # shellcheck disable=SC1090
  source "$NAMES_FILE"
  echo "Resource names saved to $NAMES_FILE"
fi

# Added after the first deployments: derive the storage account name from the
# registry suffix and remember it, so re-runs keep using the same account.
if [[ -z "${STORAGE:-}" ]]; then
  STORAGE="qiosksyncst${ACR#qiosksync}"
  echo "STORAGE=$STORAGE" >> "$NAMES_FILE"
fi
MEDIA_CONTAINER="${MEDIA_CONTAINER:-menu-media}"

step() { printf '\n==> %s\n' "$*"; }
exists() { "$@" >/dev/null 2>&1; }

step "Checking Azure login"
SUBSCRIPTION="$(az account show --query id -o tsv)"
ME="$(az ad signed-in-user show --query id -o tsv)"
echo "Subscription: $(az account show --query name -o tsv)"

step "Registering providers and the containerapp CLI extension"
az extension add --name containerapp --upgrade --only-show-errors
for ns in Microsoft.App Microsoft.OperationalInsights Microsoft.DocumentDB \
          Microsoft.KeyVault Microsoft.ContainerRegistry Microsoft.ManagedIdentity Microsoft.Storage; do
  az provider register --namespace "$ns" --wait --only-show-errors
done

step "Resource group $RG ($LOCATION)"
az group create -n "$RG" -l "$LOCATION" --only-show-errors -o none

# Cosmos DB may live in a different region than the rest (some regions run
# out of Cosmos capacity). Set COSMOS_LOCATION in names.env to change it.
COSMOS_LOCATION="${COSMOS_LOCATION:-$LOCATION}"
step "Cosmos DB for MongoDB $COSMOS in $COSMOS_LOCATION (free tier: 1000 RU/s + 25 GB)"
COSMOS_STATE="$(az cosmosdb show -g "$RG" -n "$COSMOS" --query provisioningState -o tsv 2>/dev/null || true)"
if [[ "$COSMOS_STATE" == "Failed" ]]; then
  echo "Cosmos DB account $COSMOS is in a Failed state (it is empty). Delete it, then re-run:" >&2
  echo "  az cosmosdb delete -g $RG -n $COSMOS --yes" >&2
  exit 1
fi
if [[ -z "$COSMOS_STATE" ]]; then
  # Only one free-tier account is allowed per subscription.
  if ! az cosmosdb create -g "$RG" -n "$COSMOS" --kind MongoDB --server-version 6.0 \
    --enable-free-tier true --default-consistency-level Session \
    --locations regionName="$COSMOS_LOCATION" failoverPriority=0 isZoneRedundant=false \
    --only-show-errors -o none; then
    echo >&2
    echo "Cosmos DB could not be created in $COSMOS_LOCATION (often: no capacity in that region)." >&2
    echo "Delete the failed account, pick another allowed region in $NAMES_FILE" >&2
    echo "(COSMOS_LOCATION=..., and a new COSMOS=... name), then re-run:" >&2
    echo "  az cosmosdb delete -g $RG -n $COSMOS --yes" >&2
    exit 1
  fi
fi
# New free-tier accounts can come up as MongoDB 3.6 even when 6.0 is
# requested; the Sync API needs 4.2 or later (see sync-api/requirements.txt).
COSMOS_VERSION="$(az cosmosdb show -g "$RG" -n "$COSMOS" --query apiProperties.serverVersion -o tsv)"
if [[ "$COSMOS_VERSION" == "3.2" || "$COSMOS_VERSION" == "3.6" || "$COSMOS_VERSION" == "4.0" ]]; then
  echo "Cosmos DB reports MongoDB $COSMOS_VERSION; upgrading the account to 4.2..."
  az resource update --ids "$(az cosmosdb show -g "$RG" -n "$COSMOS" --query id -o tsv)" \
    --set properties.apiProperties.serverVersion=4.2 --only-show-errors -o none
  echo "The upgrade can take a few minutes to reach every Cosmos DB node."
fi
if ! exists az cosmosdb mongodb database show -g "$RG" -a "$COSMOS" -n "$DB_NAME"; then
  # Shared database throughput, kept at the free 1000 RU/s.
  az cosmosdb mongodb database create -g "$RG" -a "$COSMOS" -n "$DB_NAME" \
    --throughput 1000 --only-show-errors -o none
fi
for coll in operations counters nonces; do
  # Unsharded collections sharing the database's free throughput. The app
  # creates its (unique) indexes at startup, while the collections are empty.
  if ! exists az cosmosdb mongodb collection show -g "$RG" -a "$COSMOS" -d "$DB_NAME" -n "$coll"; then
    az cosmosdb mongodb collection create -g "$RG" -a "$COSMOS" -d "$DB_NAME" -n "$coll" \
      --only-show-errors -o none
  fi
done

step "Key Vault $KV (RBAC mode)"
if ! exists az keyvault show -g "$RG" -n "$KV"; then
  az keyvault create -g "$RG" -n "$KV" -l "$LOCATION" --enable-rbac-authorization true \
    --only-show-errors -o none
fi
KV_ID="$(az keyvault show -g "$RG" -n "$KV" --query id -o tsv)"
az role assignment create --assignee-object-id "$ME" --assignee-principal-type User \
  --role "Key Vault Secrets Officer" --scope "$KV_ID" --only-show-errors -o none || true
echo "Waiting 30s for the Key Vault role to take effect..."
sleep 30

step "Storing the Cosmos DB connection string in Key Vault (not shown)"
az cosmosdb keys list -g "$RG" -n "$COSMOS" --type connection-strings \
  --query "connectionStrings[0].connectionString" -o tsv \
  | tr -d '\r\n' \
  | az keyvault secret set --vault-name "$KV" -n mongo-uri --file /dev/stdin \
      --only-show-errors -o none

IFS=',' read -r -a DEVICE_LIST <<< "$DEVICES"
for device in "${DEVICE_LIST[@]}"; do
  name="device-secret-$(tr '[:upper:]' '[:lower:]' <<< "$device")"
  if exists az keyvault secret show --vault-name "$KV" -n "$name"; then
    echo "Key Vault already has $name (kept). To change it: az keyvault secret set --vault-name $KV -n $name --file <file>"
    continue
  fi
  echo
  echo "Secret for device $device: must equal SYNC_DEVICE_SECRET in that device's .env"
  echo "(at least 32 characters; leave empty to generate one for a device not set up yet)."
  read -r -s -p "  $device secret: " value; echo
  if [[ -z "$value" ]]; then
    value="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
    echo "  Generated. Read it later with: az keyvault secret show --vault-name $KV -n $name --query value -o tsv"
  elif (( ${#value} < 32 )); then
    echo "  Too short (min 32 characters)." >&2; exit 1
  fi
  printf '%s' "$value" | az keyvault secret set --vault-name "$KV" -n "$name" --file /dev/stdin \
    --only-show-errors -o none
  unset value
done

step "Managed identity $IDENTITY"
if ! exists az identity show -g "$RG" -n "$IDENTITY"; then
  az identity create -g "$RG" -n "$IDENTITY" --only-show-errors -o none
fi
ID_RES="$(az identity show -g "$RG" -n "$IDENTITY" --query id -o tsv)"
ID_PRINCIPAL="$(az identity show -g "$RG" -n "$IDENTITY" --query principalId -o tsv)"
az role assignment create --assignee-object-id "$ID_PRINCIPAL" --assignee-principal-type ServicePrincipal \
  --role "Key Vault Secrets User" --scope "$KV_ID" --only-show-errors -o none || true

ID_CLIENT="$(az identity show -g "$RG" -n "$IDENTITY" --query clientId -o tsv)"

step "Storage account $STORAGE (private menu images)"
if ! exists az storage account show -g "$RG" -n "$STORAGE"; then
  # No public blob access and no account keys: only Azure AD identities with
  # a data role (the app's managed identity) can read or write images.
  az storage account create -g "$RG" -n "$STORAGE" -l "$LOCATION" \
    --sku Standard_LRS --kind StorageV2 --access-tier Hot --https-only true \
    --min-tls-version TLS1_2 --allow-blob-public-access false --allow-shared-key-access false \
    --only-show-errors -o none
fi
STORAGE_ID="$(az storage account show -g "$RG" -n "$STORAGE" --query id -o tsv)"
# Created through the management API, so no data-plane key or role is needed here.
if ! exists az storage container-rm show --storage-account "$STORAGE" -n "$MEDIA_CONTAINER"; then
  az storage container-rm create --storage-account "$STORAGE" -n "$MEDIA_CONTAINER" \
    --public-access off --only-show-errors -o none
fi
az role assignment create --assignee-object-id "$ID_PRINCIPAL" --assignee-principal-type ServicePrincipal \
  --role "Storage Blob Data Contributor" \
  --scope "$STORAGE_ID/blobServices/default/containers/$MEDIA_CONTAINER" --only-show-errors -o none || true

step "Container registry $ACR and image build (runs in Azure)"
if ! exists az acr show -g "$RG" -n "$ACR"; then
  az acr create -g "$RG" -n "$ACR" --sku Basic --admin-enabled false --only-show-errors -o none
fi
ACR_ID="$(az acr show -g "$RG" -n "$ACR" --query id -o tsv)"
az role assignment create --assignee-object-id "$ID_PRINCIPAL" --assignee-principal-type ServicePrincipal \
  --role AcrPull --scope "$ACR_ID" --only-show-errors -o none || true
# Unique per deploy, so an update always rolls out a new revision.
TAG="$(git -C "$SERVICE_DIR" rev-parse --short HEAD 2>/dev/null || echo local)-$(date +%Y%m%d%H%M%S)"
IMAGE="$ACR.azurecr.io/qiosk-sync-api:$TAG"
# Build in Azure (ACR Tasks) when allowed. Some subscriptions, e.g. Azure for
# Students, block ACR Tasks: then build with local Docker and push.
if [[ "${BUILD_MODE:-auto}" != "local" ]] \
   && az acr build -r "$ACR" -t "qiosk-sync-api:$TAG" "$SERVICE_DIR" --only-show-errors; then
  :
else
  echo "Building the image with local Docker instead (ACR Tasks not available)."
  DOCKER="${DOCKER:-docker}"
  if ! $DOCKER info >/dev/null 2>&1; then
    DOCKER="sudo docker"   # this user is not in the docker group yet
  fi
  $DOCKER build -t "$IMAGE" "$SERVICE_DIR"
  # Short-lived (about 3 h) registry token from the current az login; no
  # admin user or password is enabled on the registry.
  az acr login -n "$ACR" --expose-token --query accessToken -o tsv --only-show-errors \
    | $DOCKER login "$ACR.azurecr.io" -u 00000000-0000-0000-0000-000000000000 --password-stdin
  $DOCKER push "$IMAGE"
  $DOCKER logout "$ACR.azurecr.io" >/dev/null 2>&1 || true
fi

step "Container Apps environment $ENVIRONMENT"
ENV_MODE="$(az containerapp env show -g "$RG" -n "$ENVIRONMENT" --query properties.environmentMode -o tsv 2>/dev/null || true)"
if [[ "$ENV_MODE" == "Express" ]]; then
  # Express environments cannot use Key Vault secret references.
  echo "Environment $ENVIRONMENT is in Express mode, which cannot read Key Vault secrets." >&2
  echo "Delete it (only if it has no apps), then re-run:  az containerapp env delete -g $RG -n $ENVIRONMENT --yes" >&2
  exit 1
fi
if ! exists az containerapp env show -g "$RG" -n "$ENVIRONMENT"; then
  # WorkloadProfiles mode with the built-in Consumption profile: pay per use,
  # inside the monthly free grant. (Newer CLIs default to Express mode.)
  az containerapp env create -g "$RG" -n "$ENVIRONMENT" -l "$LOCATION" \
    --environment-mode WorkloadProfiles --only-show-errors -o none
fi

KV_URI="https://$KV.vault.azure.net/secrets"
SECRETS=("mongo-uri=keyvaultref:$KV_URI/mongo-uri,identityref:$ID_RES")
ENVVARS=("MONGO_URI=secretref:mongo-uri" "MONGO_DB_NAME=$DB_NAME" "SYNC_DEVICES=$DEVICES"
         "MEDIA_BACKEND=blob" "MEDIA_BLOB_ACCOUNT_URL=https://$STORAGE.blob.core.windows.net"
         "MEDIA_CONTAINER=$MEDIA_CONTAINER" "AZURE_CLIENT_ID=$ID_CLIENT")
for device in "${DEVICE_LIST[@]}"; do
  lower="$(tr '[:upper:]' '[:lower:]' <<< "$device")"
  upper="$(tr '[:lower:]-' '[:upper:]_' <<< "$device")"
  SECRETS+=("device-secret-$lower=keyvaultref:$KV_URI/device-secret-$lower,identityref:$ID_RES")
  ENVVARS+=("DEVICE_SECRET_$upper=secretref:device-secret-$lower")
done

step "Container app $APP"
echo "Waiting 30s for the identity roles to take effect..."
sleep 30
if ! exists az containerapp show -g "$RG" -n "$APP"; then
  az containerapp create -g "$RG" -n "$APP" --environment "$ENVIRONMENT" \
    --image "$IMAGE" --registry-server "$ACR.azurecr.io" --registry-identity "$ID_RES" \
    --user-assigned "$ID_RES" \
    --ingress external --target-port 8080 --transport http \
    --min-replicas 0 --max-replicas 2 --cpu 0.25 --memory 0.5Gi \
    --secrets "${SECRETS[@]}" --env-vars "${ENVVARS[@]}" \
    --only-show-errors -o none
else
  az containerapp secret set -g "$RG" -n "$APP" --secrets "${SECRETS[@]}" --only-show-errors -o none
  az containerapp update -g "$RG" -n "$APP" --image "$IMAGE" \
    --set-env-vars "${ENVVARS[@]}" --only-show-errors -o none
fi
az containerapp ingress update -g "$RG" -n "$APP" --allow-insecure false --only-show-errors -o none

FQDN="$(az containerapp show -g "$RG" -n "$APP" --query properties.configuration.ingress.fqdn -o tsv)"
step "Checking https://$FQDN/healthz (first start from zero can take ~30s)"
for _ in $(seq 1 20); do
  if curl -fsS --max-time 10 "https://$FQDN/healthz" >/dev/null 2>&1; then
    echo "Sync API is up."
    break
  fi
  sleep 6
done

cat <<EOF

Done. Sync API URL:  https://$FQDN

On A1, set in ~/Desktop/Qiosk_manager/.env:
  AZURE_SYNC_API_URL=https://$FQDN
then:
  docker compose up -d backend worker
  docker compose exec backend python manage.py sync_snapshot   # once: full baseline
Logs: az containerapp logs show -g $RG -n $APP --follow
EOF
