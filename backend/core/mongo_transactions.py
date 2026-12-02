"""
Per-request MongoDB transactions.

On django_mongodb_backend, Django's own transaction.atomic() and
ATOMIC_REQUESTS are no-ops. This middleware runs every unsafe (write) view
inside django_mongodb_backend.transaction.atomic(), a real multi-document
MongoDB transaction (requires a replica set), so a business write and its
SyncOperation are committed together or not at all.

* Error responses (status >= 400) and exceptions roll the transaction back,
  matching what DRF + ATOMIC_REQUESTS did on the relational backends.
* MongoDB reports concurrent writes to the same document as a
  TransientTransactionError. Nothing was committed, so the whole view is
  re-run (MongoDB's documented retry pattern), up to MAX_ATTEMPTS times.
  This replaces SELECT ... FOR UPDATE, which MongoDB does not have.
* Views decorated with @transaction.non_atomic_requests are skipped.
"""
import logging
import random
import time

from django.db import DatabaseError
from django_mongodb_backend.transaction import atomic as mongo_atomic
from pymongo.errors import PyMongoError

logger = logging.getLogger(__name__)

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
# Enough for a burst of simultaneous orders at one counter; each retry
# waits a little longer (randomised) so contenders spread out.
MAX_ATTEMPTS = 8


class _RollbackResponse(Exception):
    def __init__(self, response):
        self.response = response


def is_transient(exc):
    """True if MongoDB labelled this (or its cause) as safe to retry."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        has_label = getattr(exc, "has_error_label", None)
        if has_label and has_label("TransientTransactionError"):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


class MongoTransactionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.method in SAFE_METHODS:
            return None
        if getattr(view_func, "_non_atomic_requests", None):
            return None

        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                with mongo_atomic():
                    response = view_func(request, *view_args, **view_kwargs)
                    if getattr(response, "status_code", 200) >= 400:
                        raise _RollbackResponse(response)
                return response
            except _RollbackResponse as rollback:
                return rollback.response
            # Errors from the backend arrive as DatabaseError; raw collection
            # calls (e.g. lock()) raise pymongo errors directly.
            except (DatabaseError, PyMongoError) as exc:
                if attempt < MAX_ATTEMPTS and is_transient(exc):
                    logger.info("Transient transaction conflict on %s (attempt %s); retrying", request.path, attempt)
                    time.sleep(random.uniform(0.01, 0.05) * attempt)
                    continue
                raise
        return None  # unreachable


def in_transaction():
    """True inside a MongoDB transaction started by mongo_atomic()."""
    from django.db import connection

    return bool(getattr(connection, "in_atomic_block_mongo", False))


LOCK_COLLECTION = "core_document_locks"


def lock(name):
    """Serialize transactions that use the same lock name.

    MongoDB has no SELECT ... FOR UPDATE. Instead, every transaction that
    takes this lock writes the same small document; MongoDB lets only one of
    them commit and aborts the others with TransientTransactionError, which
    MongoTransactionMiddleware retries. Use it where correctness depends on
    a read (e.g. "next order number", "last owner") rather than on a write
    to the document being read.
    """
    from django.db import connection

    connection.ensure_connection()
    connection.get_collection(LOCK_COLLECTION).find_one_and_update(
        {"_id": str(name)},
        {"$inc": {"n": 1}},
        upsert=True,
        session=connection.session,
    )
