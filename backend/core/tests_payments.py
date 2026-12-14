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

RAZORPAY_ENV = {
    "PAYMENT_GATEWAY": "razorpay",
    "RAZORPAY_KEY_ID": "rzp_test_dummy",
    "RAZORPAY_KEY_SECRET": "dummy-secret",
}
PHONEPE_ENV = {
    "PAYMENT_GATEWAY": "phonepe",
    "PHONEPE_CLIENT_ID": "TEST-CLIENT",
    "PHONEPE_CLIENT_SECRET": "dummy-secret",
    "PHONEPE_CLIENT_VERSION": "1",
    "PHONEPE_ENV": "sandbox",
}
TEST_KEYS = PHONEPE_ENV


class FakeRazorpay:
    """Stands in for the Razorpay Payment Links API."""

    def __init__(self):
        self.links = {}
        self.created = []

    def patches(self):
        return [mock.patch.object(payments, "_razorpay_call", self)]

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

    def first_reference(self):
        return next(iter(self.links))

    def pay(self, reference, amount=None):
        link = self.links[reference]
        link["amount_paid"] = link["amount"] if amount is None else amount
        link["status"] = "paid" if link["amount_paid"] >= link["amount"] else "partially_paid"
        link["payments"] = [{"payment_id": "pay_test123", "status": "captured"}]

    def fail(self, reference):
        self.links[reference]["status"] = "cancelled"

    def expected_payment_id(self):
        return "pay_test123"


class FakePhonePe:
    """Stands in for the PhonePe PG Standard Checkout v2 API."""

    def __init__(self):
        self.orders = {}
        self.created = []
        self.token_requests = 0

    def patches(self):
        return [
            mock.patch.object(payments, "_phonepe_call", self),
            mock.patch.object(payments, "_phonepe_http_token", self.token),
        ]

    def token(self, body):
        self.token_requests += 1
        assert b"grant_type=client_credentials" in body
        return {"access_token": "tok", "expires_at": int(timezone.now().timestamp()) + 3600, "token_type": "O-Bearer"}

    def __call__(self, method, path, payload=None):
        payments._phonepe_token()  # every real call needs a token
        if method == "POST" and path == "/checkout/v2/pay":
            ref = payload["merchantOrderId"]
            assert len(ref) <= 63 and ref.replace("-", "").replace("_", "").isalnum()
            assert 300 <= payload["expireAfter"] <= 3600
            assert payload["paymentFlow"]["type"] == "PG_CHECKOUT"
            self.orders[ref] = {"state": "PENDING", "amount": payload["amount"], "paymentDetails": []}
            self.created.append(payload)
            return {"orderId": f"OMO{len(self.orders)}", "state": "PENDING", "redirectUrl": f"https://mercury-uat.phonepe.com/transact/uat_v2?token={ref}"}
        if method == "GET" and path.startswith("/checkout/v2/order/"):
            ref = path.split("/")[4]
            return dict(self.orders[ref], orderId="OMO1")
        raise AssertionError(f"unexpected call {method} {path}")

    def first_reference(self):
        return next(iter(self.orders))

    def pay(self, reference, amount=None):
        order = self.orders[reference]
        paid = order["amount"] if amount is None else amount
        order["paymentDetails"] = [{"transactionId": "OM_test123", "state": "COMPLETED", "amount": paid, "paymentMode": "UPI_QR"}]
        order["state"] = "COMPLETED" if paid >= order["amount"] else "PENDING"

    def fail(self, reference):
        self.orders[reference]["state"] = "FAILED"
        self.orders[reference]["expireAt"] = int(timezone.now().timestamp() * 1000) + 600_000

    def expected_payment_id(self):
        return "OM_test123"


class GatewayPaymentTestsMixin:
    ENV = None
    FAKE = None
    PROVIDER = None

    def setUp(self):
        cache.clear()
        env_patch = mock.patch.dict(os.environ, self.ENV)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.fake = self.FAKE()
        for patcher in self.fake.patches():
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
        cache.delete_many([k for k in [f"qiosk-upi-poll:{s.pk}" for s in PaymentSession.objects.all()]])
        return self.client.post("/api/payments/upi/status/", {"order_number": order_number}, format="json")

    def test_config_reports_gateway_in_test_mode(self):
        data = self.client.get("/api/payments/config/").json()
        self.assertEqual(data, {"upi_gateway": True, "provider": self.PROVIDER.lower(), "mode": "test"})

    def test_start_creates_payment_for_server_side_total_with_qr(self):
        order = self._order(quantity=2)
        response = self._start(order["order_number"])
        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(self.fake.created[0]["amount"], 12000)  # 2 x 60.00 in paise
        self.assertTrue(data["qr_svg"].startswith("data:image/svg+xml"))
        self.assertTrue(data["payment_url"].startswith("https://"))
        self.assertEqual(data["payment_status"], "PENDING")
        self.assertEqual(data["mode"], "test")
        self.assertEqual(data["provider"], self.PROVIDER)
        self.assertEqual(PaymentSession.objects.get().provider, self.PROVIDER)

    def test_start_twice_reuses_the_same_payment(self):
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
        self.assertEqual(data["session_status"], "CREATED")

    def test_paid_confirms_order_and_records_sync_event(self):
        order = self._order()
        self._start(order["order_number"])
        self.fake.pay(self.fake.first_reference())
        data = self._status(order["order_number"]).json()
        self.assertEqual(data["payment_status"], "PAID")
        self.assertEqual(data["order_status"], "CONFIRMED")
        self.assertIsNone(data["qr_svg"])

        db_order = Order.objects.get(order_number=order["order_number"])
        self.assertEqual(db_order.payment_status, Order.PaymentStatus.PAID)
        session = PaymentSession.objects.get()
        self.assertEqual(session.status, PaymentSession.Status.PAID)
        self.assertEqual(session.gateway_payment_id, self.fake.expected_payment_id())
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
        self.fake.pay(self.fake.first_reference(), amount=500)
        data = self._status(order["order_number"]).json()
        self.assertEqual(data["payment_status"], "PENDING")

    def test_failed_payment_lets_customer_retry_with_new_qr(self):
        order = self._order()
        self._start(order["order_number"])
        self.fake.fail(self.fake.first_reference())
        data = self._status(order["order_number"]).json()
        self.assertEqual(data["session_status"], "FAILED")
        self.assertEqual(data["payment_status"], "PENDING")
        retry = self._start(order["order_number"])
        self.assertEqual(retry.status_code, 201)
        self.assertEqual(len(self.fake.created), 2)
        self.assertEqual(retry.json()["session_status"], "CREATED")

    def test_unknown_or_malformed_order_number(self):
        self.assertEqual(self._start("not-a-uuid").status_code, 404)
        self.assertEqual(self._start("00000000-0000-0000-0000-000000000000").status_code, 404)

    def test_old_order_cannot_start_payment(self):
        order = self._order()
        Order.objects.filter(order_number=order["order_number"]).update(
            created_at=timezone.now() - timedelta(hours=2)
        )
        self.assertEqual(self._start(order["order_number"]).status_code, 409)

    def test_gateway_down_returns_502(self):
        order = self._order()
        with mock.patch.object(payments, "create_checkout", side_effect=payments.GatewayError("down")):
            response = self._start(order["order_number"])
        self.assertEqual(response.status_code, 502)
        self.assertFalse(PaymentSession.objects.exists())


class PhonePeGatewayPaymentTests(GatewayPaymentTestsMixin, APITestCase):
    ENV = PHONEPE_ENV
    FAKE = FakePhonePe
    PROVIDER = "PHONEPE"

    def test_token_is_cached_between_calls(self):
        order = self._order()
        self._start(order["order_number"])
        self._status(order["order_number"])
        self._status(order["order_number"])
        self.assertEqual(self.fake.token_requests, 1)

    def test_not_configured_returns_503(self):
        order = self._order()
        with mock.patch.dict(os.environ, {"PHONEPE_CLIENT_ID": "", "PHONEPE_CLIENT_SECRET": ""}):
            response = self._start(order["order_number"])
        self.assertEqual(response.status_code, 503)

    def test_kiosk_offers_only_upi_qr_and_card_by_default(self):
        order = self._order()
        self._start(order["order_number"])
        modes = self.fake.created[0]["paymentFlow"]["paymentModeConfig"]["enabledPaymentModes"]
        self.assertEqual(
            modes,
            [{"type": "UPI_QR"}, {"type": "CARD", "cardTypes": ["DEBIT_CARD", "CREDIT_CARD"]}],
        )

    def test_payment_modes_setting_filters_unknown_values(self):
        with mock.patch.dict(os.environ, {"PHONEPE_PAYMENT_MODES": "net_banking, bogus, UPI_QR"}):
            self.assertEqual(
                payments._phonepe_payment_modes(),
                [{"type": "NET_BANKING"}, {"type": "UPI_QR"}],
            )

    def test_production_env_is_live_mode(self):
        with mock.patch.dict(os.environ, {"PHONEPE_ENV": "production"}):
            self.assertEqual(payments.mode(), "live")
            self.assertIn("api.phonepe.com", payments._phonepe_hosts()["pg"])


class RazorpayGatewayPaymentTests(GatewayPaymentTestsMixin, APITestCase):
    ENV = RAZORPAY_ENV
    FAKE = FakeRazorpay
    PROVIDER = "RAZORPAY"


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


@mock.patch.dict(os.environ, {"PAYMENT_GATEWAY": "upi", "UPI_VPA": "canteen@okaxis", "UPI_NAME": "RVCE Canteen"})
class DirectUpiPaymentTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.restaurant = Restaurant.objects.create(name="UPI Canteen", address="3 Pay Street")
        category = MenuCategory.objects.create(restaurant=self.restaurant, name="Meals")
        self.item = MenuItem.objects.create(category=category, name="Dosa", price="45.50")
        response = self.client.post(
            "/api/orders/create/",
            {
                "restaurant": str(self.restaurant.pk),
                "order_type": "TAKEAWAY",
                "items": [{"menu_item": str(self.item.pk), "quantity": 2}],
            },
            format="json",
        )
        self.order_number = response.json()["order_number"]

    def _status(self):
        cache.clear()
        return self.client.post("/api/payments/upi/status/", {"order_number": self.order_number}, format="json").json()

    def test_qr_is_upi_request_to_own_id_with_exact_amount(self):
        response = self.client.post("/api/payments/upi/start/", {"order_number": self.order_number}, format="json")
        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(data["provider"], "UPI")
        self.assertEqual(data["mode"], "live")
        url = data["payment_url"]
        self.assertTrue(url.startswith("upi://pay?"))
        self.assertIn("pa=canteen%40okaxis", url)
        self.assertIn("am=91.00", url)
        self.assertIn("cu=INR", url)
        self.assertTrue(data["qr_svg"].startswith("data:image/svg+xml"))

    def test_stays_pending_until_staff_confirm_then_kiosk_sees_paid(self):
        self.client.post("/api/payments/upi/start/", {"order_number": self.order_number}, format="json")
        self.assertEqual(self._status()["payment_status"], "PENDING")

        staff = get_user_model().objects.create_user(username="upi-cashier", password="test-password")
        RestaurantMembership.objects.create(
            user=staff, restaurant=self.restaurant, role=RestaurantMembership.Role.STAFF,
        )
        order = Order.objects.get(order_number=self.order_number)
        cashier = self.client_class()
        cashier.force_login(staff)
        self.assertEqual(cashier.post(f"/api/orders/{order.pk}/payment/").status_code, 200)

        data = self._status()
        self.assertEqual(data["payment_status"], "PAID")
        self.assertEqual(data["order_status"], "CONFIRMED")

    def test_missing_upi_id_returns_503(self):
        with mock.patch.dict(os.environ, {"UPI_VPA": ""}):
            response = self.client.post("/api/payments/upi/start/", {"order_number": self.order_number}, format="json")
        self.assertEqual(response.status_code, 503)
