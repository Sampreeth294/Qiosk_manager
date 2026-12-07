"""
End-to-end: A1's real sync worker against the REAL Sync API code
(azure/sync-api), started as a separate uvicorn process on this laptop.

This proves A1 and the cloud service agree on the wire contract (signing,
acks, cursors). It is still a local run, NOT Azure: the service uses a
throw-away database qiosk_cloud_test_e2e_<random> on the local MongoDB,
dropped afterwards. Skipped if azure/sync-api/.venv is missing.
"""
import hashlib
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path
from unittest import skipUnless

from django.conf import settings
from django.test import override_settings
from django.utils import timezone
from pymongo import MongoClient

from sync.models import Device, InboundEvent, SyncOperation, SyncState
from sync.transport import AzureSyncTransport, NotFound
from sync.worker import SyncWorker

from .test_sync import SECRET, SYNC_SETTINGS, BaseSyncTest, free_port

S = SyncOperation.Status
SERVICE_DIR = Path(__file__).resolve().parents[3] / "azure" / "sync-api"
SERVICE_PYTHON = SERVICE_DIR / ".venv" / "bin" / "python"
A2_SECRET = "a2-e2e-secret-" + "q" * 30


@skipUnless(SERVICE_PYTHON.exists(), "azure/sync-api/.venv not installed")
@override_settings(**SYNC_SETTINGS)
class CloudServiceEndToEndTests(BaseSyncTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.db_name = f"qiosk_cloud_test_e2e_{secrets.token_hex(4)}"
        cls.media_dir = tempfile.mkdtemp(prefix="qiosk-cloud-media-")
        port = free_port()
        cls.url = f"http://127.0.0.1:{port}"
        env = {
            "PATH": os.environ.get("PATH", ""),
            "MONGO_URI": settings.MONGO_URI,
            "MONGO_DB_NAME": cls.db_name,
            "SYNC_DEVICES": "A1,A2",
            "DEVICE_SECRET_A1": SECRET,
            "DEVICE_SECRET_A2": A2_SECRET,
            "GAP_WAIT_SECONDS": "120",
            # Local stand-in for Blob Storage (same endpoints, a directory).
            "MEDIA_BACKEND": "local",
            "MEDIA_LOCAL_DIR": cls.media_dir,
        }
        cls.proc = subprocess.Popen(
            [str(SERVICE_PYTHON), "-m", "uvicorn", "app.main:app_from_env", "--factory",
             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=SERVICE_DIR, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(cls.url + "/healthz", timeout=1).read()
                break
            except OSError:
                if cls.proc.poll() is not None or time.monotonic() > deadline:
                    err = cls.proc.stderr.read().decode() if cls.proc.poll() is not None else ""
                    cls.proc.kill()
                    super().tearDownClass()
                    raise RuntimeError(f"Sync API did not start: {err}")
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.proc.stderr.close()
        assert cls.db_name.startswith("qiosk_cloud_test_e2e_")
        client = MongoClient(settings.MONGO_URI)
        client.drop_database(cls.db_name)
        client.close()
        shutil.rmtree(cls.media_dir, ignore_errors=True)
        super().tearDownClass()

    def cloud_db(self):
        client = MongoClient(settings.MONGO_URI)
        self.addCleanup(client.close)
        return client[self.db_name]

    def a1_worker(self):
        transport = AzureSyncTransport(base_url=self.url, device_id="A1", secret=SECRET, timeout=5)
        return SyncWorker(transport=transport, worker_id="e2e-worker")

    def a2(self):
        return AzureSyncTransport(base_url=self.url, device_id="A2", secret=A2_SECRET, timeout=5)

    def test_menu_image_travels_a1_to_a2_through_the_sync_api(self):
        png = b"\x89PNG\r\n\x1a\n" + secrets.token_bytes(256)
        digest = hashlib.sha256(png).hexdigest()
        a1 = self.a1_worker().transport
        self.assertEqual(a1.put_media(digest, png), "STORED")
        self.assertEqual(a1.put_media(digest, png), "EXISTS")
        self.assertEqual(self.a2().get_media(digest), png)
        with self.assertRaises(NotFound):
            self.a2().get_media(hashlib.sha256(b"never uploaded").hexdigest())

    def test_order_reaches_the_cloud_and_a2_only_through_the_sync_api(self):
        order = self.create_order()
        stats = self.a1_worker().run_cycle()
        self.assertEqual(stats["synced"], 1)

        op = SyncOperation.objects.get()
        self.assertEqual(op.status, S.SYNCED)
        self.assertEqual(op.ack_payload["status"], "ACCEPTED")
        stored = self.cloud_db().operations.find_one({"_id": str(op.operation_id)})
        self.assertIsNotNone(stored, "SYNCED but the cloud has no copy")
        self.assertEqual(stored["cloudSequence"], op.ack_payload["cloudSequence"])
        self.assertEqual(SyncState.load().azure_status, "CONNECTED")

        events, cursor = self.a2().fetch_events("0")
        mine = [e for e in events if e["operationId"] == str(op.operation_id)]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["entityId"], str(order["id"]))
        self.assertEqual(mine[0]["payload"]["order_number"], order["order_number"])

    def test_resend_after_lost_ack_is_synced_exactly_once(self):
        self.create_order()
        op = SyncOperation.objects.get()
        # The cloud stores it, but A1 never sees the answer (e.g. Wi-Fi drops).
        self.a1_worker().transport.send_operations([op.to_envelope()])
        self.assertEqual(SyncOperation.objects.get().status, S.PENDING)

        self.a1_worker().run_cycle()
        op.refresh_from_db()
        self.assertEqual(op.status, S.SYNCED)
        self.assertEqual(op.ack_payload["status"], "DUPLICATE")
        self.assertEqual(self.cloud_db().operations.count_documents({"_id": str(op.operation_id)}), 1)

    def test_wrong_device_secret_never_syncs(self):
        self.create_order()
        transport = AzureSyncTransport(base_url=self.url, device_id="A1", secret="w" * 40, timeout=5)
        SyncWorker(transport=transport, worker_id="bad").run_cycle()
        self.assertEqual(SyncOperation.objects.get().status, S.PENDING)
        self.assertEqual(SyncState.load().azure_status, "AUTH_FAILED")

    def test_a1_receives_a2_event_through_the_sync_api(self):
        Device.objects.create(device_id="A2", name="Client", role="CLIENT")
        env = {
            "eventId": str(uuid.uuid4()), "operationId": str(uuid.uuid4()),
            "eventType": "ORDER_CREATED", "sourceDeviceId": "A2", "entityType": "order",
            "entityId": f"a2-{uuid.uuid4().hex[:8]}", "entityVersion": 1, "operationType": "CREATE",
            "occurredAt": timezone.now().isoformat(), "schemaVersion": 1, "payload": {"x": 1},
        }
        acks = self.a2().send_operations([env])
        self.assertEqual(acks[env["operationId"]]["status"], "ACCEPTED")
        with override_settings(SYNC_INBOUND_ENABLED=True):
            worker = self.a1_worker()
            worker.run_cycle()
            worker.run_cycle()
        received = InboundEvent.objects.filter(event_id=env["eventId"])
        self.assertEqual(received.count(), 1)
        self.assertEqual(received.get().cloud_sequence, acks[env["operationId"]]["cloudSequence"])
