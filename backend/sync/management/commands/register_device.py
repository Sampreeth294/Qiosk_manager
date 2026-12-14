"""Register (or update) this machine as the local sync device. Idempotent."""
import os
import platform

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from sync import conf
from sync.models import Device
from sync.signing import secret_fingerprint


HOST_OS_RELEASE = "/host/os-release"  # mounted from the host in Docker


def _read_os_release(path):
    info = {}
    with open(path) as fh:
        for line in fh:
            key, sep, value = line.strip().partition("=")
            if sep:
                info[key] = value.strip().strip('"')
    return info


def os_description():
    """The machine's OS; inside Docker, the host's (not the container's)."""
    try:
        if os.path.exists(HOST_OS_RELEASE):
            info = _read_os_release(HOST_OS_RELEASE)
        else:
            info = platform.freedesktop_os_release()
        return f"{info.get('PRETTY_NAME', 'Linux')} ({platform.machine()})"
    except OSError:
        return f"{platform.system()} {platform.release()} ({platform.machine()})"


class Command(BaseCommand):
    help = "Register this machine as the local sync device (SERVER or CLIENT)."

    def add_arguments(self, parser):
        parser.add_argument("--device-id", default=None)
        parser.add_argument("--name", default=None)
        parser.add_argument("--role", default=None, choices=Device.Role.values)
        parser.add_argument("--device-type", default=None)

    @transaction.atomic
    def handle(self, *args, **opts):
        role = opts["role"] or conf.device_role()
        device_id = opts["device_id"] or conf.device_id()
        name = opts["name"] or conf.device_name()
        device_type = opts["device_type"] or (
            "Client Device" if role == Device.Role.CLIENT else "Primary Server"
        )
        Device.objects.filter(is_local=True).exclude(device_id=device_id).update(is_local=False)
        device, created = Device.objects.update_or_create(
            device_id=device_id,
            defaults={
                "name": name,
                "role": role,
                "device_type": device_type,
                "operating_system": os_description(),
                "software_version": conf.app_version(),
                "is_local": True,
                "secret_fingerprint": secret_fingerprint(conf.device_secret()),
            },
        )
        verb = "Registered" if created else "Updated"
        self.stdout.write(self.style.SUCCESS(
            f"{verb} device {device.device_id} '{device.name}' role={device.role} os={device.operating_system}"
        ))
        if not conf.device_secret():
            self.stdout.write(self.style.WARNING(
                "SYNC_DEVICE_SECRET is not set: the device cannot authenticate to the Sync API yet."
            ))
