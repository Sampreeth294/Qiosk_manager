"""
Menu image storage for the Sync API.

Images are content-addressed: the key is the SHA-256 of the bytes, so an
image is uploaded once, can never be overwritten with different content,
and a device can verify every download.

Backends (MEDIA_BACKEND):
  local  a directory on disk (on A1, a named Docker volume).
  ""     not configured: the media endpoints answer 503.
"""
import os
import re
import threading
from pathlib import Path

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class MediaUnavailable(Exception):
    """Storage could not be reached; the device should retry later."""


def sniff_image_type(data: bytes):
    """Return the MIME type of a supported image, or None."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class LocalMediaStore:
    """Directory-backed image store (A1 private cloud: a Docker volume)."""

    def __init__(self, directory):
        self.root = Path(directory)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def put_if_absent(self, key, data, content_type):
        with self._lock:
            path = self.root / key
            if path.exists():
                return False
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            (self.root / f"{key}.type").write_text(content_type)
            os.replace(tmp, path)
            return True

    def get(self, key):
        path = self.root / key
        if not path.exists():
            return None
        content_type = (self.root / f"{key}.type").read_text().strip() or "application/octet-stream"
        return path.read_bytes(), content_type


def media_store_from_settings(settings):
    if settings.media_backend == "local":
        return LocalMediaStore(settings.media_local_dir)
    return None
