# Qiosk Sync API (runs on A1, the private cloud host, in the qiosk-a1 compose project).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir --retries 10 --timeout 120 -r requirements.txt \
    && useradd --system --uid 10001 --no-create-home syncapi
COPY app/ app/

USER syncapi
EXPOSE 8080
# TLS is terminated by the "edge" Nginx container; this port is never published.
CMD ["uvicorn", "app.main:app_from_env", "--factory", "--host", "0.0.0.0", "--port", "8080", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
