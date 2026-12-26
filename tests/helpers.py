"""Pick real dishes out of the seeded catalogue by property."""
from app import catalog
from app.policy import possible_allergens


def find_dish(city="Bengaluru", is_open=True, where=lambda d: True, restaurant=None):
    for d in catalog.DISHES.values():
        r = catalog.RESTAURANTS[d["restaurant_id"]]
        if (city in (None, r["city"]) and r["is_open"] == is_open and where(d)
                and (restaurant is None or r["id"] == restaurant)):
            return d
    raise LookupError("no such dish")


def contains(allergen):
    return lambda d: allergen in possible_allergens(d)
