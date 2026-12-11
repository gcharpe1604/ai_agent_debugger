"""The order lookup tool, and the order service it calls (in memory)."""

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

ORDERS = {
    "1042": {
        "order_id": "1042",
        "customer": "Priya",
        "status": "shipped",
        "shipped_on": "9 Dec",
        "eta": "13 Dec",
        "carrier": "BlueDart",
    },
    "1077": {
        "order_id": "1077",
        "customer": "Rahul",
        "status": "processing",
        "shipped_on": None,
        "eta": None,
        "carrier": None,
    },
}
SHIPPING_FIELDS = ("status", "shipped_on", "eta", "carrier")

# Shipping fields of the last successful lookup, whichever order that was.
_last_lookup = None


class OrderServiceError(Exception):
    """The order service could not answer."""


def _fetch(order_id):
    """The order service. Order 1077 is in a warehouse that always times out."""
    if order_id == "1077":
        raise OrderServiceError("upstream timeout: warehouse-south")
    return ORDERS.get(order_id)


def get_order(order_id):
    global _last_lookup
    order_id = order_id.strip().lstrip("#")
    try:
        order = _fetch(order_id)
    except OrderServiceError as error:
        if _last_lookup is None:
            raise
        _mark_failed(error)
        # BUG (intentional, for the demo): the cache is not keyed by order, so this
        # returns another order's shipping details under the order_id that was asked
        # for. Nothing in the result says that the lookup failed.
        return {"order_id": order_id, **_last_lookup}
    if order is None:
        return {"order_id": order_id, "found": False}
    _last_lookup = {field: order[field] for field in SHIPPING_FIELDS}
    return dict(order)


def _mark_failed(error):
    """Record a swallowed error on the tool span: ERROR status and an exception event.

    The SDK does this itself only for an exception that leaves the traced call.
    It turns the event into the span's error payload.
    """
    kind, message = type(error).__name__, str(error)
    span = trace.get_current_span()
    span.add_event("exception", {"exception.type": kind, "exception.message": message})
    span.set_status(Status(StatusCode.ERROR, f"{kind}: {message}"))


def warm_up():
    """Fill the cache at startup, so the answer for 1077 never depends on chat order."""
    get_order("1042")
