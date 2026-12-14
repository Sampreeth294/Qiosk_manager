"""
Durable operation store on MongoDB (A1's own MongoDB in the private cloud).

Collections (database MONGO_DB_NAME):
  operations  one document per accepted operation, _id = operationId.
              cloudSequence is a global, increasing number used as the
              events-feed cursor. Unique (sourceDeviceId, entityType,
              entityId, entityVersion): reusing a version with a different
              operation is a CONFLICT (e.g. a device restored from an old
              backup), never a silent overwrite.
  counters    {_id: "cloudSequence", value: n}
  nonces      used request nonces (replay protection), pruned after expiry

Portability: no multi-document transactions and no partial indexes, so the
same code runs on any MongoDB 4.2+ (standalone or replica set). Envelopes are stored
as canonical JSON text (payload keys may contain "." or "$"). Write concern
is "majority": an acknowledgement is only sent after the write is durable.

Sequence gaps: a write allocates its cloudSequence, then inserts. Two writers
can finish out of order, so the events feed never moves its cursor past a
gap younger than gap_wait_seconds (it may still be committing). A writer that
allocated a sequence but cannot use it (duplicate operation, or too slow)
records a "void" placeholder so it does not leave a gap at all.
"""
import json
import time
from datetime import datetime, timedelta, timezone

from pymongo import ASCENDING, MongoClient, ReturnDocument, WriteConcern
from pymongo.errors import DuplicateKeyError

from .shared.signing import MAX_SKEW_SECONDS

SEQUENCE = "cloudSequence"
NONCE_TTL = timedelta(seconds=2 * MAX_SKEW_SECONDS + 60)
VOID_DEVICE = "__void__"  # reserved: config.py refuses it as a device id


def utcnow():
    return datetime.now(timezone.utc)


def canonical_json(env):
    return json.dumps(env, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class StoreUnavailable(Exception):
    """The database could not complete the request; the client should retry."""


class Store:
    def __init__(self, settings, client=None):
        self.settings = settings
        self.client = client or MongoClient(
            settings.mongo_uri,
            serverSelectionTimeoutMS=settings.mongo_timeout_ms,
            # Client-side operation timeout; pymongo also sends it to the
            # server as maxTimeMS, so a timed-out write cannot commit later.
            timeoutMS=settings.mongo_timeout_ms,
            appname="qiosk-sync-api",
            tz_aware=True,
        )
        db = self.client.get_database(settings.mongo_db_name, write_concern=WriteConcern("majority"))
        self.db = db
        self.operations = db.operations
        self.counters = db.counters
        self.nonces = db.nonces
        self._last_nonce_prune = 0.0

    # ---- setup ---------------------------------------------------------
    def ensure_indexes(self):
        self.operations.create_index([(SEQUENCE, ASCENDING)], unique=True, name="cloud_sequence")
        self.operations.create_index(
            [("sourceDeviceId", ASCENDING), ("entityType", ASCENDING),
             ("entityId", ASCENDING), ("entityVersion", ASCENDING)],
            unique=True,
            name="entity_version",
        )
        self.nonces.create_index([("createdAt", ASCENDING)], name="created_at")

    def ping(self):
        self.db.command("ping")

    # ---- replay protection --------------------------------------------
    def use_nonce(self, device_id, nonce):
        """Record a nonce; False if it was already used (a replayed request)."""
        if not nonce or len(nonce) > 128:
            return False
        try:
            self.nonces.insert_one({"_id": f"{device_id}:{nonce}", "createdAt": utcnow()})
        except DuplicateKeyError:
            return False
        self._prune_nonces()
        return True

    def _prune_nonces(self):
        # Requests older than MAX_SKEW_SECONDS are rejected by their
        # timestamp anyway, so older nonces are no longer needed.
        if time.monotonic() - self._last_nonce_prune < 60:
            return
        self._last_nonce_prune = time.monotonic()
        self.nonces.delete_many({"createdAt": {"$lt": utcnow() - NONCE_TTL}})

    # ---- operations ----------------------------------------------------
    def _allocate_sequence(self):
        doc = self.counters.find_one_and_update(
            {"_id": SEQUENCE},
            {"$inc": {"value": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return doc["value"]

    def _void(self, seq, reason):
        try:
            # Unique entity fields keep the entity_version index valid
            # without a partial index.
            self.operations.insert_one({
                "_id": f"void:{seq}", SEQUENCE: seq, "void": True, "reason": reason,
                "sourceDeviceId": VOID_DEVICE, "entityType": "void",
                "entityId": str(seq), "entityVersion": 0, "receivedAt": utcnow(),
            })
        except DuplicateKeyError:
            pass

    def store_operation(self, env):
        """Persist one validated envelope. Returns (status, cloudSequence, reason)."""
        op_id = env["operationId"]
        existing = self.operations.find_one({"_id": op_id})
        if existing is not None:
            return self._duplicate_result(existing, env)

        started = time.monotonic()
        seq = self._allocate_sequence()
        if time.monotonic() - started > self.settings.write_deadline_seconds:
            self._void(seq, "write deadline exceeded")
            raise StoreUnavailable("write deadline exceeded")
        doc = {
            "_id": op_id,
            SEQUENCE: seq,
            "void": False,
            "eventId": env["eventId"],
            "eventType": env["eventType"],
            "sourceDeviceId": env["sourceDeviceId"],
            "entityType": env["entityType"],
            "entityId": env["entityId"],
            "entityVersion": env["entityVersion"],
            "receivedAt": utcnow(),
            "envelopeJson": canonical_json(env),
        }
        try:
            self.operations.insert_one(doc)
        except DuplicateKeyError as exc:
            self._void(seq, "duplicate")
            existing = self.operations.find_one({"_id": op_id})
            if existing is not None:
                return self._duplicate_result(existing, env)
            return ("CONFLICT", None,
                    f"{env['entityType']} {env['entityId']} version {env['entityVersion']} "
                    "was already stored by a different operation")
        return "ACCEPTED", seq, ""

    @staticmethod
    def _duplicate_result(existing, env):
        if existing.get("void") or existing.get("envelopeJson") != canonical_json(env):
            return "REJECTED", None, "operationId was already used for a different event"
        return "DUPLICATE", existing[SEQUENCE], ""

    # ---- events feed ---------------------------------------------------
    def events_after(self, device_id, after):
        """Events from OTHER devices after the cursor, plus the next cursor.

        The cursor only ever advances over a contiguous run of sequence
        numbers (or past a gap old enough to be abandoned), so an event that
        commits late is never skipped.
        """
        cutoff = utcnow() - timedelta(seconds=self.settings.gap_wait_seconds)
        cursor = after
        events = []
        docs = (self.operations.find({SEQUENCE: {"$gt": after}})
                .sort(SEQUENCE, ASCENDING).limit(self.settings.events_page))
        for doc in docs:
            seq = doc[SEQUENCE]
            if seq != cursor + 1 and doc["receivedAt"] > cutoff:
                break  # a recent gap: an earlier write may still be committing
            cursor = seq
            if doc.get("void") or doc.get("sourceDeviceId") == device_id:
                continue
            events.append(dict(json.loads(doc["envelopeJson"]), cloudSequence=seq))
        return events, cursor
