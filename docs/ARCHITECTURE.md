# Qiosk Manager: A1 Main Server Architecture (Phase 1)

## 1. Technology stack

| Layer | Technology |
|---|---|
| Frontend | React 19 + TypeScript + Vite + Tailwind (`frontend/`) |
| Backend | Django 6.1 + Django REST Framework + Django Channels / daphne (`backend/`) |
| Database | **MongoDB 8.0, the only database.** It runs as a single-node replica set (`rs0`) and is accessed through `django-mongodb-backend` 6.1.0. It holds business data, users, sessions and the sync queue. |
| Live updates | Channels WebSockets over Redis (`/ws/orders/`, `/ws/public/orders/`) |
| Sync | `backend/sync/`: outbox, worker, transport, device registry, monitoring |

The backend stays Django rather than Node/Express, which would have meant a
rebuild. The data layer was switched from SQL to MongoDB (approved
2026-12-02). Existing SQLite data is imported once with
`manage.py import_sqlite`.

## 2. Topology

```
            restaurant LAN / this laptop only
 ┌──────────────────────────── A1 (Ubuntu) ──────────────────────────────┐
 │ Browser ──► nginx :8090 ──► daphne (Django API + WebSockets) ◄─► Redis │
 │                               │  one MongoDB transaction per request: │
 │                               │  business documents + SyncOperation   │
 │                               ▼                                        │
 │                MongoDB replica set rs0 ◄── sync worker                 │
 │                (127.0.0.1:27018 only)                                  │
 └────────────────────────────────────────────────┼──────────────────────┘
                                outbound HTTPS only│  no inbound ports,
                                (HMAC-signed)      ▼  no public IP
                 ┌──────────── Microsoft Azure (Phase 2) ─────────────┐
                 │ Sync API (App Service / Container Apps)            │
                 │   validate → persist (MongoDB Atlas) → signed ACK  │
                 │ Web PubSub: wake-up notifications (WSS)            │
                 │ Key Vault: device secrets                          │
                 └────────────────────────────▲───────────────────────┘
                                              │ outbound HTTPS/WSS
                                        A2 client (future)
```

There is **no network path between A1 and A2**. A1 never listens for Azure or A2.

## 3. MongoDB-specific design

### 3.1 Transactions: `core/mongo_transactions.py`

On this backend, Django's `transaction.atomic()` and `ATOMIC_REQUESTS` do
nothing. `MongoTransactionMiddleware` instead runs every unsafe (write)
request inside a real multi-document MongoDB transaction
(`django_mongodb_backend.transaction.atomic`). That is why MongoDB must be a
replica set.

| Situation | Behaviour |
|---|---|
| Exception, or a response with status ≥ 400 | The transaction rolls back (matches the old DRF + `ATOMIC_REQUESTS` behaviour) |
| Concurrent write to the same document | MongoDB aborts one transaction with `TransientTransactionError`. Nothing was committed, so the middleware re-runs the view, up to 8 attempts with randomised backoff. This is MongoDB's documented retry pattern. |
| Read-only requests (`GET`, `HEAD`, `OPTIONS`) | Not wrapped |

### 3.2 Replacing `SELECT … FOR UPDATE`

MongoDB has no row locks, and `select_for_update()` is silently ignored. Where
correctness depended on a lock:

- **The locked document is itself written** (order status, ingredient stock,
  PO lines, setup state). MongoDB's write-conflict detection already
  serialises these.
- **Correctness depends on a read**, such as the next daily order number or the
  "last owner" check. `core.mongo_transactions.lock(name)` increments a
  small document in `core_document_locks`, so transactions taking the same lock
  conflict and are retried one after another. Covered by
  `ConcurrentOrderNumberTests`: 6 simultaneous orders get A-01…A-06.

### 3.3 Query shim: `core/mongo_compat.py`

`django-mongodb-backend` 6.1.0 implements `.count()`, `.exists()`, aggregates
and `filter(x__in=<QuerySet>)` with a `$unionWith` stage, which MongoDB
rejects inside transactions. While a transaction is active, the shim removes
those stages and supplies the same empty-result defaults another way. Queries
outside transactions are unchanged. `MongoCompatShimTests` checks that results
are identical inside and outside a transaction. Re-run it whenever the backend
package is upgraded; the shim is pinned to 6.1.0.

### 3.4 Constraints

| Constraint type | How it's enforced |
|---|---|
| **Unique constraints** | MongoDB unique (partial) indexes. Null values are excluded, as in SQL. Conditions were rewritten to supported operators, e.g. SKU "not empty" → `sku > ""`. |
| **16 check constraints** (stock ≥ 0, rating 1–5, received ≤ ordered, …) | MongoDB can't enforce these. `core/check_constraints.py` validates every one in Python before each save and raises `IntegrityError`, as the database did. `QuerySet.update()` and `bulk_create()` bypass this, so code must use `.save()`. |
| Foreign keys | Not enforced by MongoDB. Deletion cascades are done by Django's collector. |

### 3.5 IDs

Primary keys are ObjectIds, which the API exchanges as 24-character hex strings.

- `core/drf_mongo.py` serialises ObjectIds for DRF and for Django's JSON
  encoder, and turns malformed IDs into 400 errors.
- URL routes use `<oid:pk>`, which only matches 24-character hex IDs.
- Frontend ID types are `string`.
- Timestamps are stored to the **millisecond**.

## 4. Write path (offline-first)

1. A request reaches a DRF view inside a MongoDB transaction.
2. The view saves business documents. The check constraints are validated first.
3. A `post_save`/`post_delete` signal (or an explicit call, for orders and purchase
   orders) runs `sync.events.record_event()` in the **same transaction**. It:
   - increments the per-entity version (`EntityVersion`)
   - builds and validates the envelope
   - inserts a `SyncOperation` with status `PENDING`
4. Commit. Both the business data and its event exist, or neither does
   (`test_business_write_rolls_back_when_event_cannot_be_recorded`).
5. After commit, the WebSocket broadcast runs.
6. The worker later delivers the event to Azure.

**What is captured:** restaurants, settings, menu categories and items, voting
periods, votes, ratings, ingredients, stock movements, suppliers, purchase
orders (with lines), expenses, and orders (with items).

**What is never synced:** users, password hashes, memberships, invitations,
sessions, notifications, `receipt_token_hash` and `anonymous_key`.

### Event types

`ORDER_CREATED`, `KITCHEN_STATUS_CHANGED` (CONFIRMED/PREPARING/READY),
`ORDER_COMPLETED`, `ORDER_CANCELLED`, `ORDER_UPDATED`,
`MENU_ITEM_CREATED|UPDATED|DELETED`, `MENU_CATEGORY_*`, `RESTAURANT_*`,
`RESTAURANT_SETTINGS_UPDATED`, `INVENTORY_ITEM_CREATED`, `INVENTORY_UPDATED`,
`STOCK_MOVEMENT_RECORDED`, `SUPPLIER_*`, `PURCHASE_ORDER_*`, `EXPENSE_*`,
`CUSTOMER_RATING_CREATED`, `MENU_VOTE_CREATED`, `MENU_VOTING_PERIOD_*`, and
`<ENTITY>_SNAPSHOT` (from `manage.py sync_snapshot`).

`PAYMENT_COMPLETED` and `BILL_GENERATED` are not emitted. The app has no
payment-processing or bill model yet.

## 5. Event envelope (schema version 1)

```json
{
  "eventId": "uuid", "operationId": "uuid (idempotency key)",
  "eventType": "ORDER_CREATED", "sourceDeviceId": "A1",
  "entityType": "order", "entityId": "6750c1f4a3b2c1d0e9f8a7b6", "entityVersion": 3,
  "operationType": "CREATE|UPDATE|DELETE|SNAPSHOT",
  "occurredAt": "2026-12-02T05:24:45.342000+00:00",
  "schemaVersion": 1,
  "payload": { "...full entity state; decimals as strings; ids as hex strings..." }
}
```

`sync/envelope.py::validate_envelope` validates both outbound and inbound
events. The payload is the full entity state, so applying it is idempotent.

## 6. Sync queue and worker

`SyncOperation` has these fields:

| Field | Purpose |
|---|---|
| `operation_id` | UUID; the idempotency key Azure de-duplicates on |
| `event_id`, `event_type`, `entity_type`, `entity_id`, `entity_version`, `schema_version`, `occurred_at`, `payload`, `device_id` | Envelope |
| `status` | `PENDING`, `PROCESSING`, `SYNCED`, `FAILED` or `CONFLICT` |
| `retry_count`, `next_attempt_at`, `last_attempt_at`, `last_error` | Retry state |
| `acknowledged_at`, `ack_payload` | The verified ACK |
| `locked_by`, `lease_expires_at` | Worker claim lease |

`SyncAttempt` records every delivery attempt.

The worker (`manage.py run_sync_worker`):

- **Claims** with an atomic compare-and-set update plus a lease. Two workers never
  send the same operation (tested).
- **Ordering:** only the lowest unsynced `entity_version` of each entity is
  eligible, so versions are delivered in order. A `FAILED`/`CONFLICT` head
  blocks later versions until a manual retry.
- **Offline:** operations stay `PENDING` with no retry penalty. The worker probes
  `/v1/health` with exponential backoff (5s doubling, 15 min cap, ±20% jitter)
  and drains the backlog when Azure returns.
- **Azure reachable but failing:** per-operation backoff; the operation becomes
  `FAILED` after `SYNC_MAX_RETRIES`.
- **ACK handling:** `ACCEPTED`/`DUPLICATE` → `SYNCED`, `REJECTED` → `FAILED`,
  `CONFLICT` → `CONFLICT`. Nothing becomes SYNCED without a response whose HMAC
  signature verifies against the request nonce.
- **Restart recovery:** `PROCESSING` operations go back to `PENDING` on start,
  and expired leases are recovered every cycle.
- **Manual retry:** the Server Monitor "Retry all" button,
  `POST /api/sync/operations/retry/`, or `manage.py sync_retry`.

## 7. Device authentication (A1 ↔ Azure)

HMAC-SHA256 over `METHOD\nPATH\nTIMESTAMP\nNONCE\nsha256(body)` using
`SYNC_DEVICE_SECRET`.

- The server must reject a timestamp skew over 300s and a reused nonce.
- Responses are signed over `RESPONSE\nSTATUS\nREQUEST_NONCE\nsha256(body)`.
- `https://` is required whenever `DEBUG=false`.
- The secret lives only in `.env` on A1 and in Azure Key Vault. The database
  stores just a fingerprint.

## 8. Azure Sync API contract (Phase 2)

| Endpoint | Behaviour |
|---|---|
| `GET /v1/health` | Signed `200 {"status":"ok"}` |
| `POST /v1/devices/{id}/operations` | Validate each envelope and check `sourceDeviceId` matches the authenticated device. **Persist durably (MongoDB Atlas) before acknowledging.** De-duplicate by `operationId`. Reply `{"acks":[{operationId,eventId,status,cloudSequence,reason}]}` |
| `GET /v1/devices/{id}/events?after=<cursor>` | Events from **other** devices after the cursor, plus the next cursor |
| Web PubSub (optional) | Wake-up push only. The pull endpoint is the durable path. |

`backend/sync/mock_azure.py` is a local test double of this contract, not Azure.

## 9. Inbound events (prepared, not active)

`sync/inbound.py::receive_event` validates incoming events. It rejects A1's own
events and events from unregistered devices, and de-duplicates the rest into
`InboundEvent`. Events with no registered handler stay `RECEIVED`. This is
enabled with `SYNC_INBOUND_ENABLED=true`. Phase 2 adds handlers and the conflict
policy.

## 10. Known limitations

- **The real Azure path is untested.** Sync was tested only against the local mock.
- **Docker stack:** the full stack (backend/worker/nginx containers on MongoDB)
  and the `mongo-backup` restore test still need one run on this machine (see the
  Phase 1 report).
- **Single-node replica set:** this gives transactions, not redundancy. Disk loss
  means restoring from backup.
- **MongoDB has no authentication configured:** its port is published on
  `127.0.0.1` only and it's on the internal Docker network. Enabling auth needs a
  replica-set keyfile (future hardening).
- **`$unionWith` shim:** counts and subqueries inside write transactions use the
  shim (§3.3). It must be re-checked on every `django-mongodb-backend` upgrade.
- **Check constraints:** enforced only on `.save()`, not on `QuerySet.update()` or
  `bulk_create()`.
- **Retried requests:** the middleware re-runs the whole view on a transient
  conflict. A view that sends email before its writes (staff invitations) could
  send twice in the rare case of a conflict.
- **Backup restores rewind entity version counters.** The cloud must treat
  `(entity, version)` reuse with a different `operationId` as a `CONFLICT`.
- **Not captured as events:** admin-only edits to `OrderItem`, and changes made via
  `QuerySet.update()`.
