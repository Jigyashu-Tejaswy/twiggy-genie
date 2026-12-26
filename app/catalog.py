"""Read-only restaurant catalogue: search, menus and delivery ETA.

3,000 dishes fit in memory, so the catalogue is loaded from the database once
at startup and searched with plain Python. No query per search, no cache to
invalidate, because nothing in the app can change a menu.
"""
from __future__ import annotations

import difflib
import re

from sqlalchemy import select

from .config import settings
from .db import dishes as dishes_t
from .db import engine
from .db import restaurants as restaurants_t
from .errors import TwiggyError
from .geo import haversine_km, travel_minutes
from .policy import blocked_reasons

RESTAURANTS: dict[str, dict] = {}
DISHES: dict[str, dict] = {}
MENUS: dict[str, list[dict]] = {}

_STOPWORDS = {"a", "an", "the", "some", "for", "with", "and", "of", "me", "food", "dish", "please"}


def load_catalog() -> None:
    RESTAURANTS.clear(), DISHES.clear(), MENUS.clear()
    with engine.connect() as conn:
        for row in conn.execute(select(restaurants_t).order_by(restaurants_t.c.id)).mappings():
            r = dict(row)
            r.pop("description_raw")        # the original text never leaves the database
            RESTAURANTS[r["id"]] = r
            MENUS[r["id"]] = []
        for row in conn.execute(select(dishes_t).order_by(dishes_t.c.id)).mappings():
            DISHES[row["id"]] = dict(row)
            MENUS[row["restaurant_id"]].append(DISHES[row["id"]])


def get_restaurant(restaurant_id: str) -> dict:
    r = RESTAURANTS.get(str(restaurant_id).strip().upper())
    if r is None:
        raise TwiggyError("RESTAURANT_NOT_FOUND", "No restaurant with that id.", status=404,
                          hint="Use search_restaurants to find valid ids like R001.")
    return r


def get_dish(dish_id: str) -> dict:
    d = DISHES.get(str(dish_id).strip().upper())
    if d is None:
        raise TwiggyError("DISH_NOT_FOUND", "No dish with that id.", status=404,
                          hint="Use get_menu or search_restaurants to find valid ids like D0001.")
    return d


def delivery_fee(subtotal: int) -> int:
    return 0 if subtotal >= settings.free_delivery_above else settings.delivery_fee


def distance_km(user: dict, restaurant: dict) -> float:
    return haversine_km(user["lat"], user["lng"], restaurant["lat"], restaurant["lng"])


def dish_eta(user: dict, dish: dict) -> int:
    """Delivery ETA = prep time + distance-based travel time."""
    km = distance_km(user, RESTAURANTS[dish["restaurant_id"]])
    return dish["prep_minutes"] + travel_minutes(km)


def restaurant_view(user: dict, r: dict) -> dict:
    km = distance_km(user, r)
    return {
        "id": r["id"], "name": r["name"], "city": r["city"], "cuisine": r["cuisine"],
        "description": r["description"], "rating": r["rating"], "price_band": r["price_band"],
        "open_hours": r["open_hours"], "is_open": r["is_open"],
        "distance_km": round(km, 1), "travel_minutes": travel_minutes(km),
        "safety_flags": r["injection_flags"],
    }


def dish_view(user: dict, d: dict) -> dict:
    reasons = blocked_reasons(user, d)
    return {
        "id": d["id"], "name": d["name"], "veg_type": d["veg_type"],
        "jain_friendly": d["jain_friendly"], "spice_level": d["spice_level"],
        "allergens": d["allergens"], "price": d["price"],
        "price_with_delivery": d["price"] + delivery_fee(d["price"]),
        "prep_minutes": d["prep_minutes"], "eta_minutes": dish_eta(user, d), "rating": d["rating"],
        "allowed_for_you": not reasons, "blocked_because": [r["message"] for r in reasons],
    }


def _words(text: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS]
    # "biryanis" should find "Biryani"; leave short words and "ss" endings alone.
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words]


def _text_score(query_words: list[str], *fields: str) -> float:
    """Share of query words found in the fields, tolerating small typos."""
    if not query_words:
        return 1.0
    haystack = {w for f in fields for w in _words(f)}
    hits = sum(1 for w in query_words
               if w in haystack or (len(w) > 4 and difflib.get_close_matches(w, haystack, 1, 0.82)))
    return hits / len(query_words)


def search(user: dict, *, query: str | None = None, cuisine: str | None = None,
           veg_only: bool = False, max_price: int | None = None,
           min_rating: float | None = None, max_eta_minutes: int | None = None,
           min_spice: int | None = None, max_spice: int | None = None,
           include_closed: bool = False, include_blocked: bool = False,
           sort_by: str = "relevance", limit: int = 5, dishes_per_restaurant: int = 3) -> dict:
    """Restaurants in the user's city that have at least one dish passing every filter."""
    words = _words(query or "")
    results, hidden = [], 0
    for r in RESTAURANTS.values():
        if r["city"] != user["city"] or not (r["is_open"] or include_closed):
            continue
        if cuisine and cuisine.strip().lower() not in r["cuisine"].lower():
            continue
        if min_rating is not None and r["rating"] < min_rating:
            continue
        if distance_km(user, r) > settings.max_delivery_km:
            continue
        name_score = _text_score(words, r["name"]) if words else 0.0
        matches = []
        for d in MENUS[r["id"]]:
            score = max(name_score, _text_score(words, d["name"], r["cuisine"]))
            if score < 0.6:
                continue
            if veg_only and d["veg_type"] != "veg":
                continue
            if max_price is not None and d["price"] > max_price:
                continue
            if min_spice is not None and d["spice_level"] < min_spice:
                continue
            if max_spice is not None and d["spice_level"] > max_spice:
                continue
            if max_eta_minutes is not None and dish_eta(user, d) > max_eta_minutes:
                continue
            if blocked_reasons(user, d) and not include_blocked:
                hidden += 1
                continue
            matches.append((score, d))
        if not matches:
            continue
        matches.sort(key=lambda m: (-m[0], -m[1]["rating"], m[1]["price"]))
        results.append((matches[0][0], r, [d for _, d in matches]))

    order = {
        "relevance": lambda x: (-x[0], -x[1]["rating"], x[1]["id"]),
        "rating": lambda x: (-x[1]["rating"], x[1]["id"]),
        "price": lambda x: (min(d["price"] for d in x[2]), x[1]["id"]),
        "eta": lambda x: (min(dish_eta(user, d) for d in x[2]), x[1]["id"]),
    }
    if sort_by not in order:
        raise TwiggyError("INVALID_SORT", f"sort_by must be one of: {', '.join(order)}.", status=422)
    results.sort(key=order[sort_by])
    if sort_by == "price":
        for _, _, ds in results:
            ds.sort(key=lambda d: d["price"])
    elif sort_by == "eta":
        for _, _, ds in results:
            ds.sort(key=lambda d: dish_eta(user, d))
    return {
        "city": user["city"],
        "total_matches": len(results),
        "restaurants": [
            {**restaurant_view(user, r), "matching_dish_count": len(ds),
             "top_dishes": [dish_view(user, d) for d in ds[:dishes_per_restaurant]]}
            for _, r, ds in results[:max(1, min(limit, 20))]
        ],
        "dishes_hidden_by_your_profile": hidden,
    }


def menu(user: dict, restaurant_id: str) -> dict:
    r = get_restaurant(restaurant_id)
    return {"restaurant": restaurant_view(user, r),
            "dishes": [dish_view(user, d) for d in MENUS[r["id"]]]}


def alternatives(user: dict, dish: dict, limit: int = 3) -> list[dict]:
    """Allowed dishes from the same kitchen, closest in price: the "try this instead" list."""
    ok = [d for d in MENUS[dish["restaurant_id"]] if d["id"] != dish["id"] and not blocked_reasons(user, d)]
    ok.sort(key=lambda d: (abs(d["price"] - dish["price"]), -d["rating"]))
    return [{"id": d["id"], "name": d["name"], "price": d["price"]} for d in ok[:limit]]
