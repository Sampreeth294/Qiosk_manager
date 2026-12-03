"""
A1 synchronization tests.

"Azure" in these tests is the LOCAL mock Sync API (sync.mock_azure) running
on a real HTTP socket; outage scenarios use a closed port. No real Azure
resources are involved.
"""
import json
import socket
import threading
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import MenuCategory, MenuItem, Order, Restaurant, RestaurantMembership
from sync import signing
from sync.envelope import validate_envelope
from sync.inbound import receive_event
from sync.mock_azure import make_server
from sync.models import Device, InboundEvent, SyncAttempt, SyncOperation, SyncState
from sync.transport import AzureSyncTransport
from sync.worker import SyncWorker, recover_expired_leases, retry_operations

S = SyncOperation.Status
SECRET = "test-device-secret-" + "x" * 24


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class MockAzureMixin:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = make_server({"A1": SECRET, "A2": "a2-secret"})
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.azure_url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        store = self.server.store
        store.mode = "normal"
        store.operations.clear()
        store.events.clear()

    def worker(self, url=None, secret=SECRET, worker_id="test-worker"):
        transport = AzureSyncTransport(base_url=url or self.azure_url, device_id="A1", secret=secret, timeout=3)
        return SyncWorker(transport=transport, worker_id=worker_id)


SYNC_SETTINGS = dict(
    SYNC_DEVICE_ID="A1",
    SYNC_DEVICE_SECRET=SECRET,
    SYNC_REQUIRE_HTTPS=False,
    SYNC_BACKOFF_BASE_SECONDS=0,
    SYNC_MAX_RETRIES=3,
)


@override_settings(**SYNC_SETTINGS)
class BaseSyncTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser("root", "root@example.com", "pw-unused-123")
        cls.restaurant = Restaurant.objects.create(name="Canteen", address="Block A")
        cls.category = MenuCategory.objects.create(restaurant=cls.restaurant, name="Tiffin")
        cls.item = MenuItem.objects.create(category=cls.category, name="Idli", price=Decimal("30.00"))
        call_command("register_device", stdout=StringIO())
        # Fixture rows above generated events; start every test from a clean queue.
        SyncOperation.objects.all().delete()

    def create_order(self, qty=2):
        response = self.client.post(
            "/api/orders/create/",
            {
                "restaurant": self.restaurant.pk,
                "order_type": "TAKEAWAY",
                "items": [{"menu_item": self.item.pk, "quantity": qty}],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()


# --------------------------------------------------------------- capture

class EventCaptureTests(BaseSyncTest):
    def test_application_starts_and_liveness_reports_database(self):
        response = self.client.get("/api/health/live/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_database_connectivity_and_transactions(self):
        from sync.monitoring import database_status

        status = database_status()
        self.assertTrue(status["connected"])
        self.assertEqual(status["engine"], "mongodb")
        self.assertTrue(status["transactions"], "MongoDB must run as a replica set")

    def test_create_order_queues_order_created_with_items(self):
        order = self.create_order(qty=3)
        op = SyncOperation.objects.get(entity_type="order")
        self.assertEqual(op.event_type, "ORDER_CREATED")
        self.assertEqual(op.operation_type, "CREATE")
        self.assertEqual(op.status, S.PENDING)
        self.assertEqual(op.entity_id, str(order["id"]))
        self.assertEqual(op.entity_version, 1)
        self.assertEqual(op.device_id, "A1")
        self.assertEqual(op.payload["total_amount"], "90.00")
        self.assertEqual(len(op.payload["items"]), 1)
        self.assertEqual(op.payload["items"][0]["quantity"], 3)
        self.assertNotIn("receipt_token_hash", op.payload)
        self.assertEqual(validate_envelope(op.to_envelope()), [])

    def test_order_status_change_emits_semantic_events_with_versions(self):
        order = self.create_order()
        self.client.force_login(self.admin)
        for new_status in ["CONFIRMED", "PREPARING", "READY", "COMPLETED"]:
            r = self.client.patch(
                f"/api/orders/{order['id']}/status/",
                {"status": new_status},
                content_type="application/json",
            )
            self.assertEqual(r.status_code, 200, r.content)
        ops = list(SyncOperation.objects.filter(entity_type="order").order_by("id"))
        self.assertEqual(
            [o.event_type for o in ops],
            ["ORDER_CREATED", "KITCHEN_STATUS_CHANGED", "KITCHEN_STATUS_CHANGED",
             "KITCHEN_STATUS_CHANGED", "ORDER_COMPLETED"],
        )
        self.assertEqual([o.entity_version for o in ops], [1, 2, 3, 4, 5])
        self.assertEqual(ops[-1].payload["previous_status"], "READY")

    def test_menu_item_price_update_is_queued(self):
        self.client.force_login(self.admin)
        r = self.client.patch(
            f"/api/menu-items/{self.item.pk}/update/",
            {"price": "35.50"},
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        op = SyncOperation.objects.get(entity_type="menu_item")
        self.assertEqual(op.event_type, "MENU_ITEM_UPDATED")
        self.assertEqual(op.payload["price"], "35.50")

    def test_menu_item_delete_is_queued(self):
        extra = MenuItem.objects.create(category=self.category, name="Vada", price=Decimal("20"))
        extra_id = extra.pk
        extra.delete()
        events = list(
            SyncOperation.objects.filter(entity_type="menu_item", entity_id=str(extra_id))
            .order_by("id").values_list("event_type", flat=True)
        )
        self.assertEqual(events, ["MENU_ITEM_CREATED", "MENU_ITEM_DELETED"])

    def test_business_write_rolls_back_when_event_cannot_be_recorded(self):
        self.client.raise_request_exception = False
        with mock.patch("sync.signals.record_event", side_effect=RuntimeError("disk full")):
            response = self.client.post(
                "/api/orders/create/",
                {"restaurant": self.restaurant.pk, "order_type": "TAKEAWAY",
                 "items": [{"menu_item": self.item.pk, "quantity": 1}]},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 500)
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(SyncOperation.objects.count(), 0)

    def test_users_and_passwords_are_not_synced(self):
        get_user_model().objects.create_user("staff1", password="pw-unused-456")
        self.assertFalse(SyncOperation.objects.exists())

    def test_mongo_mirror_is_deferred_until_commit(self):
        from django.db import transaction

        from core import mongodb

        with mock.patch.object(mongodb, "get_collection") as get_collection:
            try:
                with transaction.atomic():
                    mongodb.mongo_upsert_restaurant({"id": 999, "name": "x"})
                    raise RuntimeError("rollback")
            except RuntimeError:
                pass
            get_collection.assert_not_called()

    def test_snapshot_command_queues_existing_records(self):
        call_command("sync_snapshot", stdout=StringIO())
        types = set(SyncOperation.objects.values_list("event_type", flat=True))
        self.assertTrue({"RESTAURANT_SNAPSHOT", "MENU_CATEGORY_SNAPSHOT", "MENU_ITEM_SNAPSHOT"} <= types)


# ------------------------------------------------------------ validation

class EnvelopeAndSigningTests(TestCase):
    def envelope(self, **over):
        env = {
            "eventId": str(uuid.uuid4()), "operationId": str(uuid.uuid4()),
            "eventType": "ORDER_CREATED", "sourceDeviceId": "A2", "entityType": "order",
            "entityId": "7", "entityVersion": 1, "operationType": "CREATE",
            "occurredAt": timezone.now().isoformat(), "schemaVersion": 1, "payload": {"id": 7},
        }
        env.update(over)
        return env

    def test_valid_envelope(self):
        self.assertEqual(validate_envelope(self.envelope()), [])

    def test_invalid_envelopes_are_rejected(self):
        bad = [
            self.envelope(eventId="not-a-uuid"),
            self.envelope(eventType="order created"),
            self.envelope(entityVersion=0),
            self.envelope(entityVersion=True),
            self.envelope(operationType="DROP"),
            self.envelope(schemaVersion=99),
            self.envelope(occurredAt="2026-01-01T00:00:00"),  # no timezone
            self.envelope(payload=[1, 2]),
            "not an object",
        ]
        for env in bad:
            self.assertNotEqual(validate_envelope(env), [], env)
        env = self.envelope()
        del env["payload"]
        self.assertIn("missing field: payload", validate_envelope(env))

    def test_request_signature_detects_tampering_skew_and_wrong_secret(self):
        body = b'{"a":1}'
        headers = signing.sign_request("s3cret", "A1", "POST", "/v1/x", body)
        self.assertTrue(signing.verify_request("s3cret", "POST", "/v1/x", body, headers))
        self.assertFalse(signing.verify_request("s3cret", "POST", "/v1/x", b'{"a":2}', headers))
        self.assertFalse(signing.verify_request("other", "POST", "/v1/x", body, headers))
        self.assertFalse(signing.verify_request("s3cret", "POST", "/v1/y", body, headers))
        old = signing.sign_request("s3cret", "A1", "POST", "/v1/x", body, timestamp=1)
        self.assertFalse(signing.verify_request("s3cret", "POST", "/v1/x", body, old))

    def test_response_signature_bound_to_request_nonce(self):
        sig = signing.sign_response("s3cret", 200, "nonce-1", b"{}")
        self.assertTrue(signing.verify_response("s3cret", 200, "nonce-1", b"{}", sig))
        self.assertFalse(signing.verify_response("s3cret", 200, "nonce-2", b"{}", sig))
        self.assertFalse(signing.verify_response("s3cret", 200, "nonce-1", b"{}", None))


# --------------------------------------------------------------- worker

class WorkerTests(MockAzureMixin, BaseSyncTest):
    def test_ack_marks_operations_synced_and_azure_stores_them(self):
        self.create_order()
        stats = self.worker().run_cycle()
        self.assertEqual(stats["synced"], 1)
        op = SyncOperation.objects.get()
        self.assertEqual(op.status, S.SYNCED)
        self.assertIsNotNone(op.acknowledged_at)
        self.assertEqual(op.ack_payload["status"], "ACCEPTED")
        self.assertIn(str(op.operation_id), self.server.store.operations)
        self.assertEqual(SyncState.load().azure_status, "CONNECTED")
        self.assertIsNotNone(Device.objects.get(device_id="A1").last_sync_at)

    def test_azure_unavailable_keeps_operations_pending_and_app_keeps_working(self):
        dead = f"http://127.0.0.1:{free_port()}"
        self.create_order()
        worker = self.worker(url=dead)
        worker.run_cycle()
        self.create_order()  # local operation still works while "offline"
        op_statuses = list(SyncOperation.objects.values_list("status", "retry_count"))
        self.assertEqual(op_statuses, [(S.PENDING, 0), (S.PENDING, 0)])
        self.assertEqual(SyncState.load().azure_status, "DISCONNECTED")
        self.assertIn("unreachable", SyncState.load().last_error)

    def test_sync_resumes_when_connectivity_returns(self):
        self.create_order()
        self.create_order()
        worker = self.worker(url=f"http://127.0.0.1:{free_port()}")
        worker.run_cycle()
        self.assertEqual(SyncOperation.objects.filter(status=S.PENDING).count(), 2)
        # "Internet restored": same worker, reachable endpoint, probe due.
        worker.transport.base_url = self.azure_url
        worker.next_probe_at = 0
        worker.run_cycle()
        self.assertEqual(SyncOperation.objects.filter(status=S.SYNCED).count(), 2)

    def test_offline_probe_wait_is_capped_so_reconnect_is_prompt(self):
        # A long outage must not push the next health probe out to
        # SYNC_BACKOFF_MAX_SECONDS (900 s): the device should notice the
        # network is back within SYNC_OFFLINE_PROBE_MAX_SECONDS.
        with override_settings(SYNC_BACKOFF_BASE_SECONDS=5, SYNC_OFFLINE_PROBE_MAX_SECONDS=30):
            worker = self.worker(url=f"http://127.0.0.1:{free_port()}")
            for _ in range(10):
                worker.next_probe_at = 0
                worker.run_cycle()
            wait = worker.next_probe_at - time.monotonic()
        self.assertEqual(worker.offline_attempts, 10)
        self.assertLessEqual(wait, 30 * 1.2 + 1)
        self.assertGreater(wait, 0)

    def test_failed_pull_marks_azure_disconnected_when_queue_is_empty(self):
        # Nothing to send: the pull is the only Azure call, so its failure
        # must show on the monitor instead of a stale CONNECTED.
        with override_settings(SYNC_INBOUND_ENABLED=True):
            worker = self.worker()
            worker.run_cycle()
            self.assertEqual(SyncState.load().azure_status, "CONNECTED")
            worker.transport.base_url = f"http://127.0.0.1:{free_port()}"
            worker.run_cycle()
        state = SyncState.load()
        self.assertEqual(state.azure_status, "DISCONNECTED")
        self.assertFalse(worker.azure_connected)
        self.assertIn("unreachable", state.last_error)

    def test_successful_pull_refreshes_last_azure_success(self):
        with override_settings(SYNC_INBOUND_ENABLED=True):
            worker = self.worker()
            worker.run_cycle()
            before = SyncState.load().last_azure_success_at
            worker.run_cycle()
        after = SyncState.load().last_azure_success_at
        self.assertIsNotNone(before)
        self.assertGreater(after, before)

    def test_interrupted_upload_is_recovered_after_restart(self):
        self.create_order()
        op = SyncOperation.objects.get()
        # Simulate a crash mid-upload: claimed, lease expired, never acked.
        SyncOperation.objects.filter(pk=op.pk).update(
            status=S.PROCESSING, locked_by="dead-worker",
            lease_expires_at=timezone.now() - timedelta(seconds=1),
        )
        self.assertEqual(recover_expired_leases(), 1)
        self.assertEqual(self.worker().run_cycle()["synced"], 1)

    def test_duplicate_send_is_idempotent(self):
        self.create_order()
        op = SyncOperation.objects.get()
        env = op.to_envelope()
        transport = self.worker().transport
        first = transport.send_operations([env])
        second = transport.send_operations([env])  # e.g. ACK lost, resent
        self.assertEqual(first[env["operationId"]]["status"], "ACCEPTED")
        self.assertEqual(second[env["operationId"]]["status"], "DUPLICATE")
        self.assertEqual(len(self.server.store.events), 1)

    def test_lost_ack_then_resend_results_in_synced_once(self):
        self.create_order()
        self.server.store.mode = "drop_acks"
        self.worker().run_cycle()
        op = SyncOperation.objects.get()
        self.assertEqual(op.status, S.PENDING)
        self.assertEqual(op.retry_count, 1)
        self.server.store.mode = "normal"
        SyncOperation.objects.update(next_attempt_at=None)
        self.worker().run_cycle()
        op.refresh_from_db()
        self.assertEqual(op.status, S.SYNCED)
        self.assertEqual(op.ack_payload["status"], "DUPLICATE")
        self.assertEqual(len(self.server.store.events), 1)

    def test_invalid_ack_signature_never_marks_synced(self):
        self.create_order()
        worker = self.worker()
        worker.azure_connected = True  # skip health probe (also signed)
        self.server.store.mode = "bad_signature"
        worker.run_cycle()
        op = SyncOperation.objects.get()
        self.assertNotEqual(op.status, S.SYNCED)
        self.assertEqual(op.attempts.first().outcome, SyncAttempt.Outcome.BAD_ACK)

    def test_retry_with_backoff_then_failed_then_manual_retry(self):
        self.create_order()
        worker = self.worker()
        worker.azure_connected = True
        self.server.store.mode = "error500"
        with override_settings(SYNC_BACKOFF_BASE_SECONDS=60):
            worker.run_cycle()
        op = SyncOperation.objects.get()
        self.assertEqual((op.status, op.retry_count), (S.PENDING, 1))
        self.assertGreater(op.next_attempt_at, timezone.now() + timedelta(seconds=40))
        # Not due yet -> not resent.
        self.assertEqual(worker.run_cycle()["sent"], 0)
        for _ in range(2):
            SyncOperation.objects.update(next_attempt_at=None)
            worker.run_cycle()
        op.refresh_from_db()
        self.assertEqual((op.status, op.retry_count), (S.FAILED, 3))
        self.assertEqual(op.attempts.filter(outcome="RETRY", http_status=500).count(), 3)
        # Manual retry after Azure recovers.
        self.server.store.mode = "normal"
        self.assertEqual(retry_operations(SyncOperation.objects.all()), 1)
        worker.run_cycle()
        op.refresh_from_db()
        self.assertEqual(op.status, S.SYNCED)

    def test_rejected_and_conflict_acks(self):
        self.create_order()
        self.server.store.mode = "reject"
        self.worker().run_cycle()
        self.assertEqual(SyncOperation.objects.get().status, S.FAILED)
        retry_operations(SyncOperation.objects.all())
        self.server.store.mode = "conflict"
        self.worker().run_cycle()
        self.assertEqual(SyncOperation.objects.get().status, S.CONFLICT)

    def test_failed_operation_blocks_later_versions_of_same_entity(self):
        order = self.create_order()
        self.server.store.mode = "reject"
        self.worker().run_cycle()
        self.server.store.mode = "normal"
        self.client.force_login(self.admin)
        self.client.patch(f"/api/orders/{order['id']}/status/", {"status": "CONFIRMED"},
                          content_type="application/json")
        self.worker().run_cycle()
        statuses = list(SyncOperation.objects.order_by("id").values_list("entity_version", "status"))
        self.assertEqual(statuses, [(1, S.FAILED), (2, S.PENDING)])  # v2 waits for v1

    def test_two_workers_never_claim_the_same_operation(self):
        for _ in range(4):
            self.create_order()
        a = self.worker(worker_id="a").claim(10)
        b = self.worker(worker_id="b").claim(10)
        self.assertEqual(len(a), 4)
        self.assertEqual(b, [])

    def test_device_authentication_failure(self):
        self.create_order()
        self.worker(secret="wrong-secret").run_cycle()
        self.assertEqual(SyncOperation.objects.get().status, S.PENDING)
        self.assertEqual(SyncState.load().azure_status, "AUTH_FAILED")
        self.assertEqual(Device.objects.get(device_id="A1").connection_status, "AUTH_FAILED")

    def test_not_configured_keeps_everything_local(self):
        self.create_order()
        SyncWorker(transport=AzureSyncTransport(base_url="", secret="")).run_cycle()
        self.assertEqual(SyncOperation.objects.get().status, S.PENDING)
        self.assertEqual(SyncState.load().azure_status, "NOT_CONFIGURED")

    def test_https_required_outside_tests(self):
        with override_settings(SYNC_REQUIRE_HTTPS=True):
            self.create_order()
            self.worker().run_cycle()
        self.assertEqual(SyncOperation.objects.get().status, S.PENDING)
        self.assertIn("https", SyncState.load().last_error)


# --------------------------------------------------------------- inbound

class InboundTests(MockAzureMixin, BaseSyncTest):
    def a2_envelope(self, **over):
        env = {
            "eventId": str(uuid.uuid4()), "operationId": str(uuid.uuid4()),
            "eventType": "ORDER_CREATED", "sourceDeviceId": "A2", "entityType": "order",
            "entityId": "a2-1", "entityVersion": 1, "operationType": "CREATE",
            "occurredAt": timezone.now().isoformat(), "schemaVersion": 1, "payload": {"x": 1},
        }
        env.update(over)
        return env

    def test_inbound_validation_dedup_and_device_checks(self):
        env = self.a2_envelope(eventType="UNREGISTERED_EVENT")
        self.assertEqual(receive_event(env)[1], "UNKNOWN_DEVICE")
        Device.objects.create(device_id="A2", name="Client", role="CLIENT")
        self.assertEqual(receive_event(env)[1], "STORED")
        self.assertEqual(receive_event(env)[1], "DUPLICATE")
        self.assertEqual(receive_event(self.a2_envelope(sourceDeviceId="A1"))[1], "OWN_EVENT")
        self.assertEqual(receive_event(self.a2_envelope(entityVersion=-1))[1], "INVALID")
        self.assertEqual(InboundEvent.objects.get().status, "RECEIVED")

    def test_failing_handler_rolls_back_and_is_recorded_rejected(self):
        from sync import inbound

        Device.objects.update_or_create(device_id="A2", defaults={"name": "Client", "role": "CLIENT"})

        def broken(event):
            MenuCategory.objects.create(restaurant=self.restaurant, name="Half-applied")
            raise RuntimeError("handler failed")

        env = self.a2_envelope(eventType="TEST_BROKEN_EVENT")
        with mock.patch.dict(inbound._HANDLERS, {"TEST_BROKEN_EVENT": broken}):
            event, outcome = receive_event(env)
        self.assertEqual(outcome, "REJECTED")
        # The handler's business write was rolled back...
        self.assertFalse(MenuCategory.objects.filter(name="Half-applied").exists())
        # ...but the event is kept, visibly, with the reason (never dropped).
        stored = InboundEvent.objects.get(event_id=env["eventId"])
        self.assertEqual(stored.status, InboundEvent.Status.REJECTED)
        self.assertIn("RuntimeError: handler failed", stored.error)
        self.assertEqual(receive_event(env)[1], "DUPLICATE")

    def test_business_constraint_error_is_not_mistaken_for_a_duplicate(self):
        from django.db import IntegrityError

        from sync import inbound

        Device.objects.update_or_create(device_id="A2", defaults={"name": "Client", "role": "CLIENT"})

        def violates(event):
            raise IntegrityError("E11000 duplicate key error collection: core_order")

        env = self.a2_envelope(eventType="TEST_CONSTRAINT_EVENT")
        with mock.patch.dict(inbound._HANDLERS, {"TEST_CONSTRAINT_EVENT": violates}):
            _, outcome = receive_event(env)
        self.assertEqual(outcome, "REJECTED")
        self.assertEqual(InboundEvent.objects.get(event_id=env["eventId"]).status, "REJECTED")

    def test_transient_database_error_is_retried_not_rejected(self):
        from pymongo.errors import AutoReconnect

        from sync import inbound

        Device.objects.update_or_create(device_id="A2", defaults={"name": "Client", "role": "CLIENT"})

        def flaky(event):
            raise AutoReconnect("connection lost")

        env = self.a2_envelope(eventType="TEST_FLAKY_EVENT")
        with mock.patch.dict(inbound._HANDLERS, {"TEST_FLAKY_EVENT": flaky}):
            with self.assertRaises(AutoReconnect):
                receive_event(env)
        # Nothing recorded: the cursor is not advanced, so it is fetched again.
        self.assertFalse(InboundEvent.objects.filter(event_id=env["eventId"]).exists())

    def test_one_bad_event_does_not_block_the_inbound_feed(self):
        from sync import inbound

        Device.objects.update_or_create(device_id="A2", defaults={"name": "Client", "role": "CLIENT"})
        a2 = AzureSyncTransport(base_url=self.azure_url, device_id="A2", secret="a2-secret")
        bad = self.a2_envelope(eventType="TEST_POISON_EVENT", entityId="p-1")
        good = self.a2_envelope(entityId="g-1")
        a2.send_operations([bad, good])

        def poison(event):
            raise KeyError("name")

        with mock.patch.dict(inbound._HANDLERS, {"TEST_POISON_EVENT": poison}):
            with override_settings(SYNC_INBOUND_ENABLED=True):
                worker = self.worker()
                worker.run_cycle()
        statuses = dict(InboundEvent.objects.values_list("event_id", "status"))
        self.assertEqual(statuses[uuid.UUID(bad["eventId"])], "REJECTED")
        self.assertIn(uuid.UUID(good["eventId"]), statuses)
        self.assertEqual(SyncState.load().inbound_cursor, "2")

    def test_worker_pulls_events_published_by_other_device_through_azure(self):
        Device.objects.create(device_id="A2", name="Client", role="CLIENT")
        a2 = AzureSyncTransport(base_url=self.azure_url, device_id="A2", secret="a2-secret")
        a2.send_operations([self.a2_envelope()])
        with override_settings(SYNC_INBOUND_ENABLED=True):
            worker = self.worker()
            worker.run_cycle()
            worker.run_cycle()  # cursor prevents re-fetching
        self.assertEqual(InboundEvent.objects.count(), 1)
        self.assertEqual(SyncState.load().inbound_cursor, "1")


# ------------------------------------------------------------ monitoring

class MonitoringApiTests(BaseSyncTest):
    def test_requires_server_admin(self):
        self.assertIn(self.client.get("/api/system/status/").status_code, (401, 403))
        staff = get_user_model().objects.create_user("cashier", password="pw-unused-789")
        RestaurantMembership.objects.create(user=staff, restaurant=self.restaurant, role="STAFF", is_active=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get("/api/system/status/").status_code, 403)

    def test_status_reports_real_values(self):
        self.create_order()
        self.client.force_login(self.admin)
        data = self.client.get("/api/system/status/").json()
        self.assertTrue(data["database"]["connected"])
        self.assertEqual(data["sync"]["pending"], 1)
        self.assertEqual(data["device"]["device_id"], "A1")
        self.assertEqual(data["device"]["role"], "SERVER")
        self.assertTrue(data["device"]["secret_matches_registration"])
        self.assertGreaterEqual(data["system"]["memory_total_mb"], 1)
        self.assertIn("LOCAL SERVER ONLINE", data["states"])
        self.assertIn("SYNCHRONIZATION PENDING", data["states"])
        self.assertIn("SYNC WORKER NOT RUNNING", data["states"])

    def test_manual_retry_endpoint(self):
        self.create_order()
        SyncOperation.objects.update(status=S.FAILED)
        self.client.force_login(self.admin)
        r = self.client.post("/api/sync/operations/retry/", {}, content_type="application/json")
        self.assertEqual(r.json(), {"requeued": 1})
        listed = self.client.get("/api/sync/operations/?status=PENDING").json()
        self.assertEqual(len(listed), 1)

    def test_mongodb_full_sync_endpoint_requires_admin(self):
        r = self.client.post("/api/mongodb/sync/")
        self.assertIn(r.status_code, (401, 403))

    def test_status_reports_client_role_neutrally_on_a2(self):
        self.client.force_login(self.admin)
        with override_settings(
            QIOSK_DEVICE_ROLE="CLIENT",
            SYNC_DEVICE_ID="A2",
            SYNC_DEVICE_NAME="Qiosk Client Device",
            SYNC_DEVICE_SECRET="a2-secret",
        ):
            call_command("register_device", stdout=StringIO())
            data = self.client.get("/api/system/status/").json()
        self.assertEqual(data["server"]["role"], "CLIENT")
        self.assertEqual(data["device"]["device_id"], "A2")
        self.assertEqual(data["device"]["role"], "CLIENT")
        self.assertIn("LOCAL CLIENT ONLINE", data["states"])
        self.assertNotIn("LOCAL SERVER ONLINE", data["states"])
        self.assertIn("os_platform", data["system"])
        self.assertIn("inbound_applied", data["sync"])
        self.assertIn("inbound_conflict", data["sync"])


class RoleConfigurationTests(TestCase):
    def test_explicit_inbound_setting_overrides_role_default(self):
        from sync import conf

        with override_settings(QIOSK_DEVICE_ROLE="CLIENT"):
            if hasattr(conf.settings, "SYNC_INBOUND_ENABLED"):
                # Verify override_settings explicitly wins when set
                with override_settings(SYNC_INBOUND_ENABLED=False):
                    self.assertFalse(conf.inbound_enabled())
            with override_settings(SYNC_INBOUND_ENABLED=True):
                self.assertTrue(conf.inbound_enabled())
            with override_settings(SYNC_INBOUND_ENABLED=False):
                self.assertFalse(conf.inbound_enabled())

    def test_client_role_defaults_in_settings_module(self):
        import os
        import subprocess
        import sys
        from pathlib import Path

        backend_dir = Path(__file__).resolve().parents[2]
        env = {
            **os.environ,
            "QIOSK_DEVICE_ROLE": "CLIENT",
            "DJANGO_DEBUG": "True",
        }
        env.pop("SYNC_DEVICE_ID", None)
        env.pop("SYNC_DEVICE_NAME", None)
        env.pop("SYNC_INBOUND_ENABLED", None)
        out = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "import os, django; os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
                "django.setup(); from sync import conf; import json;"
                "print(json.dumps({'role': conf.device_role(), 'id': conf.device_id(), "
                "'name': conf.device_name(), 'inbound': conf.inbound_enabled(), "
                "'poll': conf.poll_seconds()}))",
            ],
            cwd=backend_dir,
            env=env,
            text=True,
        )
        data = json.loads(out)
        self.assertEqual(data["role"], "CLIENT")
        self.assertEqual(data["id"], "A2")
        self.assertEqual(data["name"], "Qiosk Client Device")
        self.assertTrue(data["inbound"])
        self.assertEqual(data["poll"], 5)

        # Explicit SYNC_INBOUND_ENABLED=false wins over CLIENT role default.
        env["SYNC_INBOUND_ENABLED"] = "false"
        out2 = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "import os, django; os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
                "django.setup(); from sync import conf; print(conf.inbound_enabled())",
            ],
            cwd=backend_dir,
            env=env,
            text=True,
        )
        self.assertEqual(out2.strip(), "False")

    def test_register_device_uses_client_role_defaults(self):
        with override_settings(
            QIOSK_DEVICE_ROLE="CLIENT",
            SYNC_DEVICE_ID="A2",
            SYNC_DEVICE_NAME="Qiosk Client Device",
            SYNC_DEVICE_SECRET="a2-secret",
        ):
            call_command("register_device", stdout=StringIO())
            dev = Device.objects.get(device_id="A2")
            self.assertEqual(dev.role, Device.Role.CLIENT)
            self.assertEqual(dev.name, "Qiosk Client Device")
            self.assertEqual(dev.device_type, "Client Device")
            self.assertTrue(dev.is_local)

    def test_transport_user_agent_is_role_neutral(self):
        transport = AzureSyncTransport(base_url="https://sync.example.invalid", device_id="A2", secret="sec")
        with mock.patch("urllib.request.urlopen") as urlopen_mock:
            urlopen_mock.return_value.__enter__.return_value.status = 200
            urlopen_mock.return_value.__enter__.return_value.read.return_value = b"{}"
            urlopen_mock.return_value.__enter__.return_value.headers = {"X-Qiosk-Signature": "sig"}
            with mock.patch("sync.transport.verify_response", return_value=True):
                transport.health()
            req = urlopen_mock.call_args[0][0]
            self.assertTrue(req.headers["User-agent"].startswith("qiosk-sync/"))


class InboundHandlerTests(BaseSyncTest):
    def setUp(self):
        super().setUp()
        self.peer_a2, _ = Device.objects.get_or_create(
            device_id="A2",
            defaults={"name": "Qiosk Client Device", "role": Device.Role.CLIENT},
        )
        SyncOperation.objects.all().delete()

    def _env(self, *, source="A2", event_type, entity_type, entity_id, version=1, op_type="CREATE", payload):
        return {
            "eventId": str(uuid.uuid4()),
            "operationId": str(uuid.uuid4()),
            "eventType": event_type,
            "sourceDeviceId": source,
            "entityType": entity_type,
            "entityId": str(entity_id),
            "entityVersion": version,
            "operationType": op_type,
            "occurredAt": timezone.now().isoformat(),
            "schemaVersion": 1,
            "payload": payload,
        }

    def test_order_created_upserts_with_same_object_ids_and_no_echo_loop(self):
        from bson import ObjectId

        order_oid = ObjectId()
        item_oid = ObjectId()
        order_uuid = str(uuid.uuid4())
        env = self._env(
            event_type="ORDER_CREATED",
            entity_type="order",
            entity_id=order_oid,
            version=1,
            op_type="CREATE",
            payload={
                "id": str(order_oid),
                "order_number": order_uuid,
                "display_order_number": "A2-01",
                "display_order_date": timezone.now().date().isoformat(),
                "restaurant_id": str(self.restaurant.pk),
                "order_type": "TAKEAWAY",
                "status": "PENDING",
                "payment_status": "PENDING",
                "table_number": "",
                "total_amount": "60.00",
                "items": [
                    {
                        "id": str(item_oid),
                        "order_id": str(order_oid),
                        "menu_item_id": str(self.item.pk),
                        "item_name": self.item.name,
                        "unit_price": "30.00",
                        "quantity": 2,
                        "subtotal": "60.00",
                    }
                ],
            },
        )
        ev, outcome = receive_event(env)
        self.assertEqual(outcome, "STORED")
        self.assertEqual(ev.status, InboundEvent.Status.APPLIED)
        order = Order.objects.get(pk=order_oid)
        self.assertEqual(order.items.get().pk, item_oid)
        self.assertEqual(order.total_amount, Decimal("60.00"))
        # No echo loop: outbound SyncOperation queue remains empty.
        self.assertEqual(SyncOperation.objects.count(), 0)
        # Duplicate delivery does nothing.
        self.assertEqual(receive_event(env)[1], "DUPLICATE")
        self.assertEqual(Order.objects.count(), 1)

    def test_version_gap_waits_and_retries_when_earlier_version_arrives(self):
        from bson import ObjectId

        order_oid = ObjectId()
        item_oid = ObjectId()
        order_uuid = str(uuid.uuid4())
        base_payload = {
            "id": str(order_oid),
            "order_number": order_uuid,
            "display_order_number": "A2-02",
            "display_order_date": timezone.now().date().isoformat(),
            "restaurant_id": str(self.restaurant.pk),
            "order_type": "TAKEAWAY",
            "status": "PENDING",
            "payment_status": "PENDING",
            "table_number": "",
            "total_amount": "30.00",
            "items": [
                {
                    "id": str(item_oid),
                    "order_id": str(order_oid),
                    "menu_item_id": str(self.item.pk),
                    "item_name": self.item.name,
                    "unit_price": "30.00",
                    "quantity": 1,
                    "subtotal": "30.00",
                }
            ],
        }
        v2 = self._env(
            event_type="KITCHEN_STATUS_CHANGED",
            entity_type="order",
            entity_id=order_oid,
            version=2,
            op_type="UPDATE",
            payload={**base_payload, "status": "CONFIRMED"},
        )
        ev2, outcome2 = receive_event(v2)
        self.assertEqual(outcome2, "STORED")
        self.assertEqual(ev2.status, InboundEvent.Status.RECEIVED)
        self.assertFalse(Order.objects.filter(pk=order_oid).exists())

        v1 = self._env(
            event_type="ORDER_CREATED",
            entity_type="order",
            entity_id=order_oid,
            version=1,
            op_type="CREATE",
            payload=base_payload,
        )
        ev1, outcome1 = receive_event(v1)
        self.assertEqual(outcome1, "STORED")
        self.assertEqual(ev1.status, InboundEvent.Status.APPLIED)
        ev2.refresh_from_db()
        self.assertEqual(ev2.status, InboundEvent.Status.APPLIED)
        self.assertEqual(Order.objects.get(pk=order_oid).status, "CONFIRMED")

    def test_backward_order_and_payment_status_become_visible_conflicts(self):
        from bson import ObjectId

        order_oid = ObjectId()
        order = Order.objects.create(
            pk=order_oid,
            restaurant=self.restaurant,
            status=Order.OrderStatus.READY,
            payment_status=Order.PaymentStatus.PAID,
            total_amount=Decimal("30.00"),
        )
        SyncOperation.objects.all().delete()

        # Backward order status READY -> CONFIRMED
        ev_bad_status, _ = receive_event(
            self._env(
                event_type="KITCHEN_STATUS_CHANGED",
                entity_type="order",
                entity_id=order_oid,
                version=1,
                op_type="UPDATE",
                payload={
                    "id": str(order_oid),
                    "order_number": str(order.order_number),
                    "restaurant_id": str(self.restaurant.pk),
                    "status": "CONFIRMED",
                    "payment_status": "PAID",
                },
            )
        )
        self.assertEqual(ev_bad_status.status, InboundEvent.Status.CONFLICT)
        self.assertIn("Backward", ev_bad_status.error)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.OrderStatus.READY)

        # Backward payment_status PAID -> PENDING
        ev_bad_pay, _ = receive_event(
            self._env(
                event_type="ORDER_UPDATED",
                entity_type="order",
                entity_id=order_oid,
                version=2,
                op_type="UPDATE",
                payload={
                    "id": str(order_oid),
                    "order_number": str(order.order_number),
                    "restaurant_id": str(self.restaurant.pk),
                    "status": "READY",
                    "payment_status": "PENDING",
                },
            )
        )
        self.assertEqual(ev_bad_pay.status, InboundEvent.Status.CONFLICT)
        self.assertIn("payment_status", ev_bad_pay.error)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)

    def test_client_cannot_modify_a1_menu_or_inventory_and_stock_uses_deltas(self):
        from bson import ObjectId
        from core.models import Ingredient

        # Client trying to edit MenuItem on SERVER -> CONFLICT
        ev = receive_event(
            self._env(
                source="A2",
                event_type="MENU_ITEM_UPDATED",
                entity_type="menu_item",
                entity_id=self.item.pk,
                version=1,
                op_type="UPDATE",
                payload={
                    "category_id": str(self.category.pk),
                    "name": "Hacked Price",
                    "price": "1.00",
                },
            )
        )[0]
        self.assertEqual(ev.status, InboundEvent.Status.CONFLICT)
        self.item.refresh_from_db()
        self.assertEqual(self.item.price, Decimal("30.00"))

        # Client receiving initial Ingredient snapshot + subsequent metadata update + StockMovement delta
        ing_oid = ObjectId()
        move_oid = ObjectId()
        with override_settings(QIOSK_DEVICE_ROLE="CLIENT", SYNC_DEVICE_ID="A2"):
            Device.objects.get_or_create(
                device_id="A1",
                defaults={"name": "Server", "role": Device.Role.SERVER},
            )
            receive_event(
                self._env(
                    source="A1",
                    event_type="INGREDIENT_SNAPSHOT",
                    entity_type="ingredient",
                    entity_id=ing_oid,
                    version=1,
                    op_type="SNAPSHOT",
                    payload={
                        "restaurant_id": str(self.restaurant.pk),
                        "name": "Rice",
                        "unit": "kg",
                        "current_quantity": "10.000",
                        "minimum_quantity": "2.000",
                        "unit_cost": "50.00",
                    },
                )
            )
            self.assertEqual(Ingredient.objects.get(pk=ing_oid).current_quantity, Decimal("10.000"))

            # Subsequent INVENTORY_UPDATED must NOT overwrite local stock level
            receive_event(
                self._env(
                    source="A1",
                    event_type="INVENTORY_UPDATED",
                    entity_type="ingredient",
                    entity_id=ing_oid,
                    version=2,
                    op_type="UPDATE",
                    payload={
                        "restaurant_id": str(self.restaurant.pk),
                        "name": "Basmati Rice",
                        "unit": "kg",
                        "current_quantity": "999.000",
                        "minimum_quantity": "3.000",
                        "unit_cost": "60.00",
                    },
                )
            )
            ing = Ingredient.objects.get(pk=ing_oid)
            self.assertEqual(ing.name, "Basmati Rice")
            self.assertEqual(ing.current_quantity, Decimal("10.000"))

            # Append-only StockMovement delta applies +5.000
            ev_move, _ = receive_event(
                self._env(
                    source="A1",
                    event_type="STOCK_MOVEMENT_RECORDED",
                    entity_type="stock_movement",
                    entity_id=move_oid,
                    version=1,
                    op_type="CREATE",
                    payload={
                        "ingredient_id": str(ing_oid),
                        "movement_type": "RECEIPT",
                        "quantity_delta": "5.000",
                        "reason": "Delivery",
                    },
                )
            )
            self.assertEqual(ev_move.status, InboundEvent.Status.APPLIED)
            self.assertEqual(Ingredient.objects.get(pk=ing_oid).current_quantity, Decimal("15.000"))

    def test_register_peer_records_remote_device_without_secrets_or_network(self):
        from django.core.management.base import CommandError

        out = StringIO()
        call_command("register_peer", stdout=out)
        peer = Device.objects.get(device_id="A2")
        self.assertFalse(peer.is_local)
        self.assertEqual(peer.role, Device.Role.CLIENT)
        self.assertEqual(peer.secret_fingerprint, "")
        self.assertNotIn(SECRET, out.getvalue())

        with self.assertRaises(CommandError):
            call_command("register_peer", "--device-id", "A1", stdout=StringIO())

        with override_settings(QIOSK_DEVICE_ROLE="CLIENT", SYNC_DEVICE_ID="A2"):
            call_command("register_peer", stdout=StringIO())
            peer_a1 = Device.objects.get(device_id="A1")
            self.assertFalse(peer_a1.is_local)
            self.assertEqual(peer_a1.role, Device.Role.SERVER)
            self.assertEqual(peer_a1.secret_fingerprint, "")
