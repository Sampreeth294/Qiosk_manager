"""
End-to-end A1 <-> local Sync API stand-in <-> A2 tests.

Runs two separate Django configurations with separate MongoDB databases:
- A1 (SERVER) in the Django test database
- A2 (CLIENT) in an isolated Django WSGI server + worker subprocesses backed
  by its own MongoDB database (qiosk_a2_test_e2e_<random>)
talking ONLY through the real `azure/sync-api` service running locally as a
local stand-in for Azure (never real Azure).
"""
import http.cookiejar
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import skipUnless

from bson import ObjectId
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from pymongo import MongoClient

from core.models import MenuCategory, MenuItem, Order, Restaurant
from sync.models import Device, InboundEvent, SyncOperation, SyncState
from sync.transport import AzureSyncTransport
from sync.worker import SyncWorker

from .test_sync import SECRET, SYNC_SETTINGS, BaseSyncTest, free_port

S = SyncOperation.Status
REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
SERVICE_DIR = REPO_ROOT / "azure" / "sync-api"
SERVICE_PYTHON = SERVICE_DIR / ".venv" / "bin" / "python"
A2_SECRET = "a2-e2e-secret-" + "k" * 30


class _HttpSession:
    """Minimal cookie+CSRF HTTP client for talking to the live A2 server."""

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))

    def _csrf(self):
        try:
            self.opener.open(self.base_url + "/api/auth/me/", timeout=5).read()
        except urllib.error.HTTPError as exc:
            exc.read()
        for cookie in self.cj:
            if cookie.name == "csrftoken":
                return cookie.value
        raise RuntimeError("No csrftoken cookie received from A2")

    def request(self, method, path, payload=None):
        headers = {"Accept": "application/json"}
        data = None
        if method in ("POST", "PATCH", "PUT", "DELETE"):
            headers["X-CSRFToken"] = self._csrf()
            headers["Referer"] = self.base_url + "/"
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=10) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, json.loads(raw) if raw else None


@skipUnless(SERVICE_PYTHON.exists(), "azure/sync-api/.venv not installed")
@override_settings(**SYNC_SETTINGS)
class A2ClientEndToEndTests(BaseSyncTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cloud_db_name = f"qiosk_cloud_test_e2e_{secrets.token_hex(4)}"
        cls.a2_db_name = f"qiosk_a2_test_e2e_{secrets.token_hex(4)}"
        cls.standin_port = free_port()
        cls.standin_url = f"http://127.0.0.1:{cls.standin_port}"
        cls.a2_port = free_port()
        cls.a2_url = f"http://127.0.0.1:{cls.a2_port}"

        cls.standin_proc = None
        cls.a2_proc = None

        cls.a2_env = {
            **os.environ,
            "DJANGO_DEBUG": "True",
            "MONGO_URI": settings.MONGO_URI,
            "MONGO_DB_NAME": cls.a2_db_name,
            "QIOSK_DEVICE_ROLE": "CLIENT",
            "SYNC_DEVICE_ID": "A2",
            "SYNC_DEVICE_NAME": "Qiosk Client Device",
            "SYNC_DEVICE_SECRET": A2_SECRET,
            "SYNC_INBOUND_ENABLED": "true",
            "SYNC_REQUIRE_HTTPS": "False",
            "SYNC_BACKOFF_BASE_SECONDS": "0",
            "AZURE_SYNC_API_URL": cls.standin_url,
            "DJANGO_ALLOWED_HOSTS": "localhost,127.0.0.1",
            "CSRF_TRUSTED_ORIGINS": cls.a2_url,
        }

        cls._start_standin()
        cls._run_a2_manage("migrate", "--noinput")
        cls._run_a2_manage("register_device")
        cls._run_a2_manage("register_peer", "--device-id", "A1", "--role", "SERVER")
        cls._run_a2_python(
            "from django.contrib.auth import get_user_model; "
            "U = get_user_model(); "
            "U.objects.filter(username='a2admin').exists() or "
            "U.objects.create_superuser('a2admin', 'a2@example.com', 'a2-pass-12345')"
        )
        cls._start_a2_server()

    @classmethod
    def tearDownClass(cls):
        cls._stop_a2_server()
        cls._stop_standin()
        client = MongoClient(settings.MONGO_URI)
        try:
            assert cls.cloud_db_name.startswith("qiosk_cloud_test_e2e_")
            assert cls.a2_db_name.startswith("qiosk_a2_test_e2e_")
            client.drop_database(cls.cloud_db_name)
            client.drop_database(cls.a2_db_name)
        finally:
            client.close()
        super().tearDownClass()

    @classmethod
    def _start_standin(cls):
        env = {
            "PATH": os.environ.get("PATH", ""),
            "MONGO_URI": settings.MONGO_URI,
            "MONGO_DB_NAME": cls.cloud_db_name,
            "SYNC_DEVICES": "A1,A2",
            "DEVICE_SECRET_A1": SECRET,
            "DEVICE_SECRET_A2": A2_SECRET,
            "GAP_WAIT_SECONDS": "120",
        }
        cls.standin_proc = subprocess.Popen(
            [
                str(SERVICE_PYTHON),
                "-m",
                "uvicorn",
                "app.main:app_from_env",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(cls.standin_port),
                "--log-level",
                "warning",
            ],
            cwd=SERVICE_DIR,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        cls._wait_http(cls.standin_url + "/healthz", cls.standin_proc, "local Sync API stand-in")

    @classmethod
    def _stop_standin(cls):
        if cls.standin_proc is None:
            return
        cls.standin_proc.terminate()
        try:
            cls.standin_proc.wait(10)
        except subprocess.TimeoutExpired:
            cls.standin_proc.kill()
        if cls.standin_proc.stderr:
            cls.standin_proc.stderr.close()
        cls.standin_proc = None

    @classmethod
    def _start_a2_server(cls):
        cls.a2_proc = subprocess.Popen(
            [
                sys.executable,
                "manage.py",
                "runserver",
                f"127.0.0.1:{cls.a2_port}",
                "--noreload",
            ],
            cwd=BACKEND_DIR,
            env=cls.a2_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        cls._wait_http(cls.a2_url + "/api/health/live/", cls.a2_proc, "A2 Django server")

    @classmethod
    def _stop_a2_server(cls):
        if cls.a2_proc is None:
            return
        cls.a2_proc.terminate()
        try:
            cls.a2_proc.wait(10)
        except subprocess.TimeoutExpired:
            cls.a2_proc.kill()
        if cls.a2_proc.stderr:
            cls.a2_proc.stderr.close()
        cls.a2_proc = None

    @staticmethod
    def _wait_http(url, proc, label):
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(url, timeout=1).read()
                return
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    err = proc.stderr.read().decode() if proc.poll() is not None and proc.stderr else ""
                    proc.kill()
                    raise RuntimeError(f"{label} did not start: {err}")
                time.sleep(0.2)

    @classmethod
    def _run_a2_manage(cls, *args):
        subprocess.run(
            [sys.executable, "manage.py", *args],
            cwd=BACKEND_DIR,
            env=cls.a2_env,
            check=True,
            capture_output=True,
            text=True,
        )

    @classmethod
    def _run_a2_python(cls, code, url_override=None):
        env = dict(cls.a2_env)
        if url_override is not None:
            env["AZURE_SYNC_API_URL"] = url_override
        script = (
            "import os, django; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); "
            "django.setup(); " + code
        )
        res = subprocess.run(
            [sys.executable, "-c", script],
            cwd=BACKEND_DIR,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return res.stdout.strip()

    def a1_worker(self):
        transport = AzureSyncTransport(
            base_url=self.standin_url, device_id="A1", secret=SECRET, timeout=5
        )
        return SyncWorker(transport=transport, worker_id="a1-e2e-worker")

    def a2_run_cycle(self, url_override=None):
        out = self._run_a2_python(
            "import json; from sync.worker import SyncWorker; "
            "print(json.dumps(SyncWorker(worker_id='a2-e2e-worker').run_cycle()))",
            url_override=url_override,
        )
        return json.loads(out.splitlines()[-1])

    def test_full_a1_a2_sync_lifecycle_and_scenarios(self):
        # Register A2 as peer on A1 (no secrets exchanged).
        call_command("register_peer", "--device-id", "A2", "--role", "CLIENT", stdout=StringIO())

        # Scenario 5 & 9: A1 queues its catalog snapshot, pushes to local stand-in;
        # A2 pulls A1's menu with exact same ObjectIds and zero echo loops.
        call_command("sync_snapshot", stdout=StringIO())
        a1_push = self.a1_worker().run_cycle()
        self.assertGreaterEqual(a1_push["synced"], 3)

        self.a2_run_cycle()
        a2_counts = json.loads(
            self._run_a2_python(
                "import json; from core.models import Restaurant, MenuCategory, MenuItem; "
                "from sync.models import SyncOperation; "
                "print(json.dumps({"
                "'rest_ids': [str(x) for x in Restaurant.objects.values_list('pk', flat=True)], "
                "'cat_ids': [str(x) for x in MenuCategory.objects.values_list('pk', flat=True)], "
                "'item_ids': [str(x) for x in MenuItem.objects.values_list('pk', flat=True)], "
                "'ops': SyncOperation.objects.count()}))"
            ).splitlines()[-1]
        )
        self.assertEqual(a2_counts["rest_ids"], [str(self.restaurant.pk)])
        self.assertEqual(a2_counts["cat_ids"], [str(self.category.pk)])
        self.assertEqual(a2_counts["item_ids"], [str(self.item.pk)])
        self.assertEqual(a2_counts["ops"], 0, "Inbound catalog apply on A2 must not echo outbound ops")

        # Scenario 1: A2 works while A1 is off (A1 makes no calls/sync).
        http = _HttpSession(self.a2_url)
        st, order1 = http.request(
            "POST",
            "/api/orders/create/",
            {
                "restaurant": str(self.restaurant.pk),
                "order_type": "TAKEAWAY",
                "items": [{"menu_item": str(self.item.pk), "quantity": 2}],
            },
        )
        self.assertEqual(st, 201, order1)
        self.assertEqual(order1["display_order_number"], "A2-01")
        self.assertEqual(order1["owner_device_id"], "A2")

        # Scenario 10: A2 blocks admin, menu editing, procurement & inventory admin.
        st_login, _ = http.request("POST", "/api/auth/login/", {"username": "a2admin", "password": "a2-pass-12345"})
        self.assertEqual(st_login, 200)
        for method, path, body in [
            ("POST", "/api/restaurants/create/", {"name": "Blocked", "address": "X"}),
            ("POST", "/api/menu-items/create/", {"category": str(self.category.pk), "name": "X", "price": "5.00"}),
            ("GET", f"/api/inventory/ingredients/?restaurant_id={self.restaurant.pk}", None),
            ("GET", f"/api/suppliers/?restaurant_id={self.restaurant.pk}", None),
            ("GET", f"/api/purchase-orders/?restaurant_id={self.restaurant.pk}", None),
            ("GET", f"/api/expenses/?restaurant_id={self.restaurant.pk}", None),
        ]:
            blocked_st, _ = http.request(method, path, body)
            self.assertEqual(blocked_st, 403, f"Expected 403 for {method} {path}")

        # Scenario 2: Take down the local Sync API stand-in; A2 still works, queues PENDING,
        # and keeps ops across a server restart.
        self._stop_standin()
        try:
            st2, order2 = http.request(
                "POST",
                "/api/orders/create/",
                {
                    "restaurant": str(self.restaurant.pk),
                    "order_type": "TAKEAWAY",
                    "items": [{"menu_item": str(self.item.pk), "quantity": 1}],
                },
            )
            self.assertEqual(st2, 201, order2)
            self.assertEqual(order2["display_order_number"], "A2-02")

            self.a2_run_cycle()
            self._stop_a2_server()
            self._start_a2_server()

            pending_after_restart = int(
                self._run_a2_python(
                    "from sync.models import SyncOperation; "
                    "print(SyncOperation.objects.filter(status='PENDING').count())"
                ).splitlines()[-1]
            )
            self.assertEqual(pending_after_restart, 2)
        finally:
            # Always bring the local stand-in back for remaining steps & cleanup.
            if self.standin_proc is None:
                self._start_standin()

        # Scenario 3: Stand-in is back; A2 syncs and marks SYNCED only after verified ACK.
        a2_push = self.a2_run_cycle()
        self.assertEqual(a2_push["synced"], 2)
        a2_states = json.loads(
            self._run_a2_python(
                "import json; from sync.models import SyncOperation; "
                "print(json.dumps(list(SyncOperation.objects.values_list('status', 'ack_payload'))))"
            ).splitlines()[-1]
        )
        self.assertTrue(all(st == "SYNCED" and ack["status"] == "ACCEPTED" for st, ack in a2_states))

        # Scenario 4 & 9: A1 pulls and applies A2's orders with same ObjectIds & no echo loops.
        a1_ops_before = SyncOperation.objects.count()
        with override_settings(SYNC_INBOUND_ENABLED=True):
            self.a1_worker().run_cycle()
        self.assertEqual(SyncOperation.objects.count(), a1_ops_before, "Inbound apply on A1 must not echo")
        self.assertEqual(Order.objects.get(pk=ObjectId(order1["id"])).display_order_number, "A2-01")
        self.assertEqual(Order.objects.get(pk=ObjectId(order2["id"])).display_order_number, "A2-02")

        # Scenario 6: Re-pulling/duplicate delivery creates no duplicate orders.
        with override_settings(SYNC_INBOUND_ENABLED=True):
            SyncState.objects.filter(key="default").update(inbound_cursor="0")
            self.a1_worker().run_cycle()
        self.assertEqual(Order.objects.count(), 2)

        # Scenario 7: Version gap waits (v2 before v1) and retries when v1 arrives.
        gap_order_oid = ObjectId()
        gap_item_oid = ObjectId()
        gap_uuid = str(uuid.uuid4())
        a2_transport = AzureSyncTransport(
            base_url=self.standin_url, device_id="A2", secret=A2_SECRET, timeout=5
        )
        base_payload = {
            "id": str(gap_order_oid),
            "order_number": gap_uuid,
            "display_order_number": "A2-03",
            "display_order_date": timezone.now().date().isoformat(),
            "restaurant_id": str(self.restaurant.pk),
            "order_type": "TAKEAWAY",
            "status": "PENDING",
            "payment_status": "PENDING",
            "table_number": "",
            "total_amount": "30.00",
            "items": [
                {
                    "id": str(gap_item_oid),
                    "order_id": str(gap_order_oid),
                    "menu_item_id": str(self.item.pk),
                    "item_name": self.item.name,
                    "unit_price": "30.00",
                    "quantity": 1,
                    "subtotal": "30.00",
                }
            ],
        }
        v2_env = {
            "eventId": str(uuid.uuid4()),
            "operationId": str(uuid.uuid4()),
            "eventType": "KITCHEN_STATUS_CHANGED",
            "sourceDeviceId": "A2",
            "entityType": "order",
            "entityId": str(gap_order_oid),
            "entityVersion": 2,
            "operationType": "UPDATE",
            "occurredAt": timezone.now().isoformat(),
            "schemaVersion": 1,
            "payload": {**base_payload, "status": "CONFIRMED"},
        }
        a2_transport.send_operations([v2_env])
        with override_settings(SYNC_INBOUND_ENABLED=True):
            self.a1_worker().run_cycle()
        v2_row = InboundEvent.objects.get(event_id=v2_env["eventId"])
        self.assertEqual(v2_row.status, InboundEvent.Status.RECEIVED)
        self.assertFalse(Order.objects.filter(pk=gap_order_oid).exists())

        v1_env = {
            "eventId": str(uuid.uuid4()),
            "operationId": str(uuid.uuid4()),
            "eventType": "ORDER_CREATED",
            "sourceDeviceId": "A2",
            "entityType": "order",
            "entityId": str(gap_order_oid),
            "entityVersion": 1,
            "operationType": "CREATE",
            "occurredAt": timezone.now().isoformat(),
            "schemaVersion": 1,
            "payload": base_payload,
        }
        a2_transport.send_operations([v1_env])
        with override_settings(SYNC_INBOUND_ENABLED=True):
            self.a1_worker().run_cycle()
        v2_row.refresh_from_db()
        self.assertEqual(v2_row.status, InboundEvent.Status.APPLIED)
        self.assertEqual(Order.objects.get(pk=gap_order_oid).status, "CONFIRMED")

        # Scenario 8: Backward status / payment_status becomes a visible CONFLICT.
        Order.objects.filter(pk=gap_order_oid).update(
            status=Order.OrderStatus.READY,
            payment_status=Order.PaymentStatus.PAID,
        )
        bad_env = {
            "eventId": str(uuid.uuid4()),
            "operationId": str(uuid.uuid4()),
            "eventType": "KITCHEN_STATUS_CHANGED",
            "sourceDeviceId": "A2",
            "entityType": "order",
            "entityId": str(gap_order_oid),
            "entityVersion": 3,
            "operationType": "UPDATE",
            "occurredAt": timezone.now().isoformat(),
            "schemaVersion": 1,
            "payload": {**base_payload, "status": "CONFIRMED", "payment_status": "PENDING"},
        }
        a2_transport.send_operations([bad_env])
        with override_settings(SYNC_INBOUND_ENABLED=True):
            self.a1_worker().run_cycle()
        bad_row = InboundEvent.objects.get(event_id=bad_env["eventId"])
        self.assertEqual(bad_row.status, InboundEvent.Status.CONFLICT)
        self.assertEqual(Order.objects.get(pk=gap_order_oid).status, "READY")
        self.assertEqual(Order.objects.get(pk=gap_order_oid).payment_status, "PAID")

    def test_a2_configuration_has_no_a1_address_or_direct_link(self):
        # Scenario 11: A2 compose & env files contain no A1 ports/hosts/secrets.
        compose_text = (REPO_ROOT / "a2" / "docker-compose.yml").read_text()
        env_text = (REPO_ROOT / "a2" / ".env.example").read_text()
        combined = compose_text + "\n" + env_text
        for forbidden in ("8090", "8091", "27018", "qiosk-a1", "host.docker.internal"):
            self.assertNotIn(forbidden, combined)
        self.assertIn("AZURE_SYNC_API_URL=", env_text)
        self.assertIn("QIOSK_DEVICE_ROLE=CLIENT", env_text)
