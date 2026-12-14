"""
Background synchronization worker (run with: manage.py run_sync_worker).

Guarantees
* Never marks an operation SYNCED without a signature-verified ACK.
* Claims operations with an atomic compare-and-set + lease, so two workers
  cannot send the same operation; a crashed worker's lease expires and the
  operation returns to PENDING (restart recovery).
* Per-entity ordering: only the oldest unsynced operation of an entity is
  eligible, so v3 of an order is never delivered before v2.
* Offline (network down / Sync API down): operations stay PENDING with no retry
  penalty; the worker probes Sync API health with exponential backoff and
  resumes automatically.
* Sync API reachable but failing (5xx / bad ACK): per-operation exponential
  backoff; FAILED after SYNC_MAX_RETRIES. REJECTED -> FAILED immediately,
  CONFLICT -> CONFLICT. Both block later ops of that entity until a manual
  retry (dashboard / API / manage.py sync_retry).
"""
import logging
import os
import random
import socket
import threading
import time
from datetime import timedelta

from django.db import close_old_connections
from django.db.models import Min, Q
from django.db.utils import DatabaseError
from django.utils import timezone
from django_mongodb_backend.transaction import atomic as mongo_atomic

from . import conf
from . import media
from .inbound import process_pending_inbound, receive_event
from .models import Device, SyncAttempt, SyncOperation, SyncState
from .transport import (
    AuthFailed,
    AzureSyncTransport,
    BadAcknowledgement,
    NotConfigured,
    Retryable,
    Unavailable,
)

logger = logging.getLogger("sync.worker")

S = SyncOperation.Status
UNSYNCED = [S.PENDING, S.PROCESSING, S.FAILED, S.CONFLICT]


def backoff_seconds(attempt, cap=None):
    base = conf.backoff_base_seconds() * (2 ** max(attempt - 1, 0))
    cap = conf.backoff_max_seconds() if cap is None else cap
    return min(base, cap) * random.uniform(0.8, 1.2)


def check_internet(timeout=3):
    host, port = conf.internet_probe()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _update_state(**fields):
    SyncState.load()
    SyncState.objects.filter(key="default").update(**fields)


def _update_local_device(**fields):
    Device.objects.filter(is_local=True).update(**fields)


def recover_expired_leases(now=None):
    """PROCESSING ops whose worker died go back to PENDING."""
    now = now or timezone.now()
    return SyncOperation.objects.filter(
        status=S.PROCESSING,
    ).filter(
        Q(lease_expires_at__lt=now) | Q(lease_expires_at__isnull=True),
    ).update(status=S.PENDING, locked_by="", lease_expires_at=None)


def retry_operations(queryset):
    """Manual retry: FAILED/CONFLICT -> PENDING (keeps history)."""
    return queryset.filter(status__in=[S.FAILED, S.CONFLICT]).update(
        status=S.PENDING,
        retry_count=0,
        next_attempt_at=None,
        locked_by="",
        lease_expires_at=None,
        updated_at=timezone.now(),
    )


class SyncWorker:
    def __init__(self, transport=None, worker_id=None):
        self.transport = transport or AzureSyncTransport()
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
        self.offline_attempts = 0
        self.next_probe_at = 0.0
        self.next_internet_check = 0.0
        self.azure_connected = False

    # ---------------------------------------------------------------- claim
    def eligible_ids(self, limit):
        """Oldest due PENDING ops that are the head (lowest unsynced version)
        of their entity, so versions of one entity are delivered in order."""
        now = timezone.now()
        heads = {
            (entity_type, entity_id): version
            for entity_type, entity_id, version in (
                SyncOperation.objects.filter(status__in=UNSYNCED)
                .values("entity_type", "entity_id")
                .annotate(head=Min("entity_version"))
                .values_list("entity_type", "entity_id", "head")
            )
        }
        candidates = (
            SyncOperation.objects.filter(status=S.PENDING)
            .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
            .order_by("occurred_at", "id")
            .values_list("id", "entity_type", "entity_id", "entity_version")[: limit * 5]
        )
        eligible = []
        for op_id, entity_type, entity_id, version in candidates:
            if heads.get((entity_type, entity_id)) == version:
                eligible.append(op_id)
                if len(eligible) >= limit:
                    break
        return eligible

    def claim(self, limit):
        lease_until = timezone.now() + timedelta(seconds=conf.lease_seconds())
        claimed = []
        for op_id in self.eligible_ids(limit):
            # Compare-and-set: only one worker can move PENDING -> PROCESSING.
            won = SyncOperation.objects.filter(pk=op_id, status=S.PENDING).update(
                status=S.PROCESSING,
                locked_by=self.worker_id,
                lease_expires_at=lease_until,
                last_attempt_at=timezone.now(),
                updated_at=timezone.now(),
            )
            if won:
                claimed.append(op_id)
        return list(SyncOperation.objects.filter(pk__in=claimed).order_by("occurred_at", "id"))

    def _mine(self, op):
        return SyncOperation.objects.filter(pk=op.pk, status=S.PROCESSING, locked_by=self.worker_id)

    def release(self, ops, error):
        for op in ops:
            self._mine(op).update(
                status=S.PENDING,
                locked_by="",
                lease_expires_at=None,
                last_error=error[:2000],
                updated_at=timezone.now(),
            )

    # ------------------------------------------------------------- outcomes
    def _attempt(self, op, outcome, detail="", http_status=None):
        SyncAttempt.objects.create(
            operation_id=op.pk,
            worker_id=self.worker_id,
            outcome=outcome,
            http_status=http_status,
            detail=detail[:2000],
        )

    def _fail_or_retry(self, op, error, outcome, http_status=None):
        retries = op.retry_count + 1
        final = retries >= conf.max_retries()
        with mongo_atomic():
            self._mine(op).update(
                status=S.FAILED if final else S.PENDING,
                retry_count=retries,
                next_attempt_at=None if final else timezone.now() + timedelta(seconds=backoff_seconds(retries)),
                last_error=error[:2000],
                locked_by="",
                lease_expires_at=None,
                updated_at=timezone.now(),
            )
            self._attempt(op, outcome, error, http_status)

    def apply_ack(self, op, ack):
        now = timezone.now()
        status = ack["status"]
        with mongo_atomic():
            if status in ("ACCEPTED", "DUPLICATE"):
                updated = self._mine(op).update(
                    status=S.SYNCED,
                    acknowledged_at=now,
                    ack_payload=ack,
                    last_error="",
                    locked_by="",
                    lease_expires_at=None,
                    updated_at=now,
                )
                if updated:
                    self._attempt(op, "ACKED" if status == "ACCEPTED" else "DUPLICATE", ack.get("reason", ""))
                return "synced" if updated else "lost_lease"
            new_status = S.CONFLICT if status == "CONFLICT" else S.FAILED
            self._mine(op).update(
                status=new_status,
                ack_payload=ack,
                last_error=f"{status}: {ack.get('reason', '')}"[:2000],
                locked_by="",
                lease_expires_at=None,
                updated_at=now,
            )
            self._attempt(op, status, ack.get("reason", ""))
            return status.lower()

    # ----------------------------------------------------------------- cycle
    def _mark_connected(self):
        now = timezone.now()
        self.azure_connected = True
        self.offline_attempts = 0
        self.next_probe_at = 0.0
        _update_state(
            azure_status=SyncState.AzureStatus.CONNECTED,
            azure_checked_at=now,
            last_azure_success_at=now,
            next_retry_at=None,
            last_error="",
        )
        _update_local_device(connection_status=Device.ConnectionStatus.ONLINE, last_active_at=now)

    def _mark_disconnected(self, status, error):
        self.azure_connected = False
        self.offline_attempts += 1
        delay = backoff_seconds(self.offline_attempts, cap=conf.offline_probe_max_seconds())
        self.next_probe_at = time.monotonic() + delay
        _update_state(
            azure_status=status,
            azure_checked_at=timezone.now(),
            last_error=str(error)[:2000],
            next_retry_at=timezone.now() + timedelta(seconds=delay),
        )
        _update_local_device(
            connection_status=(
                Device.ConnectionStatus.AUTH_FAILED
                if status == SyncState.AzureStatus.AUTH_FAILED
                else Device.ConnectionStatus.OFFLINE
            ),
        )
        logger.warning("Sync API %s: %s (next probe in %.0fs)", status, error, delay)

    def ensure_connected(self):
        """Cheap health probe while disconnected, with exponential backoff."""
        if self.azure_connected:
            return True
        if time.monotonic() < self.next_probe_at:
            return False
        try:
            self.transport.health()
        except NotConfigured as exc:
            _update_state(azure_status=SyncState.AzureStatus.NOT_CONFIGURED, last_error=str(exc))
            self.next_probe_at = time.monotonic() + 60
            return False
        except AuthFailed as exc:
            self._mark_disconnected(SyncState.AzureStatus.AUTH_FAILED, exc)
            return False
        except (Unavailable, Retryable, BadAcknowledgement) as exc:
            self._mark_disconnected(SyncState.AzureStatus.DISCONNECTED, exc)
            return False
        self._mark_connected()
        return True

    def push_once(self):
        """Send one batch. Returns a dict of counts."""
        stats = {"sent": 0, "synced": 0, "failed": 0, "conflict": 0, "released": 0}
        if not self.ensure_connected():
            return stats
        ops = self.claim(conf.batch_size())
        if not ops:
            return stats
        _update_state(worker_activity="SYNCING")
        stats["sent"] = len(ops)
        try:
            # Images go first, so a receiver never sees an event naming a
            # picture that the Sync API does not have yet. A failed image upload is
            # retried later and does not hold back the event itself.
            media.upload_for_operations(self.transport, ops)
            acks = self.transport.send_operations([op.to_envelope() for op in ops])
        except Unavailable as exc:
            self.release(ops, str(exc))
            stats["released"] = len(ops)
            self._mark_disconnected(SyncState.AzureStatus.DISCONNECTED, exc)
            return stats
        except AuthFailed as exc:
            self.release(ops, str(exc))
            stats["released"] = len(ops)
            self._mark_disconnected(SyncState.AzureStatus.AUTH_FAILED, exc)
            return stats
        except (Retryable, BadAcknowledgement) as exc:
            outcome = "BAD_ACK" if isinstance(exc, BadAcknowledgement) else "RETRY"
            for op in ops:
                self._fail_or_retry(op, str(exc), outcome, getattr(exc, "http_status", None))
                stats["failed"] += 1
            _update_state(last_error=str(exc)[:2000])
            return stats

        now = timezone.now()
        for op in ops:
            ack = acks.get(str(op.operation_id))
            if ack is None:
                self._fail_or_retry(op, "No acknowledgement returned for operation", "BAD_ACK")
                stats["failed"] += 1
                continue
            result = self.apply_ack(op, ack)
            if result == "synced":
                stats["synced"] += 1
            elif result == "conflict":
                stats["conflict"] += 1
            else:
                stats["failed"] += 1
        if stats["synced"]:
            _update_state(last_ack_at=now, last_azure_success_at=now)
            _update_local_device(last_sync_at=now, last_active_at=now)
        return stats

    def pull_once(self):
        if not (conf.inbound_enabled() and self.azure_connected):
            return 0
        state = SyncState.load()
        try:
            events, cursor = self.transport.fetch_events(state.inbound_cursor)
        except AuthFailed as exc:
            self._mark_disconnected(SyncState.AzureStatus.AUTH_FAILED, exc)
            return 0
        except (Unavailable, Retryable, BadAcknowledgement) as exc:
            # The pull is often the only Sync API call while nothing is queued,
            # so its failure must show in the status, not only in the log.
            logger.warning("Inbound fetch failed: %s", exc)
            self._mark_disconnected(SyncState.AzureStatus.DISCONNECTED, exc)
            return 0
        now = timezone.now()
        _update_state(azure_checked_at=now, last_azure_success_at=now)
        stored = 0
        for env in events:
            _, outcome = receive_event(env)
            stored += outcome == "STORED"
        process_pending_inbound()
        _update_state(inbound_cursor=cursor)
        return stored

    def heartbeat(self, activity):
        now = timezone.now()
        fields = {
            "worker_id": self.worker_id,
            "worker_heartbeat_at": now,
            "worker_activity": activity,
            "last_sync_cycle_at": now,
        }
        if time.monotonic() >= self.next_internet_check:
            fields["internet_ok"] = check_internet()
            fields["internet_checked_at"] = now
            self.next_internet_check = time.monotonic() + 30
        _update_state(**fields)
        _update_local_device(last_active_at=now)

    def run_cycle(self):
        recover_expired_leases()
        total = {"sent": 0, "synced": 0, "failed": 0, "conflict": 0, "released": 0}
        while True:
            stats = self.push_once()
            for key in total:
                total[key] += stats[key]
            # Keep draining while batches fully succeed.
            if not stats["sent"] or stats["synced"] < stats["sent"]:
                break
        self.pull_once()
        self.sync_media()
        return total

    def sync_media(self):
        """Retry image uploads and fetch images named by inbound events."""
        if not self.azure_connected:
            return
        try:
            media.retry_uploads(self.transport)
            media.download_pending(self.transport)
        except AuthFailed as exc:
            self._mark_disconnected(SyncState.AzureStatus.AUTH_FAILED, exc)
        except Unavailable as exc:
            self._mark_disconnected(SyncState.AzureStatus.DISCONNECTED, exc)

    def run_forever(self, stop_event: threading.Event):
        _update_state(worker_id=self.worker_id, worker_started_at=timezone.now(), worker_activity="STARTING")
        recovered = recover_expired_leases(now=timezone.now() + timedelta(days=36500))
        if recovered:
            # On startup every PROCESSING op belongs to a dead worker only if
            # no other worker is alive; we run a single worker per A1.
            logger.info("Recovered %s interrupted operation(s) after restart", recovered)
        logger.info("Sync worker %s started (device %s)", self.worker_id, conf.device_id())
        while not stop_event.is_set():
            try:
                close_old_connections()
                stats = self.run_cycle()
                if stats["sent"]:
                    logger.info("Sync cycle: %s", stats)
                pending = SyncOperation.objects.filter(status=S.PENDING).exists()
                self.heartbeat("IDLE" if not pending else ("WAITING_FOR_AZURE" if not self.azure_connected else "SYNCING"))
            except DatabaseError as exc:
                # Local database down: nothing is lost (queue is in the DB);
                # wait and retry.
                logger.error("Database unavailable in sync worker: %s", exc)
                close_old_connections()
            except Exception:
                logger.exception("Unexpected sync worker error; continuing")
            stop_event.wait(conf.poll_seconds())
        _update_state(worker_activity="STOPPED")
        logger.info("Sync worker stopped")
