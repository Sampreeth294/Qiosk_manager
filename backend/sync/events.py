"""
Recording business events into the persistent outbox.

`record_event` MUST run inside the same MongoDB transaction as the business
write it describes. core.mongo_transactions.MongoTransactionMiddleware wraps
every API write in one, so a business write and its SyncOperation commit
together; if either fails, both roll back.
"""
import json
import logging
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

from django.db import transaction
from django.db.models import F
from django.db.models.fields.files import FieldFile
from django.utils import timezone

from core.mongo_transactions import in_transaction

from . import conf
from .envelope import SCHEMA_VERSION, require_valid
from .models import EntityVersion, SyncOperation

logger = logging.getLogger(__name__)

# Fields that must never leave this machine.
SENSITIVE_FIELDS = {
    "password",
    "receipt_token_hash",
    "anonymous_key",
    "token_hash",
}


def _jsonable(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return str(value)  # keep exact money values
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, FieldFile):
        return value.name or ""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return str(value)


def model_payload(instance, extra=None):
    """Concrete field values (FKs as ids) with sensitive fields removed.

    A stored file is sent as its name plus "<field>_sha256", so a receiving
    device can fetch the exact bytes from the Sync API (see sync/media.py).
    """
    from .media import file_sha256

    data = {}
    for field in instance._meta.concrete_fields:
        if field.name in SENSITIVE_FIELDS:
            continue
        value = field.value_from_object(instance)
        data[field.attname] = _jsonable(value)
        if isinstance(value, FieldFile) and value.name:
            digest = file_sha256(value.name)
            if digest:
                data[f"{field.attname}_sha256"] = digest
    if extra:
        data.update(_jsonable(extra))
    return data


def _next_version(entity_type, entity_id):
    row, _ = EntityVersion.objects.get_or_create(
        entity_type=entity_type,
        entity_id=entity_id,
    )
    # The UPDATE takes a row lock, so concurrent writers serialize here.
    EntityVersion.objects.filter(pk=row.pk).update(version=F("version") + 1)
    return EntityVersion.objects.values_list("version", flat=True).get(pk=row.pk)


def record_event(*, event_type, entity_type, entity_id, operation_type, payload):
    """Persist one outbound event. Returns the SyncOperation."""
    if not in_transaction():
        logger.debug(
            "record_event(%s) called outside a transaction; the business write "
            "and its sync event are not atomic.",
            event_type,
        )

    entity_id = str(entity_id)
    payload = json.loads(json.dumps(_jsonable(payload)))  # proves JSON-safe

    with transaction.atomic():
        op = SyncOperation(
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            operation_type=operation_type,
            payload=payload,
            device_id=conf.device_id(),
            entity_version=_next_version(entity_type, entity_id),
            schema_version=SCHEMA_VERSION,
            occurred_at=timezone.now(),
            next_attempt_at=None,
        )
        require_valid(op.to_envelope())
        op.save()
    return op
