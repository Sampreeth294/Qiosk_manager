# Qiosk A2 Client Device Runbook (Ubuntu, MongoDB)

## 1. Architecture and Data Flow

Qiosk uses a hub-and-spoke topology across two Ubuntu laptops. The hub (the Sync API) is hosted on A1 as a private cloud:

```
┌─────────────── A1 (Main Server) ───────────────┐
│ Browser ──► nginx :8090 ──► daphne + Redis     │
│                               │                │
│                   MongoDB rs0 (qiosk)          │
└───────────────────────────────┼────────────────┘
                                │ HTTPS (HMAC-signed), Docker network
                                ▼
       A1 private cloud: edge :8445 ──► Sync API (cloud/sync-api)
                                ▲
                                │ HTTPS (HMAC-signed) over Tailscale
┌───────────────────────────────┼────────────────┐
│                   MongoDB rs0 (qiosk_a2)       │
│                               │                │
│ Browser ──► nginx :8190 ──► daphne + Redis     │
└─────────────── A2 (Client Device) ─────────────┘
```

- **Isolation:** A2 never connects to A1's application (no A1 API, WebSocket, or shared MongoDB). All cross-device communication flows exclusively through the Sync API, which A1 hosts at `https://<A1 Tailscale IP>:8445`.
- **Same codebase, client role:** Setting `QIOSK_DEVICE_ROLE=CLIENT` configures the backend and UI for A2:
  - **Outbound:** Customer orders placed on A2 (`A2-01`, `A2-02`, ... per restaurant and day), kitchen/order status updates, customer food ratings, and menu votes are written atomically with a `SyncOperation` row (`PENDING`) inside a local MongoDB transaction and pushed to the Sync API by `worker`. An operation is marked `SYNCED` only after an HMAC-verified `ACCEPTED` or `DUPLICATE` acknowledgement bound to the request nonce.
  - **Inbound:** A2's worker pulls events from the Sync API (`GET /v1/devices/A2/events?after=<cursor>`), validates and de-duplicates them into `InboundEvent`, applies A1's restaurants, settings, menu categories, menu items, and order updates using the **exact same MongoDB ObjectIds**, and broadcasts order updates over A2's own local Redis/Channels WebSocket.
  - **Images:** Menu item payloads carry the image path and its SHA-256. A2 downloads the picture from the Sync API (never from A1's app), verifies the hash and stores it in `a2/media/`. Until a picture has arrived, A2 shows `/images/menu-placeholder.svg`.
  - **Allowed vs. blocked on A2:** Customer ordering, menu viewing, POS/order/kitchen status updates, food ratings, customer voting, and `Client Monitor` are enabled. Restaurant creation/editing, settings editing, menu editing, procurement, suppliers, purchase orders, inventory administration, and expenses return `403 Forbidden`.

---

## 2. Environment Variables (`a2/.env`)

Copy `a2/.env.example` to `a2/.env`. Key variables:

| Variable | Default (`a2/.env.example`) | Purpose |
|---|---|---|
| `QIOSK_DEVICE_ROLE` | `CLIENT` | Enables client mode (`A2` defaults, `403` on admin/menu/procurement/inventory endpoints, placeholder images until a picture arrives through the Sync API, `Client Monitor` UI). |
| `SYNC_DEVICE_ID` | `A2` | Device identifier used for signing, outbox rows, and `A2-01` order numbering. |
| `SYNC_DEVICE_NAME` | `"Qiosk Client Device"` | Human-readable label shown in `Device` and `Client Monitor`. |
| `SYNC_INBOUND_ENABLED` | `true` | Enables inbound event pull from the Sync API (explicit `.env` value always overrides role defaults). |
| `SYNC_API_URL` | *(empty)* | `https://<A1 Tailscale IP>:8445`, the Sync API on A1. Empty keeps operations PENDING. |
| `SYNC_CA_FILE` | `/certs/qiosk-ca.pem` | A1's CA certificate; copy A1's `certs/qiosk-ca.pem` to `a2/certs/qiosk-ca.pem`. |
| `SYNC_DEVICE_SECRET` | `CHANGE_ME_...` | Shared HMAC-SHA256 secret for `A2` (must match `DEVICE_SECRET_A2` in A1's `.env.sync-api`). Never commit `.env`. |
| `DJANGO_SECRET_KEY` | `CHANGE_ME_...` | Django session/CSRF signing secret (unique to A2). |
| `MONGO_DB_NAME` | `qiosk_a2` | Local MongoDB database name on A2's `rs0` replica set. |
| `A2_MONGO_HOST_PORT` | `27019` | Host port bound to `127.0.0.1` for A2's MongoDB. |
| `A2_HTTP_PORT` | `8190` | Host port bound to `127.0.0.1` for A2's nginx web UI. |
| `A2_BACKEND_PORT` | `8191` | Host port bound to `127.0.0.1` for A2's Django backend/admin. |
| `SYNC_POLL_SECONDS` | `5` | Worker push/pull polling interval in seconds. |

---

## 3. Fresh Ubuntu Laptop Installation & Runbook

### 3.1 Install prerequisites

```bash
sudo apt update && sudo apt install -y git docker.io docker-compose-v2 docker-buildx
sudo usermod -aG docker $USER
# Log out and log back in (or run: newgrp docker) so group membership applies
```

### 3.2 Clone and configure

```bash
git clone <YOUR_REPO_URL> Qiosk_manager
cd Qiosk_manager

cp a2/.env.example a2/.env
chmod 600 a2/.env

# Generate two distinct secrets (one for DJANGO_SECRET_KEY, one for SYNC_DEVICE_SECRET):
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
python3 -c "import secrets; print(secrets.token_urlsafe(48))"

nano a2/.env   # set DJANGO_SECRET_KEY and SYNC_DEVICE_SECRET
```

### 3.3 Start, inspect logs, and stop

```bash
cd a2

# Build and start all A2 containers (mongo rs0, redis, backend, worker, frontend, mongo-backup)
docker compose up -d --build

# Check service health
docker compose ps

# View logs (all services or a single service)
docker compose logs -f
docker compose logs -f worker

# Stop cleanly (NEVER use `docker compose down -v`: -v deletes MongoDB data)
docker compose down
```

Once healthy, open `http://127.0.0.1:8190/order` for the customer kiosk or `http://127.0.0.1:8190/admin` for staff/monitoring.

---

## 4. Peer Registration

Each laptop must record the other device's ID locally (without exchanging secrets or connecting across the network) so inbound events from the peer are accepted:

- **On A2** (registers `A1` as `SERVER`):
  ```bash
  cd a2
  docker compose exec backend python manage.py register_peer --device-id A1 --role SERVER
  ```
- **On A1** (registers `A2` as `CLIENT`):
  ```bash
  docker compose exec backend python manage.py register_peer --device-id A2 --role CLIENT
  ```

`register_peer` writes only to the local `sync_device` collection, never prints or stores secrets, and makes zero network calls.

---

## 5. Local Users on A2

User accounts and password hashes are **never synced**. A2 starts with zero users.

1. Create a local admin account on A2:
   ```bash
   cd a2
   docker compose exec backend python manage.py createsuperuser
   ```
2. Wait until A1's restaurant has synced to A2 (after the Sync API is connected), or create a staff user first and assign a `RestaurantMembership`:
   ```bash
   cd a2
   # Create a membership once the Restaurant document has arrived via sync:
   docker compose exec backend python manage.py assign_restaurant_membership \
     --username <local_username> \
     --role STAFF
   ```
   *(If multiple active restaurants exist, pass `--restaurant-id <24-char-objectid>`. You can also manage memberships via Django Admin on `http://127.0.0.1:8191/admin/`.)*

---

## 6. Offline Mode & Expected Behavior Before Sync Is Configured

- **Without `SYNC_API_URL`:**
  - A2 operates normally and queues every local write in `SyncOperation` with `status=PENDING` (and `SyncState.azure_status=NOT_CONFIGURED`).
  - **No menu before sync is expected:** Because menus and restaurants originate on A1 and arrive only through the Sync API, a fresh A2 laptop has an empty menu until sync is configured. This is by design, not a bug.
- **When A1 is unreachable (A1 off, Tailscale down):**
  - `SyncOperation` rows remain `PENDING` with zero retry penalty and survive container or laptop restarts.
  - The worker probes `/v1/health` with exponential backoff (5 s up to 15 min) and drains the backlog automatically once connectivity returns.
  - Operations become `SYNCED` only upon receiving a valid, nonce-bound HMAC signature from the Sync API.

---

## 7. Connecting A2 to the Sync API on A1

1. Install Tailscale on A2, log in to the same tailnet as A1, and note A1's IP (`tailscale ip -4` on A1).
2. Copy A1's **public** CA certificate (never `certs/ca/`) to A2:
   ```bash
   mkdir -p a2/certs && scp <user>@<A1 Tailscale IP>:Desktop/Qiosk_manager/certs/qiosk-ca.pem a2/certs/
   ```
3. Update `a2/.env` (configuration only, no code changes). The A2 secret stays the same:
   ```env
   SYNC_API_URL=https://<A1 Tailscale IP>:8445
   SYNC_CA_FILE=/certs/qiosk-ca.pem
   ```
3. Restart `backend` and `worker` so they pick up the new environment:
   ```bash
   cd a2
   docker compose up -d backend worker
   ```
4. Verify in **Admin → Client Monitor** (`/admin/server`) or CLI:
   ```bash
   cd a2
   docker compose exec backend python manage.py sync_status
   ```
   The Sync API kept the full history when it moved from Azure to A1, so no cursor reset or `sync_snapshot` is needed.

---

## 8. Two-Laptop Separate-Hotspots Test Procedure

Run these once both A1 and A2 have `SYNC_API_URL` and their respective `SYNC_DEVICE_SECRET` configured. Tailscale connects the two laptops across separate networks:

1. Connect **Laptop 1 (A1)** to Hotspot/Wi-Fi A and **Laptop 2 (A2)** to a completely separate mobile hotspot B (no shared LAN).
2. Confirm A2 reaches only A1's edge over Tailscale (`curl --cacert a2/certs/qiosk-ca.pem https://<A1 Tailscale IP>:8445/healthz`), and not A1's app ports `8090`/`8091`.
3. On A1, make sure `.env` has `SYNC_INBOUND_ENABLED=true` (otherwise A1 never receives A2's orders), restart with `docker compose up -d backend worker`, then run `register_peer --device-id A2 --role CLIENT` and `sync_snapshot`. Wait ~10 s and confirm A2's `/order` page displays A1's menu items with placeholder images and matching ObjectIds.
4. Disconnect A2 from Hotspot B (offline). Place two orders on A2 (`A2-01`, `A2-02`), restart A2 (`docker compose restart backend worker`), and confirm **Client Monitor** shows `Pending: 2`, `Internet: Disconnected`, `Sync API: Disconnected`.
5. Reconnect A2 to Hotspot B. Confirm **Client Monitor** transitions to `Sync API: Connected` and `Synced: 2`, and confirm A1's **Orders / Kitchen Display** shows `A2-01` and `A2-02` within a few polling cycles.
6. Advance `A2-01` status on A1 (`CONFIRMED` → `PREPARING` → `READY`), and confirm A2's local UI updates via A2's own WebSocket.

---

## 9. Troubleshooting & Security Notes

| Symptom | Cause / Action |
|---|---|
| Empty menu on A2 | Expected before sync is configured. Check `Client Monitor` → `Sync API (A1 private cloud)` and `Inbound applied`. |
| `CLOUD SYNC NOT CONFIGURED` | `SYNC_API_URL` is blank in `a2/.env`, or `a2/certs/qiosk-ca.pem` is missing. Queued orders stay safe as `PENDING`. |
| Disconnected with a certificate error | A1's certificate doesn't list the IP A2 uses: on A1 run `./scripts/make_certs.sh` then `docker compose restart edge`. |
| `AUTH FAILED` | `SYNC_DEVICE_SECRET` in `a2/.env` does not match `DEVICE_SECRET_A2` in A1's `.env.sync-api`. Update `a2/.env` and restart `backend` and `worker`. |
| `403` on menu/inventory/settings | Expected on A2 (`QIOSK_DEVICE_ROLE=CLIENT`); edit catalog/inventory only on A1. |
| `Inbound rejected > 0` | An event's handler failed (bad payload or a business constraint). Its writes were rolled back and it is kept in `InboundEvent` (`status=REJECTED`) with the reason, so one bad event never blocks the feed. |
| `Inbound conflicts > 0` | A stale/backward status or unauthorized client catalog write was rejected and logged in `InboundEvent` (`status=CONFLICT`) without skipping the cursor. |

**Security notes:**
- All A2 Docker ports (`8190`, `8191`, `27019`) bind exclusively to `127.0.0.1`.
- Secrets exist only in `a2/.env` (mode `0600`, git-ignored) and A1's `.env.sync-api` — never in source files, Compose templates, or images.
- `SYNC_REQUIRE_HTTPS` is automatically enforced whenever `DJANGO_DEBUG=false`.
- Accounts, password hashes, sessions, and `receipt_token_hash` / `anonymous_key` are never emitted to the sync queue.
