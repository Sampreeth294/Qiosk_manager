"""ObjectId helpers for ids arriving in URLs, query strings and payloads."""
from bson import ObjectId

from .drf_mongo import is_object_id  # noqa: F401  (re-export)


def to_object_id(value):
    """Convert a validated id string to ObjectId (call is_object_id first)."""
    return value if isinstance(value, ObjectId) else ObjectId(str(value))


class ObjectIdConverter:
    """URL converter: <oid:pk> matches a 24-character hex ObjectId."""

    regex = "[0-9a-fA-F]{24}"

    def to_python(self, value):
        return ObjectId(value)

    def to_url(self, value):
        return str(value)
