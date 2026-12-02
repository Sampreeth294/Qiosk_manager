# Qiosk Manager: A1 Main Server Architecture (Phase 1)

## 1. Actual technology stack

The repository is **not MERN**. It is:

| Layer | Technology |
|---|---|
| Frontend | React 19 + TypeScript + Vite + Tailwind (`frontend/`) |
| Backend | Django 6.1 + Django REST Framework + Django Channels / daphne (`backend/`) |
| Source of truth | PostgreSQL 17 in Docker (SQLite `backend/db.sqlite3` for non-Docker development) |
| Local MongoDB | Best-effort **mirror** for reporting (`core/mongodb.py`); rebuildable at any time |
| Live updates | Channels WebSockets over Redis (`/ws/orders/`, `/ws/public/orders/`) |
| Sync | `backend/sync/`: outbox, worker, transport, device registry, monitoring |

The decision (approved before implementation) was to **keep Django** rather than
rewrite the backend, and to put the sync queue in the **same relational database**
as the business data.

## 2. Topology

```
            restaurant LAN / this laptop only
 ┌──────────────────────────── A1 (Ubuntu) ──────────────────────────────┐
 │ Browser ──► nginx :8080 ──► daphne (Django API + WebSockets) ◄─► Redis │
 │                               │  one DB transaction:                   │
 │                               │  business row + SyncOperation row      │
 │                               ▼                                        │
 │                          PostgreSQL ◄── sync worker ──┐   MongoDB      │
 │                     (data + outbox + history)         │   (mirror)     │
 └───────────────────────────────────────────────────────┼────────────────┘
                                outbound HTTPS only       │  no inbound ports,
                                (HMAC-signed)             ▼  no public IP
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
It only makes outbound HTTPS requests. The local UI port is for this restaurant's
own browsers, and A2 never uses it.

## 3. Write path (offline-first)

1. A request reaches a DRF view. `ATOMIC_REQUESTS=True` wraps it in a transaction.
2. The view saves business rows.
3. A `post_save`/`post_delete` signal (or an explicit call, for orders and purchase
   orders) calls `sync.events.record_event()`. Inside the same transaction, this:
   - increments the per-entity version (`EntityVersion`, row-locked)
   - builds and validates the event envelope
   - inserts a `SyncOperation` with status `PENDING`
4. Commit. Either both the business data and its event exist, or neither does.
   The test `test_business_write_rolls_back_when_event_cannot_be_recorded` covers this.
5. After commit, the Mongo mirror write and the WebSocket broadcast run. Both are
   best effort; the Mongo write uses a circuit breaker.
6. The worker later delivers the event to Azure.

**What is captured:** restaurants, restaurant settings, menu categories, menu
items, voting periods, menu votes, food ratings, ingredients (inventory), stock
movements, suppliers, purchase orders (with lines), expenses, and orders (with items).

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

`PAYMENT_COMPLETED` and `BILL_GENERATED` are **not emitted**. The application
currently has no payment-processing or bill model: `Order.payment_status` is never
changed by any view. They will be added when those features exist.

## 4. Event envelope (schema version 1)

```json
{
  "eventId": "uuid", "operationId": "uuid (idempotency key)",
  "eventType": "ORDER_CREATED", "sourceDeviceId": "A1",
  "entityType": "order", "entityId": "42", "entityVersion": 3,
  "operationType": "CREATE|UPDATE|DELETE|SNAPSHOT",
  "occurredAt": "2026-12-02T05:24:45.342579+00:00",
  "schemaVersion": 1,
  "payload": { "...full entity state; decimals as strings..." }
}
```

`sync/envelope.py::validate_envelope` is used for outbound events (before insert)
and inbound events (before storage). The payload is the **full entity state**, not
a diff, so applying events is idempotent and a lost intermediate update cannot
corrupt state.

## 5. Sync queue (`SyncOperation`)

| Field | Purpose |
|---|---|
| `id` | Local commit sequence (ordering) |
| `operation_id` | UUID, unique; the idempotency key Azure de-duplicates on |
| `event_id`, `event_type`, `entity_type`, `entity_id`, `entity_version`, `schema_version`, `occurred_at`, `payload`, `device_id` | Envelope |
| `status` | `PENDING → PROCESSING → SYNCED`; or `FAILED` / `CONFLICT` |
| `retry_count`, `next_attempt_at`, `last_attempt_at`, `last_error` | Retry state |
| `acknowledged_at`, `ack_payload` | The verified ACK from Azure |
| `locked_by`, `lease_expires_at` | Worker claim lease |

`SyncAttempt` records every delivery attempt (synchronization history). Admin
pages for queue entries are read-only, and operations can't be deleted there.

## 6. Worker (`manage.py run_sync_worker`)

- **Claim:** an atomic compare-and-set `UPDATE ... WHERE status='PENDING'` plus a
  lease. Two workers can never send the same operation (tested).
- **Ordering:** only the oldest unsynced operation of each entity is eligible. A
  `FAILED`/`CONFLICT` head blocks later versions of that entity until a manual retry.
- **Offline:** when Azure is unreachable, claimed operations go back to `PENDING`
  with **no retry penalty**. The worker probes `/v1/health` with exponential backoff
  (5s, doubling, capped at 15 min, ±20% jitter) and drains the backlog when it
  returns. An outage of days loses nothing.
- **Azure reachable but failing** (5xx, 429, malformed or unsigned response):
  per-operation exponential backoff. The operation becomes `FAILED` after
  `SYNC_MAX_RETRIES` (default 10).
- **ACK handling:** `ACCEPTED` or `DUPLICATE` → `SYNCED`. `REJECTED` → `FAILED`.
  `CONFLICT` → `CONFLICT`. **Nothing becomes SYNCED without a response whose HMAC
  signature verifies against the request's nonce,** and whose `operationId`/`eventId`
  match what was sent.
- **Restart recovery:** on start, all `PROCESSING` rows return to `PENDING` (one
  worker per A1). During operation, expired leases are recovered every cycle.
- **Local DB down:** the worker logs the error, keeps running, and retries. The
  queue is in the DB, so nothing is lost.
- **Manual retry:** the Server Monitor "Retry all" button,
  `POST /api/sync/operations/retry/`, or `manage.py sync_retry [operation_id...]`.

## 7. Device authentication (A1 ↔ Azure)

HMAC-SHA256 over `METHOD\nPATH\nTIMESTAMP\nNONCE\nsha256(body)` using
`SYNC_DEVICE_SECRET`, sent as `X-Qiosk-Device`, `X-Qiosk-Timestamp`,
`X-Qiosk-Nonce` and `X-Qiosk-Signature`.

- The server must reject a timestamp skew over 300s and a reused nonce.
- Responses are signed as `HMAC(secret, RESPONSE\nSTATUS\nREQUEST_NONCE\nsha256(body))`.
- `https://` is required whenever `DEBUG=false`.
- The secret only ever lives in `.env` on A1 and in Azure Key Vault on the cloud
  side. The database stores just a fingerprint, so the dashboard can flag a
  rotated or mismatched secret.

Phase 2 may replace HMAC with Microsoft Entra ID client credentials. Only
`sync/transport.py` and `sync/signing.py` would change.

## 8. Azure Sync API contract (to implement in Phase 2)

| Endpoint | Behaviour |
|---|---|
| `GET /v1/health` | Signed `200 {"status":"ok"}` |
| `POST /v1/devices/{id}/operations` | For each envelope, in order: validate it, check `sourceDeviceId == authenticated device`, **persist durably (MongoDB Atlas) before acknowledging**, and de-duplicate by `operationId` (resend → `DUPLICATE`). Reply `{"acks":[{operationId,eventId,status,cloudSequence,reason}]}` |
| `GET /v1/devices/{id}/events?after=<cursor>` | Events from **other** devices after the cursor, plus the next cursor |
| Web PubSub (optional) | Push "new events available" to connected devices. The pull endpoint stays the durable path, because Web PubSub is not a queue. |

`backend/sync/mock_azure.py` is a **local test double** implementing this
contract. It is not Azure and is never used to claim cloud synchronization.

## 9. Inbound events (prepared, not active)

`sync/inbound.py::receive_event` validates incoming envelopes and ignores A1's own
echoes. It rejects events from unregistered devices, de-duplicates by `eventId`,
and stores the rest as `InboundEvent`. Events with no registered handler stay
`RECEIVED`.

It is enabled with `SYNC_INBOUND_ENABLED=true`. Phase 2 adds handlers
(`@register_handler("ORDER_CREATED")`) and the conflict policy.

## 10. Known limitations

- The PostgreSQL, Docker and real-Azure paths are written but **not executed**
  in Phase 1 (see the Phase 1 report).
- Restoring an older backup rewinds entity version counters. Later edits can then
  reuse a version number already sent to Azure. The cloud must treat
  `(entity, version)` reuse with a different `operationId` as a `CONFLICT`, which A1
  surfaces on the dashboard.
- Changes made by direct `QuerySet.update()`/`bulk_create()` bypass signals.
  Today only `PurchaseOrderLine.bulk_create` does this, and it is handled
  explicitly. New code should use `.save()` or call `record_event()`.
- Admin-only edits to `OrderItem` rows are not captured as events.
