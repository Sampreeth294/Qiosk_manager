# PHASE 2 PROMPT: QIOSK MANAGER A2 CLIENT DEVICE

You are working in the Qiosk Manager repository, cloned on a second Ubuntu
laptop. Your job is to add **A2**, a client device that works on its own,
keeps working offline, and exchanges data with A1 **only through Microsoft
Azure**.

Do not rebuild anything. Extend the code that is already here.

---

## 0. The actual stack (read this first)

Older notes call this project "MERN". **That is wrong.** The real stack:

- **Backend:** Django 6.1 + Django REST Framework + Channels/daphne, in `backend/`.
  Apps: `core` (business logic) and `sync` (device sync).
- **Frontend:** React 19 + TypeScript + Vite + Tailwind, in `frontend/`.
- **Database:** **MongoDB only**, through `django-mongodb-backend` 6.1.0, on a
  single-node replica set `rs0`. There is no Node/Express, no PostgreSQL, and
  no SQLite in use.
- **Cloud service:** `azure/sync-api/` (Python, Starlette, pymongo). It is
  deployed by `azure/deploy/deploy.sh` to Azure Container Apps + Cosmos DB
  for MongoDB + Key Vault.

**Do NOT migrate to Node/Express or any other stack. Do NOT add a second
database.**

---

## 1. Hard rules (never break these)

1. **A1 ↔ Azure ↔ A2 only.**
   - A2 never connects to A1: no A1 IP or hostname, no A1 API or WebSocket,
     no LAN, no peer-to-peer link, and no shared or remote MongoDB.
   - No port forwarding. Nothing is exposed publicly.
   - There is no fallback to a direct link.
2. **Azure is reached only by outbound HTTPS** to the Sync API.
3. **SYNCED requires a valid signed acknowledgement.** An operation is marked
   SYNCED only after a correctly signed Azure ack. Sending a request is not
   enough.
4. **Never lose or silently drop an operation**, and never process the same
   one twice.
5. **No secrets in code, images or committed files.** Configuration comes
   from `.env` (git-ignored) and, in Azure, from Key Vault.
6. **Do not delete or overwrite existing data, collections or Docker
   volumes.** Never run `docker compose down -v`.
7. **A1 must keep working exactly as before.** All existing tests must still pass.
8. **Do not deploy or change Azure resources; Azure is done last, by me (section 4).** Do not add Azure services such
   as Web PubSub. Any such change needs my explicit approval, because I have
   limited student credit.
9. **Report test results honestly.** Never say a test passed unless you ran it
   and saw it pass.
10. **Plan first.** Present your assessment and plan, then wait for my
    approval before changing any files.

---

## 2. What already exists (reuse it; don't reinvent it)

Read these before planning:

- **Architecture and contract:** `docs/ARCHITECTURE.md`, `docs/OPERATIONS.md`,
  `docs/AZURE_DEPLOY.md`. These are the source of truth for the wire contract.
- **Outbox:** `backend/sync/models.py`.
  - `SyncOperation` is the persistent outbox. Statuses: `PENDING`,
    `PROCESSING`, `SYNCED`, `FAILED`, `CONFLICT`.
  - Also `EntityVersion`, `SyncAttempt`, `Device`, `SyncState` (it holds the
    inbound cursor) and `InboundEvent`.
- **Capture:** `backend/sync/events.py` (`record_event`) and
  `backend/sync/signals.py`.
  - `TRACKED` lists the business models that emit events.
  - `explicit_capture(...)` suppresses automatic capture for the given
    entity types.
- **Envelope:** `backend/sync/envelope.py` defines the wire envelope
  (schemaVersion 1) and its validation.
- **Signing:** `backend/sync/signing.py` signs every request with HMAC-SHA256
  and checks that each response signature is bound to the request nonce.
- **Transport and worker:** `backend/sync/transport.py` (Azure client) and
  `backend/sync/worker.py` (sync worker).
  - The worker handles claim and lease, per-entity ordering, exponential
    backoff, and offline detection.
  - It also does the inbound pull with a cursor.
- **Inbound:** `backend/sync/inbound.py`.
  - `receive_event` validates incoming events, removes duplicates and stores
    them inside a real MongoDB transaction.
  - `register_handler(event_type)` is the extension point for applying
    events. **No handlers exist yet.**
- **Device registration:** `backend/sync/management/commands/register_device.py`.
  - It supports `--role SERVER|CLIENT` and `--name`.
  - The device ID comes from `SYNC_DEVICE_ID`.
- **Monitoring:**
  - API: `backend/sync/monitoring.py` and `views.py`, at `/api/system/status/`
    and `/api/sync/operations/`.
  - Page: `frontend/src/pages/ServerMonitor.tsx`.
- **MongoDB shims (must keep working):** `backend/core/mongo_transactions.py`,
  `mongo_compat.py`, `check_constraints.py`, `drf_mongo.py`.
  - IDs are **MongoDB ObjectIds**, which are strings in the API.
  - Django's `transaction.atomic` does **nothing** on this backend. Use
    `django_mongodb_backend.transaction.atomic` (imported as `mongo_atomic`)
    for real transactions. API writes are already wrapped by
    `MongoTransactionMiddleware`.
- **Sync API (`azure/sync-api/app/`):**
  - `GET /v1/health`
  - `POST /v1/devices/{id}/operations`, which replies with acks of
    `ACCEPTED`, `DUPLICATE`, `REJECTED` or `CONFLICT`
  - `GET /v1/devices/{id}/events?after=<cursor>`
  - `SYNC_DEVICES=A1,A2` and `DEVICE_SECRET_A2` already anticipate A2.
- **Tests:**
  - `backend/sync/tests/test_sync.py` (uses the in-process mock in
    `sync/mock_azure.py`)
  - `backend/sync/tests/test_cloud_e2e.py` (starts the real Sync API locally)
  - `backend/core/tests*.py`
  - `azure/sync-api/tests/`

If something A2 needs is missing from this list or doesn't work, **report it
before you implement anything.**

---

## 3. Intended design (confirm or improve in your plan)

### 3a. A2 is the same codebase, configured as a client

Don't copy the backend.

- **Configuration:** run `backend/` and `frontend/` with `SYNC_DEVICE_ID=A2`,
  role `CLIENT`, and name `"Qiosk Client Device"`.
- **Compose:** add an A2 Compose setup, for example `a2/docker-compose.yml`
  plus `a2/.env.example`. It must have:
  - its own project name and its own MongoDB volume,
  - health checks and `restart: unless-stopped`,
  - ports bound to 127.0.0.1 and configurable.
- **Role behaviour:** wherever behaviour differs by role, use a setting such as
  `QIOSK_DEVICE_ROLE`. Don't fork the code.

### 3b. A2's data comes only through Azure

A2 starts with an empty database. Do **not** run `import_sqlite` on A2, and
never copy A1's `.env`, database, `backups/` or `media/`.

- A1 already queues SNAPSHOT and CREATED/UPDATED events (see `sync_snapshot`).
  A2 builds its local copy by applying these through inbound handlers.
- **Menu images:** event payloads carry only the image path. Propose how A2
  shows them without contacting A1, for example a placeholder now and Azure
  Blob Storage later (Blob needs my approval).

### 3c. Inbound handlers, on both devices

Write handlers in `backend/sync/` with `register_handler`. Requirements:

- **No echo loops.** Writes made while applying an inbound event must not be
  captured as new outbound events. Use `explicit_capture` or an equivalent
  suppression mechanism.
- **Idempotency.** Applying the same event twice must change nothing.
- **Order.** Respect each entity's order (`entityVersion` per source device).
- **Atomicity.** The event row and the business writes commit together in
  one transaction.
- **Conflicts.** A conflicting event is stored with a CONFLICT status and a
  reason, and shown in the monitor. It is never silently dropped.

### 3d. Conflict rules per domain (propose exact rules in your plan)

- **Menu, categories, restaurants, settings:** A1 is the authority. A2 can't
  edit them unless I approve it.
- **Orders:** the device that created the order owns it. Status may only move
  forward through the existing order state machine; an older or backward
  status is a conflict.
  - **Order numbers:** today they are per restaurant (A-01, A-02, …) and
    generated locally. Two devices would produce the same numbers, so
    propose a device-specific scheme (for example a prefix per device).
- **Payments and bills:** append-only. Never overwrite them.
- **Inventory:** stock movements are deltas and append-only. Never set stock
  levels from another device's snapshot.
- **Users and passwords:** never synced. They are already excluded in
  `sync/events.py`.

### 3e. Which features A2 offers

Inspect `core` and propose a list, respecting the existing roles and
permissions. A likely minimum:
- menu viewing, customer ordering, and order status updates;
- ratings, if they already exist;
- **no admin operations** unless I approve them.

### 3f. Peer registration

A1's `receive_event` rejects events from unregistered devices. Propose how
each device learns the other's ID without contacting it, for example a
management command run on each laptop.

### 3g. Real-time updates

The durable path is the worker's pull from `/v1/devices/{id}/events`. It is
already gap-safe and cursor-based.

- Make the polling interval configurable.
- Make A2's UI update from its own local backend, for example through its
  own Channels/WebSocket. Never use A1's.
- Azure Web PubSub is optional and future. Don't add it without approval.

### 3h. A2 monitoring page

Reuse `ServerMonitor` and the `/api/system/status/` API, labelled for a
client. Show **real values only**:
- device ID, role, OS, uptime, CPU, memory, disk;
- backend health and local DB health;
- internet status and Azure status, shown separately;
- pending, synced, failed and conflicted counts;
- last successful sync and the last error;
- a retry button.

---

## 4. Azure comes LAST: build and test everything without it

Azure is **not deployed**, on purpose: I have limited student credit. I will
deploy it myself at the very end, after A1 and A2 are both complete. Until
then:

- A2 must be complete and fully testable **without Azure**.
- With no Azure URL configured, A2 works normally and keeps every change
  queued as PENDING.
- When I later set `AZURE_SYNC_API_URL` to the real Azure URL and restart, the
  queue must sync automatically. That must need no code change, only
  configuration.
- Never create, deploy or change Azure resources.
- Never run `azure/deploy/deploy.sh` or any `az` command.
- Never use a paid service.

## 5. Testing

- Test everything on this one laptop:
  - Use the real Sync API from `azure/sync-api` running on localhost, the
    way `test_cloud_e2e.py` does.
  - Run one A1-configured backend and one A2-configured backend with
    **separate databases**.
  - Label this clearly as a local stand-in for Azure, never as Azure.
- **Scenarios** (automated wherever possible):
  1. A2 works while A1 is off.
  2. A2 queues operations while the Sync API is down, and keeps them across
     a restart.
  3. They sync once the API returns, and are marked SYNCED only after a
     valid ack.
  4. A1 pulls and applies them.
  5. Duplicate delivery creates no duplicate records.
  6. Conflicting offline updates are detected, logged and shown.
  7. There are no echo loops.
  8. The A2 code contains no A1 address and no direct path to A1.
- **Two laptops on separate hotspots** can only be tested after I approve
  deploying Azure. Write the steps, but don't run them.
- **Run the existing test suites and report the real results:**

  ```bash
  cd backend && ../.venv/bin/python manage.py test core sync --parallel 1 --noinput
  cd azure/sync-api && .venv/bin/python -m unittest
  ```

  The tests need MongoDB as a replica set; see `docs/OPERATIONS.md` §4.

---

## 6. Documentation

Write `docs/A2_CLIENT.md`. It must cover:
- the architecture and data flow,
- device registration and environment variables,
- the exact Ubuntu commands to install and run A2 on a fresh laptop (git,
  Docker, Compose, `.env` setup, start, stop, logs),
- how offline mode works,
- troubleshooting and security notes,
- how to connect A2 to the real Azure URL later.

---

## 7. Process

1. Read the repository and the docs listed in section 2.
2. Give me an **assessment**: what can be reused, what's missing, and what
   risks you see (order numbers, echo loops, images, peer registration).
3. Give me an **architecture plan** and a **file-by-file change plan**.
4. **Stop and wait for my approval.**
5. After I approve, implement in small steps, and run the tests after each
   step.
6. Report the real test results, the limitations, and the commands for me
   to run.
