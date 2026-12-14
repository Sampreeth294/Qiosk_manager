"""
HTTPS client for the Sync API, which runs on A1 (the private cloud host)
behind the "edge" Nginx (TLS). Devices only ever pull and push through it;
A2 reaches it over Tailscale and trusts A1's private CA (SYNC_CA_FILE).

API contract implemented by cloud/sync-api (and by mock_azure in tests):
  GET  /v1/health
  POST /v1/devices/{deviceId}/operations   {"deviceId", "operations": [envelope...]}
       -> 200 {"acks": [{"operationId","eventId","status","cloudSequence","reason"}]}
          status in ACCEPTED | DUPLICATE | REJECTED | CONFLICT
  GET  /v1/devices/{deviceId}/events?after=<cursor>
       -> 200 {"events": [envelope + "cloudSequence"], "cursor": "<next>"}
"""
import hashlib
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

from . import conf
from .signing import sign_request, verify_response

ACK_STATUSES = {"ACCEPTED", "DUPLICATE", "REJECTED", "CONFLICT"}


class TransportError(Exception):
    http_status = None


class NotConfigured(TransportError):
    """SYNC_API_URL / SYNC_DEVICE_SECRET missing."""


class Unavailable(TransportError):
    """Network down, DNS failure, timeout, connection refused."""


class AuthFailed(TransportError):
    """The Sync API rejected the device credentials (401/403)."""


class Retryable(TransportError):
    """Sync API reachable but the call failed (429/5xx/unexpected 4xx)."""

    def __init__(self, message, http_status=None):
        super().__init__(message)
        self.http_status = http_status


class NotFound(TransportError):
    """The Sync API answered with a correctly signed 404."""


class BadAcknowledgement(TransportError):
    """Response unsigned, wrongly signed, or malformed. Never trusted."""


class AzureSyncTransport:
    def __init__(self, base_url=None, device_id=None, secret=None, timeout=None):
        self.base_url = (base_url if base_url is not None else conf.sync_api_url()).rstrip("/")
        self.device_id = device_id or conf.device_id()
        self.secret = secret if secret is not None else conf.device_secret()
        self.timeout = timeout or conf.http_timeout_seconds()

    @property
    def configured(self):
        return bool(self.base_url and self.secret)

    def _check_config(self):
        if not self.configured:
            raise NotConfigured("SYNC_API_URL and SYNC_DEVICE_SECRET must be set")
        if conf.require_https() and not self.base_url.startswith("https://"):
            raise NotConfigured("SYNC_API_URL must use https://")

    def _request(self, method, path, payload=None, *, raw_body=None, content_type="application/json",
                 raw_response=False):
        self._check_config()
        if raw_body is not None:
            body = raw_body
        else:
            body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else b""
        parsed = urllib.parse.urlsplit(self.base_url)
        signed_path = (parsed.path.rstrip("/") + path) or "/"
        headers = sign_request(self.secret, self.device_id, method, signed_path, body)
        headers["Content-Type"] = content_type
        headers["Accept"] = "*/*" if raw_response else "application/json"
        headers["User-Agent"] = f"qiosk-sync/{conf.app_version()}"
        request = urllib.request.Request(
            self.base_url + path,
            data=body if method != "GET" else None,
            method=method,
            headers=headers,
        )
        try:
            context = ssl.create_default_context(cafile=conf.ca_file() or None)
        except (OSError, ssl.SSLError) as exc:
            raise NotConfigured(f"SYNC_CA_FILE cannot be loaded: {exc}") from exc
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=context) as resp:
                status, raw, sig = resp.status, resp.read(), resp.headers.get("X-Qiosk-Signature")
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
            if status == 404 and raw_response and verify_response(
                self.secret, status, headers["X-Qiosk-Nonce"], raw, exc.headers.get("X-Qiosk-Signature")
            ):
                raise NotFound("Sync API has no such object (signed 404)") from exc
            if status in (401, 403):
                raise AuthFailed(f"Sync API rejected device credentials (HTTP {status})") from exc
            raise Retryable(f"Sync API returned HTTP {status}: {raw[:200]!r}", http_status=status) from exc
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
            raise Unavailable(f"Sync API unreachable: {getattr(exc, 'reason', exc)}") from exc

        if not verify_response(self.secret, status, headers["X-Qiosk-Nonce"], raw, sig):
            raise BadAcknowledgement("Response signature missing or invalid")
        if raw_response:
            return raw
        try:
            return json.loads(raw or b"{}")
        except ValueError as exc:
            raise BadAcknowledgement("Response is not valid JSON") from exc

    def health(self):
        return self._request("GET", "/v1/health")

    def send_operations(self, envelopes):
        """Returns {operationId: ack} for the batch, validated against what was sent."""
        result = self._request(
            "POST",
            f"/v1/devices/{urllib.parse.quote(self.device_id)}/operations",
            {"deviceId": self.device_id, "operations": envelopes},
        )
        sent = {e["operationId"]: e for e in envelopes}
        acks = {}
        for ack in result.get("acks", []) if isinstance(result, dict) else []:
            if not isinstance(ack, dict):
                raise BadAcknowledgement("ack entry is not an object")
            op_id = ack.get("operationId")
            if op_id not in sent:
                raise BadAcknowledgement(f"ack for unknown operation {op_id!r}")
            if ack.get("eventId") != sent[op_id]["eventId"]:
                raise BadAcknowledgement(f"ack eventId mismatch for {op_id}")
            if ack.get("status") not in ACK_STATUSES:
                raise BadAcknowledgement(f"invalid ack status {ack.get('status')!r}")
            acks[op_id] = ack
        return acks

    def _media_path(self, sha256):
        if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
            raise ValueError("media key must be a lowercase SHA-256 hex digest")
        return f"/v1/devices/{urllib.parse.quote(self.device_id)}/media/{sha256}"

    def put_media(self, sha256, data):
        """Upload an image; returns "STORED" or "EXISTS" once the Sync API has it."""
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ValueError("image bytes do not match their SHA-256")
        result = self._request(
            "PUT", self._media_path(sha256), raw_body=data, content_type="application/octet-stream"
        )
        status = result.get("status") if isinstance(result, dict) else None
        if result.get("key") != sha256 or status not in ("STORED", "EXISTS"):
            raise BadAcknowledgement(f"invalid media acknowledgement {result!r}")
        return status

    def get_media(self, sha256):
        """Download an image and verify it is exactly the requested content."""
        data = self._request("GET", self._media_path(sha256), raw_response=True)
        if hashlib.sha256(data).hexdigest() != sha256:
            raise BadAcknowledgement("downloaded image does not match its SHA-256")
        return data

    def fetch_events(self, cursor=""):
        query = urllib.parse.urlencode({"after": cursor or ""})
        result = self._request(
            "GET",
            f"/v1/devices/{urllib.parse.quote(self.device_id)}/events?{query}",
        )
        events = result.get("events", []) if isinstance(result, dict) else []
        return events, str(result.get("cursor", cursor or ""))
