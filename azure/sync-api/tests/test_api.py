"""
Sync API tests. They need a MongoDB (default: the local A1 replica set on
127.0.0.1:27018) and use a throw-away database qiosk_cloud_test_<random>
that is dropped afterwards; no other database is touched.

  cd azure/sync-api && .venv/bin/python -m unittest -v
"""
import json
import logging
import os
import secrets
import threading
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from pymongo import MongoClient
from pymongo.errors import AutoReconnect
from starlette.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.media import BlobMediaStore, LocalMediaStore
from app.shared.signing import sign_request, verify_response
from app.store import Store

TEST_MONGO_URI = os.getenv("TEST_MONGO_URI", "mongodb://127.0.0.1:27018/?directConnection=true")
A1_SECRET = "a1-" + "x" * 40
A2_SECRET = "a2-" + "y" * 40

logging.getLogger("qiosk.sync_api").setLevel(logging.CRITICAL)  # expected errors stay quiet


def envelope(device="A1", entity_id="e1", version=1, **overrides):
    env = {
        "eventId": str(uuid.uuid4()),
        "operationId": str(uuid.uuid4()),
        "eventType": "ORDER_CREATED",
        "sourceDeviceId": device,
        "entityType": "order",
        "entityId": entity_id,
        "entityVersion": version,
        "operationType": "CREATE",
        "occurredAt": datetime.now(timezone.utc).isoformat(),
        "schemaVersion": 1,
        "payload": {"total": "12.50", "weird.key": 1, "$also": True},
    }
    env.update(overrides)
    return env


class SyncApiTestCase(unittest.TestCase):
    def setUp(self):
        self.db_name = f"qiosk_cloud_test_{secrets.token_hex(4)}"
        self.settings = Settings(
            mongo_uri=TEST_MONGO_URI,
            mongo_db_name=self.db_name,
            device_secrets={"A1": A1_SECRET, "A2": A2_SECRET},
            max_batch=5,
            max_body_bytes=200_000,
            mongo_timeout_ms=5_000,
        )
        self.store = Store(self.settings)
        self.app = create_app(self.settings, self.store)
        self.client = TestClient(self.app)
        self.client.__enter__()  # runs the lifespan (creates indexes)

    def tearDown(self):
        self.client.__exit__(None, None, None)
        assert self.db_name.startswith("qiosk_cloud_test_")
        self.store.client.drop_database(self.db_name)
        self.store.client.close()

    # ---- helpers -------------------------------------------------------
    def call(self, method, path, payload=None, device="A1", secret=None, headers=None, raw=None):
        secret = secret or {"A1": A1_SECRET, "A2": A2_SECRET}.get(device, "z" * 40)
        body = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else b"")
        signed = sign_request(secret, device, method, path, body)
        if headers:
            signed.update(headers)
        resp = self.client.request(method, path, content=body or None, headers=signed)
        resp.request_nonce = signed["X-Qiosk-Nonce"]
        resp.secret = secret
        return resp

    def send(self, envelopes, device="A1"):
        return self.call("POST", f"/v1/devices/{device}/operations",
                         {"deviceId": device, "operations": envelopes}, device=device)

    def assert_signed(self, resp):
        self.assertTrue(
            verify_response(resp.secret, resp.status_code, resp.request_nonce,
                            resp.content, resp.headers.get("X-Qiosk-Signature")),
            f"response not validly signed: {resp.status_code} {resp.text}",
        )


class SharedCodeTests(unittest.TestCase):
    def test_shared_modules_are_identical_to_a1(self):
        here = Path(__file__).resolve().parents[1] / "app" / "shared"
        a1 = Path(__file__).resolve().parents[3] / "backend" / "sync"
        for name in ("signing.py", "envelope.py"):
            self.assertEqual((here / name).read_bytes(), (a1 / name).read_bytes(),
                             f"{name} differs from backend/sync/{name}: copy it again")


class HealthAndAuthTests(SyncApiTestCase):
    def test_liveness_probe_needs_no_auth_and_reveals_nothing(self):
        resp = self.client.get("/healthz")
        self.assertEqual((resp.status_code, resp.text), (200, "ok"))

    def test_signed_health_checks_database(self):
        resp = self.call("GET", "/v1/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "ok")
        self.assert_signed(resp)

    def test_unknown_device_wrong_secret_and_unsigned_requests_are_rejected(self):
        self.assertEqual(self.call("GET", "/v1/health", device="A9").status_code, 401)
        self.assertEqual(self.call("GET", "/v1/health", secret="w" * 40).status_code, 401)
        self.assertEqual(self.client.get("/v1/health").status_code, 401)
        resp = self.call("GET", "/v1/health")
        self.assertEqual(resp.status_code, 200)

    def test_replayed_nonce_is_rejected(self):
        body = b""
        headers = sign_request(A1_SECRET, "A1", "GET", "/v1/health", body)
        self.assertEqual(self.client.get("/v1/health", headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/v1/health", headers=headers).status_code, 401)

    def test_old_timestamp_is_rejected(self):
        old = datetime.now(timezone.utc).timestamp() - 3600
        headers = sign_request(A1_SECRET, "A1", "GET", "/v1/health", b"", timestamp=old)
        self.assertEqual(self.client.get("/v1/health", headers=headers).status_code, 401)

    def test_tampered_body_is_rejected(self):
        body = json.dumps({"deviceId": "A1", "operations": [envelope()]}).encode()
        headers = sign_request(A1_SECRET, "A1", "POST", "/v1/devices/A1/operations", body)
        resp = self.client.post("/v1/devices/A1/operations", content=body.replace(b"12.50", b"99.99"),
                                headers=headers)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(self.store.operations.count_documents({}), 0)

    def test_signed_query_string_cannot_be_changed(self):
        headers = sign_request(A2_SECRET, "A2", "GET", "/v1/devices/A2/events?after=5", b"")
        resp = self.client.get("/v1/devices/A2/events?after=0", headers=headers)
        self.assertEqual(resp.status_code, 401)

    def test_device_cannot_act_as_another_device(self):
        resp = self.call("POST", "/v1/devices/A2/operations", {"deviceId": "A2", "operations": []})
        self.assertEqual(resp.status_code, 403)
        self.assert_signed(resp)
        resp = self.call("POST", "/v1/devices/A1/operations", {"deviceId": "A2", "operations": []})
        self.assertEqual(resp.status_code, 403)
        resp = self.call("GET", "/v1/devices/A2/events?after=0")
        self.assertEqual(resp.status_code, 403)

    def test_size_limits(self):
        resp = self.send([envelope(entity_id=f"e{i}") for i in range(6)])
        self.assertEqual(resp.status_code, 413)
        huge = envelope(payload={"blob": "x" * 300_000})
        resp = self.send([huge])
        self.assertEqual(resp.status_code, 413)
        self.assertEqual(self.store.operations.count_documents({}), 0)

    def test_malformed_body(self):
        resp = self.call("POST", "/v1/devices/A1/operations", raw=b"not json")
        self.assertEqual(resp.status_code, 400)
        self.assert_signed(resp)


class OperationTests(SyncApiTestCase):
    def test_accepts_and_stores_durably_before_ack(self):
        env = envelope()
        resp = self.send([env])
        self.assertEqual(resp.status_code, 200)
        self.assert_signed(resp)
        (ack,) = resp.json()["acks"]
        self.assertEqual(ack["status"], "ACCEPTED")
        self.assertEqual((ack["operationId"], ack["eventId"]), (env["operationId"], env["eventId"]))
        stored = self.store.operations.find_one({"_id": env["operationId"]})
        self.assertEqual(stored["cloudSequence"], ack["cloudSequence"])
        self.assertEqual(json.loads(stored["envelopeJson"]), env)

    def test_resending_is_idempotent(self):
        env = envelope()
        first = self.send([env]).json()["acks"][0]
        second = self.send([env]).json()["acks"][0]
        self.assertEqual(second["status"], "DUPLICATE")
        self.assertEqual(second["cloudSequence"], first["cloudSequence"])
        self.assertEqual(self.store.operations.count_documents({"void": False}), 1)

    def test_operation_id_reused_for_different_event_is_rejected(self):
        env = envelope()
        self.send([env])
        forged = dict(env, payload={"total": "0.00"})
        (ack,) = self.send([forged]).json()["acks"]
        self.assertEqual(ack["status"], "REJECTED")
        stored = self.store.operations.find_one({"_id": env["operationId"]})
        self.assertEqual(json.loads(stored["envelopeJson"]), env)  # never overwritten

    def test_same_entity_version_from_different_operation_is_a_conflict(self):
        self.send([envelope(entity_id="o1", version=3)])
        (ack,) = self.send([envelope(entity_id="o1", version=3)]).json()["acks"]
        self.assertEqual(ack["status"], "CONFLICT")
        self.assertIn("version 3", ack["reason"])
        self.assertEqual(self.store.operations.count_documents({"void": False}), 1)

    def test_invalid_or_spoofed_envelopes_are_rejected_individually(self):
        good = envelope(entity_id="ok")
        bad = envelope(entity_id="bad", entityVersion=0)
        spoofed = envelope(device="A2", entity_id="spoof")
        resp = self.send([good, bad, spoofed, "nonsense"])
        statuses = [a["status"] for a in resp.json()["acks"]]
        self.assertEqual(statuses, ["ACCEPTED", "REJECTED", "REJECTED", "REJECTED"])
        self.assertIn("sourceDeviceId", resp.json()["acks"][2]["reason"])
        self.assertEqual(self.store.operations.count_documents({"void": False}), 1)

    def test_database_failure_returns_signed_503_and_no_ack(self):
        with mock.patch.object(self.store, "store_operation", side_effect=AutoReconnect("down")):
            resp = self.send([envelope()])
        self.assertEqual(resp.status_code, 503)
        self.assert_signed(resp)
        self.assertNotIn("acks", resp.json())

    def test_concurrent_writers_get_unique_contiguous_sequences(self):
        envs = [envelope(entity_id=f"c{i}") for i in range(40)]
        results, errors = [], []

        def worker(chunk):
            try:
                for env in chunk:
                    results.append(self.store.store_operation(env))
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(envs[i::8],)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        seqs = sorted(seq for status, seq, _ in results)
        self.assertTrue(all(status == "ACCEPTED" for status, _, _ in results))
        self.assertEqual(seqs, list(range(1, 41)))


class EventFeedTests(SyncApiTestCase):
    def feed(self, device, after=0):
        resp = self.call("GET", f"/v1/devices/{device}/events?after={after}", device=device)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assert_signed(resp)
        data = resp.json()
        return data["events"], int(data["cursor"])

    def test_devices_receive_only_other_devices_events_in_order(self):
        a1 = [envelope(entity_id=f"a{i}") for i in range(3)]
        a2 = envelope(device="A2", entity_id="b0")
        self.send(a1[:2])
        self.send([a2], device="A2")
        self.send(a1[2:])

        events, cursor = self.feed("A2")
        self.assertEqual([e["operationId"] for e in events], [e["operationId"] for e in a1])
        self.assertEqual([e["cloudSequence"] for e in events], [1, 2, 4])
        self.assertEqual(cursor, 4)
        self.assertEqual({k: v for k, v in events[0].items() if k != "cloudSequence"}, a1[0])

        events, cursor = self.feed("A1")
        self.assertEqual([e["operationId"] for e in events], [a2["operationId"]])

        events, cursor2 = self.feed("A2", after=cursor)
        self.assertEqual((events, cursor2), ([], 4))

    def test_duplicate_and_conflict_leave_no_gap(self):
        env = envelope(entity_id="x", version=1)
        self.send([env])
        self.send([envelope(entity_id="x", version=1)])  # conflict -> void
        self.send([envelope(entity_id="y")])
        events, cursor = self.feed("A2")
        self.assertEqual(len(events), 2)
        self.assertEqual(cursor, self.store.counters.find_one()["value"])

    def test_recent_gap_holds_the_cursor_until_the_late_write_lands(self):
        self.send([envelope(entity_id="first")])            # seq 1
        late_seq = self.store._allocate_sequence()           # seq 2, still "committing"
        self.send([envelope(entity_id="third")])            # seq 3
        events, cursor = self.feed("A2")
        self.assertEqual((len(events), cursor), (1, 1))      # must not skip seq 2

        late = envelope(entity_id="late")
        doc_seq = late_seq
        self.store.operations.insert_one({
            "_id": late["operationId"], "cloudSequence": doc_seq, "void": False,
            "eventId": late["eventId"], "eventType": late["eventType"],
            "sourceDeviceId": "A1", "entityType": "order", "entityId": "late",
            "entityVersion": 1, "receivedAt": datetime.now(timezone.utc),
            "envelopeJson": json.dumps(late),
        })
        events, cursor = self.feed("A2", after=cursor)
        self.assertEqual([e["entityId"] for e in events], ["late", "third"])
        self.assertEqual(cursor, 3)

    def test_abandoned_gap_is_skipped_after_the_wait(self):
        self.send([envelope(entity_id="first")])
        self.store._allocate_sequence()                      # never written
        self.send([envelope(entity_id="third")])
        self.store.operations.update_many(
            {}, {"$set": {"receivedAt": datetime.now(timezone.utc) - timedelta(seconds=600)}})
        events, cursor = self.feed("A2")
        self.assertEqual([e["entityId"] for e in events], ["first", "third"])
        self.assertEqual(cursor, 3)

    def test_invalid_cursor(self):
        resp = self.call("GET", "/v1/devices/A2/events?after=-1", device="A2")
        self.assertEqual(resp.status_code, 400)
        resp = self.call("GET", "/v1/devices/A2/events?after=abc", device="A2")
        self.assertEqual(resp.status_code, 400)


class ConfigTests(unittest.TestCase):
    def test_secrets_come_from_environment_and_are_validated(self):
        env = {"MONGO_URI": "mongodb://x", "SYNC_DEVICES": "A1,A2",
               "DEVICE_SECRET_A1": "s" * 40, "DEVICE_SECRET_A2": "t" * 40}
        with mock.patch.dict(os.environ, env, clear=True):
            s = Settings.from_env()
        self.assertEqual(s.device_secrets, {"A1": "s" * 40, "A2": "t" * 40})
        with mock.patch.dict(os.environ, dict(env, DEVICE_SECRET_A2="short"), clear=True):
            self.assertRaises(ValueError, Settings.from_env)
        with mock.patch.dict(os.environ, dict(env, SYNC_DEVICES="A1,__void__"), clear=True):
            self.assertRaises(ValueError, Settings.from_env)
        with mock.patch.dict(os.environ, {k: v for k, v in env.items() if k != "MONGO_URI"}, clear=True):
            self.assertRaises(ValueError, Settings.from_env)


# A real (tiny) PNG and JPEG header are enough: the API sniffs magic bytes.
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"jpeg-bytes" * 10


def sha(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


class MediaTests(SyncApiTestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.media = LocalMediaStore(self.tmp.name)
        super().setUp()
        # Rebuild the app with a media store (setUp built one without).
        self.client.__exit__(None, None, None)
        self.app = create_app(self.settings, self.store, media=self.media)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        super().tearDown()
        self.tmp.cleanup()

    def put(self, data, key=None, device="A1", path_device=None):
        key = key or sha(data)
        return self.call("PUT", f"/v1/devices/{path_device or device}/media/{key}", device=device, raw=data)

    def test_upload_then_other_device_downloads_identical_signed_bytes(self):
        resp = self.put(PNG)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["status"], "STORED")
        self.assert_signed(resp)
        got = self.call("GET", f"/v1/devices/A2/media/{sha(PNG)}", device="A2")
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.content, PNG)
        self.assertEqual(got.headers["content-type"], "image/png")
        self.assert_signed(got)

    def test_reupload_is_idempotent_and_never_overwrites(self):
        self.assertEqual(self.put(JPEG).json()["status"], "STORED")
        self.assertEqual(self.put(JPEG).json()["status"], "EXISTS")
        self.assertEqual(self.media.get(sha(JPEG))[0], JPEG)

    def test_body_must_match_its_key(self):
        resp = self.put(PNG, key=sha(JPEG))
        self.assertEqual(resp.status_code, 400)
        self.assertIsNone(self.media.get(sha(JPEG)))

    def test_non_images_and_bad_keys_are_rejected(self):
        script = b"<script>alert(1)</script>"
        self.assertEqual(self.put(script).status_code, 415)
        self.assertEqual(self.put(PNG, key="../../etc/passwd").status_code, 404)
        self.assertEqual(self.put(PNG, key=sha(PNG).upper()).status_code, 400)

    def test_unsigned_or_foreign_path_requests_are_refused(self):
        self.assertEqual(self.client.get(f"/v1/devices/A1/media/{sha(PNG)}").status_code, 401)
        self.assertEqual(self.put(PNG, device="A2", path_device="A1").status_code, 403)

    def test_missing_image_is_a_signed_404(self):
        resp = self.call("GET", f"/v1/devices/A1/media/{sha(PNG)}")
        self.assertEqual(resp.status_code, 404)
        self.assert_signed(resp)

    def test_size_limit_applies_to_images(self):
        big = PNG + b"\x00" * (self.settings.max_media_bytes + 1)
        self.assertEqual(self.put(big).status_code, 413)

    def test_media_not_configured_is_503(self):
        self.client.__exit__(None, None, None)
        self.client = TestClient(create_app(self.settings, self.store))
        self.client.__enter__()
        self.assertEqual(self.put(PNG).status_code, 503)


class BlobMediaStoreTests(unittest.TestCase):
    """BlobMediaStore against a fake Blob service + managed-identity endpoint."""

    def setUp(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        blobs, calls = {}, []
        self.blobs, self.calls = blobs, calls

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status, body=b"", ctype="application/octet-stream"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                calls.append(("GET", self.path, dict(self.headers)))
                if self.path.startswith("/identity"):
                    if self.headers.get("X-IDENTITY-HEADER") != "id-secret":
                        return self._reply(401)
                    token = json.dumps({"access_token": "tok", "expires_on": "9999999999"}).encode()
                    return self._reply(200, token, "application/json")
                if self.headers.get("Authorization") != "Bearer tok":
                    return self._reply(403)
                if self.path not in blobs:
                    return self._reply(404)
                data, ctype = blobs[self.path]
                return self._reply(200, data, ctype)

            def do_PUT(self):
                calls.append(("PUT", self.path, dict(self.headers)))
                if self.headers.get("Authorization") != "Bearer tok":
                    return self._reply(403)
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.headers.get("If-None-Match") == "*" and self.path in blobs:
                    return self._reply(409)
                blobs[self.path] = (body, self.headers["Content-Type"])
                return self._reply(201)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.env = mock.patch.dict(os.environ, {"IDENTITY_ENDPOINT": f"{base}/identity",
                                                "IDENTITY_HEADER": "id-secret"})
        self.env.start()
        self.store = BlobMediaStore(base, "menu-media", client_id="client-123")

    def tearDown(self):
        self.env.stop()
        self.server.shutdown()
        self.server.server_close()

    def test_put_get_and_no_overwrite_with_managed_identity_token(self):
        key = sha(PNG)
        self.assertTrue(self.store.put_if_absent(key, PNG, "image/png"))
        self.assertFalse(self.store.put_if_absent(key, PNG, "image/png"))
        self.assertEqual(self.store.get(key), (PNG, "image/png"))
        self.assertIsNone(self.store.get(sha(JPEG)))
        identity_calls = [c for c in self.calls if c[1].startswith("/identity")]
        self.assertEqual(len(identity_calls), 1, "token must be cached")
        self.assertIn("client_id=client-123", identity_calls[0][1])
        self.assertIn("resource=https%3A%2F%2Fstorage.azure.com%2F", identity_calls[0][1])
        put = next(c for c in self.calls if c[0] == "PUT")
        headers = {k.lower(): v for k, v in put[2].items()}  # HTTP headers are case-insensitive
        self.assertEqual(put[1], f"/menu-media/{key}")
        self.assertEqual(headers["x-ms-blob-type"], "BlockBlob")
        self.assertEqual(headers["if-none-match"], "*")
        self.assertIn("x-ms-version", headers)
        self.assertIn("x-ms-date", headers)


if __name__ == "__main__":
    unittest.main()
