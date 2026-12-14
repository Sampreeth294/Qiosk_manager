"""
Import the legacy SQLite database (backend/db.sqlite3) into MongoDB.

    python manage.py import_sqlite [--sqlite PATH] [--dry-run]

* Reads SQLite read-only; never modifies it.
* Refuses to run if MongoDB already contains restaurants or users.
* Every row gets a new ObjectId; foreign keys and many-to-many links are
  re-mapped from the old integer ids. Permissions are matched by
  (app_label, model, codename).
* Rows are saved with raw=True, so no sync events are generated (run
  `manage.py sync_snapshot` afterwards to queue a baseline for the Sync API).
* Sessions, admin log entries and old sync-queue rows are not imported
  (their ids no longer apply; users simply sign in again).
"""
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import models

IMPORT_APPS = ("auth", "core")
SKIP_MODELS = {"auth.permission"}


def import_order():
    """Models to import, parents before children (FK dependency order)."""
    selected = [
        m for m in apps.get_models()
        if m._meta.app_label in IMPORT_APPS
        and m._meta.label_lower not in SKIP_MODELS
        and not m._meta.auto_created
    ]
    ordered, seen = [], set()

    def visit(model, stack=()):
        if model in seen:
            return
        if model in stack:
            raise CommandError(f"Circular foreign keys involving {model._meta.label}")
        for field in model._meta.concrete_fields:
            target = field.related_model if field.is_relation else None
            if target in selected and target is not model:
                visit(target, stack + (model,))
        seen.add(model)
        ordered.append(model)

    for model in selected:
        visit(model)
    return ordered


class Command(BaseCommand):
    help = "Import backend/db.sqlite3 into MongoDB (one-time migration)."

    def add_arguments(self, parser):
        parser.add_argument("--sqlite", default=str(Path(settings.BASE_DIR) / "db.sqlite3"))
        parser.add_argument("--dry-run", action="store_true", help="Only report what would be imported.")

    def handle(self, *args, **opts):
        path = Path(opts["sqlite"])
        if not path.exists():
            raise CommandError(f"SQLite file not found: {path}")
        from django.contrib.auth import get_user_model
        from core.models import Restaurant

        if Restaurant.objects.exists() or get_user_model().objects.exists():
            raise CommandError("MongoDB already contains restaurants or users. Refusing to import over existing data.")

        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.db.row_factory = sqlite3.Row
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.id_map = defaultdict(dict)  # model -> {old_pk: new_pk}
        self.dry_run = opts["dry_run"]
        report = []

        for model in import_order():
            table = model._meta.db_table
            if table not in tables:
                report.append((model._meta.label, "absent", 0))
                continue
            count = self.import_model(model, table)
            report.append((model._meta.label, "rows", count))

        m2m_count = 0
        for model in import_order():
            for field in model._meta.local_many_to_many:
                through = field.remote_field.through
                if through._meta.auto_created and through._meta.db_table in tables:
                    m2m_count += self.import_m2m(model, field, through)

        for label, kind, count in report:
            self.stdout.write(f"  {label:38} {count:6} {kind if kind == 'absent' else ''}")
        self.stdout.write(f"  {'many-to-many links':38} {m2m_count:6}")
        self.verify(report)
        verb = "Would import" if self.dry_run else "Imported"
        self.stdout.write(self.style.SUCCESS(f"{verb} {sum(c for _, _, c in report)} rows from {path}"))

    # ----------------------------------------------------------------- rows
    def convert(self, field, value):
        if value is None:
            return None
        if isinstance(field, models.JSONField):
            return json.loads(value) if isinstance(value, str) else value
        if isinstance(field, models.DateTimeField):
            parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt_timezone.utc)
        if isinstance(field, models.BooleanField):
            return bool(value)
        return field.to_python(value)

    def import_model(self, model, table):
        pk_column = model._meta.pk.column
        count = 0
        for row in self.db.execute(f'SELECT * FROM "{table}"'):  # table names come from Django models
            row = dict(row)
            values = {}
            for field in model._meta.concrete_fields:
                if field.primary_key and field.get_internal_type() == "ObjectIdAutoField":
                    continue
                column = "id" if field.primary_key else field.column
                if column not in row:
                    if field.has_default():
                        continue  # new field (e.g. singleton key): use its default
                    raise CommandError(f"{table}.{column} missing in SQLite")
                raw = row[column]
                if field.is_relation and raw is not None:
                    try:
                        values[field.attname] = self.id_map[field.related_model][raw]
                    except KeyError:
                        raise CommandError(
                            f"{model._meta.label} row {row.get(pk_column, row.get('id'))}: "
                            f"{field.name} points to missing {field.related_model._meta.label} {raw}"
                        ) from None
                else:
                    values[field.attname] = self.convert(field, raw)
            instance = model(**values)
            if not self.dry_run:
                # raw=True: no auto_now overrides, no sync events.
                instance.save_base(raw=True, force_insert=True)
            old_pk = row.get("id", row.get(pk_column))
            self.id_map[model][old_pk] = instance.pk if not self.dry_run else f"new:{old_pk}"
            count += 1
        return count

    # ------------------------------------------------------------ m2m links
    def _permission_map(self):
        if not hasattr(self, "_perms"):
            self._perms = {}
            query = (
                "SELECT p.id, p.codename, c.app_label, c.model FROM auth_permission p "
                "JOIN django_content_type c ON c.id = p.content_type_id"
            )
            for old_id, codename, app_label, model_name in self.db.execute(query):
                perm = Permission.objects.filter(
                    codename=codename,
                    content_type__app_label=app_label,
                    content_type__model=model_name,
                ).first()
                if perm is not None:
                    self._perms[old_id] = perm.pk
        return self._perms

    def import_m2m(self, model, field, through):
        source_col = field.m2m_column_name()
        target_col = field.m2m_reverse_name()
        target_model = field.related_model
        count = 0
        for row in self.db.execute(f'SELECT * FROM "{through._meta.db_table}"'):
            source = self.id_map[model].get(row[source_col])
            if target_model is Permission:
                target = self._permission_map().get(row[target_col])
            else:
                target = self.id_map[target_model].get(row[target_col])
            if source is None or target is None:
                self.stdout.write(self.style.WARNING(
                    f"  skipped {through._meta.db_table} link {row[source_col]}->{row[target_col]} (target missing)"
                ))
                continue
            if not self.dry_run:
                through.objects.create(**{source_col: source, target_col: target})
            count += 1
        return count

    # --------------------------------------------------------------- verify
    def verify(self, report):
        if self.dry_run:
            return
        mismatches = []
        for model in import_order():
            expected = len(self.id_map[model])
            actual = model._base_manager.count()
            if actual != expected:
                mismatches.append(f"{model._meta.label}: expected {expected}, found {actual}")
        if mismatches:
            raise CommandError("Count mismatch after import: " + "; ".join(mismatches))
        self.stdout.write("  verification: MongoDB document counts match imported rows")
