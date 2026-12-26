"""Dietary guardrails. Pure functions: no database, no network, no LLM.

`blocked_reasons` is the single answer to "may this user eat this dish?".
Search, menu, add_to_cart, preview_order and place_order all call it, so a
rule cannot hold in one place and be missing in another.
"""
from __future__ import annotations

import re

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
