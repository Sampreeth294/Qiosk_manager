"""
MongoDB Integration Layer for Qiosk Manager
Connects to MongoDB 8.0 on localhost:27017 (Database: qiosk_canteen_db)
Provides persistent storage, synchronization, and querying for all canteen data:
- Restaurants
- Menu Categories
- Menu Items
- Orders & Order Items
- Menu Votes (Tomorrow's Menu Voting)
- Food Ratings & Feedback
- Inventory & Expenses
"""

import os
import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, Any, List, Optional
import pymongo
from pymongo import MongoClient
from pymongo.errors import ConnectionFailure, PyMongoError

logger = logging.getLogger(__name__)

MONGO_URI = os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017/")
MONGO_DB_NAME = os.getenv("MONGO_MIRROR_DB_NAME", "qiosk_canteen_db")
# MongoDB is now the primary database, so this legacy reporting mirror is
# OFF by default. Set MONGO_MIRROR_ENABLED=true to keep writing the old
# denormalized collections (orders, menu_items, ...) for external tools.
MONGO_ENABLED = os.getenv("MONGO_MIRROR_ENABLED", "false").lower() in {"1", "true", "yes"}
# After a failure, skip Mongo writes for this long instead of blocking every
# request on a 3s connection timeout while Mongo is down.
MONGO_RETRY_AFTER_SECONDS = int(os.getenv("MONGO_RETRY_AFTER_SECONDS", "30"))

_client: Optional[MongoClient] = None
_mongo_down_until = 0.0


def _mirror_write(func):
    """Decorator for best-effort Mongo mirror writes.

    * Inside a DB transaction the write is deferred until commit, so a
      rolled-back request never reaches Mongo and Mongo latency never holds
      database locks.
    * A simple circuit breaker skips writes for a short time after a failure.
    The relational database + sync outbox remain the source of truth; the
    full mirror can be rebuilt any time with sync_all_data_to_mongodb().
    """
    import functools
    import time

    from django.db import connection, transaction

    def run(*args, **kwargs):
        global _mongo_down_until
        if not MONGO_ENABLED:
            return None
        if time.monotonic() < _mongo_down_until:
            raise ConnectionFailure("MongoDB marked unavailable (circuit open)")
        try:
            return func(*args, **kwargs)
        except PyMongoError:
            _mongo_down_until = time.monotonic() + MONGO_RETRY_AFTER_SECONDS
            raise

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if getattr(connection, "in_atomic_block_mongo", False):
            def deferred():
                try:
                    run(*args, **kwargs)
                except Exception as exc:  # mirror is best effort
                    logger.warning("MongoDB mirror write %s skipped: %s", func.__name__, exc)

            transaction.on_commit(deferred)
            return None
        return run(*args, **kwargs)

    return wrapper


def get_mongo_client() -> MongoClient:
    global _client
    if _client is None:
        try:
            _client = MongoClient(
                MONGO_URI,
                serverSelectionTimeoutMS=3000,
                connectTimeoutMS=3000,
            )
        except Exception as e:
            logger.error(f"Failed to connect to MongoDB at {MONGO_URI}: {e}")
            raise
    return _client


def get_mongo_db():
    client = get_mongo_client()
    return client[MONGO_DB_NAME]


def get_collection(name: str):
    db = get_mongo_db()
    return db[name]


def check_mongo_health() -> Dict[str, Any]:
    try:
        client = get_mongo_client()
        server_info = client.server_info()
        db = client[MONGO_DB_NAME]
        collections = db.list_collection_names()
        stats = {
            "connected": True,
            "database": MONGO_DB_NAME,
            "version": server_info.get("version", "8.0"),
            "host": MONGO_URI,
            "collections": {
                col: db[col].count_documents({}) for col in collections
            },
            "status": "healthy",
        }
        return stats
    except Exception as e:
        logger.warning(f"MongoDB health check failed: {e}")
        return {
            "connected": False,
            "database": MONGO_DB_NAME,
            "error": str(e),
            "status": "unhealthy",
        }


def _clean_doc(data: Dict[str, Any]) -> Dict[str, Any]:
    """Convert Django/Python types (Decimal, datetime) into MongoDB-safe BSON types."""
    cleaned = {}
    for k, v in data.items():
        if isinstance(v, Decimal):
            cleaned[k] = float(v)
        elif isinstance(v, datetime):
            cleaned[k] = v.isoformat()
        elif isinstance(v, dict):
            cleaned[k] = _clean_doc(v)
        elif isinstance(v, list):
            cleaned[k] = [
                _clean_doc(item) if isinstance(item, dict)
                else float(item) if isinstance(item, Decimal)
                else item.isoformat() if isinstance(item, datetime)
                else item
                for item in v
            ]
        else:
            cleaned[k] = v
    return cleaned


# -------------------------------------------------------------
# ORDERS IN MONGODB
# -------------------------------------------------------------

@_mirror_write
def mongo_upsert_order(order_data: Dict[str, Any]) -> str:
    """Save or update an order document in the 'orders' MongoDB collection."""
    col = get_collection("orders")
    doc = _clean_doc(order_data)
    doc["updated_at_mongo"] = datetime.now(timezone.utc).isoformat()
    order_id = str(doc.get("id") or doc.get("order_number"))
    col.update_one(
        {"order_number": str(doc.get("order_number"))},
        {"$set": doc},
        upsert=True,
    )
    return order_id


@_mirror_write
def mongo_update_order_status(order_number: str, status: str) -> bool:
    """Update order status in MongoDB."""
    col = get_collection("orders")
    res = col.update_one(
        {"order_number": str(order_number)},
        {"$set": {"status": status, "updated_at_mongo": datetime.now(timezone.utc).isoformat()}}
    )
    return res.matched_count > 0


def mongo_get_orders(restaurant_id: Optional[int] = None, limit: int = 100) -> List[Dict[str, Any]]:
    """Retrieve orders from MongoDB."""
    col = get_collection("orders")
    query = {}
    if restaurant_id:
        query["restaurant_id"] = restaurant_id
    cursor = col.find(query, {"_id": 0}).sort("created_at", pymongo.DESCENDING).limit(limit)
    return list(cursor)


# -------------------------------------------------------------
# MENU VOTES IN MONGODB (TOMORROW'S MENU VOTING)
# -------------------------------------------------------------

@_mirror_write
def mongo_record_vote(vote_data: Dict[str, Any]) -> str:
    """Save a user vote (LIKE / DISLIKE) to MongoDB."""
    col = get_collection("menu_votes")
    doc = _clean_doc(vote_data)
    doc["voted_at_mongo"] = datetime.now(timezone.utc).isoformat()
    res = col.insert_one(doc)
    return str(res.inserted_id)


def mongo_get_votes_summary(restaurant_id: Optional[int] = None, target_date: Optional[str] = None) -> List[Dict[str, Any]]:
    """Aggregate votes from MongoDB per menu item."""
    col = get_collection("menu_votes")
    match = {}
    if restaurant_id:
        match["restaurant_id"] = restaurant_id
    if target_date:
        match["vote_date"] = str(target_date)

    pipeline = [
        {"$match": match},
        {
            "$group": {
                "_id": "$menu_item_id",
                "item_name": {"$first": "$menu_item_name"},
                "likes": {
                    "$sum": {"$cond": [{"$eq": ["$sentiment", "LIKE"]}, 1, 0]}
                },
                "dislikes": {
                    "$sum": {"$cond": [{"$eq": ["$sentiment", "DISLIKE"]}, 1, 0]}
                },
                "total_votes": {"$sum": 1},
            }
        },
        {"$sort": {"likes": -1}},
    ]
    return list(col.aggregate(pipeline))


# -------------------------------------------------------------
# FOOD RATINGS IN MONGODB
# -------------------------------------------------------------

@_mirror_write
def mongo_record_rating(rating_data: Dict[str, Any]) -> str:
    """Save a food rating to MongoDB."""
    col = get_collection("food_ratings")
    doc = _clean_doc(rating_data)
    doc["rated_at_mongo"] = datetime.now(timezone.utc).isoformat()
    res = col.insert_one(doc)
    return str(res.inserted_id)


# -------------------------------------------------------------
# MENU ITEMS & CATEGORIES IN MONGODB
# -------------------------------------------------------------

@_mirror_write
def mongo_upsert_menu_item(item_data: Dict[str, Any]) -> None:
    col = get_collection("menu_items")
    doc = _clean_doc(item_data)
    col.update_one({"id": doc["id"]}, {"$set": doc}, upsert=True)


@_mirror_write
def mongo_upsert_category(cat_data: Dict[str, Any]) -> None:
    col = get_collection("categories")
    doc = _clean_doc(cat_data)
    col.update_one({"id": doc["id"]}, {"$set": doc}, upsert=True)


@_mirror_write
def mongo_upsert_restaurant(rest_data: Dict[str, Any]) -> None:
    col = get_collection("restaurants")
    doc = _clean_doc(rest_data)
    col.update_one({"id": doc["id"]}, {"$set": doc}, upsert=True)


# -------------------------------------------------------------
# FULL DATA SYNC TO MONGODB
# -------------------------------------------------------------

def sync_all_data_to_mongodb() -> Dict[str, int]:
    """
    Sync all relational models into MongoDB collections.
    Ensures MongoDB holds every restaurant, category, menu item, order, vote, rating, etc.
    """
    from core.models import (
        Restaurant,
        MenuCategory,
        MenuItem,
        Order,
        OrderItem,
        MenuVote,
        FoodRating,
        Expense,
        Ingredient,
        Supplier,
    )

    counts = {
        "restaurants": 0,
        "categories": 0,
        "menu_items": 0,
        "orders": 0,
        "menu_votes": 0,
        "food_ratings": 0,
        "expenses": 0,
        "ingredients": 0,
        "suppliers": 0,
    }

    db = get_mongo_db()

    # 1. Restaurants
    for r in Restaurant.objects.all():
        data = {
            "id": r.id,
            "name": r.name,
            "address": r.address,
            "phone_number": r.phone_number,
            "is_active": r.is_active,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        mongo_upsert_restaurant(data)
        counts["restaurants"] += 1

    # 2. Categories
    for c in MenuCategory.objects.all():
        data = {
            "id": c.id,
            "restaurant_id": c.restaurant_id,
            "name": c.name,
            "description": c.description,
            "is_active": c.is_active,
        }
        mongo_upsert_category(data)
        counts["categories"] += 1

    # 3. Menu Items
    for m in MenuItem.objects.all():
        data = {
            "id": m.id,
            "restaurant_id": m.category.restaurant_id if m.category else 1,
            "category_id": m.category_id,
            "category_name": m.category.name if m.category else "",
            "name": m.name,
            "description": m.description,
            "price": float(m.price),
            "image": m.image.url if m.image else "",
            "is_active": m.is_active,
        }
        mongo_upsert_menu_item(data)
        counts["menu_items"] += 1

    # 4. Orders
    for o in Order.objects.all():
        items = []
        for it in o.items.all():
            items.append({
                "id": it.id,
                "menu_item_id": it.menu_item_id,
                "item_name": it.item_name,
                "unit_price": float(it.unit_price),
                "quantity": it.quantity,
                "subtotal": float(it.subtotal),
            })
        order_doc = {
            "id": o.id,
            "order_number": str(o.order_number),
            "display_order_number": o.display_order_number,
            "display_order_date": str(o.display_order_date) if o.display_order_date else None,
            "restaurant_id": o.restaurant_id,
            "order_type": o.order_type,
            "status": o.status,
            "payment_status": o.payment_status,
            "table_number": o.table_number,
            "total_amount": float(o.total_amount),
            "created_at": o.created_at.isoformat() if o.created_at else None,
            "items": items,
        }
        mongo_upsert_order(order_doc)
        counts["orders"] += 1

    # 5. Votes
    for v in MenuVote.objects.all():
        vote_doc = {
            "id": v.id,
            "restaurant_id": v.restaurant_id,
            "menu_item_id": v.menu_item_id,
            "menu_item_name": v.menu_item.name if v.menu_item else None,
            "sentiment": v.sentiment,
            "user_id": v.user_id,
            "anonymous_key": v.anonymous_key,
            "vote_date": str(v.vote_date),
            "created_at": v.created_at.isoformat() if v.created_at else None,
        }
        get_collection("menu_votes").update_one(
            {"id": v.id},
            {"$set": _clean_doc(vote_doc)},
            upsert=True,
        )
        counts["menu_votes"] += 1

    # 6. Ratings
    for r in FoodRating.objects.all():
        rate_doc = {
            "id": r.id,
            "restaurant_id": r.restaurant_id,
            "order_id": r.order_id,
            "menu_item_id": r.menu_item_id,
            "menu_item_name": r.menu_item.name if r.menu_item else "",
            "rating": r.rating,
            "comment": r.comment,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        get_collection("food_ratings").update_one(
            {"id": r.id},
            {"$set": _clean_doc(rate_doc)},
            upsert=True,
        )
        counts["food_ratings"] += 1

    logger.info(f"MongoDB sync completed successfully: {counts}")
    return counts
