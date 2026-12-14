"""Run the cloud sync worker until SIGTERM/SIGINT."""
import signal
import threading

from django.core.management.base import BaseCommand

from sync import conf
from sync.worker import SyncWorker


class Command(BaseCommand):
    help = "Run the background synchronization worker (outbound queue -> Sync API)."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run a single cycle and exit.")

    def handle(self, *args, **opts):
        worker = SyncWorker()
        if opts["once"]:
            self.stdout.write(str(worker.run_cycle()))
            return
        if not conf.enabled():
            self.stdout.write(self.style.WARNING("SYNC_ENABLED=false: worker idle."))
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        if conf.enabled():
            worker.run_forever(stop)
        else:
            stop.wait()
