# Deploying the Qiosk Azure Sync API

The Sync API is the **only** link between A1 and A2. Both devices open
outbound HTTPS connections to it. Nothing connects to A1 or A2 directly.

```
A1 (restaurant laptop) --HTTPS--> Azure Container Apps (Sync API) <--HTTPS-- A2
                                       |  managed identity
                         Key Vault (secrets)    Cosmos DB for MongoDB (operations)
```

| Piece | Azure resource | Cost on a student/free subscription |
|---|---|---|
| Sync API | Container Apps (Consumption), scales to zero | Inside the monthly free grant at restaurant volumes |
| Operations store | Cosmos DB for MongoDB, **free tier** (1000 RU/s, 25 GB) | Free; only one free-tier account per subscription |
| Secrets | Key Vault (RBAC) | A few cents per month |
| Image | Container Registry **Basic** | About USD 5 per month, paid from student credit |
| Logs | Log Analytics (created with the environment) | First 5 GB per month free |

Code lives in `azure/sync-api/`. The deploy script is `azure/deploy/deploy.sh`.

## 1. One-time: install and sign in to the Azure CLI (Ubuntu)

```bash
curl -sL https://aka.ms/InstallAzureCLIDeb | sudo bash
az login --use-device-code          # sign in with your student account
az account show -o table            # check that the right subscription is selected
```

## 2. Test the service on this laptop first

The local Mongo from `docker compose` must be running. The tests use a
scratch database and drop it afterwards.

```bash
cd ~/Desktop/Qiosk_manager/azure/sync-api
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m unittest -v                       # Sync API tests

cd ~/Desktop/Qiosk_manager/backend
../.venv/bin/python manage.py test sync.tests.test_cloud_e2e --parallel 1   # A1 worker <-> Sync API
```

## 3. Deploy

```bash
cd ~/Desktop/Qiosk_manager
grep SYNC_DEVICE_SECRET .env        # A1's secret: you will type it at a hidden prompt
./azure/deploy/deploy.sh
```

- **Region:** the script uses `centralindia`. If your subscription's policy
  rejects that region, delete `azure/deploy/names.env`, then run
  `LOCATION=southindia ./azure/deploy/deploy.sh`.
- **A1 secret:** paste A1's `SYNC_DEVICE_SECRET` when the script asks for it.
- **A2 secret:** A2 isn't set up yet, so leave its prompt empty and the
  script generates a secret for it. You'll copy that value into A2's `.env`
  later.
- **Re-running:** the script is safe to run again. Existing resources and
  secrets are kept, and a new image is built and rolled out.

The script ends by printing the URL, for example
`https://qiosk-sync-api.<random>.centralindia.azurecontainerapps.io`.

## 4. Connect A1

```bash
cd ~/Desktop/Qiosk_manager
nano .env                     # set AZURE_SYNC_API_URL=https://<the printed URL>
docker compose up -d backend worker
docker compose exec backend python manage.py sync_snapshot     # once: full baseline
docker compose exec backend python manage.py sync_status
```

**Admin → Server Monitor** should then show Azure **CONNECTED**, and the
queued operations should become **SYNCED**. An operation is only marked
SYNCED after a signed acknowledgement from the service, and the service only
sends one after the operation is stored in Cosmos DB.

## 5. Day-to-day

| Task | Command |
|---|---|
| Live logs | `az containerapp logs show -g qiosk-sync-rg -n qiosk-sync-api --follow` |
| Deploy new code | `./azure/deploy/deploy.sh` |
| Change a device secret | `az keyvault secret set --vault-name <KV> -n device-secret-a1 --file <file>`, then `az containerapp revision restart ...` and update that device's `.env` |
| Stop all costs | `az group delete -n qiosk-sync-rg` (**deletes the cloud copy of all operations**; A1's local data is not affected) |

Resource names are saved in `azure/deploy/names.env`.

## 6. Menu images

Menu pictures travel A1 → Azure → A2 like everything else:

1. An event that names an image also carries its SHA-256 (`image_sha256`).
2. Before sending such an event, A1 uploads the bytes:
   `PUT /v1/devices/A1/media/<sha256>`.
3. The Sync API checks the bytes against the key, accepts only JPEG, PNG,
   GIF or WebP up to 5 MB, and stores them in a **private** Blob container
   (`menu-media`). The storage account has no public access and no account
   keys; the app signs in with its managed identity, which has
   *Storage Blob Data Contributor* on that one container.
4. A2 applies the menu event, then downloads the image with
   `GET /v1/devices/A2/media/<sha256>`, checks the SHA-256 and saves it in
   its own `media/` folder. From then on A2 shows it even when offline.
   Until it arrives, A2 shows a placeholder.

To send pictures for menu items that already exist (once, on A1):

```bash
sudo docker compose exec backend python manage.py sync_snapshot --only menu_item
```

Cost: a few MB in Standard LRS storage, well under ₹1 a month.

## Security notes

- **Devices:** every `/v1` request is HMAC-signed by the device, with a 5-minute
  clock window and a single-use nonce. A device can only send and read as
  itself.
- **Responses:** every response is signed and bound to the request's nonce.
  An acknowledgement can't be forged or replayed.
- **Secrets:** the device secrets and the Cosmos DB connection string exist
  only in Key Vault. The app reads them through its managed identity, so
  they're never stored in code, in the image or in `names.env`.
- **Public endpoint:** only `/healthz` is unauthenticated, and it returns just
  `ok`.
- **Restored devices:** if a device is restored from an old backup and
  re-uses an entity version with different content, the service answers
  **CONFLICT** and keeps the original. A1 then shows the operation as
  CONFLICT instead of overwriting cloud data.
