"""Register a remote peer device locally so inbound sync accepts its events.

Never contacts the peer device and never exchanges, stores, or prints secrets.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from sync import conf
from sync.models import Device


class Command(BaseCommand):
    help = "Register a peer sync device locally (e.g. A2 on A1, or A1 on A2)."

    def add_arguments(self, parser):
        parser.add_argument("--device-id", default=None, help="Peer device ID (e.g. A2 or A1).")
        parser.add_argument("--role", default=None, choices=Device.Role.values)
        parser.add_argument("--name", default=None)
        parser.add_argument("--device-type", default=None)

    @transaction.atomic
    def handle(self, *args, **opts):
        local_id = conf.device_id()
        default_peer_id = "A1" if conf.is_client_device() else "A2"
        peer_id = (opts["device_id"] or default_peer_id).strip()
        if not peer_id:
            raise CommandError("Peer --device-id cannot be empty.")
        if peer_id == local_id:
            raise CommandError(
                f"Cannot register local device {local_id!r} as a peer; use register_device."
            )

        default_role = (
            Device.Role.SERVER
            if (peer_id == "A1" or (opts["device_id"] is None and conf.is_client_device()))
            else Device.Role.CLIENT
        )
        role = opts["role"] or default_role
        name = opts["name"] or (
            "Qiosk Main Server" if role == Device.Role.SERVER else "Qiosk Client Device"
        )
        device_type = opts["device_type"] or (
            "Primary Server" if role == Device.Role.SERVER else "Client Device"
        )

        device, created = Device.objects.update_or_create(
            device_id=peer_id,
            defaults={
                "name": name,
                "role": role,
                "device_type": device_type,
                "is_local": False,
                "secret_fingerprint": "",
            },
        )
        verb = "Registered" if created else "Updated"
        self.stdout.write(
            self.style.SUCCESS(
                f"{verb} peer device {device.device_id} '{device.name}' role={device.role}"
            )
        )
