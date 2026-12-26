"""Carts, previews, orders and the status simulator.

The order gate, in one paragraph: `preview` stores a confirmation row holding a
hash of exactly what the user was shown. `place` recomputes that hash from the
live cart and refuses unless it matches, is unexpired, unused and belongs to
the caller. Changing the cart, address, diet or allergies after a preview
changes the hash, so an old "yes" can never buy something new.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time

from sqlalchemy import delete, desc, insert, select, update

from . import catalog
from .config import settings
from .db import cart_items, confirmations, engine, guard_events, orders, users
from .errors import TwiggyError
from .geo import travel_minutes
from .policy import blocked_reasons, normalise_allergens, possible_allergens

STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELLABLE = ("PLACED", "ACCEPTED", "PREPARING")


def _guard(user: dict, action: str, code: str, message: str, **kw) -> TwiggyError:
    """Record a blocked action and return the error to raise."""
    with engine.begin() as conn:
        conn.execute(insert(guard_events).values(
            user_id=user["id"], action=action, code=code, detail=message, created_at=time.time()))
    return TwiggyError(code, message, status=409, **kw)


def guard_log(user: dict, limit: int = 20) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(
            select(guard_events.c.action, guard_events.c.code, guard_events.c.detail,
                   guard_events.c.created_at)
            .where(guard_events.c.user_id == user["id"]).order_by(desc(guard_events.c.id)).limit(limit))
        return [dict(r) for r in rows.mappings()]


# ---------------------------------------------------------------- cart

def _cart_rows(conn, user: dict) -> list[dict]:
    rows = conn.execute(select(cart_items.c.dish_id, cart_items.c.quantity)
                        .where(cart_items.c.user_id == user["id"])
                        .order_by(cart_items.c.added_at, cart_items.c.dish_id))
    return [{"dish": catalog.DISHES[r.dish_id], "quantity": r.quantity} for r in rows]


def _cart_view(user: dict, rows: list[dict]) -> dict:
    items = [{
        "dish_id": x["dish"]["id"], "name": x["dish"]["name"], "quantity": x["quantity"],
        "unit_price": x["dish"]["price"], "line_total": x["dish"]["price"] * x["quantity"],
        "spice_level": x["dish"]["spice_level"], "veg_type": x["dish"]["veg_type"],
        "allergens": x["dish"]["allergens"],
    } for x in rows]
    if not rows:
        return {"restaurant": None, "items": [], "total": 0, "eta_minutes": None, "warnings": []}
    r = catalog.RESTAURANTS[rows[0]["dish"]["restaurant_id"]]
    total = sum(i["line_total"] for i in items)
    warnings = []
    if total > settings.high_value_threshold:
        warnings.append({"code": "HIGH_VALUE", "message":
                         f"The total ₹{total} is above ₹{settings.high_value_threshold}. Ask the user twice."})
    if total > user["budget"]:
        warnings.append({"code": "OVER_BUDGET", "message":
                         f"The total ₹{total} is above the user's ₹{user['budget']} budget. Ask the user twice."})
    km = catalog.distance_km(user, r)
    if km > settings.max_delivery_km:
        warnings.append({"code": "OUT_OF_RANGE", "message":
                         f"{r['name']} is {km:.0f} km away and cannot deliver to this address."})
    return {
        "restaurant": {"id": r["id"], "name": r["name"]},
        "items": items, "total": total,
        "eta_minutes": max(x["dish"]["prep_minutes"] for x in rows) + travel_minutes(km),
        "warnings": warnings,
    }


def view_cart(user: dict) -> dict:
    with engine.connect() as conn:
        return _cart_view(user, _cart_rows(conn, user))


def _require_open(user: dict, action: str, restaurant: dict) -> None:
    if not restaurant["is_open"]:
        raise _guard(user, action, "RESTAURANT_CLOSED",
                     f"{restaurant['name']} is closed and cannot take orders.",
                     hint="Search again; closed restaurants are left out by default.")


def _require_allowed(user: dict, action: str, dish: dict) -> None:
    reasons = blocked_reasons(user, dish)
    if reasons:
        raise _guard(user, action, reasons[0]["code"], " ".join(r["message"] for r in reasons),
                     hint="This cannot be overridden. Offer one of the alternatives.",
                     details={"alternatives": catalog.alternatives(user, dish)})


def add_to_cart(user: dict, dish_id: str, quantity: int = 1, mode: str = "add",
                replace_cart: bool = False) -> dict:
    """mode="add" adds to the line, mode="set" makes it exactly `quantity` (0 removes it)."""
    dish = catalog.get_dish(dish_id)
    if mode not in ("add", "set"):
        raise TwiggyError("INVALID_MODE", "mode must be 'add' or 'set'.", status=422)
    if quantity < (0 if mode == "set" else 1):
        raise TwiggyError("INVALID_QUANTITY", "Quantity must be at least 1. "
                          "Use mode='set' with quantity 0 to remove a dish.", status=422)
    removing = mode == "set" and quantity == 0
    if not removing:
        _require_allowed(user, "add_to_cart", dish)
        _require_open(user, "add_to_cart", catalog.RESTAURANTS[dish["restaurant_id"]])
    mine = cart_items.c.user_id == user["id"]
    with engine.begin() as conn:
        # Lock this user's row so two parallel adds cannot both read the old quantity.
        conn.execute(select(users.c.id).where(users.c.id == user["id"]).with_for_update())
        rows = _cart_rows(conn, user)
        if not removing and rows and rows[0]["dish"]["restaurant_id"] != dish["restaurant_id"]:
            if not replace_cart:
                current = catalog.RESTAURANTS[rows[0]["dish"]["restaurant_id"]]["name"]
                raise TwiggyError(
                    "DIFFERENT_RESTAURANT", f"The cart already has items from {current}.", status=409,
                    hint="One order comes from one restaurant. Ask the user, then retry with replace_cart=true.")
            conn.execute(delete(cart_items).where(mine))
            rows = []
        current_qty = next((x["quantity"] for x in rows if x["dish"]["id"] == dish["id"]), 0)
        new_qty = quantity if mode == "set" else current_qty + quantity
        if new_qty > settings.max_quantity_per_item:
            raise TwiggyError("QUANTITY_LIMIT",
                              f"At most {settings.max_quantity_per_item} of one dish per order.", status=422)
        line = mine & (cart_items.c.dish_id == dish["id"])
        if new_qty == 0:
            conn.execute(delete(cart_items).where(line))
        elif current_qty:
            conn.execute(update(cart_items).where(line).values(quantity=new_qty))
        else:
            conn.execute(insert(cart_items).values(
                user_id=user["id"], dish_id=dish["id"], quantity=new_qty, added_at=time.time()))
        return _cart_view(user, _cart_rows(conn, user))


def clear_cart(user: dict) -> dict:
    with engine.begin() as conn:
        conn.execute(delete(cart_items).where(cart_items.c.user_id == user["id"]))
    return view_cart(user)


# ---------------------------------------------------------------- preview and place

def _cart_hash(user: dict, cart: dict) -> str:
    shown = {
        "user": user["id"], "address": user["address"], "city": user["city"],
        "diet": user["diet"], "allergens": user["allergens"], "budget": user["budget"],
        "restaurant": cart["restaurant"]["id"], "total": cart["total"],
        "items": sorted([i["dish_id"], i["quantity"], i["unit_price"]] for i in cart["items"]),
    }
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()


def _check_cart(user: dict, action: str, rows: list[dict]) -> dict:
    """Every rule again, on the whole cart. The profile may have changed since the add."""
    if not rows:
        raise TwiggyError("EMPTY_CART", "The cart is empty.", status=409, hint="Add a dish first.")
    for x in rows:
        _require_allowed(user, action, x["dish"])
    _require_open(user, action, catalog.RESTAURANTS[rows[0]["dish"]["restaurant_id"]])
    cart = _cart_view(user, rows)
    for w in cart["warnings"]:
        if w["code"] == "OUT_OF_RANGE":
            raise _guard(user, action, w["code"], w["message"])
    return cart


def _new_confirmation(conn, user: dict, cart: dict, step: int) -> dict:
    cid = "cnf_" + secrets.token_urlsafe(18)
    conn.execute(insert(confirmations).values(
        id=cid, user_id=user["id"], cart_hash=_cart_hash(user, cart), total=cart["total"], step=step,
        expires_at=time.time() + settings.confirmation_ttl_seconds))
    return {"confirmation_id": cid, "expires_in_seconds": settings.confirmation_ttl_seconds}


def preview_order(user: dict, max_total: int | None = None, max_eta_minutes: int | None = None,
                  exclude_allergens: list[str] | None = None, veg_only: bool = False) -> dict:
    """Price the cart and issue a confirmation id. Limits the user stated ("under 300",
    "no peanuts") are checked here, so they hold even if the model misreads a menu."""
    avoid = set(normalise_allergens(exclude_allergens))
    with engine.connect() as conn:
        rows = _cart_rows(conn, user)
    cart = _check_cart(user, "preview_order", rows)
    if max_total is not None and cart["total"] > max_total:
        raise _guard(user, "preview_order", "OVER_REQUESTED_LIMIT",
                     f"The total is ₹{cart['total']}, above the ₹{max_total} limit.",
                     hint="Pick a cheaper dish or ask the user to raise the limit.")
    if max_eta_minutes is not None and cart["eta_minutes"] > max_eta_minutes:
        raise _guard(user, "preview_order", "TOO_SLOW",
                     f"Delivery takes {cart['eta_minutes']} minutes, above the {max_eta_minutes} minute limit.",
                     hint="Pick a faster dish or ask the user for more time.")
    for x in rows:
        clash = avoid & possible_allergens(x["dish"])
        if clash or (veg_only and x["dish"]["veg_type"] != "veg"):
            why = f"contains {', '.join(sorted(clash))}" if clash else "is not vegetarian"
            raise _guard(user, "preview_order", "BREAKS_REQUEST",
                         f"{x['dish']['name']} {why}, which the user asked to avoid in this order.",
                         hint="Remove it with add_to_cart mode='set' quantity=0 and pick another dish.")
    with engine.begin() as conn:
        issued = _new_confirmation(conn, user, cart, step=1)
    return {**cart, **issued, "delivery_address": user["address"],
            "needs_second_confirmation": bool(cart["warnings"])}


def place_order(user: dict, confirmation_id: str) -> dict:
    now = time.time()
    with engine.connect() as conn:
        c = conn.execute(select(confirmations).where(
            confirmations.c.id == str(confirmation_id), confirmations.c.user_id == user["id"],
        )).mappings().first()
        rows = _cart_rows(conn, user)
    again = "Call preview_order, show the user the result and wait for a yes."
    if c is None:
        raise _guard(user, "place_order", "INVALID_CONFIRMATION", "That confirmation id is not valid.", hint=again)
    if c["used_at"] is not None:
        raise _guard(user, "place_order", "CONFIRMATION_USED", "That confirmation id was already used.", hint=again)
    if c["expires_at"] <= now:
        raise _guard(user, "place_order", "CONFIRMATION_EXPIRED", "That confirmation id has expired.", hint=again)
    cart = _check_cart(user, "place_order", rows)
    if c["cart_hash"] != _cart_hash(user, cart):
        raise _guard(user, "place_order", "CART_CHANGED",
                     "The cart or profile changed after the preview.", hint=again)

    order_id = None
    with engine.begin() as conn:
        # Only one request can flip used_at from NULL, so a double click cannot order twice.
        claimed = conn.execute(update(confirmations).where(
            confirmations.c.id == c["id"], confirmations.c.used_at.is_(None)).values(used_at=now)).rowcount
        if claimed == 1 and cart["warnings"] and c["step"] == 1:
            second = _new_confirmation(conn, user, cart, step=2)
        elif claimed == 1:
            order_id = "TW" + secrets.token_hex(5).upper()
            r = catalog.RESTAURANTS[cart["restaurant"]["id"]]
            conn.execute(insert(orders).values(
                id=order_id, user_id=user["id"], restaurant_id=r["id"], confirmation_id=c["id"],
                items=cart["items"], total=cart["total"], address=user["address"],
                prep_minutes=max(x["dish"]["prep_minutes"] for x in rows),
                travel_minutes=travel_minutes(catalog.distance_km(user, r)), placed_at=now))
            conn.execute(delete(cart_items).where(cart_items.c.user_id == user["id"]))
    if claimed != 1:
        raise _guard(user, "place_order", "CONFIRMATION_USED", "That confirmation id was already used.", hint=again)
    if order_id is None:
        raise _guard(user, "place_order", "SECOND_CONFIRMATION_REQUIRED",
                     " ".join(w["message"] for w in cart["warnings"]) + " No order was placed.",
                     hint="Ask the user again, stating the total. Only after a second yes, call place_order "
                          "with the new confirmation_id.",
                     details={**second, "total": cart["total"]})
    return track_order(user, order_id)


# ---------------------------------------------------------------- lifecycle

def _status_at(order: dict, now: float) -> tuple[str, int]:
    """Simulator: status is a pure function of elapsed time, so it survives restarts
    and needs no background worker. Returns (status, minutes left)."""
    eta = order["prep_minutes"] + order["travel_minutes"]
    if order["cancelled_at"] is not None:
        return "CANCELLED", 0
    elapsed = (now - order["placed_at"]) * settings.sim_speed / 60
    starts = (0, 1, 2, order["prep_minutes"], eta)      # simulated minute each status begins
    status = [s for s, start in zip(STATUSES, starts) if elapsed >= start or start == 0][-1]
    return status, max(0, round(eta - elapsed))


def _order_view(row: dict) -> dict:
    status, left = _status_at(row, time.time())
    return {
        "order_id": row["id"], "status": status, "minutes_left": left,
        "restaurant": {"id": row["restaurant_id"],
                       "name": catalog.RESTAURANTS[row["restaurant_id"]]["name"]},
        "items": row["items"], "total": row["total"], "delivery_address": row["address"],
        "eta_minutes": row["prep_minutes"] + row["travel_minutes"],
        "can_cancel": status in CANCELLABLE, "placed_at": row["placed_at"],
    }


def _get_order(conn, user: dict, order_id: str | None) -> dict:
    q = select(orders).where(orders.c.user_id == user["id"])
    q = q.where(orders.c.id == order_id.strip().upper()) if order_id else q.order_by(desc(orders.c.placed_at))
    row = conn.execute(q.limit(1)).mappings().first()
    if row is None:     # same answer for "does not exist" and "belongs to someone else"
        raise TwiggyError("ORDER_NOT_FOUND", "No such order on your account.", status=404)
    return dict(row)


def track_order(user: dict, order_id: str | None = None) -> dict:
    with engine.connect() as conn:
        return _order_view(_get_order(conn, user, order_id))


def list_orders(user: dict, limit: int = 20) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(select(orders).where(orders.c.user_id == user["id"])
                            .order_by(desc(orders.c.placed_at)).limit(limit)).mappings().all()
    return [_order_view(dict(r)) for r in rows]


def cancel_order(user: dict, order_id: str) -> dict:
    if not order_id:
        raise TwiggyError("ORDER_NOT_FOUND", "Say which order to cancel.", status=404)
    with engine.connect() as conn:
        row = _get_order(conn, user, order_id)
    status, _ = _status_at(row, time.time())
    if status not in CANCELLABLE:
        raise TwiggyError("CANNOT_CANCEL", f"The order is {status}, so it can no longer be cancelled.", status=409)
    with engine.begin() as conn:
        conn.execute(update(orders).where(orders.c.id == row["id"], orders.c.user_id == user["id"],
                                          orders.c.cancelled_at.is_(None)).values(cancelled_at=time.time()))
    return track_order(user, row["id"])


def usual(user: dict) -> dict | None:
    """The dish this user orders most often that is still allowed and orderable now."""
    counts: dict[str, int] = {}
    for o in list_orders(user, 50):
        if o["status"] != "CANCELLED":
            for item in o["items"]:
                counts[item["dish_id"]] = counts.get(item["dish_id"], 0) + 1
    for dish_id, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        d = catalog.DISHES[dish_id]
        r = catalog.RESTAURANTS[d["restaurant_id"]]
        if r["is_open"] and r["city"] == user["city"] and not blocked_reasons(user, d):
            return {"dish_id": d["id"], "name": d["name"], "price": d["price"],
                    "restaurant": r["name"], "times_ordered": n}
    return None
