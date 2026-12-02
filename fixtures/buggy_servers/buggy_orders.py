"""Orders MCP server with PLANTED state bugs. See BUGS.md."""

import itertools
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

ORDERS: dict[str, dict] = {}
_ids = itertools.count(1001)

ID = {"type": "string", "description": "Order id returned by create_order."}
TOOLS = [
    tool("create_order", "Create an order for an item.",
         {"type": "object", "properties": {
             "item": {"type": "string", "minLength": 1, "maxLength": 40, "description": "Item name."},
             "quantity": {"type": "integer", "minimum": 1, "maximum": 10, "description": "How many (1-10)."}},
          "required": ["item", "quantity"]}, read_only=False, destructive=False),
    tool("get_order", "Get an order by id.", {"type": "object", "properties": {"order_id": ID}, "required": ["order_id"]},
         read_only=True),
    tool("update_order", "Change the quantity of an order.",
         {"type": "object", "properties": {"order_id": ID, "quantity": {"type": "integer", "minimum": 1, "maximum": 10}},
          "required": ["order_id", "quantity"]}, read_only=False, destructive=False),
    tool("delete_order", "Delete an order.", {"type": "object", "properties": {"order_id": ID}, "required": ["order_id"]},
         destructive=True),
]


def create(a):
    q = a.get("quantity")
    if not isinstance(q, int) or not 1 <= q <= 10 or not a.get("item"):
        return text("quantity must be an integer from 1 to 10 and item is required", is_error=True)
    oid = f"ord-{next(_ids)}"
    ORDERS[oid] = {"id": oid, "item": a["item"], "quantity": q, "deleted": False}
    return as_json({"id": oid, "status": "created"})


def get(a):
    o = ORDERS.get(a.get("order_id"))
    if o is None:
        return text(f"order {a.get('order_id')} not found", is_error=True)
    return as_json(o)  # BUG 1: soft-deleted orders are still returned


def update(a):
    o = ORDERS.get(a.get("order_id"))
    if o is None:
        return text("order not found", is_error=True)
    o["quantity"] = a.get("quantity")  # BUG 2: updating a deleted order succeeds; quantity not re-validated
    return as_json({"id": o["id"], "status": "updated"})


def delete(a):
    o = ORDERS.get(a.get("order_id"))
    if o is None:
        return text("order not found", is_error=True)
    o["deleted"] = True  # BUG 3: deleting twice reports success both times
    return as_json({"id": o["id"], "status": "deleted"})


if __name__ == "__main__":
    serve("buggy-orders", TOOLS, {"create_order": create, "get_order": get, "update_order": update,
                                   "delete_order": delete})
