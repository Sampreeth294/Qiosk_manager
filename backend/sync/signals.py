"""
Automatic capture of business changes into the sync outbox.

Generic post_save / post_delete handlers cover the tracked models. Orders
additionally get explicit, semantically named events (see
`record_order_event`) so ORDER_CREATED carries its line items and status
changes map to ORDER_COMPLETED / KITCHEN_STATUS_CHANGED / ...

Not synchronized on purpose: users, passwords, memberships, invitations,
sessions and notifications (local-only, security sensitive).
"""
import contextvars
import logging
from contextlib import contextmanager

from django.db.models.signals import post_delete, post_save

from core.models import (
    Expense,
    FoodRating,
    Ingredient,
    MenuCategory,
    MenuItem,
    MenuVote,
    MenuVotingPeriod,
    Order,
    PurchaseOrder,
    PurchaseOrderLine,
    Restaurant,
    RestaurantSetting,
    StockMovement,
    Supplier,
)

from .events import model_payload, record_event

logger = logging.getLogger(__name__)

# model -> (entity_type, {"created": EVENT, "updated": EVENT, "deleted": EVENT})
TRACKED = {
    Restaurant: ("restaurant", {
        "created": "RESTAURANT_CREATED",
        "updated": "RESTAURANT_UPDATED",
        "deleted": "RESTAURANT_DELETED",
    }),
    RestaurantSetting: ("restaurant_setting", {
        "created": "RESTAURANT_SETTINGS_UPDATED",
        "updated": "RESTAURANT_SETTINGS_UPDATED",
        "deleted": "RESTAURANT_SETTINGS_DELETED",
    }),
    MenuCategory: ("menu_category", {
        "created": "MENU_CATEGORY_CREATED",
        "updated": "MENU_CATEGORY_UPDATED",
        "deleted": "MENU_CATEGORY_DELETED",
    }),
    MenuItem: ("menu_item", {
        "created": "MENU_ITEM_CREATED",
        "updated": "MENU_ITEM_UPDATED",
        "deleted": "MENU_ITEM_DELETED",
    }),
    MenuVotingPeriod: ("menu_voting_period", {
        "created": "MENU_VOTING_PERIOD_CREATED",
        "updated": "MENU_VOTING_PERIOD_UPDATED",
        "deleted": "MENU_VOTING_PERIOD_DELETED",
    }),
    MenuVote: ("menu_vote", {
        "created": "MENU_VOTE_CREATED",
        "updated": "MENU_VOTE_UPDATED",
        "deleted": "MENU_VOTE_DELETED",
    }),
    FoodRating: ("food_rating", {
        "created": "CUSTOMER_RATING_CREATED",
        "updated": "CUSTOMER_RATING_UPDATED",
        "deleted": "CUSTOMER_RATING_DELETED",
    }),
    Ingredient: ("ingredient", {
        "created": "INVENTORY_ITEM_CREATED",
        "updated": "INVENTORY_UPDATED",
        "deleted": "INVENTORY_ITEM_DELETED",
    }),
    StockMovement: ("stock_movement", {
        "created": "STOCK_MOVEMENT_RECORDED",
        "updated": "STOCK_MOVEMENT_UPDATED",
        "deleted": "STOCK_MOVEMENT_DELETED",
    }),
    Supplier: ("supplier", {
        "created": "SUPPLIER_CREATED",
        "updated": "SUPPLIER_UPDATED",
        "deleted": "SUPPLIER_DELETED",
    }),
    PurchaseOrder: ("purchase_order", {
        "created": "PURCHASE_ORDER_CREATED",
        "updated": "PURCHASE_ORDER_UPDATED",
        "deleted": "PURCHASE_ORDER_DELETED",
    }),
    PurchaseOrderLine: ("purchase_order_line", {
        "created": "PURCHASE_ORDER_LINE_CREATED",
        "updated": "PURCHASE_ORDER_LINE_UPDATED",
        "deleted": "PURCHASE_ORDER_LINE_DELETED",
    }),
    Expense: ("expense", {
        "created": "EXPENSE_CREATED",
        "updated": "EXPENSE_UPDATED",
        "deleted": "EXPENSE_DELETED",
    }),
    Order: ("order", {
        "created": "ORDER_CREATED",
        "updated": "ORDER_UPDATED",
        "deleted": "ORDER_DELETED",
    }),
}

ORDER_STATUS_EVENTS = {
    "COMPLETED": "ORDER_COMPLETED",
    "CANCELLED": "ORDER_CANCELLED",
    "CONFIRMED": "KITCHEN_STATUS_CHANGED",
    "PREPARING": "KITCHEN_STATUS_CHANGED",
    "READY": "KITCHEN_STATUS_CHANGED",
}

_suppressed = contextvars.ContextVar("sync_suppressed_entities", default=frozenset())


@contextmanager
def explicit_capture(*entity_types):
    """Suppress generic capture for entity types the caller records itself."""
    token = _suppressed.set(_suppressed.get() | frozenset(entity_types))
    try:
        yield
    finally:
        _suppressed.reset(token)


def order_payload(order):
    return model_payload(
        order,
        extra={
            "items": [model_payload(item) for item in order.items.all()],
        },
    )


def payload_for(instance):
    if isinstance(instance, Order):
        return order_payload(instance)
    if isinstance(instance, PurchaseOrder):
        return model_payload(
            instance,
            extra={"lines": [model_payload(line) for line in instance.lines.all()]},
        )
    return model_payload(instance)


def record_instance_event(instance, kind):
    entity_type, events = TRACKED[type(instance)]
    return record_event(
        event_type=events[kind],
        entity_type=entity_type,
        entity_id=instance.pk,
        operation_type={"created": "CREATE", "updated": "UPDATE", "deleted": "DELETE"}[kind],
        payload=payload_for(instance) if kind != "deleted" else model_payload(instance),
    )


def record_order_event(order, event_type, *, operation_type="UPDATE", extra=None):
    payload = order_payload(order)
    if extra:
        payload.update(extra)
    return record_event(
        event_type=event_type,
        entity_type="order",
        entity_id=order.pk,
        operation_type=operation_type,
        payload=payload,
    )


def _on_save(sender, instance, created, raw=False, **kwargs):
    if raw:  # loaddata / fixtures: no events
        return
    entity_type, _ = TRACKED[sender]
    if entity_type in _suppressed.get():
        return
    record_instance_event(instance, "created" if created else "updated")


def _on_delete(sender, instance, **kwargs):
    entity_type, _ = TRACKED[sender]
    if entity_type in _suppressed.get():
        return
    record_instance_event(instance, "deleted")


for _model in TRACKED:
    post_save.connect(_on_save, sender=_model, dispatch_uid=f"sync_save_{_model.__name__}")
    post_delete.connect(_on_delete, sender=_model, dispatch_uid=f"sync_delete_{_model.__name__}")
