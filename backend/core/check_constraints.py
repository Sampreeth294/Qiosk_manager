"""
Application-level enforcement of CheckConstraints.

SQL databases enforced the CheckConstraints declared in core.models (stock
never negative, rating 1-5, received <= ordered, ...). MongoDB cannot, so
this pre_save hook evaluates them in Python before every save and raises
IntegrityError, exactly like the database used to. Existing
`except IntegrityError` handlers therefore keep working unchanged.

Limitation: QuerySet.update() and bulk_create() bypass model saves, so code
must use .save() for rows protected by a CheckConstraint.
"""
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import CheckConstraint
from django.db.models.signals import pre_save


def enforce_check_constraints(sender, instance, raw=False, **kwargs):
    if raw:  # fixtures / imports load data that was already validated
        return
    for constraint in sender._meta.constraints:
        if isinstance(constraint, CheckConstraint):
            try:
                constraint.validate(sender, instance)
            except ValidationError as exc:
                raise IntegrityError(
                    f"CHECK constraint failed: {constraint.name} ({sender._meta.label})"
                ) from exc


def connect():
    from django.apps import apps

    for model in apps.get_app_config("core").get_models():
        if any(isinstance(c, CheckConstraint) for c in model._meta.constraints):
            pre_save.connect(
                enforce_check_constraints,
                sender=model,
                dispatch_uid=f"check_constraints_{model._meta.label_lower}",
            )
