"""A fake shop: looks up orders and pays refunds."""

from __future__ import annotations

from fake_services.timing import timing

ORDERS = {
    "ORD-3101": {"item": "Desk lamp", "amount": 42.0, "delivered_days_ago": 4},
    "ORD-3102": {"item": "Standing desk", "amount": 640.0, "delivered_days_ago": 9},
    "ORD-3103": {"item": "Office chair", "amount": 189.0, "delivered_days_ago": 12},
    "ORD-3104": {"item": "Monitor arm", "amount": 95.5, "delivered_days_ago": 6},
    "ORD-3105": {"item": "Keyboard", "amount": 119.0, "delivered_days_ago": 58},
    "ORD-3106": {"item": "Webcam", "amount": 74.9, "delivered_days_ago": 2},
    "ORD-3107": {"item": "Headset", "amount": 131.0, "delivered_days_ago": 17},
    "ORD-3108": {"item": "Laptop stand", "amount": 38.0, "delivered_days_ago": 21},
}


class OrdersApi:
    def __init__(self, latency: float = 1.0) -> None:
        self.latency = latency
        self.refunded: list[str] = []  # orders actually refunded: the real side effect

    def get(self, order_id: str) -> dict:
        timing.wait(self.latency)
        return {"order_id": order_id, **ORDERS[order_id]}

    def refund(self, order_id: str, amount: float) -> dict:
        timing.wait(self.latency)
        self.refunded.append(order_id)
        return {"refund_id": f"REF-{order_id}", "amount": amount}
