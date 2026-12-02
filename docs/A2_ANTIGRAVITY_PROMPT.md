# Qiosk Manager: build the A2 client device

Use **Planning mode**. Before you write any code:
1. Produce an **Implementation Plan** artifact and a **Task List** artifact.
2. Wait for my approval of the plan.

After implementing, produce a **Walkthrough** artifact with the real test
output.

Don't run any terminal command that deletes data. Ask me first before
installing system packages (`apt`, `sudo`).

---

## 1. What this project is

Qiosk Manager is a restaurant kiosk system that runs on two Ubuntu laptops:

- **A1:** the main server. It is already built (Phase 1), on another laptop.
- **A2:** the client device. This laptop. **You are building it now.**
- **Microsoft Azure:** the only bridge between them. The cloud Sync API is
  already written. It is **not deployed yet**, and that is on purpose.

**Communication rule:** A1 ↔ Azure ↔ A2 only. The two laptops may be on
different networks or mobile hotspots and never talk to each other directly.

### The real stack

Some older notes say "MERN". **That is wrong.** The real stack:

- **Backend:** Django 6.1 + Django REST Framework + Channels/daphne, in `backend/`.
  Apps: `core` (business logic) and `sync` (device sync).
- **Frontend:** React 19 + TypeScript + Vite + Tailwind, in `frontend/`.
- **Database:** **MongoDB only**, through `django-mongodb-backend` 6.1.0, on a
  single-node replica set `rs0`.
- **Cloud Sync API:** `azure/sync-api/` (Python, Starlette, pymongo).
- **A1's Docker setup:** `docker-compose.yml` at the repo root.

**Do not migrate to Node/Express, PostgreSQL or any other stack. Do not add a
second database. Do not rebuild the app. Extend it.**

---

## 2. Hard rules

1. **A2 never connects to A1.**
   - No A1 IP or hostname, no A1 API or WebSocket.
   - No LAN or peer-to-peer link, and no shared or remote MongoDB.
   - No port forwarding, nothing exposed publicly, and no fallback to a
     direct link.
2. **A2 talks only to the Sync API**, by outbound HTTPS. Its address comes
   from `AZURE_SYNC_API_URL`.
3. **SYNCED requires a valid signed Azure acknowledgement.** An operation is
   marked SYNCED only after that ack. A sent request is not enough.
4. **Never lose, silently drop or double-process an operation or event.**
5. **No secrets in code, images or committed files.** Use `.env` (git-ignored).
6. **Never delete data, collections or Docker volumes.** Never run
   `docker compose down -v`. Database migrations must be additive.
7. **A1 must keep working exactly as before.** All existing tests must still pass.
8. **Azure comes last, and I do it myself.**
   - Don't create, deploy or change Azure resources.
   - Don't run `azure/deploy/deploy.sh` or any `az` command.
   - Don't add paid services such as Web PubSub or Blob Storage. I have
     limited student credit.
9. **Report test results honestly.** Never say a test passed unless you ran it
   and saw the output.

---

## 3. Read these first (reuse them; don't reinvent them)

- **Design and contract:** `docs/ARCHITECTURE.md`, `docs/OPERATIONS.md`,
  `docs/AZURE_DEPLOY.md`. These define the wire contract.
- **Models:** `backend/sync/models.py`.
  - `SyncOperation` is the persistent outbox. Statuses: `PENDING`,
    `PROCESSING`, `SYNCED`, `FAILED`, `CONFLICT`.
  - Also `EntityVersion`, `SyncAttempt`, `Device` (roles `SERVER`/`CLIENT`),
    `SyncState` (it holds the inbound cursor) and `InboundEvent`.
- **Capture:** `backend/sync/events.py` (`record_event`) and
  `backend/sync/signals.py`.
  - `TRACKED` lists the business models that emit events.
  - `ORDER_STATUS_EVENTS` maps order statuses to events.
  - `explicit_capture(...)` suppresses automatic capture.
- **Envelope and signing:** `backend/sync/envelope.py` defines the envelope
  (schemaVersion 1). `backend/sync/signing.py` does HMAC request signing and
  checks that the response signature is bound to the request nonce.
- **Transport and worker:** `backend/sync/transport.py` and
  `backend/sync/worker.py`.
  - The worker handles claim and lease, per-entity ordering, backoff, and
    offline detection.
  - It also does the inbound pull with a cursor.
- **Inbound:** `backend/sync/inbound.py`.
  - `receive_event` validates, de-duplicates and stores incoming events in a
    real MongoDB transaction.
  - `register_handler(event_type)` is the extension point for applying
    events. **No handlers exist yet.**
- **Commands:** in `backend/sync/management/commands/`: `register_device`
  (`--role`, `--name`), `run_sync_worker`, `sync_snapshot`, `sync_status`,
  `sync_retry`, `mock_azure`.
- **Monitoring:** `backend/sync/monitoring.py` serves `/api/system/status/` and
  `/api/sync/operations/`. The page is `frontend/src/pages/ServerMonitor.tsx`.
- **MongoDB shims (must keep working):** `backend/core/mongo_transactions.py`,
  `mongo_compat.py`, `check_constraints.py`, `drf_mongo.py`.
  - IDs are **MongoDB ObjectIds**, which are strings in the API.
  - Django's `transaction.atomic` does **nothing** here. Use
    `django_mongodb_backend.transaction.atomic` for real transactions.
  - API writes are already wrapped by `MongoTransactionMiddleware`.
- **Sync API endpoints:**
  - `GET /v1/health`
  - `POST /v1/devices/{id}/operations`, which replies with acks of
    `ACCEPTED`, `DUPLICATE`, `REJECTED` or `CONFLICT`
  - `GET /v1/devices/{id}/events?after=<cursor>`
  - `SYNC_DEVICES=A1,A2` already includes A2.
- **Tests:**
  - `backend/sync/tests/test_sync.py` (in-process mock)
  - `backend/sync/tests/test_cloud_e2e.py` (real Sync API run locally)
  - `backend/core/tests*.py`
  - `azure/sync-api/tests/`

---

## 4. Approved design (implement this)

### 4.1 Same codebase, configured as a client

Don't copy the backend.

- **New settings:**
  - `QIOSK_DEVICE_ROLE` (`SERVER` or `CLIENT`), with A2 defaults:
    `SYNC_DEVICE_ID=A2`, role `CLIENT`, name `"Qiosk Client Device"`.
  - Expose the role and the polling interval in `sync/conf.py`.
  - Make the transport's user-agent role-neutral.
- **Explicit settings win:** `SYNC_INBOUND_ENABLED` set in `.env` always
  overrides any role-based default.
- **A2 Compose:** new files `a2/docker-compose.yml` and `a2/.env.example`. They
  must have:
  - its own Compose project name and its own MongoDB volume (`rs0`),
  - health checks and `restart: unless-stopped`,
  - every port bound to `127.0.0.1` and configurable.
  - They reuse `backend/Dockerfile` and `frontend/Dockerfile`.

### 4.2 Inbound handlers

Put them in a new `backend/sync/handlers.py`, registered with
`register_handler`, active on **both** A1 and A2. Requirements:

- **Same primary keys.** Create and update records using the **source record's
  ObjectId** as the primary key, and the same IDs for foreign keys. Upsert by
  primary key; never make a second copy with a new ID.
- **No echo loops.** Every inbound business write runs under
  `explicit_capture(...)`, so it is never re-sent as a new outbound event.
- **Idempotency.** De-duplicate by `eventId`. Applying the same event twice
  changes nothing.
- **Ordering.** Respect `(sourceDeviceId, entityType, entityId, entityVersion)`.
  - If an event arrives before an earlier version of the same entity (a
    version gap), store it and retry it later. Never drop it.
- **Cursor.** The inbound cursor must never skip an event. A conflict is stored
  as `InboundEvent` status `CONFLICT` with a reason; after that, the cursor may
  advance.
- **Atomicity.** The `InboundEvent` row and its business writes commit in
  one transaction.

### 4.3 Conflict rules

- **Restaurants, settings, menu categories, menu items:** A1 is the authority.
  A2 applies them but cannot edit them.
- **Inventory:**
  - A1's snapshot sets A2's starting stock only.
  - After that, stock movements are **append-only deltas**. Never overwrite
    stock levels from another device.
- **Orders:**
  - The device that created the order owns it.
  - Status ranks are `PENDING → CONFIRMED → PREPARING → READY → COMPLETED`.
    `CANCELLED` is allowed only before `COMPLETED`.
  - A backward or stale status change becomes a visible `CONFLICT`.
- **`Order.payment_status`:** this field already exists. The same rule
  applies: it only moves forward, and a backward change is a `CONFLICT`.
- **Order numbers:**
  - A1 keeps its current format (`A-01` …).
  - A2 uses `A2-01`, `A2-02` … per restaurant and day.
  - Lengthen `display_order_number`, and keep the existing unique constraint.
- **Users and passwords:** never synced. They are already excluded in
  `sync/events.py`.

### 4.4 Migrations

- **Additive only:** the new order-owner field and the longer
  `display_order_number` must not rewrite existing orders.
- **Old orders:** orders without an owner are treated as owned by A1.
- **Review first:** show me each migration before running it on real data.

### 4.5 What A2 can do

- **Allowed:** customer ordering, menu viewing, order and kitchen status
  updates, and ratings.
- **Not allowed:** admin, menu editing, procurement and inventory
  administration. Block these on A2 using the existing roles and permissions.

### 4.6 Local users on A2

A2 starts with **no users**, because accounts are never synced. Document and
support creating A2's own staff and admin users:
- `createsuperuser`,
- plus a `RestaurantMembership`, once the restaurant has arrived through sync.

### 4.7 Peer registration

Add a new command `backend/sync/management/commands/register_peer.py`.

- **What it does:** each laptop records the other device's ID locally: A1
  registers A2, and A2 registers A1.
- **Limits:** it never exchanges, copies or prints secrets, and it never
  contacts the other device.

### 4.8 Menu images

Event payloads carry only the image path. On A2:
- Show a **placeholder image**.
- Never fetch pictures from A1.
- Image sync through Azure Blob Storage would be a later change that needs my
  approval.

### 4.9 Real-time updates and monitoring

- **Updates:** the durable path is the worker's pull. A2's UI updates from
  **its own** local backend and WebSocket, never A1's.
- **Monitoring page:** make `ServerMonitor` role-neutral (it says "Client
  Monitor" on A2). Show **real values only**:
  - device ID, role, OS, uptime, CPU, memory, disk;
  - backend health and local database health;
  - internet and Azure status, shown separately;
  - pending, synced, failed and conflict counts;
  - last successful sync, last error, and a retry button.

---

## 5. Azure comes last: everything must work without it

- **With no `AZURE_SYNC_API_URL` set:** A2 works normally and keeps every
  change queued as `PENDING`.
- **When I set it later:** restarting must sync the queue automatically, with
  configuration only and no code changes.
- **No menu before Azure is expected.** Until Azure is deployed, A2 on this
  laptop has no menu, because the menu only arrives from A1 through Azure.
  That's correct by design, not a bug.

---

## 6. Testing

### How to test

- **Everything runs on this laptop.** Use the real Sync API from
  `azure/sync-api` on localhost, the way `test_cloud_e2e.py` does.
- **Run both roles** (one A1-configured and one A2-configured backend) with
  **separate databases**.
- **Labelling:** always call this a local stand-in for Azure, never "Azure".

### Scenarios to automate

1. A2 works while A1 is off.
2. A2 queues changes while the Sync API is down, and keeps them across a
   restart.
3. They sync once the API is back, and are marked SYNCED only after a valid
   ack.
4. A1 pulls and applies A2's orders.
5. A2 pulls A1's menu with the **same IDs**.
6. Duplicate delivery creates no duplicate records.
7. A version gap waits and is retried, and is never dropped.
8. A backward status or payment change becomes a visible `CONFLICT`.
9. There are no echo loops.
10. A2 blocks admin operations.
11. The A2 code contains no A1 address and no direct path to A1.

### Running the full suites

The MongoDB replica set must be running for the tests; see
`docs/OPERATIONS.md` §4. This laptop is fresh, so create the virtual
environments first:
- `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` at the
  repo root
- `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt` in
  `azure/sync-api`

After **every** step, run both suites and report the real counts:

```bash
cd backend && ../.venv/bin/python manage.py test core sync --parallel 1 --noinput
cd azure/sync-api && .venv/bin/python -m unittest
```

A1's existing **132 backend tests** and **24 Sync API tests** must still pass.

### Not now

Testing two laptops on separate hotspots needs Azure. Write the steps for it,
but don't run them.

---

## 7. Documentation

Write `docs/A2_CLIENT.md`. It must cover:
- the architecture and data flow, and the environment variables;
- the exact Ubuntu commands to install and run A2 on a fresh laptop:
  - `sudo apt install -y git docker.io docker-compose-v2 docker-buildx`
  - clone, set up `.env`, start, stop and view logs;
- peer registration and creating local users;
- how offline mode works, troubleshooting, and security notes;
- how to connect A2 to the real Azure URL later.

---

## 8. Order of work

1. **Implementation Plan and Task List** artifacts. Then **stop and wait for
   my approval**.
2. **Settings and role configuration.**
3. **A2 Docker Compose setup.**
4. **Inbound handlers, ordering, conflicts and echo protection**, with tests.
5. **Order ownership, numbering, status rules and migrations**, with tests.
   Show me the migrations first.
6. **A2 permission restrictions and the menu image placeholder.**
7. **Peer registration and local users.**
8. **Monitoring page.**
9. **End-to-end tests** with the local Sync API stand-in.
10. **Documentation.**
11. **Walkthrough** artifact: what changed, the real test output, the
    limitations, and the exact commands for me to run.
