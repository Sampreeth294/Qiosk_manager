from django.urls import path

from . import views

urlpatterns = [
    path("health/live/", views.liveness, name="liveness"),
    path("system/status/", views.system_status, name="system_status"),
    path("sync/operations/", views.operation_list, name="sync_operation_list"),
    path("sync/operations/retry/", views.operation_retry, name="sync_operation_retry"),
]
