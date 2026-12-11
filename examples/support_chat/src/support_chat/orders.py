"""The order lookup tool, over two orders in memory. Amounts are in rupees."""

ORDERS = {
    "1042": {
        "order_id": "1042",
        "customer": "Priya",
        "status": "delivered",
        "delivered_on": "5 Dec",
        "amount": 1299,
        "currency": "INR",
    },
    "1077": {
        "order_id": "1077",
        "customer": "Rahul",
        "status": "delivered",
        "delivered_on": "6 Dec",
        "amount": 2499,
        "currency": "INR",
    },
}


def normalize(order_id):
    return order_id.strip().lstrip("#")


def get_order(order_id):
    order_id = normalize(order_id)
    order = ORDERS.get(order_id)
    return dict(order) if order else {"order_id": order_id, "found": False}
