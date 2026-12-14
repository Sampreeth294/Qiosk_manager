"""Queue a SNAPSHOT event for every tracked record (initial cloud seeding).

Existing data that pre-dates the outbox has no events. Run this once before
the first real cloud sync so the cloud receives a full baseline.

  --only menu_item   resend just one entity type, e.g. so client devices get
                     the image fingerprints and fetch menu pictures via the Sync API.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from sync.events import record_event
from sync.signals import TRACKED, payload_for


class Command(BaseCommand):
    help = "Enqueue SNAPSHOT events for all tracked business records."

    def add_arguments(self, parser):
        parser.add_argument(
            "--only",
            action="append",
            default=[],
            metavar="ENTITY_TYPE",
            help="Limit to these entity types (repeatable), e.g. --only menu_item",
        )

    def handle(self, *args, **opts):
        known = {entity_type for entity_type, _ in TRACKED.values()}
        unknown = set(opts["only"]) - known
        if unknown:
            raise CommandError(f"Unknown entity type(s): {', '.join(sorted(unknown))}. Known: {', '.join(sorted(known))}")
        total = 0
        for model, (entity_type, _) in TRACKED.items():
            if opts["only"] and entity_type not in opts["only"]:
                continue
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
