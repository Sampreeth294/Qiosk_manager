"""
Menu images through the Sync API on A1 (never directly between devices).

* Outbound events that reference a file carry "<field>_sha256" next to the
  file name (see events.model_payload).
* The owning device (A1) uploads the bytes to the Sync API before the event
  that references them is sent (SyncWorker.push_once), and retries failed
  uploads later.
* A receiving device (A2) records a DOWNLOAD when an inbound event names an
  image; the worker fetches it from the Sync API, checks the SHA-256 and
  writes it into its own MEDIA_ROOT, so pictures keep working offline.
"""
import hashlib
import logging
import os
import posixpath
import tempfile
from datetime import timedelta

from django.conf import settings
from django.core.files.storage import default_storage
from django.utils import timezone

from .models import MediaFile
from .transport import AuthFailed, NotFound, Unavailable

logger = logging.getLogger("sync.media")

# Only these folders may be written by a download (paths come from another
# device, so they are validated before touching the disk).
ALLOWED_PREFIXES = ("menu_items/",)
MAX_ATTEMPTS = 30
BATCH = 10

M = MediaFile.Status


def file_sha256(name):
    """SHA-256 of a stored file, or "" when it cannot be read."""
    if not name:
        return ""
    try:
        digest = hashlib.sha256()
        with default_storage.open(name, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except (OSError, ValueError):
        return ""


def safe_media_path(path):
    """Return a normalized relative path inside an allowed folder, or None."""
    if not isinstance(path, str) or not path or "\\" in path or "\x00" in path:
        return None
    norm = posixpath.normpath(path)
    if norm.startswith(("/", "..")) or norm != path or not norm.startswith(ALLOWED_PREFIXES):
        return None
    return norm


def referenced_media(payload):
    """[(path, sha256)] for every "<field>_sha256" in an event payload."""
    found = []
    if not isinstance(payload, dict):
        return found
    for key, digest in payload.items():
        if not key.endswith("_sha256") or not isinstance(digest, str) or len(digest) != 64:
            continue
        path = payload.get(key[: -len("_sha256")])
        if isinstance(path, str) and path:
            found.append((path, digest))
    return found


def _retry_later(row, error):
    row.attempts += 1
    row.last_error = str(error)[:2000]
    if row.attempts >= MAX_ATTEMPTS:
        row.status = M.MISSING
        row.next_attempt_at = None
    else:
        row.status = M.FAILED
        row.next_attempt_at = timezone.now() + timedelta(seconds=min(30 * 2 ** min(row.attempts, 6), 1800))
    row.save()


def _due(direction):
    now = timezone.now()
    rows = MediaFile.objects.filter(direction=direction, status__in=[M.PENDING, M.FAILED])
    return [r for r in rows.order_by("id")[:200] if r.next_attempt_at is None or r.next_attempt_at <= now][:BATCH]


# ------------------------------------------------------------------ upload

def upload_one(transport, row):
    """Upload one image. Raises Unavailable/AuthFailed (connection problems);
    any other failure is recorded on the row and retried later."""
    data = None
    try:
        with default_storage.open(row.path, "rb") as fh:
            data = fh.read()
    except (OSError, ValueError) as exc:
        _retry_later(row, f"image file not readable: {exc}")
        return False
    if hashlib.sha256(data).hexdigest() != row.sha256:
        # The file changed after the event was recorded; the newer event
        # carries the new hash and gets its own upload.
        row.status, row.last_error = M.MISSING, "file on disk no longer matches this version"
        row.save()
        return False
    try:
        transport.put_media(row.sha256, data)
    except (Unavailable, AuthFailed):
        raise
    except Exception as exc:  # Retryable, BadAcknowledgement, ValueError
        _retry_later(row, exc)
        logger.warning("Image upload %s failed: %s", row.path, exc)
        return False
    row.status, row.size, row.last_error = M.DONE, len(data), ""
    row.completed_at = timezone.now()
    row.next_attempt_at = None
    row.save()
    return True


def upload_for_operations(transport, ops):
    """Make sure images referenced by these outbound operations are in the Sync API."""
    for op in ops:
        for path, digest in referenced_media(op.payload):
            row, _ = MediaFile.objects.get_or_create(
                direction=MediaFile.Direction.UPLOAD, sha256=digest, path=path
            )
            if row.status in (M.DONE, M.MISSING):
                continue
            upload_one(transport, row)


def retry_uploads(transport):
    for row in _due(MediaFile.Direction.UPLOAD):
        upload_one(transport, row)


# ---------------------------------------------------------------- download

def queue_download(path, digest):
    """Called by inbound handlers (inside their transaction)."""
    safe = safe_media_path(path)
    if safe is None or not isinstance(digest, str) or len(digest) != 64:
        logger.warning("Ignoring unsafe or invalid image reference %r", path)
        return None
    row, created = MediaFile.objects.get_or_create(
        direction=MediaFile.Direction.DOWNLOAD, sha256=digest, path=safe
    )
    if not created and row.status == M.DONE and file_sha256(safe) == digest:
        return row
    if row.status != M.PENDING or row.attempts:
        row.status, row.attempts, row.next_attempt_at = M.PENDING, 0, None
        row.save()
    return row


def _write_atomically(path, data):
    target = default_storage.path(path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".dl-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        # mkstemp creates the file as 0600; the web server (another user)
        # must be able to read it, like any uploaded media file.
        os.chmod(tmp, settings.FILE_UPLOAD_PERMISSIONS or 0o644)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def download_one(transport, row):
    if file_sha256(row.path) == row.sha256:
        row.status, row.completed_at, row.last_error = M.DONE, timezone.now(), ""
        row.save()
        return True
    try:
        data = transport.get_media(row.sha256)
    except (Unavailable, AuthFailed):
        raise
    except NotFound as exc:
        _retry_later(row, f"not in the Sync API yet: {exc}")
        return False
    except Exception as exc:  # Retryable, BadAcknowledgement (hash mismatch)
        _retry_later(row, exc)
        logger.warning("Image download %s failed: %s", row.path, exc)
        return False
    try:
        _write_atomically(row.path, data)
    except OSError as exc:
        _retry_later(row, f"cannot write image: {exc}")
        logger.warning("Cannot write image %s: %s", row.path, exc)
        return False
    row.status, row.size, row.last_error = M.DONE, len(data), ""
    row.completed_at = timezone.now()
    row.next_attempt_at = None
    row.save()
    return True


def download_pending(transport):
    done = 0
    for row in _due(MediaFile.Direction.DOWNLOAD):
        done += download_one(transport, row)
    return done
