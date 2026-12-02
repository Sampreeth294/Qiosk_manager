"""
Django REST Framework support for MongoDB ObjectId primary keys.

Applied once from CoreConfig.ready():
* ObjectId fields serialize as 24-character hex strings.
* PrimaryKeyRelatedField emits str(pk) and turns malformed ids into a normal
  400 validation error instead of an unhandled exception.
* DRF's JSON encoder understands bson.ObjectId.
"""
from bson import ObjectId
from bson.errors import InvalidId
from django.core.exceptions import ValidationError as DjangoValidationError
from django_mongodb_backend.fields import ObjectIdAutoField, ObjectIdField
from rest_framework import relations, serializers
from rest_framework.utils import encoders


class ObjectIdSerializerField(serializers.CharField):
    def to_representation(self, value):
        return str(value)

    def to_internal_value(self, data):
        try:
            return ObjectId(str(data))
        except (InvalidId, TypeError):
            self.fail("invalid")

    default_error_messages = {"invalid": "A valid object id is required."}


def is_object_id(value):
    """True for a 24-character hex ObjectId string (or an ObjectId)."""
    if isinstance(value, ObjectId):
        return True
    return isinstance(value, str) and ObjectId.is_valid(value) and len(value) == 24


def _install():
    mapping = serializers.ModelSerializer.serializer_field_mapping
    mapping[ObjectIdAutoField] = ObjectIdSerializerField
    mapping[ObjectIdField] = ObjectIdSerializerField

    original_to_internal = relations.PrimaryKeyRelatedField.to_internal_value

    def to_internal_value(self, data):
        if self.pk_field is None and not is_object_id(data):
            self.fail("incorrect_type", data_type=type(data).__name__)
        try:
            return original_to_internal(self, data)
        except DjangoValidationError:
            self.fail("incorrect_type", data_type=type(data).__name__)

    def to_representation(self, value):
        if self.pk_field is not None:
            return self.pk_field.to_representation(value.pk)
        return str(value.pk)

    relations.PrimaryKeyRelatedField.to_internal_value = to_internal_value
    relations.PrimaryKeyRelatedField.to_representation = to_representation

    original_default = encoders.JSONEncoder.default

    def default(self, obj):
        if isinstance(obj, ObjectId):
            return str(obj)
        return original_default(self, obj)

    encoders.JSONEncoder.default = default

    # Django's encoder too (JsonResponse, test client, sessions-free JSON).
    from django.core.serializers.json import DjangoJSONEncoder

    original_django_default = DjangoJSONEncoder.default

    def django_default(self, obj):
        if isinstance(obj, ObjectId):
            return str(obj)
        return original_django_default(self, obj)

    DjangoJSONEncoder.default = django_default


_installed = False


def install():
    global _installed
    if not _installed:
        _install()
        _installed = True
