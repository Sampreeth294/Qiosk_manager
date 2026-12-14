"""Live server / sync status for the monitoring dashboard. No fake values."""
import os
import platform
import shutil
import sys
import time
from datetime import timedelta

import psutil
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.models import Count, Max
from django.utils import timezone

from . import conf
from .models import Device, InboundEvent, SyncOperation, SyncState
from .signing import secret_fingerprint
from .worker import check_internet

S = SyncOperation.Status
PROCESS_STARTED_AT = time.time()


def _iso(dt):
    return dt.isoformat() if dt else None


def ping_database():
    """Round-trip to the MongoDB server (raises on failure)."""
    connection.ensure_connection()
    connection.connection.admin.command("ping")


def database_status():
    started = time.perf_counter()
    try:
        ping_database()
        latency = round((time.perf_counter() - started) * 1000, 1)
        hello = connection.connection.admin.command("hello")
        return {
            "connected": True,
            "engine": "mongodb",
            "database": connection.settings_dict["NAME"],
            "latency_ms": latency,
            "replica_set": hello.get("setName"),
            # Multi-document transactions need a replica set.
            "transactions": bool(hello.get("setName")),
        }
    except Exception as exc:
        return {"connected": False, "engine": "mongodb", "error": str(exc)[:300]}


def mongodb_status():
    from core import mongodb

    if not mongodb.MONGO_ENABLED:
        return {"enabled": False, "connected": None, "role": "local mirror"}
    started = time.perf_counter()
    try:
        client = mongodb.get_mongo_client()
        client.admin.command("ping")
        return {
            "enabled": True,
            "connected": True,
            "role": "local mirror",
            "database": mongodb.MONGO_DB_NAME,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
    except Exception as exc:
        return {"enabled": True, "connected": False, "role": "local mirror", "error": str(exc)[:300]}


def redis_status():
    url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    try:
        import redis

        client = redis.Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)
        client.ping()
        return {"connected": True, "role": "live order updates"}
    except Exception as exc:
        return {"connected": False, "role": "live order updates", "error": str(exc)[:200]}


def internet_status():
    cached = cache.get("sync:internet_probe")
    if cached is None:
        cached = {"ok": check_internet(timeout=2), "checked_at": _iso(timezone.now())}
        cache.set("sync:internet_probe", cached, 15)
    return cached


def system_status():
    disk_path = str(settings.BASE_DIR)
    disk = shutil.disk_usage(disk_path)
    mem = psutil.virtual_memory()
    proc = psutil.Process()
    try:
        load = os.getloadavg()
    except OSError:
        load = None
    return {
        "cpu_percent": psutil.cpu_percent(interval=0.2),
        "cpu_count": psutil.cpu_count(),
        "load_average": [round(v, 2) for v in load] if load else None,
        "memory_percent": mem.percent,
        "memory_used_mb": round(mem.used / 1048576),
        "memory_total_mb": round(mem.total / 1048576),
        "disk_percent": round(disk.used / disk.total * 100, 1),
        "disk_free_gb": round(disk.free / 1073741824, 1),
        "disk_total_gb": round(disk.total / 1073741824, 1),
        "process_rss_mb": round(proc.memory_info().rss / 1048576, 1),
        "process_threads": proc.num_threads(),
        "process_pid": proc.pid,
        "python_version": platform.python_version(),
        "os_platform": platform.platform(),
        "host_uptime_seconds": int(time.time() - psutil.boot_time()),
        "backend_uptime_seconds": int(time.time() - PROCESS_STARTED_AT),
    }


def sync_summary():
    counts = {row["status"]: row["n"] for row in SyncOperation.objects.values("status").annotate(n=Count("id"))}
    agg = SyncOperation.objects.aggregate(last_acknowledged=Max("acknowledged_at"))
    oldest_pending = (
        SyncOperation.objects.filter(status__in=[S.PENDING, S.PROCESSING])
        .order_by("occurred_at")
        .values_list("created_at", flat=True)
        .first()
    )
    return {
        "pending": counts.get(S.PENDING, 0),
        "processing": counts.get(S.PROCESSING, 0),
        "synced": counts.get(S.SYNCED, 0),
        "failed": counts.get(S.FAILED, 0),
        "conflict": counts.get(S.CONFLICT, 0),
        "total": sum(counts.values()),
        "oldest_unsynced_at": _iso(oldest_pending),
        "last_acknowledged_at": _iso(agg["last_acknowledged"]),
        "inbound_received": InboundEvent.objects.filter(status=InboundEvent.Status.RECEIVED).count(),
        "inbound_applied": InboundEvent.objects.filter(status=InboundEvent.Status.APPLIED).count(),
        "inbound_conflict": InboundEvent.objects.filter(status=InboundEvent.Status.CONFLICT).count(),
        "inbound_rejected": InboundEvent.objects.filter(status=InboundEvent.Status.REJECTED).count(),
    }


def worker_status(state):
    alive_window = timedelta(seconds=max(conf.poll_seconds() * 3, 30))
    alive = bool(state.worker_heartbeat_at and timezone.now() - state.worker_heartbeat_at < alive_window)
    return {
        "alive": alive,
        "worker_id": state.worker_id,
        "activity": state.worker_activity if alive else "NOT_RUNNING",
        "started_at": _iso(state.worker_started_at),
        "heartbeat_at": _iso(state.worker_heartbeat_at),
        "last_cycle_at": _iso(state.last_sync_cycle_at),
    }


def device_info():
    device = Device.objects.filter(is_local=True).first()
    if device is None:
        return {
            "registered": False,
            "device_id": conf.device_id(),
            "role": conf.device_role(),
        }
    return {
        "registered": True,
        "device_id": device.device_id,
        "name": device.name,
        "role": device.role,
        "device_type": device.device_type,
        "operating_system": device.operating_system,
        "software_version": device.software_version,
        "connection_status": device.connection_status,
        "registered_at": _iso(device.registered_at),
        "last_active_at": _iso(device.last_active_at),
        "last_sync_at": _iso(device.last_sync_at),
        "secret_configured": bool(conf.device_secret()),
        "secret_matches_registration": (
            bool(device.secret_fingerprint)
            and device.secret_fingerprint == secret_fingerprint(conf.device_secret())
        ),
    }


def derive_states(db, internet, state, sync, worker, configured):
    states = []
    if db["connected"]:
        states.append("LOCAL CLIENT ONLINE" if conf.is_client_device() else "LOCAL SERVER ONLINE")
        if not db.get("transactions"):
            states.append("DATABASE NOT A REPLICA SET")
    else:
        states.append("LOCAL DATABASE DISCONNECTED")
    if not internet["ok"]:
        states.append("INTERNET DISCONNECTED")
    if not configured:
        states.append("CLOUD SYNC NOT CONFIGURED")
    elif state.azure_status != SyncState.AzureStatus.CONNECTED:
        states.append("CLOUD SYNC DISCONNECTED")
    if not worker["alive"]:
        states.append("SYNC WORKER NOT RUNNING")
    if sync["failed"] or sync["conflict"]:
        states.append("SYNCHRONIZATION FAILED")
    if sync["processing"]:
        states.append("SYNCHRONIZATION IN PROGRESS")
    elif sync["pending"]:
        states.append("SYNCHRONIZATION PENDING")
    if not (sync["pending"] or sync["processing"] or sync["failed"] or sync["conflict"]) and sync["synced"]:
        states.append("SYNCHRONIZATION COMPLETED")
    return states


def full_status():
    db = database_status()
    state = SyncState.load() if db["connected"] else SyncState()
    sync = sync_summary() if db["connected"] else {}
    worker = worker_status(state)
    internet = internet_status()
    configured = bool(conf.sync_api_url() and conf.device_secret())
    return {
        "generated_at": _iso(timezone.now()),
        "server": {
            "online": True,
            "backend_healthy": db["connected"],
            "app_version": conf.app_version(),
            "device_id": conf.device_id(),
            "role": conf.device_role(),
            "debug": settings.DEBUG,
        },
        "database": db,
        "mongodb": mongodb_status(),
        "redis": redis_status(),
        "network": {
            "internet_connected": internet["ok"],
            "internet_checked_at": internet["checked_at"],
            "azure_configured": configured,
            "azure_endpoint_host": conf.sync_api_url().split("/")[2] if configured else None,
            "azure_status": state.azure_status if configured else SyncState.AzureStatus.NOT_CONFIGURED,
            "azure_checked_at": _iso(state.azure_checked_at),
            "last_azure_success_at": _iso(state.last_azure_success_at),
            "next_retry_at": _iso(state.next_retry_at),
            "last_error": state.last_error,
        },
        "sync": {**sync, "last_ack_at": _iso(state.last_ack_at), "last_cycle_at": _iso(state.last_sync_cycle_at)},
        "worker": worker,
        "device": device_info() if db["connected"] else {},
        "system": system_status(),
        "states": derive_states(db, internet, state, sync, worker, configured) if db["connected"] else ["LOCAL DATABASE DISCONNECTED"],
    }
