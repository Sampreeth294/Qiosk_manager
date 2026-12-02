# Qiosk A1 backend (Django + DRF + Channels) and sync worker image.
# Build context: repository root (needs requirements.txt).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# postgresql-client provides pg_dump/pg_restore (v17, matches the db image)
# for the backup_database command.
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 qiosk
WORKDIR /app

COPY requirements.txt /tmp/requirements.txt
# Generous retries/timeouts: slow or flaky connections otherwise make pip
# report "No matching distribution" when an index request times out.
RUN pip install --retries 10 --timeout 120 -r /tmp/requirements.txt

COPY --chown=qiosk:qiosk backend/ /app/
RUN chmod +x /app/docker/entrypoint.sh && mkdir -p /app/media /backups && chown qiosk:qiosk /app/media /backups

USER qiosk
EXPOSE 8000
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "config.asgi:application"]
