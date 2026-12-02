"""
The wire format shared by A1, the Azure Sync API, and (later) A2.

Envelope (schema_version 1):
{
  "eventId": uuid, "operationId": uuid, "eventType": "ORDER_CREATED",
  "sourceDeviceId": "A1", "entityType": "order", "entityId": "42",
  "entityVersion": 3, "operationType": "CREATE|UPDATE|DELETE|SNAPSHOT",
  "occurredAt": ISO-8601 UTC, "schemaVersion": 1, "payload": {...}
}
"""
import re
import uuid
from datetime import datetime

SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSIONS = {1}

EVENT_TYPE_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,59}$")
ENTITY_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{1,59}$")
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
OPERATION_TYPES = {"CREATE", "UPDATE", "DELETE", "SNAPSHOT"}
MAX_PAYLOAD_KEYS = 500

REQUIRED_FIELDS = (
    "eventId",
    "operationId",
    "eventType",
    "sourceDeviceId",
    "entityType",
    "entityId",
    "entityVersion",
    "operationType",
    "occurredAt",
    "schemaVersion",
    "payload",
)


class EnvelopeError(ValueError):
    pass


def operation_envelope(op):
    return {
        "eventId": str(op.event_id),
        "operationId": str(op.operation_id),
        "eventType": op.event_type,
        "sourceDeviceId": op.device_id,
        "entityType": op.entity_type,
        "entityId": str(op.entity_id),
        "entityVersion": op.entity_version,
        "operationType": op.operation_type,
        "occurredAt": op.occurred_at.isoformat(),
        "schemaVersion": op.schema_version,
        "payload": op.payload,
    }


def _is_uuid(value):
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def validate_envelope(env):
    """Return a list of problems; an empty list means the envelope is valid."""
    if not isinstance(env, dict):
        return ["envelope must be a JSON object"]

    errors = [f"missing field: {f}" for f in REQUIRED_FIELDS if f not in env]
    if errors:
        return errors

    for field in ("eventId", "operationId"):
        if not _is_uuid(env[field]):
            errors.append(f"{field} must be a UUID")
    if not isinstance(env["eventType"], str) or not EVENT_TYPE_RE.match(env["eventType"]):
        errors.append("eventType must be UPPER_SNAKE_CASE")
    if not isinstance(env["entityType"], str) or not ENTITY_TYPE_RE.match(env["entityType"]):
        errors.append("entityType must be lower_snake_case")
    if not isinstance(env["sourceDeviceId"], str) or not DEVICE_ID_RE.match(env["sourceDeviceId"]):
        errors.append("sourceDeviceId is invalid")
    if not isinstance(env["entityId"], str) or not 0 < len(env["entityId"]) <= 64:
        errors.append("entityId must be a non-empty string (max 64)")
    if (
        not isinstance(env["entityVersion"], int)
        or isinstance(env["entityVersion"], bool)
        or env["entityVersion"] < 1
    ):
        errors.append("entityVersion must be a positive integer")
    if env["operationType"] not in OPERATION_TYPES:
        errors.append("operationType is invalid")
    if env["schemaVersion"] not in SUPPORTED_SCHEMA_VERSIONS:
        errors.append(f"unsupported schemaVersion {env['schemaVersion']!r}")
    try:
        parsed = datetime.fromisoformat(str(env["occurredAt"]))
        if parsed.tzinfo is None:
            errors.append("occurredAt must include a timezone")
    except ValueError:
        errors.append("occurredAt must be ISO-8601")
    if not isinstance(env["payload"], dict):
        errors.append("payload must be an object")
    elif len(env["payload"]) > MAX_PAYLOAD_KEYS:
        errors.append("payload has too many keys")
    return errors


def require_valid(env):
    errors = validate_envelope(env)
    if errors:
        raise EnvelopeError("; ".join(errors))
    return env
