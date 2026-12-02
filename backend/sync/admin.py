from django.contrib import admin

from .models import Device, InboundEvent, SyncAttempt, SyncOperation, SyncState


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ("device_id", "name", "role", "is_local", "connection_status", "last_sync_at")
    readonly_fields = ("secret_fingerprint", "registered_at", "last_active_at", "last_sync_at")


class AttemptInline(admin.TabularInline):
    model = SyncAttempt
    extra = 0
    can_delete = False
    readonly_fields = ("attempted_at", "worker_id", "outcome", "http_status", "detail")


@admin.register(SyncOperation)
class SyncOperationAdmin(admin.ModelAdmin):
    list_display = ("id", "event_type", "entity_type", "entity_id", "entity_version", "status", "retry_count", "created_at")
    list_filter = ("status", "entity_type", "event_type")
    search_fields = ("operation_id", "event_id", "entity_id")
    inlines = [AttemptInline]

    def has_change_permission(self, request, obj=None):
        return False  # queue entries are append-only; use retry instead

    def has_delete_permission(self, request, obj=None):
        return False  # never delete un-acknowledged operations


@admin.register(InboundEvent)
class InboundEventAdmin(admin.ModelAdmin):
    list_display = ("event_type", "source_device_id", "entity_type", "entity_id", "status", "received_at")
    list_filter = ("status", "source_device_id")

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(SyncState)
class SyncStateAdmin(admin.ModelAdmin):
    list_display = ("worker_id", "azure_status", "worker_heartbeat_at", "last_ack_at")
