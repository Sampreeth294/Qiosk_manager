"""
Menu images through Azure: A1 uploads, A2 downloads, nothing direct.

Uses the in-process mock of the Sync API (sync/mock_azure.py), like
test_sync.py. The real Sync API media endpoints are covered by
azure/sync-api/tests.
"""
import hashlib
import shutil
import tempfile
import uuid
from io import StringIO
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from core.models import MenuItem
from core.serializers import MenuItemSerializer
from sync.inbound import receive_event
from sync.media import queue_download, safe_media_path
from sync.models import Device, InboundEvent, MediaFile, SyncOperation, SyncState
from sync.tests.test_sync import BaseSyncTest, MockAzureMixin, S, free_port
from sync.transport import AzureSyncTransport
from sync.worker import SyncWorker

PNG = b"\x89PNG\r\n\x1a\n" + b"menu-picture" * 20
DIGEST = hashlib.sha256(PNG).hexdigest()


class MediaSyncTests(MockAzureMixin, BaseSyncTest):
    def setUp(self):
        super().setUp()
        self.media_root = tempfile.mkdtemp(prefix="qiosk-media-test-")
        self.override = override_settings(MEDIA_ROOT=self.media_root)
        self.override.enable()
        self.server.store.media.clear()
        SyncOperation.objects.all().delete()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media_root, ignore_errors=True)
        super().tearDown()

    def a2_worker(self):
        transport = AzureSyncTransport(base_url=self.azure_url, device_id="A2", secret="a2-secret", timeout=3)
        return SyncWorker(transport=transport, worker_id="a2-worker")

    def menu_item_event(self, image="menu_items/idli.png", digest=DIGEST):
        return {
            "eventId": str(uuid.uuid4()),
            "operationId": str(uuid.uuid4()),
            "eventType": "MENU_ITEM_UPDATED",
            "sourceDeviceId": "A1",
            "entityType": "menu_item",
            "entityId": str(self.item.pk),
            "entityVersion": 1,
            "operationType": "UPDATE",
            "occurredAt": timezone.now().isoformat(),
            "schemaVersion": 1,
            "payload": {
                "id": str(self.item.pk),
                "category_id": str(self.category.pk),
                "name": self.item.name,
                "description": "",
                "price": "30.00",
                "image": image,
                "image_sha256": digest,
                "is_active": True,
            },
        }

    # ------------------------------------------------------------ A1 side
    def test_image_is_uploaded_to_azure_before_its_event_is_synced(self):
        item = MenuItem.objects.create(
            category=self.category, name="Dosa", price="40.00", image=SimpleUploadedFile("dosa.png", PNG)
        )
        op = SyncOperation.objects.get(entity_type="menu_item", entity_id=str(item.pk))
        self.assertEqual(op.payload["image_sha256"], DIGEST)
        self.assertEqual(op.payload["image"], item.image.name)

        self.worker().run_cycle()

        self.assertEqual(self.server.store.media[DIGEST], PNG)
        op.refresh_from_db()
        self.assertEqual(op.status, S.SYNCED)
        upload = MediaFile.objects.get(direction=MediaFile.Direction.UPLOAD)
        self.assertEqual((upload.status, upload.size), (MediaFile.Status.DONE, len(PNG)))

    def test_azure_down_during_image_upload_keeps_the_event_pending(self):
        MenuItem.objects.create(
            category=self.category, name="Dosa", price="40.00", image=SimpleUploadedFile("dosa.png", PNG)
        )
        self.worker(url=f"http://127.0.0.1:{free_port()}").run_cycle()
        self.assertEqual(SyncOperation.objects.get().status, S.PENDING)
        self.assertEqual(SyncState.load().azure_status, "DISCONNECTED")
        self.assertFalse(MediaFile.objects.filter(status=MediaFile.Status.DONE).exists())
        self.assertEqual(self.server.store.media, {})

    def test_snapshot_only_menu_items_resends_them_with_image_fingerprints(self):
        MenuItem.objects.create(
            category=self.category, name="Dosa", price="40.00", image=SimpleUploadedFile("dosa.png", PNG)
        )
        SyncOperation.objects.all().delete()
        call_command("sync_snapshot", "--only", "menu_item", stdout=StringIO())
        ops = list(SyncOperation.objects.all())
        self.assertEqual({op.entity_type for op in ops}, {"menu_item"})
        self.assertEqual(len(ops), MenuItem.objects.count())
        with_image = [op for op in ops if op.payload.get("image")]
        self.assertEqual([op.payload["image_sha256"] for op in with_image], [DIGEST])

    # ------------------------------------------------------------ A2 side
    def test_client_downloads_image_through_azure_and_then_shows_it(self):
        self.server.store.media[DIGEST] = PNG  # uploaded earlier by A1
        with override_settings(QIOSK_DEVICE_ROLE="CLIENT", SYNC_DEVICE_ID="A2", SYNC_INBOUND_ENABLED=True):
            event, outcome = receive_event(self.menu_item_event())
            self.assertEqual(event.status, InboundEvent.Status.APPLIED)
            self.item.refresh_from_db()
            # Not downloaded yet: no link, so the page shows a placeholder.
            self.assertIsNone(MenuItemSerializer(self.item).data["image_url"])

            self.a2_worker().run_cycle()

            saved = Path(self.media_root) / "menu_items/idli.png"
            self.assertEqual(saved.read_bytes(), PNG)
            # Readable by the web server (another user), like uploaded media.
            self.assertEqual(saved.stat().st_mode & 0o777, 0o644)
            row = MediaFile.objects.get(direction=MediaFile.Direction.DOWNLOAD)
            self.assertEqual(row.status, MediaFile.Status.DONE)
            self.assertEqual(MenuItemSerializer(self.item).data["image_url"], "/media/menu_items/idli.png")
        # Applying the event and fetching the picture created no outbound echo.
        self.assertEqual(SyncOperation.objects.count(), 0)

    def test_tampered_image_from_azure_is_not_written(self):
        self.server.store.media[DIGEST] = b"\x89PNG\r\n\x1a\nnot-the-real-picture"
        with override_settings(QIOSK_DEVICE_ROLE="CLIENT", SYNC_DEVICE_ID="A2", SYNC_INBOUND_ENABLED=True):
            receive_event(self.menu_item_event())
            self.a2_worker().run_cycle()
        self.assertFalse((Path(self.media_root) / "menu_items/idli.png").exists())
        row = MediaFile.objects.get(direction=MediaFile.Direction.DOWNLOAD)
        self.assertEqual(row.status, MediaFile.Status.FAILED)
        self.assertIn("SHA-256", row.last_error)

    def test_image_not_yet_in_azure_is_retried_later(self):
        with override_settings(QIOSK_DEVICE_ROLE="CLIENT", SYNC_DEVICE_ID="A2", SYNC_INBOUND_ENABLED=True):
            receive_event(self.menu_item_event())
            self.a2_worker().run_cycle()
            row = MediaFile.objects.get(direction=MediaFile.Direction.DOWNLOAD)
            self.assertEqual(row.status, MediaFile.Status.FAILED)
            self.assertIsNotNone(row.next_attempt_at)
            # A1 uploads it; once the retry is due the download succeeds.
            self.server.store.media[DIGEST] = PNG
            MediaFile.objects.filter(pk=row.pk).update(next_attempt_at=timezone.now())
            self.a2_worker().run_cycle()
        row.refresh_from_db()
        self.assertEqual(row.status, MediaFile.Status.DONE)

    def test_paths_from_other_devices_cannot_escape_the_media_folder(self):
        for bad in ("../settings.py", "/etc/passwd", "menu_items/../../x.png", "core/x.png",
                    "menu_items\\..\\x.png", "", None):
            self.assertIsNone(safe_media_path(bad), bad)
            self.assertIsNone(queue_download(bad, DIGEST))
        self.assertEqual(safe_media_path("menu_items/idli.png"), "menu_items/idli.png")
        self.assertIsNone(queue_download("menu_items/idli.png", "not-a-digest"))
        self.assertFalse(MediaFile.objects.exists())
