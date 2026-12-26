"""Bonus features: time-of-day suggestions and group orders from a shared link."""
from __future__ import annotations

import datetime as dt
import secrets
import time
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import insert, select, update

from . import catalog, orders
from .api import User
from .auth import user_by_id
from .db import engine, group_links
from .errors import TwiggyError
from .policy import blocked_reasons
from .ratelimit import rate_limit

router = APIRouter(prefix="/api")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
GROUP_TTL = 3 * 3600

# (from hour, greeting, cuisines that suit it)
_MEALS = [
    (0, "Late-night cravings", ("Street Food", "Chinese", "Desserts")),
    (5, "Good morning", ("South Indian", "Healthy", "Street Food")),
    (11, "Lunch time", ("Biryani", "North Indian", "South Indian")),
    (16, "Evening snack time", ("Street Food", "Desserts", "Chinese")),
    (19, "Dinner time", ("North Indian", "Biryani", "Chinese", "Seafood")),
    (23, "Late-night cravings", ("Street Food", "Chinese", "Desserts")),
]


def suggest(user: dict, hour: int) -> dict:
    """One well-rated dish per fitting cuisine, within the user's diet, allergies and budget."""
    _, greeting, cuisines = [m for m in _MEALS if hour >= m[0]][-1]
    picks = []
    for cuisine in cuisines:
        options = [
            d for r in catalog.RESTAURANTS.values()
            if r["city"] == user["city"] and r["is_open"] and r["cuisine"] == cuisine
            for d in catalog.MENUS[r["id"]] if d["price"] <= user["budget"] and not blocked_reasons(user, d)]
        if options:
            d = max(options, key=lambda d: (d["rating"], -catalog.dish_eta(user, d)))
            picks.append({"dish_id": d["id"], "name": d["name"], "price": d["price"],
                          "eta_minutes": catalog.dish_eta(user, d),
                          "restaurant": catalog.RESTAURANTS[d["restaurant_id"]]["name"]})
    return {"greeting": greeting, "dishes": picks[:3]}


@router.get("/suggestions")
def suggestions(user: User) -> dict:
    return suggest(user, dt.datetime.now(IST).hour)


# ---- group orders. Friends need no account. A link can only add dishes to one cart:
# it cannot see the address, remove items or place the order, and every dish still
# passes the host's own diet, allergy and closed-restaurant checks.

class GroupItem(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    dish_id: str
    quantity: int = Field(1, ge=1, le=10)


def _open_link(link_id: str) -> tuple[dict, dict]:
    with engine.connect() as conn:
        link = conn.execute(select(group_links).where(
            group_links.c.id == link_id, group_links.c.expires_at > time.time())).mappings().first()
    if link is None:
        raise TwiggyError("LINK_EXPIRED", "This group order link has expired.", status=404)
    return dict(link), user_by_id(link["user_id"])


@router.post("/group", status_code=201)
def start_group(user: User) -> dict:
    if not orders.view_cart(user)["items"]:
        raise TwiggyError("EMPTY_CART", "Add a first dish, so friends know which restaurant it is.", status=409)
    link_id = secrets.token_urlsafe(12)
    with engine.begin() as conn:
        conn.execute(insert(group_links).values(
            id=link_id, user_id=user["id"], activity=[], expires_at=time.time() + GROUP_TTL))
    return {"id": link_id}


@router.get("/group/{link_id}", dependencies=[Depends(rate_limit("group", 120))])
def view_group(link_id: str) -> dict:
    link, host = _open_link(link_id)
    cart = orders.view_cart(host)
    menu = catalog.menu(host, cart["restaurant"]["id"])["dishes"] if cart["restaurant"] else []
    return {"host": host["name"] or "Your friend", "restaurant": cart["restaurant"], "total": cart["total"],
            "items": [{"name": i["name"], "quantity": i["quantity"]} for i in cart["items"]],
            "menu": [{k: d[k] for k in ("id", "name", "price", "spice_level", "veg_type")}
                     for d in menu if d["allowed_for_you"]],
            "activity": link["activity"]}


@router.post("/group/{link_id}/items", dependencies=[Depends(rate_limit("group-add", 30))])
def add_to_group(link_id: str, body: GroupItem) -> dict:
    link, host = _open_link(link_id)
    if not orders.view_cart(host)["items"]:
        raise TwiggyError("ORDER_CLOSED", "The host has already ordered or emptied the cart.", status=409)
    orders.add_to_cart(host, body.dish_id, body.quantity)
    entry = {"name": body.name.strip() or "A friend", "dish": catalog.get_dish(body.dish_id)["name"],
             "quantity": body.quantity}
    with engine.begin() as conn:
        conn.execute(update(group_links).where(group_links.c.id == link_id)
                     .values(activity=[*link["activity"], entry][-50:]))
    return view_group(link_id)
