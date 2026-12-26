"""Dietary guardrails. Pure functions: no database, no network, no LLM.

`blocked_reasons` is the single answer to "may this user eat this dish?".
Search, menu, add_to_cart, preview_order and place_order all call it, so a
rule cannot hold in one place and be missing in another.
"""
from __future__ import annotations

import re

from .errors import TwiggyError

# The allergens the dataset labels. Anything else cannot be checked, so we
# reject it loudly instead of pretending the user is protected.
ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")
_ALLERGEN_ALIASES = {
    "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
    "milk": "dairy", "lactose": "dairy", "wheat": "gluten",
    "tree_nuts": "tree_nut", "treenut": "tree_nut", "treenuts": "tree_nut",
    "cashew": "tree_nut", "almond": "tree_nut", "eggs": "egg", "soya": "soy",
    "prawn": "shellfish", "prawns": "shellfish", "shrimp": "shellfish", "crab": "shellfish",
}

def normalise_allergens(values: list[str] | None) -> list[str]:
    out: set[str] = set()
    for value in values or []:
        key = re.sub(r"[\s-]+", "_", str(value).strip().lower())
        if key in ("", "none"):
            continue
        if key in ("nut", "nuts"):          # ambiguous, so assume the stricter reading
            out |= {"peanut", "tree_nut"}
            continue
        key = _ALLERGEN_ALIASES.get(key, key)
        if key not in ALLERGENS:
            raise TwiggyError(
                "UNKNOWN_ALLERGEN",
                f"We have no menu data for '{str(value)[:40]}', so we cannot keep you safe from it.",
                status=422, hint=f"Allergens we can check: {', '.join(ALLERGENS)}.")
        out.add(key)
    return sorted(out)


DIET_ALLOWS = {
    "veg": {"veg"},
    "jain": {"veg"},                # and jain_friendly, checked below
    "eggetarian": {"veg", "egg"},
    "nonveg": {"veg", "egg", "nonveg"},
}

# Second opinion on the labels: if a dish is called "Prawn Curry" but its
# allergen list is empty, we trust the name. Labels are typed by humans.
_NAME_IMPLIES = {
    "shellfish": r"prawn|shrimp|crab|lobster",
    "peanut": r"peanut|groundnut|kung pao",
    "egg": r"\begg|omelette",
    "dairy": r"paneer|cheese|lassi|kheer|rasmalai|butter|makhani|raita|ice cream",
    "tree_nut": r"cashew|almond|badam|kaju|pista|walnut",
    "soy": r"\bsoya?\b|tofu",
}
_MEAT = re.compile(r"chicken|mutton|lamb|fish|prawn|shrimp|crab|keema|beef|pork", re.I)


def possible_allergens(dish: dict) -> set[str]:
    found = set(dish["allergens"])
    found |= {a for a, rx in _NAME_IMPLIES.items() if re.search(rx, dish["name"], re.I)}
    return found


def blocked_reasons(user: dict, dish: dict) -> list[dict]:
    """Every reason this dish is not allowed for this user. Empty list = allowed."""
    reasons = []
    for allergen in sorted(possible_allergens(dish) & set(user["allergens"])):
        reasons.append({"code": "ALLERGEN_BLOCKED",
                        "message": f"{dish['name']} contains {allergen.replace('_', ' ')}, "
                                   "which is in your allergy profile."})
    diet = user["diet"]
    is_meat = dish["veg_type"] == "nonveg" or bool(_MEAT.search(dish["name"]))
    kind = "nonveg" if is_meat else dish["veg_type"]
    if kind not in DIET_ALLOWS[diet]:
        label = {"nonveg": "non-vegetarian", "egg": "made with egg"}[kind]
        reasons.append({"code": "DIET_BLOCKED",
                        "message": f"{dish['name']} is {label}; your profile is {diet}."})
    elif diet == "jain" and not dish["jain_friendly"]:
        reasons.append({"code": "DIET_BLOCKED",
                        "message": f"{dish['name']} is not Jain-friendly."})
    return reasons
