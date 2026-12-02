"""
Back up the A1 relational database (business data + sync queue) and verify it.

  python manage.py backup_database                  # backup + verify + prune
  python manage.py backup_database --verify-restore # PostgreSQL: also restore
                                                    # into a scratch DB and compare
  python manage.py backup_database --verify FILE    # verify an existing backup

The sync outbox lives in the same database, so every backup also captures
pending (un-acknowledged) operations. After a restore the worker re-sends
them; Azure de-duplicates by operationId, so nothing is lost or doubled.
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

COUNT_TABLES = [
    "core_restaurant",
    "core_menucategory",
    "core_menuitem",
    "core_order",
    "core_orderitem",
    "core_ingredient",
    "sync_syncoperation",
]


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def table_counts(cursor):
    counts = {}
    for table in COUNT_TABLES:
        cursor.execute(f'SELECT COUNT(*) FROM "{table}"')  # fixed whitelist above
        counts[table] = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM sync_syncoperation WHERE status <> 'SYNCED'")
    counts["sync_unsynced"] = cursor.fetchone()[0]
    return counts


class Command(BaseCommand):
    help = "Back up and verify the local database (business data + sync queue)."

    def add_arguments(self, parser):
        parser.add_argument("--dir", default=os.getenv("BACKUP_DIR", str(Path(settings.BASE_DIR).parent / "backups")))
        parser.add_argument("--retention-days", type=int, default=int(os.getenv("BACKUP_RETENTION_DAYS", "14")))
        parser.add_argument("--keep-min", type=int, default=int(os.getenv("BACKUP_KEEP_MIN", "5")))
        parser.add_argument("--verify-restore", action="store_true")
        parser.add_argument("--verify", metavar="FILE", help="Only verify an existing backup file.")

    # ------------------------------------------------------------------ main
    def handle(self, *args, **opts):
        vendor = connection.vendor
        if vendor not in ("postgresql", "sqlite"):
            raise CommandError(f"Unsupported database engine: {vendor}")

        if opts["verify"]:
            self.verify(Path(opts["verify"]), vendor, restore=opts["verify_restore"])
            return

        out_dir = Path(opts["dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        with connection.cursor() as cursor:
            source_counts = table_counts(cursor)

        if vendor == "postgresql":
            path = out_dir / f"qiosk-pg-{stamp}.dump"
            self.pg_dump(path)
        else:
            path = out_dir / f"qiosk-sqlite-{stamp}.sqlite3"
            self.sqlite_backup(path)

        manifest = {
            "file": path.name,
            "engine": vendor,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "sha256": sha256_file(path),
            "size_bytes": path.stat().st_size,
            "counts": source_counts,
        }
        manifest_path = path.with_name(path.name + ".json")
        manifest_path.write_text(json.dumps(manifest, indent=2))
        # Read-only: protects against accidental overwrite / edits.
        os.chmod(path, 0o440)
        os.chmod(manifest_path, 0o440)
        self.stdout.write(self.style.SUCCESS(f"Backup written: {path} ({manifest['size_bytes']} bytes)"))

        self.verify(path, vendor, restore=opts["verify_restore"])
        self.prune(out_dir, opts["retention_days"], opts["keep_min"])

    # --------------------------------------------------------------- engines
    def _pg_env(self):
        db = connection.settings_dict
        env = dict(os.environ, PGPASSWORD=db["PASSWORD"] or "")
        args = ["-h", db["HOST"] or "localhost", "-p", str(db["PORT"] or 5432), "-U", db["USER"]]
        return env, args, db["NAME"]

    def pg_dump(self, path):
        env, args, name = self._pg_env()
        subprocess.run(["pg_dump", *args, "-Fc", "--no-owner", "-f", str(path), name], env=env, check=True)

    def sqlite_backup(self, path):
        source = sqlite3.connect(connection.settings_dict["NAME"])
        target = sqlite3.connect(path)
        try:
            source.backup(target)  # consistent online copy
        finally:
            target.close()
            source.close()

    # ---------------------------------------------------------------- verify
    def verify(self, path, vendor, restore=False):
        if not path.exists():
            raise CommandError(f"Backup not found: {path}")
        manifest_path = path.with_name(path.name + ".json")
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
        if manifest and manifest["sha256"] != sha256_file(path):
            raise CommandError(f"CHECKSUM MISMATCH for {path}: backup is corrupt or modified")

        if vendor == "sqlite" or path.suffix == ".sqlite3":
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                result = db.execute("PRAGMA integrity_check").fetchone()[0]
                if result != "ok":
                    raise CommandError(f"SQLite integrity check failed: {result}")
                counts = table_counts(db.cursor())
            finally:
                db.close()
            self._compare(manifest, counts)
        else:
            env, args, _ = self._pg_env()
            listing = subprocess.run(["pg_restore", "--list", str(path)], env=env, check=True, capture_output=True, text=True).stdout
            for table in ("core_order", "sync_syncoperation"):
                if f"TABLE DATA public {table} " not in listing:
                    raise CommandError(f"Backup is missing table data for {table}")
            if restore:
                self._pg_restore_test(path, manifest)
        self.stdout.write(self.style.SUCCESS(f"Backup verified: {path.name}"))

    def _pg_restore_test(self, path, manifest):
        env, args, _ = self._pg_env()
        scratch = f"qiosk_restore_check_{int(time.time())}"
        subprocess.run(["createdb", *args, scratch], env=env, check=True)
        try:
            subprocess.run(["pg_restore", *args, "--no-owner", "-d", scratch, str(path)], env=env, check=True)
            sql = ";".join(f"SELECT '{t}', COUNT(*) FROM \"{t}\"" for t in COUNT_TABLES)
            out = subprocess.run(
                ["psql", *args, "-d", scratch, "-At", "-F", "=", "-c", sql],
                env=env, check=True, capture_output=True, text=True,
            ).stdout
            counts = {k: int(v) for k, v in (line.split("=") for line in out.split() if "=" in line)}
            self._compare(manifest, counts)
            self.stdout.write(f"Restore test OK into scratch DB ({counts})")
        finally:
            subprocess.run(["dropdb", *args, "--if-exists", scratch], env=env, check=False)

    def _compare(self, manifest, counts):
        if not manifest:
            self.stdout.write(self.style.WARNING("No manifest found; skipped row-count comparison"))
            return
        expected = {k: v for k, v in manifest["counts"].items() if k in COUNT_TABLES}
        actual = {k: counts.get(k) for k in expected}
        if expected != actual:
            raise CommandError(f"Row counts differ from manifest: expected {expected}, got {actual}")

    # ----------------------------------------------------------------- prune
    def prune(self, out_dir, retention_days, keep_min):
        backups = sorted(
            [p for p in out_dir.glob("qiosk-*") if not p.name.endswith(".json")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        cutoff = time.time() - retention_days * 86400
        for old in backups[keep_min:]:
            if old.stat().st_mtime < cutoff:
                for victim in (old, old.with_name(old.name + ".json")):
                    if victim.exists():
                        os.chmod(victim, 0o640)
                        victim.unlink()
                self.stdout.write(f"Pruned old backup {old.name}")
