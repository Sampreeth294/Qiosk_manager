"""Queue a SNAPSHOT event for every tracked record (initial cloud seeding).

Existing data that pre-dates the outbox has no events. Run this once before
the first real Azure sync so the cloud receives a full baseline.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from sync.events import record_event
from sync.signals import TRACKED, payload_for


class Command(BaseCommand):
    help = "Enqueue SNAPSHOT events for all tracked business records."

    def handle(self, *args, **opts):
        total = 0
        for model, (entity_type, _) in TRACKED.items():
            count = 0
            for instance in model.objects.order_by("pk").iterator():
                with transaction.atomic():
                    record_event(
                        event_type=f"{entity_type.upper()}_SNAPSHOT",
                        entity_type=entity_type,
                        entity_id=instance.pk,
                        operation_type="SNAPSHOT",
                        payload=payload_for(instance),
                    )
                count += 1
            total += count
            self.stdout.write(f"{entity_type:22} {count}")
        self.stdout.write(self.style.SUCCESS(f"Queued {total} snapshot event(s)."))
