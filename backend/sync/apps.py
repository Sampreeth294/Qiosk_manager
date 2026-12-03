from django.apps import AppConfig


class SyncConfig(AppConfig):
    default_auto_field = "django_mongodb_backend.fields.ObjectIdAutoField"
    name = "sync"
    verbose_name = "Azure synchronization"

    def ready(self):
        from . import handlers  # noqa: F401  (registers inbound handlers)
        from . import signals  # noqa: F401  (registers capture handlers)
