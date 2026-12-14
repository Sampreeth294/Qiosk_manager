"""
HMAC-SHA256 device authentication shared by the devices and the Sync API.

Request headers:
  X-Qiosk-Device     device id ("A1")
  X-Qiosk-Timestamp  unix seconds (rejected if skew > MAX_SKEW_SECONDS)
  X-Qiosk-Nonce      random, single use (replay protection on the server)
  X-Qiosk-Signature  hex HMAC(secret, METHOD\\nPATH\\nTIMESTAMP\\nNONCE\\nsha256(body))

Response header:
  X-Qiosk-Signature  hex HMAC(secret, RESPONSE\\nSTATUS\\nREQUEST_NONCE\\nsha256(body))

Binding the response signature to the request nonce means an
acknowledgement cannot be forged or replayed from an earlier request:
A1 only marks an operation SYNCED after verifying it.
"""
import hashlib
import hmac
import secrets
import time

MAX_SKEW_SECONDS = 300


def _sha256(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def _mac(secret: str, message: str) -> str:
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def sign_request(secret, device_id, method, path, body: bytes, *, timestamp=None, nonce=None):
    timestamp = str(int(timestamp if timestamp is not None else time.time()))
    nonce = nonce or secrets.token_hex(16)
    signature = _mac(secret, "\n".join([method.upper(), path, timestamp, nonce, _sha256(body)]))
    return {
        "X-Qiosk-Device": device_id,
        "X-Qiosk-Timestamp": timestamp,
        "X-Qiosk-Nonce": nonce,
        "X-Qiosk-Signature": signature,
    }


def verify_request(secret, method, path, body: bytes, headers, *, now=None):
    """Return True when the request signature and timestamp are valid."""
    try:
        timestamp = headers["X-Qiosk-Timestamp"]
        nonce = headers["X-Qiosk-Nonce"]
        signature = headers["X-Qiosk-Signature"]
        skew = abs((now if now is not None else time.time()) - int(timestamp))
    except (KeyError, TypeError, ValueError):
        return False
    if skew > MAX_SKEW_SECONDS:
        return False
    expected = _mac(secret, "\n".join([method.upper(), path, timestamp, nonce, _sha256(body)]))
    return hmac.compare_digest(expected, signature)


def sign_response(secret, status_code, request_nonce, body: bytes):
    return _mac(secret, "\n".join(["RESPONSE", str(status_code), request_nonce, _sha256(body)]))


def verify_response(secret, status_code, request_nonce, body: bytes, signature):
    if not signature:
        return False
    expected = sign_response(secret, status_code, request_nonce, body)
    return hmac.compare_digest(expected, signature)


def secret_fingerprint(secret: str) -> str:
    return hashlib.sha256(("qiosk-device:" + secret).encode()).hexdigest() if secret else ""
