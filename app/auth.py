"""Accounts, passwords and bearer tokens.

* Passwords are hashed with scrypt and a random salt per user.
* Tokens are 256-bit random strings. Only their SHA-256 hash is stored, so a
  leaked database does not leak working tokens.
* One token works for both the REST API and the MCP endpoint.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from typing import Any

from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from .config import settings
from .db import engine, sessions, users
from .errors import TwiggyError
from .geo import CITY_CENTRES, normalise_city

DIETS = ("veg", "jain", "eggetarian", "nonveg")
_DIET_ALIASES = {
    "vegetarian": "veg", "egg": "eggetarian", "eggitarian": "eggetarian",
    "non-veg": "nonveg", "non veg": "nonveg", "non-vegetarian": "nonveg",
}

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
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PROFILE_COLUMNS = [c for c in users.c if c.name != "password_hash"]


def normalise_diet(value: str) -> str:
    key = str(value or "").strip().lower()
    key = _DIET_ALIASES.get(key, key)
    if key not in DIETS:
        raise TwiggyError("INVALID_DIET", f"diet must be one of: {', '.join(DIETS)}.", status=422)
    return key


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


def _require_city(value: str | None) -> str:
    city = normalise_city(value)
    if city is None:
        raise TwiggyError("CITY_NOT_SERVED", f"We deliver in {', '.join(CITY_CENTRES)}.", status=422)
    return city


def _require_budget(value: Any) -> int:
    budget = int(value)
    if not 1 <= budget <= 100_000:
        raise TwiggyError("INVALID_BUDGET", "Budget must be between ₹1 and ₹1,00,000.", status=422)
    return budget


def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    salt_hex = stored.split("$")[0]
    return hmac.compare_digest(_hash_password(password, bytes.fromhex(salt_hex)), stored)


# Checked when the email is unknown, so timing does not reveal which emails exist.
_DUMMY_HASH = _hash_password("not-a-real-password")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _new_user(conn, *, diet: str, city: str, allergens: list[str] | None = None,
              budget: int | None = None, name: str = "", address: str = "",
              email: str | None = None, password_hash: str | None = None) -> int:
    city = _require_city(city)
    lat, lng = CITY_CENTRES[city]
    return conn.execute(insert(users).values(
        email=email, password_hash=password_hash, name=name[:80], city=city,
        address=address[:200] or f"City centre, {city}", lat=lat, lng=lng,
        diet=normalise_diet(diet), allergens=normalise_allergens(allergens),
        budget=_require_budget(500 if budget is None else budget), created_at=time.time(),
    )).inserted_primary_key[0]


def _new_session(conn, user_id: int) -> str:
    token = "tw_" + secrets.token_urlsafe(32)
    conn.execute(insert(sessions).values(
        token_hash=_token_hash(token), user_id=user_id,
        expires_at=time.time() + settings.session_ttl_days * 86400))
    return token


def signup(email: str, password: str, **profile: Any) -> str:
    email = email.strip().lower()
    if not _EMAIL.match(email):
        raise TwiggyError("INVALID_EMAIL", "Enter a valid email address.", status=422)
    if len(password) < 8:
        raise TwiggyError("WEAK_PASSWORD", "Use at least 8 characters.", status=422)
    try:
        with engine.begin() as conn:
            uid = _new_user(conn, email=email, password_hash=_hash_password(password), **profile)
            return _new_session(conn, uid)
    except IntegrityError:
        raise TwiggyError("EMAIL_TAKEN", "An account with this email already exists.", status=409) from None


def login(email: str, password: str) -> str:
    with engine.begin() as conn:
        row = conn.execute(select(users.c.id, users.c.password_hash)
                           .where(users.c.email == email.strip().lower())).first()
        ok = _verify_password(password, row.password_hash if row else _DUMMY_HASH)
        if not (row and ok):
            raise TwiggyError("INVALID_CREDENTIALS", "Email or password is incorrect.", status=401)
        return _new_session(conn, row.id)


def logout(token: str) -> None:
    with engine.begin() as conn:
        conn.execute(delete(sessions).where(sessions.c.token_hash == _token_hash(token)))


def create_eval_user(diet: str, allergens: list[str] | None, city: str, budget: int | None) -> str:
    """The graders' contract: every call makes a fresh, isolated user."""
    with engine.begin() as conn:
        return _new_session(conn, _new_user(conn, diet=diet, allergens=allergens, city=city,
                                            budget=budget, name="Eval user"))


def user_from_token(token: str) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(
            select(*_PROFILE_COLUMNS).join(sessions, sessions.c.user_id == users.c.id)
            .where(sessions.c.token_hash == _token_hash(token), sessions.c.expires_at > time.time())
        ).mappings().first()
    return dict(row) if row else None


def update_profile(user_id: int, changes: dict[str, Any]) -> dict:
    values: dict[str, Any] = {}
    if changes.get("name") is not None:
        values["name"] = changes["name"][:80]
    if changes.get("address"):
        values["address"] = changes["address"][:200]
    if changes.get("diet") is not None:
        values["diet"] = normalise_diet(changes["diet"])
    if changes.get("allergens") is not None:
        values["allergens"] = normalise_allergens(changes["allergens"])
    if changes.get("budget") is not None:
        values["budget"] = _require_budget(changes["budget"])
    if changes.get("city") is not None:
        values["city"] = _require_city(changes["city"])
        values["lat"], values["lng"] = CITY_CENTRES[values["city"]]
    with engine.begin() as conn:
        if values:
            conn.execute(update(users).where(users.c.id == user_id).values(**values))
        return dict(conn.execute(select(*_PROFILE_COLUMNS).where(users.c.id == user_id)).mappings().one())
