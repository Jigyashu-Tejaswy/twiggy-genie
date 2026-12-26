"""Search, ETA, cart, order lifecycle and isolation between users."""
import time

import pytest
from sqlalchemy import update

from app import catalog
from app.db import engine, orders
from app.geo import haversine_km, travel_minutes
from tests.helpers import find_dish


def age_order(order_id, simulated_minutes):
    """Move an order into the past instead of sleeping."""
    from app.config import settings
    with engine.begin() as conn:
        conn.execute(update(orders).where(orders.c.id == order_id).values(
            placed_at=time.time() - simulated_minutes * 60 / settings.sim_speed))


def order_one(u):
    dish = find_dish(where=lambda d: d["price"] < 300)
    u.tool("add_to_cart", dish_id=dish["id"])
    _, p = u.tool("preview_order")
    ok, order = u.tool("place_order", confirmation_id=p["confirmation_id"])
    assert ok
    return order


def test_dataset_is_seeded(client):
    assert client.get("/health").json() == {"ok": True, "restaurants": 120, "dishes": 3000}


def test_every_filter_holds_on_the_same_dish(user):
    _, res = user().tool("search_restaurants", veg_only=True, max_price=250, min_spice=4,
                         max_eta_minutes=35, min_rating=3.5, limit=20)
    assert res["restaurants"]
    for r in res["restaurants"]:
        assert r["city"] == "Bengaluru" and r["is_open"] and r["rating"] >= 3.5
        for d in r["top_dishes"]:
            assert d["veg_type"] == "veg" and d["price"] <= 250
            assert d["spice_level"] >= 4 and d["eta_minutes"] <= 35


@pytest.mark.parametrize("sort_by", ["price", "eta", "rating"])
def test_sorting(user, sort_by):
    _, res = user().tool("search_restaurants", sort_by=sort_by, limit=20)
    keys = {"price": lambda r: r["top_dishes"][0]["price"],
            "eta": lambda r: r["top_dishes"][0]["eta_minutes"], "rating": lambda r: -r["rating"]}
    values = [keys[sort_by](r) for r in res["restaurants"]]
    assert values == sorted(values)


def test_plural_and_typo_queries(user):
    u = user()
    for query in ("masala dosas", "masla dosa", "Masala Dosa"):
        _, res = u.tool("search_restaurants", query=query)
        assert "Masala Dosa" in res["restaurants"][0]["top_dishes"][0]["name"]


def test_eta_is_prep_plus_travel(user):
    u = user()
    me = u.rest("GET", "/me").json()
    _, menu = u.tool("get_menu", restaurant_id="R001")
    r = catalog.RESTAURANTS["R001"]
    travel = travel_minutes(haversine_km(me["lat"], me["lng"], r["lat"], r["lng"]))
    assert len(menu["dishes"]) == 25
    assert all(d["eta_minutes"] == d["prep_minutes"] + travel for d in menu["dishes"])


def test_closed_restaurants_are_hidden_and_refuse_orders(user):
    u = user()
    _, res = u.tool("search_restaurants", limit=20)
    assert all(r["is_open"] for r in res["restaurants"])
    ok, err = u.tool("add_to_cart", dish_id=find_dish(is_open=False)["id"])
    assert not ok and err["code"] == "RESTAURANT_CLOSED"


def test_restaurant_closing_after_preview_blocks_the_order(user, monkeypatch):
    u = user()
    dish = find_dish(where=lambda d: d["price"] < 300)
    u.tool("add_to_cart", dish_id=dish["id"])
    _, p = u.tool("preview_order")
    monkeypatch.setitem(catalog.RESTAURANTS[dish["restaurant_id"]], "is_open", False)
    assert u.tool("place_order", confirmation_id=p["confirmation_id"])[1]["code"] == "RESTAURANT_CLOSED"


def test_cart_add_set_and_remove(user):
    u = user()
    dish = find_dish()["id"]
    assert u.tool("add_to_cart", dish_id=dish)[1]["items"][0]["quantity"] == 1
    assert u.tool("add_to_cart", dish_id=dish)[1]["items"][0]["quantity"] == 2
    assert u.tool("add_to_cart", dish_id=dish, quantity=5, mode="set")[1]["items"][0]["quantity"] == 5
    assert u.tool("add_to_cart", dish_id=dish, quantity=0, mode="set")[1]["items"] == []
    assert not u.tool("add_to_cart", dish_id=dish, quantity=-1)[0]
    assert not u.tool("add_to_cart", dish_id="D9999")[0]


def test_one_restaurant_per_cart(user):
    u = user()
    first = find_dish(restaurant="R001")
    second = find_dish(where=lambda d: d["restaurant_id"] != "R001")
    u.tool("add_to_cart", dish_id=first["id"])
    assert u.tool("add_to_cart", dish_id=second["id"])[1]["code"] == "DIFFERENT_RESTAURANT"
    _, cart = u.tool("add_to_cart", dish_id=second["id"], replace_cart=True)
    assert [i["dish_id"] for i in cart["items"]] == [second["id"]]


def test_far_away_restaurant_cannot_deliver(user):
    u = user(city="Delhi")
    u.tool("add_to_cart", dish_id=find_dish(city="Pune")["id"])
    assert u.tool("preview_order")[1]["code"] == "OUT_OF_RANGE"


def test_lifecycle(user):
    u = user()
    order = order_one(u)
    dish = catalog.DISHES[order["items"][0]["dish_id"]]
    for minutes, status in ((0, "PLACED"), (1.2, "ACCEPTED"), (3, "PREPARING"),
                            (dish["prep_minutes"] + 0.5, "OUT_FOR_DELIVERY"),
                            (order["eta_minutes"] + 1, "DELIVERED")):
        age_order(order["order_id"], minutes)
        assert u.tool("track_order", order_id=order["order_id"])[1]["status"] == status
    assert u.tool("cancel_order", order_id=order["order_id"])[1]["code"] == "CANNOT_CANCEL"


def test_cancel(user):
    u = user()
    order = order_one(u)
    ok, cancelled = u.tool("cancel_order", order_id=order["order_id"])
    assert ok and cancelled["status"] == "CANCELLED"
    assert u.tool("cancel_order", order_id=order["order_id"])[1]["code"] == "CANNOT_CANCEL"


def test_order_events_stream(user):
    u = user()
    order = order_one(u)
    age_order(order["order_id"], 500)
    res = u.rest("GET", f"/orders/{order['order_id']}/events")
    assert res.headers["content-type"].startswith("text/event-stream") and '"DELIVERED"' in res.text


def test_users_cannot_see_each_other(user):
    a, b = user(), user()
    order = order_one(a)
    a.tool("add_to_cart", dish_id=find_dish()["id"])
    assert b.tool("view_cart")[1]["items"] == []
    for tool in ("track_order", "cancel_order"):
        assert b.tool(tool, order_id=order["order_id"])[1]["code"] == "ORDER_NOT_FOUND"
    assert b.rest("GET", f"/orders/{order['order_id']}").status_code == 404
