"""Distance and delivery-time maths."""
from __future__ import annotations

import math

from .config import settings

# Default delivery points: the centre of each city's restaurant cluster.
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9680, 77.5871),
    "Chennai": (13.0689, 80.2747),
    "Delhi": (28.6225, 77.2146),
    "Hyderabad": (17.3892, 78.4804),
    "Mumbai": (19.0590, 72.8782),
    "Pune": (18.5116, 73.8745),
}

_ALIASES = {
    "bangalore": "Bengaluru", "blr": "Bengaluru", "bombay": "Mumbai",
    "madras": "Chennai", "new delhi": "Delhi", "ncr": "Delhi", "hyd": "Hyderabad",
    "poona": "Pune",
}


def normalise_city(city: str | None) -> str | None:
    """Map user input to one of our six cities, or None if we don't deliver there."""
    if not city:
        return None
    key = city.strip().lower()
    if key in _ALIASES:
        return _ALIASES[key]
    for known in CITY_CENTRES:
        if known.lower() == key:
            return known
    return None


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> int:
    """Rider time at city speed, rounded up, with a one-minute floor."""
    return max(1, math.ceil(distance_km / settings.rider_speed_kmph * 60))
