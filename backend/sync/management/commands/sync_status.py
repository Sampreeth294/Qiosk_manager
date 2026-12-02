from django.core.management.base import BaseCommand

from sync.monitoring import sync_summary


class Command(BaseCommand):
    help = "Print synchronization queue status."

    def handle(self, *args, **opts):
        summary = sync_summary()
        for key, value in summary.items():
            self.stdout.write(f"{key:28} {value}")
