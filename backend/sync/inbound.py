"""
Receiving events that other devices published through the Sync API.

Validates, authenticates the source, de-duplicates, enforces per-(device,
entity) version ordering (parking version-gapped events as RECEIVED until
earlier versions arrive), records business conflicts as CONFLICT without
skipping the cursor, and broadcasts local WebSocket updates on commit.
"""
import logging
from datetime import datetime

from django.db import DatabaseError, IntegrityError
from django.db.models import Max
from django.utils import timezone
from django_mongodb_backend.transaction import atomic as mongo_atomic
from pymongo.errors import PyMongoError

from core.ids import is_object_id, to_object_id
from core.models import Order
from core.order_events import broadcast_order_event
from core.serializers import OrderSerializer

from . import conf
from .envelope import validate_envelope
from .models import Device, InboundEvent

logger = logging.getLogger(__name__)

_HANDLERS = {}
TERMINAL_STATUSES = (
    InboundEvent.Status.APPLIED,
    InboundEvent.Status.CONFLICT,
    InboundEvent.Status.REJECTED,
)


class InboundConflict(Exception):
    """Raised by an inbound handler when a business conflict rule triggers."""


class InboundRejected(Exception):
    """Raised by an inbound handler when the event payload is malformed."""


def register_handler(event_type):
    def decorator(func):
        _HANDLERS[event_type] = func
        return func

    return decorator


def _has_version_gap(event):
    """Return a reason string if an earlier version is missing/pending, else None."""
    if event.entity_version <= 1:
        return None
    prior_resolved = InboundEvent.objects.filter(
        source_device_id=event.source_device_id,
        entity_type=event.entity_type,
        entity_id=event.entity_id,
        entity_version=event.entity_version - 1,
        status__in=TERMINAL_STATUSES,
    ).exists()
    if prior_resolved:
        return None
    if event.event_type.endswith("_SNAPSHOT"):
        any_prior = InboundEvent.objects.filter(
            source_device_id=event.source_device_id,
            entity_type=event.entity_type,
            entity_id=event.entity_id,
            entity_version__lt=event.entity_version,
        ).exists()
        if not any_prior:
            return None
    return f"Waiting for version {event.entity_version - 1}"


def _max_resolved_version(event):
    agg = (
        InboundEvent.objects.filter(
            source_device_id=event.source_device_id,
            entity_type=event.entity_type,
            entity_id=event.entity_id,
            status__in=TERMINAL_STATUSES,
        )
        .exclude(pk=event.pk)
        .aggregate(m=Max("entity_version"))
    )
    return agg["m"] or 0


def _try_apply_event(event):
    """Apply a stored RECEIVED InboundEvent if a handler exists and ordering allows."""
    handler = _HANDLERS.get(event.event_type)
    if handler is None:
        return

    max_resolved = _max_resolved_version(event)
    if event.entity_version <= max_resolved:
        event.status = InboundEvent.Status.CONFLICT
        event.error = (
            f"Stale version {event.entity_version}; version {max_resolved} already processed."
        )
        event.processed_at = timezone.now()
        event.save(update_fields=["status", "error", "processed_at"])
        return

    gap_reason = _has_version_gap(event)
    if gap_reason:
        if event.error != gap_reason:
            event.error = gap_reason
            event.save(update_fields=["error"])
        return

    try:
        handler(event)
    except InboundConflict as exc:
        event.status = InboundEvent.Status.CONFLICT
        event.error = str(exc)[:2000]
        event.processed_at = timezone.now()
        event.save(update_fields=["status", "error", "processed_at"])
        return
    except InboundRejected as exc:
        event.status = InboundEvent.Status.REJECTED
        event.error = str(exc)[:2000]
        event.processed_at = timezone.now()
        event.save(update_fields=["status", "error", "processed_at"])
        return

    event.status = InboundEvent.Status.APPLIED
    event.error = ""
    event.processed_at = timezone.now()
    event.save(update_fields=["status", "error", "processed_at"])


def _is_transient(exc):
    """Database/connection problems: retry later; never mark the event failed."""
    return isinstance(exc, (DatabaseError, PyMongoError)) and not isinstance(exc, IntegrityError)


def _event_fields(env):
    return dict(
        event_id=env["eventId"],
        operation_id=env["operationId"],
        event_type=env["eventType"],
        source_device_id=env["sourceDeviceId"],
        entity_type=env["entityType"],
        entity_id=env["entityId"],
        entity_version=env["entityVersion"],
        schema_version=env["schemaVersion"],
        occurred_at=datetime.fromisoformat(env["occurredAt"]),
        payload=env["payload"],
        cloud_sequence=env.get("cloudSequence"),
    )


def _record_handler_failure(event_id, exc, env=None):
    """Keep a visible REJECTED record of an event whose handler failed.

    The business writes were rolled back with the failed transaction. Recording
    the failure (instead of re-raising) stops one bad event from blocking the
    inbound feed forever, and it is never silently dropped.
    """
    reason = f"Handler failed: {type(exc).__name__}: {exc}"[:2000]
    logger.error("Inbound event %s rejected: %s", event_id, reason)
    with mongo_atomic():
        event = InboundEvent.objects.filter(event_id=event_id).first()
        if event is None:
            if env is None:
                return None
            event = InboundEvent(**_event_fields(env))
        event.status = InboundEvent.Status.REJECTED
        event.error = reason
        event.processed_at = timezone.now()
        event.save()
    return event


def _broadcast_order_if_applied(event):
    if event.status != InboundEvent.Status.APPLIED or event.entity_type != "order":
        return
    if not is_object_id(event.entity_id):
        return
    order = (
        Order.objects.filter(pk=to_object_id(event.entity_id))
        .select_related("restaurant")
        .prefetch_related("items")
        .first()
    )
    if order is None:
        return
    ws_event = "order.created" if event.event_type == "ORDER_CREATED" else "order.updated"
    broadcast_order_event(ws_event, OrderSerializer(order).data)


def process_pending_inbound(*, source_device_id=None, entity_type=None, entity_id=None):
    """Retry waiting RECEIVED events in per-entity version order."""
    qs = InboundEvent.objects.filter(status=InboundEvent.Status.RECEIVED)
    if source_device_id is not None:
        qs = qs.filter(source_device_id=source_device_id)
    if entity_type is not None:
        qs = qs.filter(entity_type=entity_type)
    if entity_id is not None:
        qs = qs.filter(entity_id=entity_id)

    waiting = list(
        qs.order_by("source_device_id", "entity_type", "entity_id", "entity_version", "id")
    )
    applied = 0
    for item in waiting:
        if _HANDLERS.get(item.event_type) is None:
            continue
        try:
            with mongo_atomic():
                fresh = InboundEvent.objects.filter(pk=item.pk, status=InboundEvent.Status.RECEIVED).first()
                if fresh is None:
                    continue
                _try_apply_event(fresh)
        except Exception as exc:
            if _is_transient(exc):
                raise
            _record_handler_failure(item.event_id, exc)
            continue
        if fresh.status == InboundEvent.Status.APPLIED:
            applied += 1
            _broadcast_order_if_applied(fresh)
    return applied


def receive_event(env):
    """Store one inbound envelope. Returns (InboundEvent | None, outcome)."""
    errors = validate_envelope(env)
    if errors:
        logger.warning("Rejected invalid inbound event: %s", "; ".join(errors))
        return None, "INVALID"

    if env["sourceDeviceId"] == conf.device_id():
        return None, "OWN_EVENT"  # echo of our own upload

    if not Device.objects.filter(device_id=env["sourceDeviceId"]).exists():
        logger.warning("Inbound event from unregistered device %s", env["sourceDeviceId"])
        return None, "UNKNOWN_DEVICE"

    if InboundEvent.objects.filter(event_id=env["eventId"]).exists():
        return None, "DUPLICATE"

    try:
        with mongo_atomic():
            event = InboundEvent.objects.create(**_event_fields(env))
            _try_apply_event(event)
    except Exception as exc:
        if _is_transient(exc):
            raise  # cursor not advanced: the event is fetched again
        if isinstance(exc, IntegrityError) and InboundEvent.objects.filter(event_id=env["eventId"]).exists():
            return None, "DUPLICATE"  # stored concurrently by another worker
        # The handler failed (bad payload, or a business constraint such as a
        # unique index). Its writes were rolled back; keep a visible record.
        return _record_handler_failure(env["eventId"], exc, env), "REJECTED"

    if event.status == InboundEvent.Status.APPLIED:
        _broadcast_order_if_applied(event)
        process_pending_inbound(
            source_device_id=event.source_device_id,
            entity_type=event.entity_type,
            entity_id=event.entity_id,
        )
    return event, "STORED"
