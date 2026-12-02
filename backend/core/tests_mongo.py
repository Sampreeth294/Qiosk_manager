"""
Tests for the MongoDB-specific layer: transactions middleware, the
$unionWith compatibility shim, document locks, CheckConstraint enforcement
and ObjectId handling. Requires MongoDB running as a replica set.
"""
import threading
from decimal import Decimal
from unittest import mock

from bson import ObjectId
from django.db import DatabaseError, IntegrityError, close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase
from django_mongodb_backend.transaction import atomic as mongo_atomic
from pymongo.errors import OperationFailure

from core.models import Ingredient, MenuCategory, MenuItem, Order, Restaurant
from core.mongo_compat import rewrite_pipeline
from core.mongo_transactions import MongoTransactionMiddleware, is_transient


class MongoCompatShimTests(TestCase):
    def setUp(self):
        self.active = Restaurant.objects.create(name="Active", address="a")
        self.inactive = Restaurant.objects.create(name="Closed", address="b", is_active=False)
        Ingredient.objects.create(restaurant=self.active, name="Rice", unit="kg")
        Ingredient.objects.create(restaurant=self.inactive, name="Dal", unit="kg")

    def test_queries_return_the_same_results_inside_a_transaction(self):
        active = Restaurant.objects.filter(is_active=True)
        nobody = Restaurant.objects.filter(name="nobody")
        cases = {
            "count": lambda: Ingredient.objects.count(),
            "empty count": lambda: Ingredient.objects.filter(name="x").count(),
            "exists": lambda: Ingredient.objects.filter(name="Rice").exists(),
            "empty exists": lambda: Ingredient.objects.filter(name="x").exists(),
            "subquery": lambda: sorted(i.name for i in Ingredient.objects.filter(restaurant__in=active)),
            "empty subquery": lambda: list(Ingredient.objects.filter(restaurant__in=nobody)),
            "count over subquery": lambda: Ingredient.objects.filter(restaurant__in=active).count(),
            "count over empty subquery": lambda: Ingredient.objects.filter(restaurant__in=nobody).count(),
        }
        for name, query in cases.items():
            outside = query()
            with mongo_atomic():
                inside = query()
            self.assertEqual(inside, outside, name)

    def test_rewrite_removes_unionwith_and_patches_subquery_fallback(self):
        pipeline = [
            {
                "$lookup": {
                    "as": "__subquery0",
                    "from": "core_restaurant",
                    "pipeline": [
                        {"$group": {"_id": None, "subquery_results": {"$addToSet": "$_id"}}},
                        {"$unionWith": {"pipeline": [{"$documents": [{"subquery_results": []}]}]}},
                        {"$limit": 1},
                        {"$project": {"_id": "$subquery_results"}},
                    ],
                }
            },
            {"$set": {"__subquery0": {"$cond": {"if": True, "then": {}, "else": 1}}}},
            {"$unionWith": {"pipeline": [{"$documents": [{}]}]}},
            {"$limit": 1},
        ]
        rewritten = rewrite_pipeline(pipeline)
        self.assertNotIn("$unionWith", str(rewritten))
        self.assertEqual(rewritten[1]["$set"]["__subquery0"]["$cond"]["then"], {"$literal": {"_id": []}})
        self.assertEqual(len(rewritten), 2)

    def test_real_union_queries_are_left_alone(self):
        stage = {"$unionWith": {"coll": "core_restaurant", "pipeline": []}}
        self.assertEqual(rewrite_pipeline([stage, {"$limit": 1}]), [stage, {"$limit": 1}])


class CheckConstraintEnforcementTests(TestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(name="R", address="a")

    def test_violating_save_raises_integrity_error_and_is_not_stored(self):
        with self.assertRaises(IntegrityError):
            Ingredient.objects.create(
                restaurant=self.restaurant, name="Salt", unit="kg", current_quantity=Decimal("-1")
            )
        self.assertFalse(Ingredient.objects.filter(name="Salt").exists())

    def test_valid_save_passes(self):
        Ingredient.objects.create(restaurant=self.restaurant, name="Salt", unit="kg", current_quantity=Decimal("3"))


class TransactionMiddlewareTests(TestCase):
    def setUp(self):
        self.request = mock.Mock(method="POST", path="/api/x/")

    def test_error_response_rolls_back_writes(self):
        def view(request):
            Restaurant.objects.create(name="Ghost", address="x")
            return mock.Mock(status_code=400)

        response = MongoTransactionMiddleware(lambda r: None).process_view(self.request, view, (), {})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Restaurant.objects.filter(name="Ghost").exists())

    def test_transient_conflict_is_retried(self):
        calls = []
        transient = OperationFailure("WriteConflict", code=112, details={"errorLabels": ["TransientTransactionError"]})

        def view(request):
            calls.append(1)
            if len(calls) == 1:
                raise DatabaseError("conflict") from transient
            Restaurant.objects.create(name="Retried", address="x")
            return mock.Mock(status_code=201)

        response = MongoTransactionMiddleware(lambda r: None).process_view(self.request, view, (), {})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(calls), 2)
        self.assertEqual(Restaurant.objects.filter(name="Retried").count(), 1)

    def test_non_transient_errors_are_not_retried(self):
        self.assertFalse(is_transient(DatabaseError("boom")))

    def test_safe_methods_are_not_wrapped(self):
        self.request.method = "GET"
        self.assertIsNone(MongoTransactionMiddleware(lambda r: None).process_view(self.request, lambda r: None, (), {}))


class ObjectIdApiTests(TestCase):
    def test_malformed_and_unknown_ids_are_404_or_400(self):
        self.assertEqual(self.client.patch("/api/orders/12/status/").status_code, 404)  # not an ObjectId
        response = self.client.get("/api/public/live-display/", {"restaurant_id": "12"})
        self.assertEqual(response.status_code, 400)

    def test_ids_are_serialized_as_strings(self):
        restaurant = Restaurant.objects.create(name="Shown", address="x")
        payload = self.client.get("/api/public/restaurants/").json()
        self.assertEqual(payload, [{"id": str(restaurant.pk), "name": "Shown"}])
        self.assertTrue(ObjectId.is_valid(payload[0]["id"]))


class ConcurrentOrderNumberTests(TransactionTestCase):
    """Real concurrency: simultaneous orders must never share a display number."""

    def test_parallel_orders_get_distinct_display_numbers(self):
        restaurant = Restaurant.objects.create(name="Busy", address="x")
        category = MenuCategory.objects.create(restaurant=restaurant, name="Main")
        item = MenuItem.objects.create(category=category, name="Dosa", price=Decimal("50"))
        body = {"restaurant": str(restaurant.pk), "order_type": "TAKEAWAY",
                "items": [{"menu_item": str(item.pk), "quantity": 1}]}
        statuses = []
        barrier = threading.Barrier(6)

        def place_order():
            try:
                client = Client()
                barrier.wait()
                statuses.append(client.post("/api/orders/create/", body, content_type="application/json").status_code)
            finally:
                close_old_connections()
                connection.close()

        threads = [threading.Thread(target=place_order) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(statuses, [201] * 6)
        numbers = list(Order.objects.filter(restaurant=restaurant).values_list("display_order_number", flat=True))
        self.assertEqual(len(numbers), 6)
        self.assertEqual(len(set(numbers)), 6, numbers)
        self.assertEqual(sorted(numbers), ["A-01", "A-02", "A-03", "A-04", "A-05", "A-06"])
