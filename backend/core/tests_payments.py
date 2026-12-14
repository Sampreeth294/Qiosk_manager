import os
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from sync.models import SyncOperation

from . import payments
from .models import (
    MenuCategory,
    MenuItem,
    Order,
    PaymentSession,
    Restaurant,
    RestaurantMembership,
)

TEST_KEYS = {"RAZORPAY_KEY_ID": "rzp_test_dummy", "RAZORPAY_KEY_SECRET": "dummy-secret"}


class FakeRazorpay:
    """Stands in for the Razorpay HTTP API."""

    def __init__(self):
        self.links = {}
        self.created = []

    def __call__(self, method, path, payload=None):
        if method == "POST" and path == "/payment_links":
            link_id = f"plink_{len(self.links) + 1}"
            self.links[link_id] = {
                "id": link_id,
                "short_url": f"https://rzp.io/i/{link_id}",
                "amount": payload["amount"],
                "amount_paid": 0,
                "status": "created",
                "payments": [],
            }
            self.created.append(payload)
            return dict(self.links[link_id])
        if method == "GET" and path.startswith("/payment_links/"):
            return dict(self.links[path.rsplit("/", 1)[1]])
        raise AssertionError(f"unexpected call {method} {path}")

    def pay(self, link_id, amount=None):
        link = self.links[link_id]
        link["amount_paid"] = link["amount"] if amount is None else amount
        link["status"] = "paid" if link["amount_paid"] >= link["amount"] else "partially_paid"
        link["payments"] = [{"payment_id": "pay_test123", "status": "captured"}]


@mock.patch.dict(os.environ, TEST_KEYS)
class UpiGatewayPaymentTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.fake = FakeRazorpay()
        patcher = mock.patch.object(payments, "_call", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.restaurant = Restaurant.objects.create(name="Pay Canteen", address="1 Pay Street")
        category = MenuCategory.objects.create(restaurant=self.restaurant, name="Meals")
        self.item = MenuItem.objects.create(category=category, name="Thali", price="60.00")

    def _order(self, quantity=2):
        response = self.client.post(
            "/api/orders/create/",
            {
                "restaurant": str(self.restaurant.pk),
                "order_type": "TAKEAWAY",
                "items": [{"menu_item": str(self.item.pk), "quantity": quantity}],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def _start(self, order_number):
        return self.client.post("/api/payments/upi/start/", {"order_number": order_number}, format="json")

    def _status(self, order_number):
        cache.clear()  # skip the 3-second poll throttle
        return self.client.post("/api/payments/upi/status/", {"order_number": order_number}, format="json")

    def test_config_reports_test_mode(self):
        data = self.client.get("/api/payments/config/").json()
        self.assertEqual(data, {"upi_gateway": True, "provider": "razorpay", "mode": "test"})

    def test_start_creates_link_for_server_side_total_with_qr(self):
        order = self._order(quantity=2)
        response = self._start(order["order_number"])
        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(self.fake.created[0]["amount"], 12000)  # 2 x 60.00 in paise
        self.assertEqual(self.fake.created[0]["currency"], "INR")
        self.assertFalse(self.fake.created[0]["accept_partial"])
        self.assertTrue(data["qr_svg"].startswith("data:image/svg+xml"))
        self.assertEqual(data["payment_url"], "https://rzp.io/i/plink_1")
        self.assertEqual(data["payment_status"], "PENDING")
        self.assertEqual(data["mode"], "test")

    def test_start_twice_reuses_the_same_link(self):
        order = self._order()
        self._start(order["order_number"])
        self._start(order["order_number"])
        self.assertEqual(len(self.fake.created), 1)
        self.assertEqual(PaymentSession.objects.count(), 1)

    def test_unpaid_status_keeps_order_pending(self):
        order = self._order()
        self._start(order["order_number"])
        data = self._status(order["order_number"]).json()
        self.assertEqual(data["payment_status"], "PENDING")
        self.assertEqual(data["order_status"], "PENDING")

    def test_paid_link_confirms_order_and_records_sync_event(self):
        order = self._order()
        self._start(order["order_number"])
        self.fake.pay("plink_1")
        data = self._status(order["order_number"]).json()
        self.assertEqual(data["payment_status"], "PAID")
        self.assertEqual(data["order_status"], "CONFIRMED")
        self.assertIsNone(data["qr_svg"])

        db_order = Order.objects.get(order_number=order["order_number"])
        self.assertEqual(db_order.payment_status, Order.PaymentStatus.PAID)
        session = PaymentSession.objects.get()
        self.assertEqual(session.status, PaymentSession.Status.PAID)
        self.assertEqual(session.gateway_payment_id, "pay_test123")
        self.assertTrue(
            SyncOperation.objects.filter(
                entity_type="order",
                entity_id=str(db_order.pk),
                event_type="ORDER_UPDATED",
            ).exists()
        )

    def test_partial_payment_does_not_confirm(self):
        order = self._order()
        self._start(order["order_number"])
        self.fake.pay("plink_1", amount=500)
        data = self._status(order["order_number"]).json()
        self.assertEqual(data["payment_status"], "PENDING")

    def test_unknown_or_malformed_order_number(self):
        self.assertEqual(self._start("not-a-uuid").status_code, 404)
        self.assertEqual(self._start("00000000-0000-0000-0000-000000000000").status_code, 404)

    def test_old_order_cannot_start_payment(self):
        order = self._order()
        Order.objects.filter(order_number=order["order_number"]).update(
            created_at=timezone.now() - timedelta(hours=2)
        )
        self.assertEqual(self._start(order["order_number"]).status_code, 409)

    def test_not_configured_returns_503(self):
        order = self._order()
        with mock.patch.dict(os.environ, {"RAZORPAY_KEY_ID": "", "RAZORPAY_KEY_SECRET": ""}):
            response = self._start(order["order_number"])
        self.assertEqual(response.status_code, 503)

    def test_gateway_down_returns_502(self):
        order = self._order()
        with mock.patch.object(payments, "_call", side_effect=payments.GatewayError("down")):
            response = self._start(order["order_number"])
        self.assertEqual(response.status_code, 502)
        self.assertFalse(PaymentSession.objects.exists())


@mock.patch.dict(os.environ, TEST_KEYS)
class StaffPaymentConfirmationTests(APITestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(name="Counter Canteen", address="2 Pay Street")
        category = MenuCategory.objects.create(restaurant=self.restaurant, name="Snacks")
        item = MenuItem.objects.create(category=category, name="Samosa", price="15.00")
        response = self.client.post(
            "/api/orders/create/",
            {
                "restaurant": str(self.restaurant.pk),
                "order_type": "TAKEAWAY",
                "items": [{"menu_item": str(item.pk), "quantity": 1}],
            },
            format="json",
        )
        self.order = Order.objects.get(order_number=response.json()["order_number"])
        self.staff = get_user_model().objects.create_user(username="cashier", password="test-password")

    def test_anonymous_cannot_confirm_payment(self):
        response = self.client.post(f"/api/orders/{self.order.pk}/payment/")
        self.assertIn(response.status_code, (401, 403))
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PENDING)

    def test_non_member_cannot_confirm_payment(self):
        self.client.force_login(self.staff)
        response = self.client.post(f"/api/orders/{self.order.pk}/payment/")
        self.assertEqual(response.status_code, 403)

    def test_staff_member_confirms_payment(self):
        RestaurantMembership.objects.create(
            user=self.staff,
            restaurant=self.restaurant,
            role=RestaurantMembership.Role.STAFF,
        )
        self.client.force_login(self.staff)
        response = self.client.post(f"/api/orders/{self.order.pk}/payment/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["payment_status"], "PAID")
        self.assertEqual(response.json()["status"], "CONFIRMED")
