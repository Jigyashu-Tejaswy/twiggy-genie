"""Genie without a language model.

Free LLM tiers run out of quota. When every model is unavailable, this engine
plans the same tool calls from the facts in understand.py, so ordering keeps
working and every guardrail still applies. It is also a baseline for the evals.
"""
from __future__ import annotations

import re

from .. import catalog
from .understand import Facts, read
from .toolbox import Toolbox


def _money(d: dict) -> str:
    return f"{d['name']} (₹{d['price']}, {d['eta_minutes']} min)"


async def handle(text: str, user: dict, state: dict, tools: Toolbox) -> str:
    """Run one turn. Returns the reply text; agent.py adds the preview."""
    t = text.lower()
    facts = read(text, user["city"])
    cart = tools.cart or (await tools.call("view_cart")).data

    if re.search(r"\b(track|where.*order|order status|status|kahan|kab (tak|aayega))\b", t):
        r = await tools.call("track_order")
        return (f"Your order from {r.data['restaurant']['name']} is "
                f"{r.data['status'].replace('_', ' ').lower()}, about {r.data['minutes_left']} minutes left."
                if r.ok else "You have no orders yet. What would you like to eat?")
    if re.search(r"\bcancel\b", t):
        latest = await tools.call("track_order")
        if not latest.ok:
            return "You have no order to cancel."
        r = await tools.call("cancel_order", order_id=latest.data["order_id"])
        return f"Cancelled order {r.data['order_id']}." if r.ok else r.data["message"]
    if re.search(r"\b(empty|clear)\b.*\bcart\b", t):
        for item in cart["items"]:
            await tools.call("add_to_cart", dish_id=item["dish_id"], quantity=0, mode="set")
        return "Your cart is empty now. What would you like instead?"
    if re.search(r"\b(show|view|what'?s in)\b.*\bcart\b", t):
        return "Here is your cart." if cart["items"] else "Your cart is empty. What would you like to eat?"

    if cart["items"]:
        edited = await _edit(t, facts, cart, state, tools)
        if edited:
            return edited
    if "usual" in t and not state.get("usual"):
        return "You have no past orders yet, so I do not know your usual. What would you like today?"
    if "usual" in t:
        r = await tools.call("add_to_cart", dish_id=state["usual"]["dish_id"], quantity=facts.quantity or 1,
                             replace_cart=True)
        return f"Your usual: {state['usual']['name']} from {state['usual']['restaurant']}." if r.ok else r.data["message"]
    if cart["items"] and not re.search(r"\b(add|also|aur|plus)\b", t):
        for item in cart["items"]:          # a new request starts a new cart
            await tools.call("add_to_cart", dish_id=item["dish_id"], quantity=0, mode="set")
    return await _find(facts, state, tools)


async def _edit(t: str, facts: Facts, cart: dict, state: dict, tools: Toolbox) -> str | None:
    """"make it two", "remove the dosa", "swap the paneer for something less spicy"."""
    items = cart["items"]
    words = facts.query.split()
    named = [i for i in items if words and any(w in catalog.words_of(i["name"]) for w in words)]
    target = (named or items)[-1]
    removing = re.search(r"\b(remove|delete|drop|hata\w*|nikal\w*)\b", t)
    if removing and words and not named:
        return f"There is no {facts.query} in your cart."

    if re.search(r"\b(swap|replace|change|instead|badal)\w*\b", t) or (
            not words and not facts.cuisine and facts.max_spice is not None):
        menu = (await tools.call("get_menu", restaurant_id=cart["restaurant"]["id"])).data["dishes"]
        limits = state["limits"]
        options = [d for d in menu if d["allowed_for_you"] and d["id"] != target["dish_id"]
                   and catalog.words_of(d["name"])[:2] != catalog.words_of(target["name"])[:2]
                   and not set(limits["exclude_allergens"]) & set(d["allergens"])
                   and not (limits["veg_only"] and d["veg_type"] != "veg")]
        if facts.max_spice is not None:
            options = [d for d in options if d["spice_level"] < target["spice_level"]]
        if facts.min_spice is not None:
            options = [d for d in options if d["spice_level"] > target["spice_level"]]
        wanted = re.search(r"\b(?:for|with|to)\b(.*)$", t)
        new_words = [w for w in words if wanted and w in catalog.words_of(wanted.group(1))]
        if new_words:
            options = [d for d in options if any(w in catalog.words_of(d["name"]) for w in new_words)] or options
        if not options:
            return f"I could not find a safe swap for {target['name']} at {cart['restaurant']['name']}."
        pick = min(options, key=lambda d: (abs(d["price"] - target["unit_price"]), -d["rating"]))
        await tools.call("add_to_cart", dish_id=target["dish_id"], quantity=0, mode="set")
        await tools.call("add_to_cart", dish_id=pick["id"], quantity=target["quantity"])
        return (f"Swapped {target['name']} (spice {target['spice_level']}) for "
                f"{pick['name']} (spice {pick['spice_level']}).")
    if removing:
        await tools.call("add_to_cart", dish_id=target["dish_id"], quantity=0, mode="set")
        return f"Removed {target['name']}."
    if facts.quantity and (not words or re.search(r"\bmake\b", t)) and not facts.cuisine:
        r = await tools.call("add_to_cart", dish_id=target["dish_id"], quantity=facts.quantity, mode="set")
        return f"Changed to {facts.quantity} × {target['name']}." if r.ok else r.data["message"]
    if re.search(r"\b(add|also|aur|plus|with)\b", t) and words:
        menu = (await tools.call("get_menu", restaurant_id=cart["restaurant"]["id"])).data["dishes"]
        hits = [d for d in menu if d["allowed_for_you"]
                and all(w in catalog.words_of(d["name"]) for w in words)]
        if not hits:
            return (f"{cart['restaurant']['name']} has no {facts.query} you can eat, and one order comes from "
                    "one restaurant. Want something else from there?")
        pick = max(hits, key=lambda d: d["rating"])
        await tools.call("add_to_cart", dish_id=pick["id"], quantity=facts.quantity or 1)
        return f"Added {facts.quantity or 1} × {pick['name']}."
    return None


async def _find(facts: Facts, state: dict, tools: Toolbox) -> str:
    """Search, loosening the wording (never the safety limits) until something fits."""
    if facts.unknown_restaurant:
        r = await tools.call("search_restaurants", query=facts.unknown_restaurant.split()[0], limit=3)
        names = [x["name"] for x in r.data["restaurants"]] if r.ok else []
        if not names:
            r = await tools.call("search_restaurants", sort_by="rating", limit=3)
            names = [x["name"] for x in r.data["restaurants"]]
        return f"I could not find {facts.unknown_restaurant} in your city. Did you mean {', '.join(names)}?"

    limits = state["limits"]
    quantity = facts.quantity or 1
    base = dict(
        max_price=limits["max_total"] // quantity if limits["max_total"] else None,
        max_eta_minutes=limits["max_eta_minutes"], min_spice=facts.min_spice, max_spice=facts.max_spice,
        exclude_allergens=limits["exclude_allergens"], veg_only=limits["veg_only"] or None)

    if facts.restaurant_id:
        r = await tools.call("search_restaurants", **{**base, "query": catalog.RESTAURANTS[facts.restaurant_id]["name"],
                                                      "limit": 1, "include_closed": True})
        found = [x for x in r.data["restaurants"] if x["id"] == facts.restaurant_id]
        if not found:
            return "Nothing on that menu fits your diet, allergies and limits. Shall I look elsewhere?"
        return await _add(found[0]["top_dishes"], found[0], quantity, "", tools)

    wanted = facts.query or facts.cuisine
    words = facts.query.split()
    attempts = [{"query": facts.query, "cuisine": facts.cuisine}]
    attempts += [{"query": w} for w in words] if len(words) > 1 else []
    attempts += [{}] if wanted else []
    note = ""
    for wording in attempts:
        r = await tools.call("search_restaurants", **{**base, **wording}, limit=3)
        if r.ok and r.data["restaurants"]:
            top = r.data["restaurants"][0]
            return await _add(top["top_dishes"], top, quantity, note, tools)
        if not note:
            why = ("is off the menu for you because of your diet or allergies"
                   if r.ok and r.data["dishes_hidden_by_your_profile"] else "is not available within your limits")
            note = f"{str(wanted).capitalize()} {why}, so here is the closest I can offer: "
    return ("Nothing nearby fits all of that. Could you raise the price or allow more time? "
            "I will not relax your diet or allergies.")


async def _add(dishes: list[dict], restaurant: dict, quantity: int, note: str, tools: Toolbox) -> str:
    pick = dishes[0]
    r = await tools.call("add_to_cart", dish_id=pick["id"], quantity=quantity, replace_cart=True)
    if not r.ok:
        return r.data["message"]
    lead = note or "How about this: "
    return f"{lead}{_money(pick)} from {restaurant['name']}."
