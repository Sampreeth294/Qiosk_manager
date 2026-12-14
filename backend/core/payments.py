"""Razorpay payment gateway client (Payment Links API) and QR rendering.

The kiosk shows a QR code of a Razorpay Payment Link for the exact order
amount. The backend polls Razorpay for the link's status, so Razorpay never
needs to reach this (private) server: no public webhook URL is required.

Keys come from the environment (never commit them):
  RAZORPAY_KEY_ID      rzp_test_... (test mode) or rzp_live_... (real money)
  RAZORPAY_KEY_SECRET
"""

import base64
import json
import os
import urllib.error
import urllib.request

import segno

API_BASE = os.getenv("RAZORPAY_API_BASE", "https://api.razorpay.com/v1")
TIMEOUT_SECONDS = 10


class GatewayNotConfigured(Exception):
    pass


class GatewayError(Exception):
    pass


def _keys():
    key_id = os.getenv("RAZORPAY_KEY_ID", "").strip()
    key_secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    if not key_id or not key_secret:
        raise GatewayNotConfigured("Razorpay keys are not configured.")
    return key_id, key_secret


def is_configured():
    try:
        _keys()
    except GatewayNotConfigured:
        return False
    return True


def mode():
    """'live' only for live keys; everything else is treated as test."""
    key_id = os.getenv("RAZORPAY_KEY_ID", "").strip()
    return "live" if key_id.startswith("rzp_live_") else "test"


def _call(method, path, payload=None):
    key_id, key_secret = _keys()
    token = base64.b64encode(f"{key_id}:{key_secret}".encode()).decode()
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        f"{API_BASE}{path}",
        data=body,
        method=method,
        headers={
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode()).get("error", {}).get("description", "")
        except (ValueError, AttributeError):
            detail = ""
        raise GatewayError(f"Razorpay HTTP {exc.code}: {detail or exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise GatewayError(f"Razorpay unreachable: {exc}") from exc


def create_payment_link(*, amount_paise, reference_id, description, expire_by, notes=None):
    return _call("POST", "/payment_links", {
        "amount": amount_paise,
        "currency": "INR",
        "accept_partial": False,
        "reference_id": reference_id,
        "description": description[:2048],
        "expire_by": expire_by,
        "notify": {"sms": False, "email": False},
        "reminder_enable": False,
        "notes": notes or {},
    })


def fetch_payment_link(link_id):
    return _call("GET", f"/payment_links/{link_id}")


def cancel_payment_link(link_id):
    return _call("POST", f"/payment_links/{link_id}/cancel", {})


def paid_payment_id(link):
    """Return the captured payment id if the link is fully paid, else ''."""
    if link.get("status") != "paid":
        return ""
    if int(link.get("amount_paid") or 0) < int(link.get("amount") or 0):
        return ""
    for payment in link.get("payments") or []:
        if payment.get("status") in {"captured", "authorized"}:
            return payment.get("payment_id", "") or "paid"
    return "paid"


def qr_svg_data_uri(text):
    return segno.make(text, error="m").svg_data_uri(scale=6, border=2, dark="#0f172a")
