"""
Menu image storage for the Sync API.

Images are content-addressed: the key is the SHA-256 of the bytes, so an
image is uploaded once, can never be overwritten with different content,
and a device can verify every download.

Backends (MEDIA_BACKEND):
  blob   Azure Blob Storage, private container. The Container App signs in
         with its user-assigned managed identity (no storage keys exist in
         config); the identity needs "Storage Blob Data Contributor".
  local  a directory on disk (local testing only).
  ""     not configured: the media endpoints answer 503.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.utils import formatdate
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
    """Directory-backed store for running the Sync API on a laptop."""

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


class BlobMediaStore:
    """Azure Blob Storage via its REST API with a managed-identity token."""

    API_VERSION = "2023-11-03"
    RESOURCE = "https://storage.azure.com/"

    def __init__(self, account_url, container, client_id="", timeout=20):
        self.base = f"{account_url.rstrip('/')}/{container}"
        self.client_id = client_id
        self.timeout = timeout
        self._token = None
        self._token_expires = 0.0
        self._lock = threading.Lock()

    def _access_token(self):
        with self._lock:
            if self._token and time.time() < self._token_expires - 300:
                return self._token
            endpoint = os.getenv("IDENTITY_ENDPOINT", "")
            header = os.getenv("IDENTITY_HEADER", "")
            if not endpoint or not header:
                raise MediaUnavailable("managed identity endpoint is not available")
            query = {"api-version": "2019-08-01", "resource": self.RESOURCE}
            if self.client_id:
                query["client_id"] = self.client_id
            req = urllib.request.Request(
                f"{endpoint}?{urllib.parse.urlencode(query)}",
                headers={"X-IDENTITY-HEADER": header},
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read())
            except (urllib.error.URLError, ValueError, OSError) as exc:
                raise MediaUnavailable(f"could not get a storage token: {exc}") from exc
            self._token = data["access_token"]
            self._token_expires = float(data.get("expires_on") or time.time() + 600)
            return self._token

    def _request(self, method, key, data=None, headers=None):
        all_headers = {
            "Authorization": f"Bearer {self._access_token()}",
            "x-ms-version": self.API_VERSION,
            "x-ms-date": formatdate(usegmt=True),
        }
        all_headers.update(headers or {})
        req = urllib.request.Request(f"{self.base}/{key}", data=data, method=method, headers=all_headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.read(), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 409):
                return exc.code, b"", ""
            raise MediaUnavailable(f"blob storage returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise MediaUnavailable(f"blob storage unreachable: {exc}") from exc

    def put_if_absent(self, key, data, content_type):
        status, _, _ = self._request(
            "PUT",
            key,
            data=data,
            headers={
                "x-ms-blob-type": "BlockBlob",
                "Content-Type": content_type,
                "If-None-Match": "*",  # never overwrite an existing image
            },
        )
        if status == 409:
            return False
        return True

    def get(self, key):
        status, body, content_type = self._request("GET", key)
        if status == 404:
            return None
        return body, content_type or "application/octet-stream"


def media_store_from_settings(settings):
    if settings.media_backend == "blob":
        return BlobMediaStore(settings.media_blob_account_url, settings.media_container, settings.azure_client_id)
    if settings.media_backend == "local":
        return LocalMediaStore(settings.media_local_dir)
    return None
