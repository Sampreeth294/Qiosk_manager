from django.core.management.base import BaseCommand

from sync.models import SyncOperation
from sync.worker import retry_operations


class Command(BaseCommand):
    help = "Manually retry FAILED / CONFLICT operations (all, or by operation id)."

    def add_arguments(self, parser):
        parser.add_argument("operation_ids", nargs="*")

    def handle(self, *args, **opts):
        qs = SyncOperation.objects.all()
        if opts["operation_ids"]:
            qs = qs.filter(operation_id__in=opts["operation_ids"])
        self.stdout.write(f"Re-queued {retry_operations(qs)} operation(s).")
