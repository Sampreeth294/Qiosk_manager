"""
Persistent synchronization state for the A1 main server.

Everything here lives in the SAME database as the business data, so a
business write and its SyncOperation row commit (or roll back) together.
That is the "transactional outbox" pattern: no event can be lost between
saving an order and queueing it for the Sync API.
"""
import uuid

from django.db import models


class Device(models.Model):
    """A device that participates in Sync-API-mediated synchronization.

    Only the local device (A1) is registered in Phase 1. Device secrets are
    NEVER stored here in plaintext: A1 reads its signing secret from the
    environment, and only a SHA-256 fingerprint is kept so a rotated or
    mismatched secret is visible on the dashboard.
    """

    class Role(models.TextChoices):
        SERVER = "SERVER", "Server"
        CLIENT = "CLIENT", "Client"

    class ConnectionStatus(models.TextChoices):
        UNKNOWN = "UNKNOWN", "Unknown"
        ONLINE = "ONLINE", "Online"
        OFFLINE = "OFFLINE", "Offline"
        AUTH_FAILED = "AUTH_FAILED", "Authentication failed"

    device_id = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=120)
    role = models.CharField(max_length=10, choices=Role.choices)
    device_type = models.CharField(max_length=60, blank=True)
    operating_system = models.CharField(max_length=120, blank=True)
    software_version = models.CharField(max_length=40, blank=True)
    is_local = models.BooleanField(
        default=False,
        help_text="True for the device this server runs on.",
    )
    secret_fingerprint = models.CharField(max_length=64, blank=True)
    connection_status = models.CharField(
        max_length=12,
        choices=ConnectionStatus.choices,
        default=ConnectionStatus.UNKNOWN,
    )
    registered_at = models.DateTimeField(auto_now_add=True)
    last_active_at = models.DateTimeField(null=True, blank=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["is_local"],
                condition=models.Q(is_local=True),
                name="single_local_device",
            ),
        ]

    def __str__(self):
        return f"{self.device_id} ({self.name})"


class EntityVersion(models.Model):
    """Monotonic per-entity version counter used to stamp events."""

    entity_type = models.CharField(max_length=60)
    entity_id = models.CharField(max_length=64)
    version = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["entity_type", "entity_id"],
                name="unique_entity_version",
            ),
        ]


class SyncOperation(models.Model):
    """One durable outbound event waiting for (or holding) a Sync API ACK."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        PROCESSING = "PROCESSING", "Processing"
        SYNCED = "SYNCED", "Synced"
        FAILED = "FAILED", "Failed"
        CONFLICT = "CONFLICT", "Conflict"

    class OperationType(models.TextChoices):
        CREATE = "CREATE", "Create"
        UPDATE = "UPDATE", "Update"
        DELETE = "DELETE", "Delete"
        SNAPSHOT = "SNAPSHOT", "Snapshot"

    # Ordered by occurred_at; per-entity order comes from entity_version.
    operation_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    event_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    event_type = models.CharField(max_length=60)
    entity_type = models.CharField(max_length=60)
    entity_id = models.CharField(max_length=64)
    operation_type = models.CharField(max_length=10, choices=OperationType.choices)
    payload = models.JSONField()
    device_id = models.CharField(max_length=64)
    entity_version = models.PositiveBigIntegerField()
    schema_version = models.PositiveSmallIntegerField(default=1)
    occurred_at = models.DateTimeField()

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )
    retry_count = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    ack_payload = models.JSONField(null=True, blank=True)

    # Worker lease: lets a crashed worker's claim expire and be recovered,
    # and stops two workers from sending the same operation concurrently.
    locked_by = models.CharField(max_length=80, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["occurred_at", "id"]
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="syncop_status_due"),
            models.Index(fields=["entity_type", "entity_id", "entity_version"], name="syncop_entity_seq"),
            models.Index(fields=["status", "lease_expires_at"], name="syncop_lease"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["entity_type", "entity_id", "entity_version"],
                name="unique_syncop_entity_version",
            ),
        ]

    def __str__(self):
        return f"{self.event_type} {self.entity_type}:{self.entity_id} v{self.entity_version} [{self.status}]"

    def to_envelope(self):
        from .envelope import operation_envelope

        return operation_envelope(self)


class SyncAttempt(models.Model):
    """History of every delivery attempt (synchronization history)."""

    class Outcome(models.TextChoices):
        ACKED = "ACKED", "Acknowledged"
        DUPLICATE = "DUPLICATE", "Duplicate (already stored)"
        REJECTED = "REJECTED", "Rejected"
        CONFLICT = "CONFLICT", "Conflict"
        RETRY = "RETRY", "Retry scheduled"
        UNREACHABLE = "UNREACHABLE", "Azure unreachable"
        BAD_ACK = "BAD_ACK", "Invalid acknowledgement"

    operation = models.ForeignKey(
        SyncOperation,
        on_delete=models.CASCADE,
        related_name="attempts",
    )
    attempted_at = models.DateTimeField(auto_now_add=True)
    worker_id = models.CharField(max_length=80)
    outcome = models.CharField(max_length=12, choices=Outcome.choices)
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    detail = models.TextField(blank=True)

    class Meta:
        ordering = ["-id"]


class InboundEvent(models.Model):
    """Events received FROM the Sync API (originating on other devices, e.g. A2).

    Phase 1 stores and validates them; applying them to business tables is
    wired through handlers registered in sync.inbound and is enabled in a
    later phase.
    """

    class Status(models.TextChoices):
        RECEIVED = "RECEIVED", "Received (awaiting handler)"
        APPLIED = "APPLIED", "Applied"
        REJECTED = "REJECTED", "Rejected"
        CONFLICT = "CONFLICT", "Conflict"

    event_id = models.UUIDField(unique=True)
    operation_id = models.UUIDField()
    event_type = models.CharField(max_length=60)
    source_device_id = models.CharField(max_length=64)
    entity_type = models.CharField(max_length=60)
    entity_id = models.CharField(max_length=64)
    entity_version = models.PositiveBigIntegerField()
    schema_version = models.PositiveSmallIntegerField()
    occurred_at = models.DateTimeField()
    payload = models.JSONField()
    cloud_sequence = models.PositiveBigIntegerField(null=True, blank=True)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.RECEIVED,
    )
    error = models.TextField(blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]


class SyncState(models.Model):
    """Singleton row the worker updates so the dashboard shows real state."""

    class AzureStatus(models.TextChoices):
        UNKNOWN = "UNKNOWN", "Unknown"
        NOT_CONFIGURED = "NOT_CONFIGURED", "Not configured"
        CONNECTED = "CONNECTED", "Connected"
        DISCONNECTED = "DISCONNECTED", "Disconnected"
        AUTH_FAILED = "AUTH_FAILED", "Authentication failed"

    key = models.CharField(max_length=20, unique=True, default="default", editable=False)
    worker_id = models.CharField(max_length=80, blank=True)
    worker_started_at = models.DateTimeField(null=True, blank=True)
    worker_heartbeat_at = models.DateTimeField(null=True, blank=True)
    worker_activity = models.CharField(max_length=40, blank=True)
    internet_ok = models.BooleanField(null=True)
    internet_checked_at = models.DateTimeField(null=True, blank=True)
    azure_status = models.CharField(
        max_length=16,
        choices=AzureStatus.choices,
        default=AzureStatus.UNKNOWN,
    )
    azure_checked_at = models.DateTimeField(null=True, blank=True)
    last_azure_success_at = models.DateTimeField(null=True, blank=True)
    last_ack_at = models.DateTimeField(null=True, blank=True)
    last_sync_cycle_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    inbound_cursor = models.CharField(max_length=120, blank=True)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(key="default")
        return obj


class MediaFile(models.Model):
    """A menu image moving through the Sync API (content-addressed by SHA-256).

    UPLOAD rows live on the device that owns the image (A1): the image is
    sent to the Sync API before, or alongside, the event that references it.
    DOWNLOAD rows live on receiving devices (A2): created when an inbound
    event names an image, completed when the verified bytes are on disk.
    """

    class Direction(models.TextChoices):
        UPLOAD = "UPLOAD", "Upload to Azure"
        DOWNLOAD = "DOWNLOAD", "Download from Azure"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        DONE = "DONE", "Done"
        FAILED = "FAILED", "Failed (will retry)"
        MISSING = "MISSING", "Missing (gave up)"

    direction = models.CharField(max_length=10, choices=Direction.choices)
    sha256 = models.CharField(max_length=64)
    path = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    size = models.PositiveIntegerField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["direction", "sha256", "path"],
                name="unique_media_transfer",
            ),
        ]

    def __str__(self):
        return f"{self.direction} {self.path} ({self.status})"
