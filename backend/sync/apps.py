from django.apps import AppConfig


class SyncConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "sync"
    verbose_name = "Azure synchronization"

    def ready(self):
        from . import signals  # noqa: F401  (registers capture handlers)
