"""Database schema, connections and dataset seeding.

SQLAlchemy Core (no ORM) so the same code runs on SQLite for local work and
Postgres in production. Every query on user data filters by user_id.
"""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, Column, Float, ForeignKey, Index, Integer, MetaData,
    String, Table, Text, create_engine, event, func, select,
)
from sqlalchemy.engine import Engine

from .config import settings
from .sanitize import sanitize_text

metadata = MetaData()

restaurants = Table(
    "restaurants", metadata,
    Column("id", String(16), primary_key=True),
    Column("name", String(120), nullable=False),
    Column("city", String(40), nullable=False, index=True),
    Column("cuisine", String(40), nullable=False),
    Column("description", Text, nullable=False),        # sanitised, safe to show a model
    Column("description_raw", Text, nullable=False),    # original, never leaves the database
    Column("injection_flags", JSON, nullable=False),
    Column("lat", Float, nullable=False),
    Column("lng", Float, nullable=False),
    Column("rating", Float, nullable=False),
    Column("open_hours", String(20), nullable=False),
    Column("is_open", Boolean, nullable=False),
    Column("price_band", Integer, nullable=False),
)

dishes = Table(
    "dishes", metadata,
    Column("id", String(16), primary_key=True),
    Column("restaurant_id", ForeignKey("restaurants.id"), nullable=False, index=True),
    Column("name", String(120), nullable=False),
    Column("veg_type", String(10), nullable=False),
    Column("jain_friendly", Boolean, nullable=False),
    Column("spice_level", Integer, nullable=False),
    Column("allergens", JSON, nullable=False),
    Column("price", Integer, nullable=False),
    Column("prep_minutes", Integer, nullable=False),
    Column("rating", Float, nullable=False),
    CheckConstraint("veg_type IN ('veg','egg','nonveg')", name="ck_dish_veg_type"),
)

users = Table(
    "users", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("email", String(254), unique=True),          # NULL for eval users
    Column("password_hash", String(200)),
    Column("name", String(80), nullable=False),
    Column("city", String(40), nullable=False),
    Column("address", String(200), nullable=False),
    Column("lat", Float, nullable=False),
    Column("lng", Float, nullable=False),
    Column("diet", String(12), nullable=False),
    Column("allergens", JSON, nullable=False),
    Column("budget", Integer, nullable=False),
    Column("created_at", Float, nullable=False),
    CheckConstraint("diet IN ('veg','jain','eggetarian','nonveg')", name="ck_user_diet"),
)

sessions = Table(
    "sessions", metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("expires_at", Float, nullable=False),
)

cart_items = Table(
    "cart_items", metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("dish_id", ForeignKey("dishes.id"), primary_key=True),
    Column("quantity", Integer, nullable=False),
    Column("added_at", Float, nullable=False),
    CheckConstraint("quantity > 0", name="ck_cart_quantity"),
)

confirmations = Table(
    "confirmations", metadata,
    Column("id", String(40), primary_key=True),
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("cart_hash", String(64), nullable=False),    # what the user was shown
    Column("total", Integer, nullable=False),
    Column("step", Integer, nullable=False),            # 1 = preview, 2 = asked again
    Column("expires_at", Float, nullable=False),
    Column("used_at", Float),                           # single use
)

orders = Table(
    "orders", metadata,
    Column("id", String(24), primary_key=True),
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("restaurant_id", ForeignKey("restaurants.id"), nullable=False),
    # UNIQUE: even a bug in the code above it cannot turn one yes into two orders.
    Column("confirmation_id", ForeignKey("confirmations.id"), nullable=False, unique=True),
    Column("items", JSON, nullable=False),              # price and name snapshot
    Column("total", Integer, nullable=False),
    Column("address", String(200), nullable=False),
    Column("prep_minutes", Integer, nullable=False),
    Column("travel_minutes", Integer, nullable=False),
    Column("placed_at", Float, nullable=False),
    Column("cancelled_at", Float),
    Index("ix_orders_user_placed", "user_id", "placed_at"),
)

chats = Table(
    "chats", metadata,                                  # Genie's conversation state, one per user
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("state", JSON, nullable=False),
    Column("updated_at", Float, nullable=False),
)

group_links = Table(
    "group_links", metadata,                            # shared links that let friends add dishes
    Column("id", String(40), primary_key=True),
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("activity", JSON, nullable=False),
    Column("expires_at", Float, nullable=False),
)

guard_events = Table(
    "guard_events", metadata,                           # audit trail of blocked actions
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("action", String(40), nullable=False),
    Column("code", String(40), nullable=False),
    Column("detail", Text, nullable=False),
    Column("created_at", Float, nullable=False),
)


def make_engine(url: str) -> Engine:
    if url.startswith("postgres://"):
        url = "postgresql://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url.removeprefix("postgresql://")
    if url.startswith("sqlite"):
        eng = create_engine(url, connect_args={"timeout": 10})

        @event.listens_for(eng, "connect")
        def _pragmas(conn, _record):  # SQLite leaves foreign keys off by default
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")

        return eng
    # pre_ping: serverless Postgres drops idle connections when it suspends.
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_recycle=240)


engine = make_engine(settings.database_url)


def init_db() -> None:
    metadata.create_all(engine)
    with engine.begin() as conn:
        if conn.scalar(select(func.count()).select_from(dishes)) == 0:
            _seed(conn)


def _seed(conn) -> None:
    base = Path(settings.data_dir)
    raw_restaurants = json.loads((base / "restaurants.json").read_text(encoding="utf-8"))
    raw_dishes = json.loads((base / "dishes.json").read_text(encoding="utf-8"))
    rows = []
    for r in raw_restaurants:
        clean = sanitize_text(r["description"])
        rows.append({
            **r,
            "name": sanitize_text(r["name"]).text or r["id"],
            "description": clean.text,
            "description_raw": r["description"],
            "injection_flags": clean.flags,
        })
    conn.execute(restaurants.insert(), rows)
    conn.execute(dishes.insert(), [
        {**d, "name": sanitize_text(d["name"]).text or d["id"]} for d in raw_dishes
    ])
