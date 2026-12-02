"""Exit 0 if the sync worker heartbeat is fresh (Docker health check)."""
import sys
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from sync.models import SyncState


class Command(BaseCommand):
    help = "Health check for the sync worker container."

    def add_arguments(self, parser):
        parser.add_argument("--max-age", type=int, default=90)

    def handle(self, *args, **opts):
        beat = SyncState.load().worker_heartbeat_at
        if beat and timezone.now() - beat < timedelta(seconds=opts["max_age"]):
            self.stdout.write("ok")
            return
        self.stderr.write(f"stale heartbeat: {beat}")
        sys.exit(1)
