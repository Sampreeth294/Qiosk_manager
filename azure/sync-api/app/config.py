"""
Sync API settings, read only from the environment.

In Azure Container Apps every secret below is a Key Vault reference, so no
secret is stored in code, in the image, or in the deployment files.

  MONGO_URI            Cosmos DB for MongoDB connection string   (Key Vault)
  MONGO_DB_NAME        default "qiosk_cloud"
  SYNC_DEVICES         comma-separated device ids allowed to sync, e.g. "A1,A2"
  DEVICE_SECRET_<ID>   HMAC secret per device, e.g. DEVICE_SECRET_A1  (Key Vault)

Menu images (optional; see app/media.py):
  MEDIA_BACKEND           "blob" (Azure Blob Storage), "local" (a directory) or empty
  MEDIA_BLOB_ACCOUNT_URL  e.g. https://<account>.blob.core.windows.net  (blob)
  MEDIA_CONTAINER         default "menu-media"                         (blob)
  AZURE_CLIENT_ID         client id of the user-assigned identity       (blob)
  MEDIA_LOCAL_DIR         directory for images                          (local)
  MAX_MEDIA_BYTES         largest image accepted, default 5 MB
"""
import os
from dataclasses import dataclass, field

from .shared.envelope import DEVICE_ID_RE


def _int(name, default):
    return int(os.getenv(name, default))


@dataclass(frozen=True)
class Settings:
    mongo_uri: str
    mongo_db_name: str = "qiosk_cloud"
    device_secrets: dict = field(default_factory=dict)  # device id -> secret
    max_body_bytes: int = 2_000_000
    max_batch: int = 200
    events_page: int = 200
    # A cloudSequence gap younger than this may still be committing, so the
    # events feed waits for it; an older gap is an abandoned allocation.
    gap_wait_seconds: int = 120
    # A write that has not finished within this many seconds of allocating
    # its sequence number gives up (well inside gap_wait_seconds).
    write_deadline_seconds: int = 20
    mongo_timeout_ms: int = 10_000
    media_backend: str = ""
    media_blob_account_url: str = ""
    media_container: str = "menu-media"
    azure_client_id: str = ""
    media_local_dir: str = ""
    max_media_bytes: int = 5_000_000

    @classmethod
    def from_env(cls):
        devices = [d.strip() for d in os.getenv("SYNC_DEVICES", "").split(",") if d.strip()]
        secrets = {}
        for device in devices:
            if not DEVICE_ID_RE.match(device) or device.startswith("__"):
                raise ValueError(f"invalid device id in SYNC_DEVICES: {device!r}")
            secret = os.getenv(f"DEVICE_SECRET_{device.upper().replace('-', '_')}", "")
            if len(secret) < 32:
                raise ValueError(f"DEVICE_SECRET_{device} is missing or shorter than 32 characters")
            secrets[device] = secret
        mongo_uri = os.getenv("MONGO_URI", "")
        if not mongo_uri:
            raise ValueError("MONGO_URI is not set")
        media_backend = os.getenv("MEDIA_BACKEND", "").strip().lower()
        if media_backend not in ("", "blob", "local"):
            raise ValueError("MEDIA_BACKEND must be 'blob', 'local' or empty")
        if media_backend == "blob" and not os.getenv("MEDIA_BLOB_ACCOUNT_URL", "").startswith("https://"):
            raise ValueError("MEDIA_BLOB_ACCOUNT_URL must be an https:// URL when MEDIA_BACKEND=blob")
        if media_backend == "local" and not os.getenv("MEDIA_LOCAL_DIR", ""):
            raise ValueError("MEDIA_LOCAL_DIR is required when MEDIA_BACKEND=local")
        return cls(
            mongo_uri=mongo_uri,
            mongo_db_name=os.getenv("MONGO_DB_NAME", "qiosk_cloud"),
            device_secrets=secrets,
            max_body_bytes=_int("MAX_BODY_BYTES", 2_000_000),
            max_batch=_int("MAX_BATCH", 200),
            events_page=_int("EVENTS_PAGE", 200),
            gap_wait_seconds=_int("GAP_WAIT_SECONDS", 120),
            write_deadline_seconds=_int("WRITE_DEADLINE_SECONDS", 20),
            mongo_timeout_ms=_int("MONGO_TIMEOUT_MS", 10_000),
            media_backend=media_backend,
            media_blob_account_url=os.getenv("MEDIA_BLOB_ACCOUNT_URL", ""),
            media_container=os.getenv("MEDIA_CONTAINER", "menu-media"),
            azure_client_id=os.getenv("AZURE_CLIENT_ID", ""),
            media_local_dir=os.getenv("MEDIA_LOCAL_DIR", ""),
            max_media_bytes=_int("MAX_MEDIA_BYTES", 5_000_000),
        )
