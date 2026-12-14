"""Sync settings, all read from the environment (see backend/.env.example)."""
import os

from django.conf import settings


_UNSET = object()
VALID_DEVICE_ROLES = {"SERVER", "CLIENT"}


def _get(name, default=None):
    return getattr(settings, name, os.getenv(name, default))


def _int(name, default):
    return int(_get(name, default))


def _bool(name, default):
    return str(_get(name, default)).lower() in {"1", "true", "yes", "on"}


def device_role():
    role = str(_get("QIOSK_DEVICE_ROLE", "SERVER") or "SERVER").strip().upper()
    if role not in VALID_DEVICE_ROLES:
        raise ValueError(f"Invalid QIOSK_DEVICE_ROLE: {role!r}")
    return role


def is_client_device():
    return device_role() == "CLIENT"


def device_id():
    explicit = getattr(settings, "SYNC_DEVICE_ID", _UNSET)
    if explicit is not _UNSET and explicit:
        return explicit
    env_val = os.getenv("SYNC_DEVICE_ID")
    if env_val:
        return env_val
    return "A2" if is_client_device() else "A1"


def device_name():
    explicit = getattr(settings, "SYNC_DEVICE_NAME", _UNSET)
    if explicit is not _UNSET and explicit:
        return explicit
    env_val = os.getenv("SYNC_DEVICE_NAME")
    if env_val:
        return env_val
    return "Qiosk Client Device" if is_client_device() else "Qiosk Main Server"


def device_secret():
    """HMAC signing secret shared with the Sync API on A1. Never hardcoded."""
    return _get("SYNC_DEVICE_SECRET", "") or ""


def sync_api_url():
    """Base URL of the Sync API on A1, e.g. https://100.x.y.z:8445.

    AZURE_SYNC_API_URL is still read as a fallback so an old .env keeps working.
    """
    return (_get("SYNC_API_URL", "") or _get("AZURE_SYNC_API_URL", "") or "").rstrip("/")


def ca_file():
    """PEM file of the CA that signed A1's certificate (private cloud CA).

    When set, only this CA is trusted for the Sync API; when empty the
    system trust store is used.
    """
    return _get("SYNC_CA_FILE", "") or ""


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


def offline_probe_max_seconds():
    """Longest wait between health probes while the Sync API is unreachable.

    Kept short (unlike SYNC_BACKOFF_MAX_SECONDS, which spaces out retries of
    one failing operation) so a device reconnects soon after the network
    returns. A probe is one small signed GET.
    """
    return _int("SYNC_OFFLINE_PROBE_MAX_SECONDS", 30)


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
    explicit = getattr(settings, "SYNC_INBOUND_ENABLED", _UNSET)
    if explicit is not _UNSET:
        return str(explicit).lower() in {"1", "true", "yes", "on"}
    env_val = os.getenv("SYNC_INBOUND_ENABLED")
    if env_val is not None and env_val.strip() != "":
        return env_val.strip().lower() in {"1", "true", "yes", "on"}
    return is_client_device()


def app_version():
    default = "1.0.0-a2" if is_client_device() else "1.0.0-a1"
    return _get("QIOSK_APP_VERSION", default) or default
