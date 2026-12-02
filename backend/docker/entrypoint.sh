#!/bin/sh
# Applies migrations (additive only; never drops data) and registers the
# local device before starting the given command. Only the "backend"
# service runs migrations; the worker waits for it via depends_on.
set -e
if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  python manage.py migrate --noinput
  python manage.py register_device
fi
exec "$@"
