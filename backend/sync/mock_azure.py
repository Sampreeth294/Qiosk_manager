"""
LOCAL MOCK of the Azure Sync API, for tests and offline demos ONLY.

It implements the same contract the real Azure-hosted Sync API must
implement in Phase 2 (see transport.py): HMAC device authentication with
replay protection, envelope validation, idempotent storage keyed by
operationId, and signed acknowledgements. It is NOT Azure and must never be
used to claim real cloud synchronization.

Failure injection (for tests): POST /_mock/mode {"mode": ...}
  normal | error500 | bad_signature | reject | conflict | auth_fail | drop_acks
"""
import hashlib
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .envelope import validate_envelope
from .signing import sign_response, verify_request


class MockAzureStore:
    def __init__(self, devices):
        self.devices = dict(devices)  # device_id -> secret
        self.lock = threading.Lock()
        self.operations = {}  # operationId -> envelope
        self.events = []  # ordered envelopes (+cloudSequence)
        self.seen_nonces = set()
        self.media = {}  # sha256 -> bytes
        self.mode = "normal"
        self.requests = 0

    def store(self, env):
        with self.lock:
            if env["operationId"] in self.operations:
                return "DUPLICATE", self.operations[env["operationId"]]["cloudSequence"]
            seq = len(self.events) + 1
            stored = dict(env, cloudSequence=seq)
            self.operations[env["operationId"]] = stored
            self.events.append(stored)
            return "ACCEPTED", seq


def make_handler(store: MockAzureStore):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep test output quiet
            pass

        def _send(self, status, payload, secret=None, nonce=""):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if secret is not None:
                sig = sign_response(secret, status, nonce, body)
                if store.mode == "bad_signature":
                    sig = "0" * 64
                self.send_header("X-Qiosk-Signature", sig)
            self.end_headers()
            self.wfile.write(body)

        def _send_raw(self, status, body, secret, nonce, ctype="application/octet-stream"):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Qiosk-Signature", sign_response(secret, status, nonce, body))
            self.end_headers()
            self.wfile.write(body)

        def _auth(self, body):
            device = self.headers.get("X-Qiosk-Device", "")
            secret = store.devices.get(device)
            nonce = self.headers.get("X-Qiosk-Nonce", "")
            if store.mode == "auth_fail" or secret is None:
                return None, None, nonce
            if not verify_request(secret, self.command, self.path, body, self.headers):
                return None, None, nonce
            with store.lock:
                if nonce in store.seen_nonces:
                    return None, None, nonce  # replay
                store.seen_nonces.add(nonce)
            return device, secret, nonce

        def _handle(self):
            store.requests += 1
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            path = urllib.parse.urlsplit(self.path).path

            if path == "/_mock/mode" and self.command == "POST":
                store.mode = json.loads(body or b"{}").get("mode", "normal")
                return self._send(200, {"mode": store.mode})

            device, secret, nonce = self._auth(body)
            if device is None:
                return self._send(401, {"detail": "device authentication failed"})
            if store.mode == "error500":
                return self._send(500, {"detail": "injected failure"}, secret, nonce)

            if path == "/v1/health" and self.command == "GET":
                return self._send(200, {"status": "ok", "service": "mock-azure-sync"}, secret, nonce)

            if path == f"/v1/devices/{device}/operations" and self.command == "POST":
                data = json.loads(body or b"{}")
                acks = []
                for env in data.get("operations", []):
                    errors = validate_envelope(env)
                    op_id = env.get("operationId") if isinstance(env, dict) else None
                    if errors or env.get("sourceDeviceId") != device:
                        acks.append({
                            "operationId": op_id,
                            "eventId": env.get("eventId") if isinstance(env, dict) else None,
                            "status": "REJECTED",
                            "reason": "; ".join(errors) or "sourceDeviceId mismatch",
                        })
                        continue
                    if store.mode in ("reject", "conflict"):
                        acks.append({
                            "operationId": op_id,
                            "eventId": env["eventId"],
                            "status": store.mode.upper() + ("ED" if store.mode == "reject" else ""),
                            "reason": "injected",
                        })
                        continue
                    status, seq = store.store(env)
                    if store.mode != "drop_acks":
                        acks.append({
                            "operationId": op_id,
                            "eventId": env["eventId"],
                            "status": status,
                            "cloudSequence": seq,
                        })
                return self._send(200, {"acks": acks}, secret, nonce)

            if path == f"/v1/devices/{device}/events" and self.command == "GET":
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                after = int((query.get("after") or ["0"])[0] or 0)
                events = [e for e in store.events if e["cloudSequence"] > after and e["sourceDeviceId"] != device]
                cursor = str(events[-1]["cloudSequence"]) if events else str(after)
                return self._send(200, {"events": events[:200], "cursor": cursor}, secret, nonce)

            media = re.fullmatch(rf"/v1/devices/{re.escape(device)}/media/([0-9a-f]{{64}})", path)
            if media and self.command == "PUT":
                key = media.group(1)
                if hashlib.sha256(body).hexdigest() != key:
                    return self._send(400, {"detail": "body does not match key"}, secret, nonce)
                with store.lock:
                    status = "EXISTS" if key in store.media else "STORED"
                    store.media.setdefault(key, body)
                return self._send(200, {"key": key, "status": status, "bytes": len(body)}, secret, nonce)
            if media and self.command == "GET":
                data = store.media.get(media.group(1))
                if data is None:
                    return self._send(404, {"detail": "no image with this key"}, secret, nonce)
                return self._send_raw(200, data, secret, nonce)

            return self._send(404, {"detail": "not found"}, secret, nonce)

        do_GET = _handle
        do_POST = _handle
        do_PUT = _handle

    return Handler


def make_server(devices, host="127.0.0.1", port=0):
    store = MockAzureStore(devices)
    server = ThreadingHTTPServer((host, port), make_handler(store))
    server.daemon_threads = True
    server.store = store
    return server
