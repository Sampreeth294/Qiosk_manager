"""Inbound synchronization handlers for all tracked Qiosk business models.

Guarantees:
- Upserts by the source record's exact MongoDB ObjectId primary key and FK IDs.
- Runs inside `explicit_capture(...)` for all tracked entity types so inbound
  writes never emit new outbound SyncOperation rows (no echo loops).
- Enforces A1 authority for catalog/admin entities, append-only delta semantics
  for stock movements, and forward-only status & payment_status rules for orders.
"""
from datetime import date, datetime, time
from decimal import Decimal

from django.db import IntegrityError

from core.ids import is_object_id, to_object_id
from core.models import (
    Expense,
    FoodRating,
    Ingredient,
    MenuCategory,
    MenuItem,
    MenuVote,
    MenuVotingPeriod,
    Order,
    OrderItem,
    PurchaseOrder,
    PurchaseOrderLine,
    Restaurant,
    RestaurantSetting,
    StockMovement,
    Supplier,
)

from .inbound import InboundConflict, InboundRejected, register_handler
from .media import queue_download
from .models import Device
from .signals import TRACKED, explicit_capture

ALL_TRACKED_ENTITY_TYPES = tuple(entity_type for entity_type, _ in TRACKED.values())

ORDER_STATUS_RANK = {
    Order.OrderStatus.PENDING: 0,
    Order.OrderStatus.CONFIRMED: 1,
    Order.OrderStatus.PREPARING: 2,
    Order.OrderStatus.READY: 3,
    Order.OrderStatus.COMPLETED: 4,
}

PAYMENT_STATUS_RANK = {
    Order.PaymentStatus.PENDING: 0,
    Order.PaymentStatus.FAILED: 1,
    Order.PaymentStatus.PAID: 2,
}


def _oid(value, label="id"):
    text = str(value or "")
    if not is_object_id(text):
        raise InboundRejected(f"Invalid ObjectId for {label}: {value!r}")
    return to_object_id(text)


def _opt_oid(value, label="id"):
    if value in (None, ""):
        return None
    return _oid(value, label=label)


def _decimal(value, default="0"):
    return Decimal(str(default if value is None else value))


def _dt(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _date(value):
    if not value:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value))


def _time(value):
    if not value:
        return None
    if isinstance(value, time):
        return value
    return time.fromisoformat(str(value))


def _require_server_source(event, label):
    source = Device.objects.filter(device_id=event.source_device_id).first()
    if source is not None and source.role != Device.Role.SERVER:
        raise InboundConflict(
            f"Only the main server (SERVER) may modify {label}; rejected from {event.source_device_id}."
        )


def _is_delete(event):
    return event.event_type.endswith("_DELETED")


def _upsert_by_pk(model, pk, defaults):
    with explicit_capture(*ALL_TRACKED_ENTITY_TYPES):
        obj = model.objects.filter(pk=pk).first()
        if obj is None:
            obj = model(pk=pk, **defaults)
        else:
            for field, val in defaults.items():
                setattr(obj, field, val)
        obj.save()
        return obj


def _delete_by_pk(model, pk, deactivate_only=False):
    with explicit_capture(*ALL_TRACKED_ENTITY_TYPES):
        obj = model.objects.filter(pk=pk).first()
        if obj is None:
            return
        if deactivate_only and hasattr(obj, "is_active"):
            obj.is_active = False
            obj.save(update_fields=["is_active"])
            return
        try:
            obj.delete()
        except IntegrityError:
            if hasattr(obj, "is_active"):
                obj.is_active = False
                obj.save(update_fields=["is_active"])
            else:
                raise


# ------------------------------------------------------------------ handlers

def _handle_restaurant(event):
    _require_server_source(event, "restaurants")
    oid = _oid(event.entity_id, "restaurant")
    if _is_delete(event):
        _delete_by_pk(Restaurant, oid, deactivate_only=True)
        return
    p = event.payload
    _upsert_by_pk(
        Restaurant,
        oid,
        {
            "name": p["name"],
            "address": p["address"],
            "phone_number": p.get("phone_number", ""),
            "is_active": bool(p.get("is_active", True)),
        },
    )


def _handle_restaurant_setting(event):
    _require_server_source(event, "restaurant settings")
    oid = _oid(event.entity_id, "restaurant_setting")
    if _is_delete(event):
        _delete_by_pk(RestaurantSetting, oid)
        return
    p = event.payload
    restaurant_id = _oid(p["restaurant_id"], "restaurant_id")
    with explicit_capture(*ALL_TRACKED_ENTITY_TYPES):
        # OneToOneField on restaurant: reuse existing row for that restaurant if PK differs.
        existing_for_rest = RestaurantSetting.objects.filter(restaurant_id=restaurant_id).exclude(pk=oid).first()
        if existing_for_rest is not None:
            existing_for_rest.delete()
    _upsert_by_pk(
        RestaurantSetting,
        oid,
        {
            "restaurant_id": restaurant_id,
            "restaurant_name": p.get("restaurant_name", ""),
            "contact_email": p.get("contact_email", ""),
            "phone": p.get("phone", ""),
            "address": p.get("address", ""),
            "currency": p.get("currency", "INR"),
            "timezone": p.get("timezone", "UTC"),
            "auto_accept_orders": bool(p.get("auto_accept_orders", True)),
            "allow_customer_cancellation": bool(p.get("allow_customer_cancellation", True)),
            "order_notifications": bool(p.get("order_notifications", True)),
            "low_stock_notifications": bool(p.get("low_stock_notifications", True)),
            "email_notifications": bool(p.get("email_notifications", False)),
            "sound_alerts": bool(p.get("sound_alerts", True)),
            "menu_voting_enabled": bool(p.get("menu_voting_enabled", True)),
        },
    )


def _handle_menu_category(event):
    _require_server_source(event, "menu categories")
    oid = _oid(event.entity_id, "menu_category")
    if _is_delete(event):
        _delete_by_pk(MenuCategory, oid)
        return
    p = event.payload
    _upsert_by_pk(
        MenuCategory,
        oid,
        {
            "restaurant_id": _oid(p["restaurant_id"], "restaurant_id"),
            "name": p["name"],
            "description": p.get("description", ""),
            "is_active": bool(p.get("is_active", True)),
        },
    )


def _handle_menu_item(event):
    _require_server_source(event, "menu items")
    oid = _oid(event.entity_id, "menu_item")
    if _is_delete(event):
        _delete_by_pk(MenuItem, oid, deactivate_only=True)
        return
    p = event.payload
    _upsert_by_pk(
        MenuItem,
        oid,
        {
            "category_id": _oid(p["category_id"], "category_id"),
            "name": p["name"],
            "description": p.get("description", ""),
            "price": _decimal(p["price"]),
            "image": p.get("image") or "",
            "is_active": bool(p.get("is_active", True)),
        },
    )
    if p.get("image") and p.get("image_sha256"):
        # The picture itself comes from the Sync API too; the worker fetches it.
        queue_download(p["image"], p["image_sha256"])


def _handle_supplier(event):
    _require_server_source(event, "suppliers")
    oid = _oid(event.entity_id, "supplier")
    if _is_delete(event):
        _delete_by_pk(Supplier, oid, deactivate_only=True)
        return
    p = event.payload
    _upsert_by_pk(
        Supplier,
        oid,
        {
            "restaurant_id": _oid(p["restaurant_id"], "restaurant_id"),
            "name": p["name"],
            "contact_name": p.get("contact_name", ""),
            "email": p.get("email", ""),
            "phone": p.get("phone", ""),
            "category": p.get("category", ""),
            "is_active": bool(p.get("is_active", True)),
        },
    )


def _handle_ingredient(event):
    _require_server_source(event, "ingredients")
    oid = _oid(event.entity_id, "ingredient")
    if _is_delete(event):
        _delete_by_pk(Ingredient, oid, deactivate_only=True)
        return
    p = event.payload
    existing = Ingredient.objects.filter(pk=oid).first()
    defaults = {
        "restaurant_id": _oid(p["restaurant_id"], "restaurant_id"),
        "supplier_id": _opt_oid(p.get("supplier_id"), "supplier_id"),
        "name": p["name"],
        "sku": p.get("sku", ""),
        "description": p.get("description", ""),
        "category": p.get("category", ""),
        "unit": p["unit"],
        "minimum_quantity": _decimal(p.get("minimum_quantity", "0")),
        "unit_cost": _decimal(p.get("unit_cost", "0")),
        "is_active": bool(p.get("is_active", True)),
    }
    if existing is None:
        # Initial snapshot / creation sets starting stock only.
        defaults["current_quantity"] = _decimal(p.get("current_quantity", "0"))
    # Existing ingredient keeps its local current_quantity; never overwritten.
    _upsert_by_pk(Ingredient, oid, defaults)


def _handle_stock_movement(event):
    if event.event_type in ("STOCK_MOVEMENT_UPDATED", "STOCK_MOVEMENT_DELETED"):
        raise InboundConflict("Stock movements are append-only and immutable.")
    oid = _oid(event.entity_id, "stock_movement")
    if StockMovement.objects.filter(pk=oid).exists():
        return
    p = event.payload
    idem_key = p.get("idempotency_key") or None
    if idem_key:
        existing_idem = StockMovement.objects.filter(idempotency_key=idem_key).first()
        if existing_idem is not None:
            if existing_idem.pk == oid:
                return
            raise InboundConflict("Duplicate stock movement idempotency_key with different entity ID.")
    ingredient_id = _oid(p["ingredient_id"], "ingredient_id")
    ingredient = Ingredient.objects.filter(pk=ingredient_id).first()
    if ingredient is None:
        raise InboundConflict(f"Ingredient {ingredient_id} not found for stock movement.")

    delta = _decimal(p["quantity_delta"])
    before = ingredient.current_quantity
    after = before + delta
    if after < 0:
        raise InboundConflict(
            f"Stock movement delta {delta} would reduce {ingredient.name} stock below zero ({after})."
        )

    with explicit_capture(*ALL_TRACKED_ENTITY_TYPES):
        ingredient.current_quantity = after
        ingredient.save(update_fields=["current_quantity", "updated_at"])
        StockMovement.objects.create(
            pk=oid,
            ingredient=ingredient,
            purchase_order_line_id=_opt_oid(p.get("purchase_order_line_id"), "purchase_order_line_id"),
            order_id=_opt_oid(p.get("order_id"), "order_id"),
            movement_type=p["movement_type"],
            quantity_delta=delta,
            quantity_before=before,
            quantity_after=after,
            reason=p["reason"],
            reference=p.get("reference", ""),
            idempotency_key=idem_key,
            created_by=None,
        )


def _handle_purchase_order(event):
    _require_server_source(event, "purchase orders")
    oid = _oid(event.entity_id, "purchase_order")
    if _is_delete(event):
        _delete_by_pk(PurchaseOrder, oid)
        return
    p = event.payload
    _upsert_by_pk(
        PurchaseOrder,
        oid,
        {
            "order_number": p["order_number"],
            "restaurant_id": _oid(p["restaurant_id"], "restaurant_id"),
            "supplier_id": _oid(p["supplier_id"], "supplier_id"),
            "status": p["status"],
            "order_date": _date(p["order_date"]),
            "expected_date": _date(p.get("expected_date")),
            "notes": p.get("notes", ""),
            "created_by": None,
        },
    )
    for line in p.get("lines") or []:
        _upsert_by_pk(
            PurchaseOrderLine,
            _oid(line["id"], "purchase_order_line"),
            {
                "purchase_order_id": oid,
                "ingredient_id": _oid(line["ingredient_id"], "ingredient_id"),
                "ordered_quantity": _decimal(line["ordered_quantity"]),
                "received_quantity": _decimal(line.get("received_quantity", "0")),
                "unit_price": _decimal(line["unit_price"]),
            },
        )


def _handle_purchase_order_line(event):
    _require_server_source(event, "purchase order lines")
    oid = _oid(event.entity_id, "purchase_order_line")
    if _is_delete(event):
        _delete_by_pk(PurchaseOrderLine, oid)
        return
    p = event.payload
    _upsert_by_pk(
        PurchaseOrderLine,
        oid,
        {
            "purchase_order_id": _oid(p["purchase_order_id"], "purchase_order_id"),
            "ingredient_id": _oid(p["ingredient_id"], "ingredient_id"),
            "ordered_quantity": _decimal(p["ordered_quantity"]),
            "received_quantity": _decimal(p.get("received_quantity", "0")),
            "unit_price": _decimal(p["unit_price"]),
        },
    )


def _handle_expense(event):
    _require_server_source(event, "expenses")
    oid = _oid(event.entity_id, "expense")
    if _is_delete(event):
        _delete_by_pk(Expense, oid)
        return
    p = event.payload
    _upsert_by_pk(
        Expense,
        oid,
        {
            "restaurant_id": _oid(p["restaurant_id"], "restaurant_id"),
            "created_by": None,
            "title": p["title"],
            "category": p["category"],
            "amount": _decimal(p["amount"]),
            "date": _date(p["date"]),
            "payment_method": p["payment_method"],
            "paid_to": p["paid_to"],
        },
    )


def _handle_menu_voting_period(event):
    _require_server_source(event, "menu voting periods")
    oid = _oid(event.entity_id, "menu_voting_period")
    if _is_delete(event):
        _delete_by_pk(MenuVotingPeriod, oid)
        return
    p = event.payload
    _upsert_by_pk(
        MenuVotingPeriod,
        oid,
        {
            "restaurant_id": _oid(p["restaurant_id"], "restaurant_id"),
            "target_date": _date(p["target_date"]),
            "starts_at": _time(p["starts_at"]),
            "ends_at": _time(p["ends_at"]),
            "is_open": bool(p.get("is_open", True)),
            "publish_results": bool(p.get("publish_results", True)),
            "use_all_active_items": bool(p.get("use_all_active_items", True)),
        },
    )


def _handle_menu_vote(event):
    oid = _oid(event.entity_id, "menu_vote")
    if _is_delete(event):
        _delete_by_pk(MenuVote, oid)
        return
    p = event.payload
    # User IDs are local-only; satisfy menu_vote_has_single_voter_identity via
    # a non-PII synthetic anonymous_key when applying synced votes.
    _upsert_by_pk(
        MenuVote,
        oid,
        {
            "restaurant_id": _oid(p["restaurant_id"], "restaurant_id"),
            "menu_item_id": _opt_oid(p.get("menu_item_id"), "menu_item_id"),
            "sentiment": p.get("sentiment"),
            "user": None,
            "anonymous_key": f"sync:{str(oid)}",
            "vote_date": _date(p["vote_date"]),
        },
    )


def _handle_food_rating(event):
    oid = _oid(event.entity_id, "food_rating")
    if _is_delete(event):
        _delete_by_pk(FoodRating, oid)
        return
    p = event.payload
    order_item_id = _opt_oid(p.get("order_item_id"), "order_item_id")
    if order_item_id is not None:
        dup = FoodRating.objects.filter(order_item_id=order_item_id).exclude(pk=oid).first()
        if dup is not None:
            raise InboundConflict(f"OrderItem {order_item_id} already has a rating ({dup.pk}).")
    _upsert_by_pk(
        FoodRating,
        oid,
        {
            "restaurant_id": _oid(p["restaurant_id"], "restaurant_id"),
            "order_id": _oid(p["order_id"], "order_id"),
            "order_item_id": order_item_id,
            "menu_item_id": _oid(p["menu_item_id"], "menu_item_id"),
            "user": None,
            "rating": int(p["rating"]),
            "comment": p.get("comment", ""),
        },
    )


def _validate_order_transition(existing, new_status, new_payment):
    if new_status != existing.status:
        if existing.status == Order.OrderStatus.COMPLETED:
            raise InboundConflict(
                f"Order {existing.pk} is already COMPLETED; cannot change status to {new_status}."
            )
        if existing.status == Order.OrderStatus.CANCELLED:
            raise InboundConflict(
                f"Order {existing.pk} is already CANCELLED; cannot change status to {new_status}."
            )
        if new_status != Order.OrderStatus.CANCELLED:
            cur_rank = ORDER_STATUS_RANK.get(existing.status)
            new_rank = ORDER_STATUS_RANK.get(new_status)
            if cur_rank is None or new_rank is None or new_rank < cur_rank:
                raise InboundConflict(
                    f"Backward or invalid order status change {existing.status} -> {new_status}."
                )

    if new_payment != existing.payment_status:
        cur_pay = PAYMENT_STATUS_RANK.get(existing.payment_status)
        new_pay = PAYMENT_STATUS_RANK.get(new_payment)
        if cur_pay is None or new_pay is None or new_pay < cur_pay:
            raise InboundConflict(
                f"Backward payment_status change {existing.payment_status} -> {new_payment}."
            )


def _handle_order(event):
    oid = _oid(event.entity_id, "order")
    if _is_delete(event):
        _delete_by_pk(Order, oid)
        return
    p = event.payload
    if "restaurant_id" not in p or "order_number" not in p:
        raise InboundRejected("Order payload is missing required fields (restaurant_id, order_number).")

    incoming_status = p.get("status", Order.OrderStatus.PENDING)
    incoming_payment = p.get("payment_status", Order.PaymentStatus.PENDING)
    if incoming_status not in Order.OrderStatus.values:
        raise InboundRejected(f"Invalid order status: {incoming_status!r}")
    if incoming_payment not in Order.PaymentStatus.values:
        raise InboundRejected(f"Invalid payment_status: {incoming_payment!r}")

    existing = Order.objects.filter(pk=oid).first()
    if existing is not None:
        _validate_order_transition(existing, incoming_status, incoming_payment)

    defaults = {
        "order_number": p["order_number"],
        "display_order_number": p.get("display_order_number"),
        "display_order_date": _date(p.get("display_order_date")),
        "restaurant_id": _oid(p["restaurant_id"], "restaurant_id"),
        "order_type": p.get("order_type", Order.OrderType.TAKEAWAY),
        "status": incoming_status,
        "payment_status": incoming_payment,
        "table_number": p.get("table_number", ""),
        "total_amount": _decimal(p.get("total_amount", "0.00")),
    }
    if hasattr(Order, "owner_device_id"):
        defaults["owner_device_id"] = (
            existing.owner_device_id
            if existing is not None and existing.owner_device_id
            else p.get("owner_device_id") or event.source_device_id
        )

    order = _upsert_by_pk(Order, oid, defaults)
    for item in p.get("items") or []:
        _upsert_by_pk(
            OrderItem,
            _oid(item["id"], "order_item"),
            {
                "order_id": order.pk,
                "menu_item_id": _oid(item["menu_item_id"], "menu_item_id"),
                "item_name": item["item_name"],
                "unit_price": _decimal(item["unit_price"]),
                "quantity": int(item["quantity"]),
                "subtotal": _decimal(item["subtotal"]),
            },
        )


_EVENT_MAP = {
    "RESTAURANT_CREATED": _handle_restaurant,
    "RESTAURANT_UPDATED": _handle_restaurant,
    "RESTAURANT_DELETED": _handle_restaurant,
    "RESTAURANT_SNAPSHOT": _handle_restaurant,
    "RESTAURANT_SETTINGS_UPDATED": _handle_restaurant_setting,
    "RESTAURANT_SETTINGS_DELETED": _handle_restaurant_setting,
    "RESTAURANT_SETTING_SNAPSHOT": _handle_restaurant_setting,
    "MENU_CATEGORY_CREATED": _handle_menu_category,
    "MENU_CATEGORY_UPDATED": _handle_menu_category,
    "MENU_CATEGORY_DELETED": _handle_menu_category,
    "MENU_CATEGORY_SNAPSHOT": _handle_menu_category,
    "MENU_ITEM_CREATED": _handle_menu_item,
    "MENU_ITEM_UPDATED": _handle_menu_item,
    "MENU_ITEM_DELETED": _handle_menu_item,
    "MENU_ITEM_SNAPSHOT": _handle_menu_item,
    "SUPPLIER_CREATED": _handle_supplier,
    "SUPPLIER_UPDATED": _handle_supplier,
    "SUPPLIER_DELETED": _handle_supplier,
    "SUPPLIER_SNAPSHOT": _handle_supplier,
    "INVENTORY_ITEM_CREATED": _handle_ingredient,
    "INVENTORY_UPDATED": _handle_ingredient,
    "INVENTORY_ITEM_DELETED": _handle_ingredient,
    "INGREDIENT_SNAPSHOT": _handle_ingredient,
    "STOCK_MOVEMENT_RECORDED": _handle_stock_movement,
    "STOCK_MOVEMENT_UPDATED": _handle_stock_movement,
    "STOCK_MOVEMENT_DELETED": _handle_stock_movement,
    "STOCK_MOVEMENT_SNAPSHOT": _handle_stock_movement,
    "PURCHASE_ORDER_CREATED": _handle_purchase_order,
    "PURCHASE_ORDER_UPDATED": _handle_purchase_order,
    "PURCHASE_ORDER_DELETED": _handle_purchase_order,
    "PURCHASE_ORDER_SNAPSHOT": _handle_purchase_order,
    "PURCHASE_ORDER_LINE_CREATED": _handle_purchase_order_line,
    "PURCHASE_ORDER_LINE_UPDATED": _handle_purchase_order_line,
    "PURCHASE_ORDER_LINE_DELETED": _handle_purchase_order_line,
    "PURCHASE_ORDER_LINE_SNAPSHOT": _handle_purchase_order_line,
    "EXPENSE_CREATED": _handle_expense,
    "EXPENSE_UPDATED": _handle_expense,
    "EXPENSE_DELETED": _handle_expense,
    "EXPENSE_SNAPSHOT": _handle_expense,
    "MENU_VOTING_PERIOD_CREATED": _handle_menu_voting_period,
    "MENU_VOTING_PERIOD_UPDATED": _handle_menu_voting_period,
    "MENU_VOTING_PERIOD_DELETED": _handle_menu_voting_period,
    "MENU_VOTING_PERIOD_SNAPSHOT": _handle_menu_voting_period,
    "MENU_VOTE_CREATED": _handle_menu_vote,
    "MENU_VOTE_UPDATED": _handle_menu_vote,
    "MENU_VOTE_DELETED": _handle_menu_vote,
    "MENU_VOTE_SNAPSHOT": _handle_menu_vote,
    "CUSTOMER_RATING_CREATED": _handle_food_rating,
    "CUSTOMER_RATING_UPDATED": _handle_food_rating,
    "CUSTOMER_RATING_DELETED": _handle_food_rating,
    "FOOD_RATING_SNAPSHOT": _handle_food_rating,
    "ORDER_CREATED": _handle_order,
    "ORDER_UPDATED": _handle_order,
    "KITCHEN_STATUS_CHANGED": _handle_order,
    "ORDER_COMPLETED": _handle_order,
    "ORDER_CANCELLED": _handle_order,
    "ORDER_DELETED": _handle_order,
    "ORDER_SNAPSHOT": _handle_order,
}

for _event_type, _fn in _EVENT_MAP.items():
    register_handler(_event_type)(_fn)
