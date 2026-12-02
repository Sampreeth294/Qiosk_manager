"""Sync settings, all read from the environment (see backend/.env.example)."""
import os

from django.conf import settings


def _get(name, default=None):
    return getattr(settings, name, os.getenv(name, default))


def _int(name, default):
    return int(_get(name, default))


def _bool(name, default):
    return str(_get(name, default)).lower() in {"1", "true", "yes", "on"}


def device_id():
    return _get("SYNC_DEVICE_ID", "A1")


def device_secret():
    """HMAC signing secret shared with the Azure Sync API. Never hardcoded."""
    return _get("SYNC_DEVICE_SECRET", "") or ""


def azure_sync_url():
    return (_get("AZURE_SYNC_API_URL", "") or "").rstrip("/")


def enabled():
    return _bool("SYNC_ENABLED", True)


def batch_size():
    return _int("SYNC_BATCH_SIZE", 50)


def max_retries():
    return _int("SYNC_MAX_RETRIES", 10)


def backoff_base_seconds():
    return _int("SYNC_BACKOFF_BASE_SECONDS", 5)


def backoff_max_seconds():
    return _int("SYNC_BACKOFF_MAX_SECONDS", 900)


def lease_seconds():
    return _int("SYNC_LEASE_SECONDS", 120)


def poll_seconds():
    return _int("SYNC_POLL_SECONDS", 5)


def http_timeout_seconds():
    return _int("SYNC_HTTP_TIMEOUT_SECONDS", 15)


def require_https():
    # Plain http is only acceptable for the local mock / tests.
    return _bool("SYNC_REQUIRE_HTTPS", not settings.DEBUG)


def internet_probe():
    host, _, port = _get("SYNC_INTERNET_PROBE", "1.1.1.1:443").partition(":")
    return host, int(port or 443)


def inbound_enabled():
    return _bool("SYNC_INBOUND_ENABLED", False)


def app_version():
    return _get("QIOSK_APP_VERSION", "1.0.0-a1")
