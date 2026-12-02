"""Run the LOCAL mock Azure Sync API (testing only, NOT Azure)."""
import os

from django.core.management.base import BaseCommand, CommandError

from sync import conf
from sync.mock_azure import make_server


class Command(BaseCommand):
    help = "Run a local mock of the Azure Sync API for testing (not real Azure)."

    def add_arguments(self, parser):
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=8765)

    def handle(self, *args, **opts):
        secret = conf.device_secret() or os.getenv("MOCK_AZURE_DEVICE_SECRET", "")
        if not secret:
            raise CommandError("Set SYNC_DEVICE_SECRET so the mock can authenticate the device.")
        server = make_server({conf.device_id(): secret}, opts["host"], opts["port"])
        self.stdout.write(self.style.WARNING(
            f"MOCK Azure Sync API on http://{opts['host']}:{opts['port']} (testing only)"
        ))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
