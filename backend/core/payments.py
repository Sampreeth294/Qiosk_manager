"""Online payment gateways for the kiosk (PhonePe PG, Razorpay) and QR rendering.

The kiosk shows a QR code of the gateway's hosted payment page for the exact
order amount. The backend polls the gateway for the payment state, so the
gateway never needs to reach this (private) server: no public webhook URL.

Choose the gateway with PAYMENT_GATEWAY=phonepe (default), razorpay or upi.

Direct UPI (PAYMENT_GATEWAY=upi): no gateway account needed. The QR is a
standard UPI payment request to the restaurant's own UPI ID with the exact
amount and order token filled in. Money goes straight to that account, which
gives no automatic notification, so staff confirm the payment ("Mark payment
received"); the kiosk then updates by itself.
  UPI_VPA   the restaurant's UPI ID (e.g. canteen@okaxis)
  UPI_NAME  payee name shown in the customer's UPI app
Credentials come from the environment (never commit them):

PhonePe Payment Gateway (Standard Checkout v2)
  PHONEPE_CLIENT_ID, PHONEPE_CLIENT_SECRET, PHONEPE_CLIENT_VERSION (default 1)
  PHONEPE_ENV = sandbox (test, default) | production (real money)
  PHONEPE_REDIRECT_URL  page shown on the phone after paying (optional)
  PHONEPE_PAYMENT_MODES payment options in the PhonePe window, default
                        UPI_QR,CARD (a kiosk has no UPI apps, so UPI_INTENT
                        makes no sense; NET_BANKING and UPI_INTENT can be added)

Razorpay (Payment Links)
  RAZORPAY_KEY_ID (rzp_test_... / rzp_live_...), RAZORPAY_KEY_SECRET
"""

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import segno
from django.core.cache import cache

TIMEOUT_SECONDS = 10

PHONEPE_HOSTS = {
    "sandbox": {
        "auth": "https://api-preprod.phonepe.com/apis/pg-sandbox/v1/oauth/token",
        "pg": "https://api-preprod.phonepe.com/apis/pg-sandbox",
    },
    "production": {
        "auth": "https://api.phonepe.com/apis/identity-manager/v1/oauth/token",
        "pg": "https://api.phonepe.com/apis/pg",
    },
}
RAZORPAY_API = "https://api.razorpay.com/v1"


class GatewayNotConfigured(Exception):
    pass


class GatewayError(Exception):
    pass


# --------------------------------------------------------------------------
# Common
# --------------------------------------------------------------------------

def _env(name, default=""):
    return os.getenv(name, default).strip()


def gateway():
    return _env("PAYMENT_GATEWAY", "phonepe").lower() or "phonepe"


def is_configured():
    if gateway() == "upi":
        return bool(_env("UPI_VPA"))
    if gateway() == "razorpay":
        return bool(_env("RAZORPAY_KEY_ID") and _env("RAZORPAY_KEY_SECRET"))
    return bool(_env("PHONEPE_CLIENT_ID") and _env("PHONEPE_CLIENT_SECRET"))


def mode():
    """'live' only when real money is enabled; everything else is 'test'."""
    if gateway() == "upi":
        return "live"
    if gateway() == "razorpay":
        return "live" if _env("RAZORPAY_KEY_ID").startswith("rzp_live_") else "test"
    return "live" if _env("PHONEPE_ENV", "sandbox").lower() == "production" else "test"


def _http(method, url, *, headers, body=None):
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            data = json.loads(exc.read().decode())
            detail = (
                data.get("message")
                or data.get("code")
                or (data.get("error") or {}).get("description", "")
            )
        except (ValueError, AttributeError):
            detail = ""
        raise GatewayError(f"HTTP {exc.code}: {detail or exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise GatewayError(f"gateway unreachable: {exc}") from exc


def create_checkout(*, amount_paise, reference, description, expire_seconds, notes):
    """Create a hosted payment page.

    Returns {"reference": str, "payment_url": str}. `reference` is what
    check_payment() needs later.
    """
    if not is_configured():
        raise GatewayNotConfigured(f"{gateway()} credentials are not configured.")
    if gateway() == "upi":
        return _upi_create(amount_paise, reference, notes)
    if gateway() == "razorpay":
        return _razorpay_create(amount_paise, reference, description, expire_seconds, notes)
    return _phonepe_create(amount_paise, reference, expire_seconds, notes)


def check_payment(reference):
    """Return {"state": PAID|PENDING|FAILED|EXPIRED, "amount_paid": paise, "payment_id": str}."""
    if not is_configured():
        raise GatewayNotConfigured(f"{gateway()} credentials are not configured.")
    if gateway() == "upi":
        # A personal/business UPI ID gives no payment notification to this
        # server; staff confirm the payment, which marks the order PAID.
        return {"state": "PENDING", "amount_paid": 0, "payment_id": ""}
    if gateway() == "razorpay":
        return _razorpay_check(reference)
    return _phonepe_check(reference)


def qr_svg_data_uri(text):
    return segno.make(text, error="m").svg_data_uri(scale=6, border=2, dark="#0f172a")


# --------------------------------------------------------------------------
# Direct UPI (restaurant's own UPI ID, confirmed by staff)
# --------------------------------------------------------------------------

def _upi_create(amount_paise, reference, notes):
    rupees = f"{amount_paise // 100}.{amount_paise % 100:02d}"
    query = urllib.parse.urlencode({
        "pa": _env("UPI_VPA"),
        "pn": _env("UPI_NAME", "Canteen")[:50],
        "am": rupees,
        "cu": "INR",
        "tn": f"Token {notes.get('token', '')}"[:50],
        "tr": reference[:35],
    }, quote_via=urllib.parse.quote)
    return {"reference": reference, "payment_url": f"upi://pay?{query}"}


# --------------------------------------------------------------------------
# PhonePe Payment Gateway (Standard Checkout v2)
# --------------------------------------------------------------------------

def _phonepe_hosts():
    env = _env("PHONEPE_ENV", "sandbox").lower()
    return PHONEPE_HOSTS["production" if env == "production" else "sandbox"]


def _phonepe_token():
    """OAuth token, cached until shortly before it expires."""
    cache_key = f"phonepe-token:{_env('PHONEPE_CLIENT_ID')}:{_env('PHONEPE_ENV', 'sandbox')}"
    token = cache.get(cache_key)
    if token:
        return token
    body = urllib.parse.urlencode({
        "client_id": _env("PHONEPE_CLIENT_ID"),
        "client_version": _env("PHONEPE_CLIENT_VERSION", "1") or "1",
        "client_secret": _env("PHONEPE_CLIENT_SECRET"),
        "grant_type": "client_credentials",
    }).encode()
    data = _phonepe_http_token(body)
    token = data.get("access_token")
    if not token:
        raise GatewayError("PhonePe did not return an access token.")
    expires_at = int(data.get("expires_at") or 0)
    ttl = max(60, min(expires_at - int(time.time()) - 120, 3600)) if expires_at else 600
    cache.set(cache_key, token, timeout=ttl)
    return token


def _phonepe_http_token(body):
    return _http(
        "POST",
        _phonepe_hosts()["auth"],
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        body=body,
    )


def _phonepe_call(method, path, payload=None):
    return _http(
        method,
        f"{_phonepe_hosts()['pg']}{path}",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"O-Bearer {_phonepe_token()}",
        },
        body=json.dumps(payload).encode() if payload is not None else None,
    )


def _phonepe_create(amount_paise, reference, expire_seconds, notes):
    redirect_url = _env("PHONEPE_REDIRECT_URL") or (
        _env("FRONTEND_BASE_URL", "http://localhost:8090").rstrip("/") + "/payment-done.html"
    )
    data = _phonepe_call("POST", "/checkout/v2/pay", {
        "merchantOrderId": reference,
        "amount": amount_paise,
        "expireAfter": max(300, min(int(expire_seconds), 3600)),
        "paymentFlow": {
            "type": "PG_CHECKOUT",
            "message": str(notes.get("description", ""))[:100],
            "merchantUrls": {"redirectUrl": redirect_url},
            "paymentModeConfig": {"enabledPaymentModes": _phonepe_payment_modes()},
        },
        "metaInfo": {
            "udf1": str(notes.get("order_number", ""))[:256],
            "udf2": str(notes.get("token", ""))[:256],
        },
    })
    if not data.get("redirectUrl"):
        raise GatewayError("PhonePe returned no payment page URL.")
    return {"reference": reference, "payment_url": data["redirectUrl"]}


_PHONEPE_MODES = {"UPI_QR", "UPI_INTENT", "UPI_COLLECT", "CARD", "NET_BANKING"}


def _phonepe_payment_modes():
    wanted = [m.strip().upper() for m in _env("PHONEPE_PAYMENT_MODES", "UPI_QR,CARD").split(",")]
    modes = []
    for mode_name in wanted:
        if mode_name not in _PHONEPE_MODES or any(m["type"] == mode_name for m in modes):
            continue
        entry = {"type": mode_name}
        if mode_name == "CARD":
            entry["cardTypes"] = ["DEBIT_CARD", "CREDIT_CARD"]
        modes.append(entry)
    return modes or [{"type": "UPI_QR"}]


def _phonepe_check(reference):
    data = _phonepe_call(
        "GET",
        f"/checkout/v2/order/{urllib.parse.quote(reference, safe='')}/status?details=false",
    )
    state = data.get("state")
    details = data.get("paymentDetails") or []
    completed = [d for d in details if d.get("state") == "COMPLETED"]
    if state == "COMPLETED":
        paid = sum(int(d.get("amount") or 0) for d in completed) or int(data.get("amount") or 0)
        payment_id = (completed[0].get("transactionId") if completed else "") or data.get("orderId", "")
        return {"state": "PAID", "amount_paid": paid, "payment_id": payment_id}
    if state == "FAILED":
        expired = int(data.get("expireAt") or 0) and int(data["expireAt"]) / 1000 < time.time()
        return {"state": "EXPIRED" if expired else "FAILED", "amount_paid": 0, "payment_id": ""}
    return {"state": "PENDING", "amount_paid": 0, "payment_id": ""}


# --------------------------------------------------------------------------
# Razorpay (Payment Links)
# --------------------------------------------------------------------------

def _razorpay_call(method, path, payload=None):
    token = base64.b64encode(
        f"{_env('RAZORPAY_KEY_ID')}:{_env('RAZORPAY_KEY_SECRET')}".encode()
    ).decode()
    return _http(
        method,
        f"{RAZORPAY_API}{path}",
        headers={
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        body=json.dumps(payload).encode() if payload is not None else None,
    )


def _razorpay_create(amount_paise, reference, description, expire_seconds, notes):
    data = _razorpay_call("POST", "/payment_links", {
        "amount": amount_paise,
        "currency": "INR",
        "accept_partial": False,
        "reference_id": reference[:40],
        "description": description[:2048],
        "expire_by": int(time.time()) + max(int(expire_seconds), 16 * 60),
        "notify": {"sms": False, "email": False},
        "reminder_enable": False,
        "notes": {k: str(v)[:256] for k, v in notes.items()},
    })
    if not data.get("id") or not data.get("short_url"):
        raise GatewayError("Razorpay returned no payment link.")
    return {"reference": data["id"], "payment_url": data["short_url"]}


def _razorpay_check(reference):
    link = _razorpay_call("GET", f"/payment_links/{urllib.parse.quote(reference, safe='')}")
    status = link.get("status")
    amount_paid = int(link.get("amount_paid") or 0)
    if status == "paid" and amount_paid >= int(link.get("amount") or 0):
        payment_id = next(
            (p.get("payment_id", "") for p in link.get("payments") or []
             if p.get("status") in {"captured", "authorized"}),
            "",
        )
        return {"state": "PAID", "amount_paid": amount_paid, "payment_id": payment_id or link["id"]}
    if status == "expired":
        return {"state": "EXPIRED", "amount_paid": amount_paid, "payment_id": ""}
    if status == "cancelled":
        return {"state": "FAILED", "amount_paid": amount_paid, "payment_id": ""}
    return {"state": "PENDING", "amount_paid": amount_paid, "payment_id": ""}
