"""
Compatibility shim: let django-mongodb-backend queries run inside MongoDB
multi-document transactions.

django-mongodb-backend 6.1.0 makes aggregates (.count(), .exists(), Sum())
and subqueries (filter(x__in=<QuerySet>)) produce a default row on empty
input by appending

    {"$unionWith": {"pipeline": [{"$documents": [DEFAULT]}]}}, {"$limit": 1}

MongoDB rejects $unionWith inside transactions, and every API write runs in
one (core.mongo_transactions). While a transaction is active this shim
removes those pairs and supplies the same defaults another way:

* Aggregates (DEFAULT == {}): an empty result now returns no document;
  the backend reports None and Django substitutes each aggregate's empty
  value (Count -> 0, Sum -> None), exactly as on SQL databases.
* Subqueries (DEFAULT == {"subquery_results": []}): the backend already
  replaces an empty $lookup result with {} in the $set stage that follows
  the $lookup; the shim makes that fallback {<field>: []} instead, which is
  what the injected default document would have produced.

Queries outside transactions are untouched. Pinned to
django-mongodb-backend 6.1.0; core.tests_mongo_compat guards the behaviour
on upgrades.
"""
from django_mongodb_backend import query as mongo_query

SUBQUERY_RESULTS = "subquery_results"


def _default_doc(stage):
    """DEFAULT if stage is the backend's empty-result $unionWith, else None."""
    if not isinstance(stage, dict) or set(stage) != {"$unionWith"}:
        return None
    spec = stage["$unionWith"]
    if not isinstance(spec, dict) or "coll" in spec:  # real UNION queries
        return None
    inner = spec.get("pipeline")
    if (
        isinstance(inner, list)
        and len(inner) == 1
        and isinstance(inner[0], dict)
        and set(inner[0]) == {"$documents"}
        and len(inner[0]["$documents"]) == 1
    ):
        return inner[0]["$documents"][0]
    return None


def _rewrite(stages):
    """Return (transaction-safe pipeline, empty-result fallback or None).

    The fallback is the document this pipeline would have produced on empty
    input (only for subquery wrapping pipelines)."""
    out = []
    fallback = None
    subquery_default = None
    i = 0
    while i < len(stages):
        stage = stages[i]
        default = _default_doc(stage)
        if default is not None and i + 1 < len(stages) and stages[i + 1] == {"$limit": 1}:
            if default:
                subquery_default = default
            i += 2
            continue
        if subquery_default is not None and isinstance(stage, dict) and set(stage) == {"$project"}:
            projected = {}
            for name, source in stage["$project"].items():
                if isinstance(source, str) and source.startswith("$"):
                    key = source[1:]
                    if key in subquery_default:
                        projected[name] = subquery_default[key]
            if projected:
                fallback = projected
            subquery_default = None
        if isinstance(stage, dict) and set(stage) == {"$lookup"} and isinstance(stage["$lookup"].get("pipeline"), list):
            inner, inner_fallback = _rewrite(stage["$lookup"]["pipeline"])
            stage = {"$lookup": {**stage["$lookup"], "pipeline": inner}}
            out.append(stage)
            if inner_fallback is not None and i + 1 < len(stages):
                stages = list(stages)
                stages[i + 1] = _patch_empty_lookup_fallback(stages[i + 1], stage["$lookup"]["as"], inner_fallback)
            i += 1
            continue
        out.append(_rewrite_nested(stage))
        i += 1
    return out, fallback


def _patch_empty_lookup_fallback(stage, as_name, fallback):
    """In {"$set": {as_name: {"$cond": {..., "then": {}}}}} use fallback."""
    try:
        cond = stage["$set"][as_name]["$cond"]
    except (KeyError, TypeError):
        return stage
    if cond.get("then") != {}:
        return stage
    return {"$set": {**stage["$set"], as_name: {"$cond": {**cond, "then": {"$literal": fallback}}}}}


def _rewrite_nested(value):
    if isinstance(value, dict):
        return {
            key: (_rewrite(item)[0] if key == "pipeline" and isinstance(item, list) else _rewrite_nested(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_rewrite_nested(item) for item in value]
    return value


def rewrite_pipeline(stages):
    return _rewrite(stages)[0]


def install():
    if getattr(mongo_query.MongoQuery, "_qiosk_txn_safe", False):
        return
    original_get_cursor = mongo_query.MongoQuery.get_cursor

    @mongo_query.wrap_database_errors
    def get_cursor(self):
        session = self.compiler.connection.session
        if session is None or not session.in_transaction:
            return original_get_cursor(self)
        return self.compiler.collection.aggregate(rewrite_pipeline(self.get_pipeline()), session=session)

    mongo_query.MongoQuery.get_cursor = get_cursor
    mongo_query.MongoQuery._qiosk_txn_safe = True
