from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = 'core'
    default_auto_field = "django_mongodb_backend.fields.ObjectIdAutoField"

    def ready(self):
        from . import mongo_compat
        from .check_constraints import connect
        from .drf_mongo import install

        install()
        mongo_compat.install()
        connect()
