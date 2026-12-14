"""
Qiosk Sync API (A1 private cloud): the only path between A1 and A2.

Devices connect OUT to this service over HTTPS; it never connects to them.

  GET  /healthz                                unauthenticated liveness (Docker healthcheck)
  GET  /v1/health                              signed; also checks the database
  POST /v1/devices/{deviceId}/operations       store a batch, reply with signed acks
  GET  /v1/devices/{deviceId}/events?after=N   events from other devices after cursor N
  PUT  /v1/devices/{deviceId}/media/{sha256}   store a menu image (content-addressed)
  GET  /v1/devices/{deviceId}/media/{sha256}   read a menu image (signed binary response)

Every /v1 request must carry a valid HMAC device signature with a fresh,
single-use nonce (app/shared/signing.py). Every /v1 response is signed and
bound to the request nonce, so a device can trust an acknowledgement.
An ACCEPTED/DUPLICATE ack is only sent after the operation is durably stored.
"""
import contextlib
import hashlib
import json
import logging

from pymongo.errors import PyMongoError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from .config import Settings
from .media import SHA256_RE, MediaUnavailable, media_store_from_settings, sniff_image_type
from .shared.envelope import validate_envelope
from .shared.signing import sign_response, verify_request
from .store import Store, StoreUnavailable

logger = logging.getLogger("qiosk.sync_api")


def _json_bytes(payload):
    return json.dumps(payload, separators=(",", ":")).encode()


def _plain(status, payload):
    return Response(_json_bytes(payload), status_code=status, media_type="application/json")


class Unauthorized(Exception):
    pass


class TooLarge(Exception):
    pass


def create_app(settings=None, store=None, media=None):
    settings = settings or Settings.from_env()
    store = store or Store(settings)
    media = media if media is not None else media_store_from_settings(settings)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        await run_in_threadpool(store.ensure_indexes)
        logger.info("Sync API ready for devices: %s", ", ".join(sorted(settings.device_secrets)))
        yield

    async def authenticate(request: Request, max_bytes):
        """Return (device_id, secret, nonce, body) or raise Unauthorized."""
        length = request.headers.get("content-length", "")
        if length and (not length.isdigit() or int(length) > max_bytes):
            raise TooLarge()
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > max_bytes:
                raise TooLarge()
        device = request.headers.get("x-qiosk-device", "")
        secret = settings.device_secrets.get(device)
        if secret is None:
            raise Unauthorized("unknown device")
        query = request.scope.get("query_string", b"").decode("latin-1")
        signed_path = request.url.path + (f"?{query}" if query else "")
        headers = {
            "X-Qiosk-Timestamp": request.headers.get("x-qiosk-timestamp"),
            "X-Qiosk-Nonce": request.headers.get("x-qiosk-nonce"),
            "X-Qiosk-Signature": request.headers.get("x-qiosk-signature"),
        }
        if not verify_request(secret, request.method, signed_path, body, headers):
            raise Unauthorized("bad signature or clock skew")
        nonce = headers["X-Qiosk-Nonce"]
        if not await run_in_threadpool(store.use_nonce, device, nonce):
            raise Unauthorized("nonce replayed")
        return device, secret, nonce, body

    def signed(status, payload, secret, nonce, media_type="application/json"):
        body = payload if isinstance(payload, bytes) else _json_bytes(payload)
        return Response(
            body,
            status_code=status,
            media_type=media_type,
            headers={"X-Qiosk-Signature": sign_response(secret, status, nonce, body)},
        )

    def endpoint(handler, max_bytes=None):
        """Authenticate, run the handler in a thread, sign the response.

        A handler returns (status, json_payload) or, for binary responses,
        (status, bytes, media_type). Either way the body is signed.
        """
        limit = max_bytes or settings.max_body_bytes

        async def wrapper(request: Request):
            try:
                device, secret, nonce, body = await authenticate(request, limit)
            except TooLarge:
                return _plain(413, {"detail": f"body larger than {limit} bytes"})
            except Unauthorized as exc:
                logger.warning("Rejected request %s %s: %s", request.method, request.url.path, exc)
                return _plain(401, {"detail": "device authentication failed"})
            except (PyMongoError, ValueError):
                logger.exception("Authentication could not be completed")
                return _plain(503, {"detail": "temporarily unavailable"})
            media_type = "application/json"
            try:
                result = await run_in_threadpool(handler, request, device, body)
                status, payload = result[0], result[1]
                if len(result) == 3:
                    media_type = result[2]
            except (PyMongoError, StoreUnavailable, MediaUnavailable):
                # Nothing was acknowledged, so the device simply retries.
                logger.exception("Storage error handling %s %s", request.method, request.url.path)
                status, payload = 503, {"detail": "storage temporarily unavailable"}
            return signed(status, payload, secret, nonce, media_type)
        return wrapper

    def health(request, device, body):
        store.ping()
        return 200, {"status": "ok", "service": "qiosk-sync-api", "device": device}

    def _path_device_ok(request, device):
        return request.path_params["device_id"] == device

    def post_operations(request, device, body):
        if not _path_device_ok(request, device):
            return 403, {"detail": "a device may only send its own operations"}
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            return 400, {"detail": "body is not valid JSON"}
        if not isinstance(data, dict) or not isinstance(data.get("operations"), list):
            return 400, {"detail": "expected {\"deviceId\", \"operations\": [...]}"}
        if data.get("deviceId") != device:
            return 403, {"detail": "deviceId does not match the authenticated device"}
        operations = data["operations"]
        if len(operations) > settings.max_batch:
            return 413, {"detail": f"at most {settings.max_batch} operations per request"}

        acks = []
        for env in operations:
            is_obj = isinstance(env, dict)
            op_id = env.get("operationId") if is_obj else None
            event_id = env.get("eventId") if is_obj else None
            errors = validate_envelope(env)
            if not errors and env["sourceDeviceId"] != device:
                errors = ["sourceDeviceId does not match the authenticated device"]
            if errors:
                acks.append({"operationId": op_id, "eventId": event_id,
                             "status": "REJECTED", "reason": "; ".join(errors)})
                continue
            status, seq, reason = store.store_operation(env)
            ack = {"operationId": op_id, "eventId": event_id, "status": status}
            if seq is not None:
                ack["cloudSequence"] = seq
            if reason:
                ack["reason"] = reason
            acks.append(ack)
        return 200, {"acks": acks}

    def get_events(request, device, body):
        if not _path_device_ok(request, device):
            return 403, {"detail": "a device may only read its own feed"}
        raw = request.query_params.get("after", "") or "0"
        try:
            after = int(raw)
            if after < 0:
                raise ValueError
        except ValueError:
            return 400, {"detail": "after must be a non-negative integer cursor"}
        events, cursor = store.events_after(device, after)
        return 200, {"events": events, "cursor": str(cursor)}

    def _media_key(request, device):
        if not _path_device_ok(request, device):
            return None, (403, {"detail": "a device may only use its own media path"})
        if media is None:
            return None, (503, {"detail": "media storage is not configured"})
        key = request.path_params["sha256"]
        if not SHA256_RE.match(key):
            return None, (400, {"detail": "the media key must be a lowercase SHA-256 hex digest"})
        return key, None

    def put_media(request, device, body):
        key, error = _media_key(request, device)
        if error:
            return error
        if hashlib.sha256(body).hexdigest() != key:
            return 400, {"detail": "the body does not match its SHA-256 key"}
        content_type = sniff_image_type(body)
        if content_type is None:
            return 415, {"detail": "only JPEG, PNG, GIF and WebP images are accepted"}
        created = media.put_if_absent(key, body, content_type)
        # Only answered after the image is stored, like operation acks.
        return 200, {"key": key, "status": "STORED" if created else "EXISTS", "bytes": len(body)}

    def get_media(request, device, body):
        key, error = _media_key(request, device)
        if error:
            return error
        found = media.get(key)
        if found is None:
            return 404, {"detail": "no image with this key"}
        data, content_type = found
        return 200, data, content_type

    async def healthz(request):
        return Response("ok", media_type="text/plain")

    async def not_found(request, exc):
        return _plain(404, {"detail": "not found"})

    app = Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/v1/health", endpoint(health), methods=["GET"]),
            Route("/v1/devices/{device_id}/operations", endpoint(post_operations), methods=["POST"]),
            Route("/v1/devices/{device_id}/events", endpoint(get_events), methods=["GET"]),
            Route(
                "/v1/devices/{device_id}/media/{sha256}",
                endpoint(put_media, max_bytes=settings.max_media_bytes),
                methods=["PUT"],
            ),
            Route("/v1/devices/{device_id}/media/{sha256}", endpoint(get_media), methods=["GET"]),
        ],
        lifespan=lifespan,
        exception_handlers={404: not_found},
    )
    app.state.store = store
    app.state.settings = settings
    return app


def app_from_env():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return create_app()
