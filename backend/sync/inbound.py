"""
Receiving events that other devices (A2) published through Azure.

Phase 1 scope: validate, authenticate the source, de-duplicate and store
durably. Applying them to business tables happens through handlers
registered with `register_handler` (Phase 2); without a handler an event
stays RECEIVED and is never silently dropped.

These events only ever arrive via the worker's authenticated, signature-
verified pull from Azure. There is no inbound HTTP endpoint on A1.
"""
import logging
from datetime import datetime

from django.db import IntegrityError
from django_mongodb_backend.transaction import atomic as mongo_atomic
from django.utils import timezone

from . import conf
from .envelope import validate_envelope
from .models import Device, InboundEvent

logger = logging.getLogger(__name__)

_HANDLERS = {}


def register_handler(event_type):
    def decorator(func):
        _HANDLERS[event_type] = func
        return func

    return decorator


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
            event = InboundEvent.objects.create(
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
            handler = _HANDLERS.get(event.event_type)
            if handler is not None:
                handler(event)
                event.status = InboundEvent.Status.APPLIED
                event.processed_at = timezone.now()
                event.save(update_fields=["status", "processed_at"])
    except IntegrityError:
        return None, "DUPLICATE"
    return event, "STORED"
