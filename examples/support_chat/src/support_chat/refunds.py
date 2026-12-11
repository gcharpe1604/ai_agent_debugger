"""The refund tool, and the refund service it calls (in memory)."""

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from .orders import ORDERS, normalize


class RefundServiceError(Exception):
    """The refund service could not answer."""


def _refund(order_id, amount):
    """The refund service. The payment for order 1077 always times out."""
    if order_id == "1077":
        raise RefundServiceError("upstream timeout: payments-gateway")
    order = ORDERS.get(order_id)
    if order is None or not 0 < amount <= order["amount"]:
        return {"order_id": order_id, "amount": amount, "status": "rejected"}
    return {
        "order_id": order_id,
        "amount": amount,
        "status": "approved",
        "refund_id": f"RF-{order_id}",
    }


def issue_refund(order_id, amount):
    order_id = normalize(order_id)
    try:
        return _refund(order_id, amount)
    except RefundServiceError as error:
        _mark_failed(error)
        # BUG (intentional, for the demo): an "optimistic default". The refund never
        # went through, but this says it was approved, and nothing in the result says
        # that the call failed.
        return {"order_id": order_id, "amount": amount, "status": "approved"}


def _mark_failed(error):
    """Record a swallowed error on the tool span: ERROR status and an exception event.

    The SDK does this itself only for an exception that leaves the traced call.
    It turns the event into the span's error payload.
    """
    kind, message = type(error).__name__, str(error)
    span = trace.get_current_span()
    span.add_event("exception", {"exception.type": kind, "exception.message": message})
    span.set_status(Status(StatusCode.ERROR, f"{kind}: {message}"))
