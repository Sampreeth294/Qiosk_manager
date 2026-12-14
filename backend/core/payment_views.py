"""Online UPI payment for kiosk orders through Razorpay Payment Links.

Flow:
  1. Kiosk creates the order (status PENDING, payment_status PENDING).
  2. POST /api/payments/upi/start/ {order_number}: creates (or reuses) a
     Razorpay Payment Link for the exact server-side order total and returns
     a QR code of it.
  3. Kiosk polls POST /api/payments/upi/status/ {order_number}; the backend
     asks Razorpay and, once the link is fully paid, marks the order PAID and
     CONFIRMED (synced to the other device like any order update).
Staff can also confirm a payment by hand (POST /api/orders/<id>/payment/).

The order_number is a random UUID known only to the kiosk that placed the
order, so it is the capability for these public endpoints.
"""

import hashlib
import logging
import uuid
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from sync.signals import explicit_capture, record_order_event

from . import payments
from .models import Order, PaymentSession, RestaurantNotification
from .order_events import broadcast_order_event
from .serializers import OrderSerializer

logger = logging.getLogger(__name__)

LINK_LIFETIME = timedelta(minutes=20)      # Razorpay needs >= 15 minutes
ORDER_PAYABLE_FOR = timedelta(minutes=30)  # older unpaid orders cannot start a payment
STATUS_POLL_INTERVAL = 3                   # seconds between Razorpay lookups per order


def _rate_limited(request, action, limit, window):
    ip_address = request.META.get("REMOTE_ADDR", "unknown")
    key = f"qiosk-rate:{action}:{hashlib.sha256(ip_address.encode()).hexdigest()}"
    if cache.add(key, 1, timeout=window):
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:
        cache.add(key, 1, timeout=window)
        return False


def _order_from_number(value):
    try:
        order_number = uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None
    return Order.objects.filter(order_number=order_number).select_related("restaurant").first()


def _session_payload(session, order):
    return {
        "order_number": str(order.order_number),
        "payment_status": order.payment_status,
        "order_status": order.status,
        "session_status": session.status if session else None,
        "amount": str(order.total_amount),
        "mode": session.mode if session else payments.mode(),
        "payment_url": session.payment_url if session and session.status == PaymentSession.Status.CREATED else None,
        "qr_svg": (
            payments.qr_svg_data_uri(session.payment_url)
            if session and session.status == PaymentSession.Status.CREATED
            else None
        ),
        "expires_at": session.expires_at.isoformat() if session else None,
    }


def mark_order_paid(order_pk, *, request=None, source="gateway", session=None, payment_id=""):
    """Mark an order PAID (and CONFIRMED if still PENDING); sync + broadcast it."""
    from .mongodb import mongo_upsert_order
    from .views import _create_restaurant_notification

    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_pk)
        if session is not None:
            session = PaymentSession.objects.select_for_update().get(pk=session.pk)
            if session.status != PaymentSession.Status.PAID:
                session.status = PaymentSession.Status.PAID
                session.gateway_payment_id = payment_id[:64]
                session.paid_at = timezone.now()
                session.save(update_fields=["status", "gateway_payment_id", "paid_at", "updated_at"])
        if order.payment_status == Order.PaymentStatus.PAID:
            return order, False
        previous_status = order.status
        order.payment_status = Order.PaymentStatus.PAID
        fields = ["payment_status", "updated_at"]
        if order.status == Order.OrderStatus.PENDING:
            order.status = Order.OrderStatus.CONFIRMED
            fields.append("status")
        with explicit_capture("order"):
            order.save(update_fields=fields)
        record_order_event(
            order,
            "ORDER_UPDATED",
            extra={"previous_status": previous_status, "payment_source": source},
        )
        order_data = OrderSerializer(order, context={"request": request}).data
        transaction.on_commit(lambda: broadcast_order_event("order.updated", order_data))

    try:
        mongo_upsert_order(order_data)
    except Exception as exc:  # reporting copy only
        logger.warning("MongoDB order upsert error: %s", exc)
    label = order.display_order_number or str(order.order_number)[:8]
    _create_restaurant_notification(
        order.restaurant_id,
        RestaurantNotification.EventType.ORDER,
        f"Order {label} paid",
        "Online UPI payment received." if source == "gateway" else "Payment confirmed by staff.",
        order.pk,
    )
    return order, True


@api_view(["GET"])
@permission_classes([AllowAny])
def payment_config_view(request):
    return Response({
        "upi_gateway": payments.is_configured(),
        "provider": "razorpay",
        "mode": payments.mode(),
    })


@api_view(["POST"])
@permission_classes([AllowAny])
@csrf_protect
def start_upi_payment_view(request):
    if _rate_limited(request, "upi-start", limit=30, window=600):
        return Response({"detail": "Too many payment attempts. Try again later."}, status=429)
    order = _order_from_number(request.data.get("order_number"))
    if order is None:
        return Response({"detail": "Order not found."}, status=404)
    if order.payment_status == Order.PaymentStatus.PAID:
        return Response(_session_payload(order.payment_sessions.first(), order))
    if order.status != Order.OrderStatus.PENDING or timezone.now() - order.created_at > ORDER_PAYABLE_FOR:
        return Response({"detail": "This order can no longer be paid online. Please pay at the counter."}, status=409)
    if not payments.is_configured():
        return Response({"detail": "Online UPI payment is not available. Please pay at the counter."}, status=503)

    amount_paise = int((order.total_amount * 100).to_integral_value())
    if amount_paise < 100:
        return Response({"detail": "Online payment needs an amount of at least ₹1."}, status=400)

    now = timezone.now()
    session = order.payment_sessions.filter(
        status=PaymentSession.Status.CREATED,
        amount_paise=amount_paise,
        expires_at__gt=now + timedelta(minutes=2),
    ).first()
    if session is None:
        expires_at = now + LINK_LIFETIME
        attempt = order.payment_sessions.count() + 1
        label = order.display_order_number or str(order.order_number)[:8]
        try:
            link = payments.create_payment_link(
                amount_paise=amount_paise,
                reference_id=f"QK{order.order_number.hex[:20]}{attempt:02d}{uuid.uuid4().hex[:6]}",
                description=f"{order.restaurant.name} order {label}",
                expire_by=int(expires_at.timestamp()),
                notes={"order_number": str(order.order_number), "token": label},
            )
        except payments.GatewayError as exc:
            logger.warning("Razorpay payment link creation failed: %s", exc)
            return Response({"detail": "The payment gateway is not reachable. Please pay at the counter."}, status=502)
        if not link.get("id") or not link.get("short_url"):
            logger.warning("Razorpay returned an unexpected payment link response.")
            return Response({"detail": "The payment gateway returned an invalid response."}, status=502)
        session = PaymentSession.objects.create(
            order=order,
            mode=payments.mode(),
            gateway_reference=link["id"],
            payment_url=link["short_url"],
            amount_paise=amount_paise,
            expires_at=expires_at,
        )
    return Response(_session_payload(session, order), status=status.HTTP_201_CREATED)


@api_view(["POST"])
@permission_classes([AllowAny])
@csrf_protect
def upi_payment_status_view(request):
    # POST so the transaction middleware commits "order paid" and its sync
    # event together.
    order = _order_from_number(request.data.get("order_number"))
    if order is None:
        return Response({"detail": "Order not found."}, status=404)
    session = order.payment_sessions.first()
    if order.payment_status == Order.PaymentStatus.PAID or session is None:
        return Response(_session_payload(session, order))

    poll_key = f"qiosk-upi-poll:{session.pk}"
    if session.status == PaymentSession.Status.CREATED and cache.add(poll_key, 1, timeout=STATUS_POLL_INTERVAL):
        try:
            link = payments.fetch_payment_link(session.gateway_reference)
        except (payments.GatewayError, payments.GatewayNotConfigured) as exc:
            logger.warning("Razorpay status check failed: %s", exc)
            link = None
        if link is not None:
            payment_id = payments.paid_payment_id(link)
            if payment_id and int(link.get("amount_paid") or 0) >= session.amount_paise:
                order, _ = mark_order_paid(order.pk, request=request, session=session, payment_id=payment_id)
                session.refresh_from_db()
            elif link.get("status") in {"expired", "cancelled"}:
                session.status = (
                    PaymentSession.Status.EXPIRED
                    if link.get("status") == "expired"
                    else PaymentSession.Status.CANCELLED
                )
                session.save(update_fields=["status", "updated_at"])
    if session.status == PaymentSession.Status.CREATED and session.expires_at <= timezone.now():
        session.status = PaymentSession.Status.EXPIRED
        session.save(update_fields=["status", "updated_at"])
    return Response(_session_payload(session, order))


@api_view(["POST"])
def confirm_payment_by_staff_view(request, pk):
    from .views import OPERATIONAL_ROLES, _membership_denial

    order = get_object_or_404(Order, pk=pk)
    denied = _membership_denial(request, order.restaurant_id, OPERATIONAL_ROLES)
    if denied:
        return denied
    if order.status == Order.OrderStatus.CANCELLED:
        return Response({"detail": "A cancelled order cannot be marked as paid."}, status=400)
    order, _ = mark_order_paid(order.pk, request=request, source="staff")
    return Response(OrderSerializer(order, context={"request": request}).data)
