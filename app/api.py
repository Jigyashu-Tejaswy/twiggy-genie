"""REST API: accounts, the commerce endpoints and the graders' token endpoint."""
from __future__ import annotations

import asyncio
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import auth, catalog, orders
from .errors import TwiggyError
from .ratelimit import rate_limit

router = APIRouter(prefix="/api")


def bearer_token(authorization: Annotated[str, Header()] = "") -> str:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise TwiggyError("UNAUTHENTICATED", "Log in first.", status=401)
    return token.strip()


def current_user(token: Annotated[str, Depends(bearer_token)]) -> dict:
    user = auth.user_from_token(token)
    if user is None:
        raise TwiggyError("UNAUTHENTICATED", "Your session has expired. Log in again.", status=401)
    return user


User = Annotated[dict, Depends(current_user)]


class Credentials(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class Signup(Credentials):
    name: str = Field("", max_length=80)
    city: str
    address: str = Field("", max_length=200)
    diet: str
    allergens: list[str] = []
    budget: int = 500


class ProfileUpdate(BaseModel):
    name: str | None = Field(None, max_length=80)
    city: str | None = None
    address: str | None = Field(None, max_length=200)
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = None


class EvalProfile(BaseModel):
    diet: str
    allergens: list[str] = []
    city: str
    budget: int | None = None


class CartChange(BaseModel):
    dish_id: str
    quantity: int = 1
    mode: Literal["add", "set"] = "add"
    replace_cart: bool = False


class PreviewRequest(BaseModel):
    max_total: int | None = None
    max_eta_minutes: int | None = None


class PlaceOrder(BaseModel):
    confirmation_id: str


# ---- accounts

@router.post("/eval/token", dependencies=[Depends(rate_limit("eval", 120))])
def eval_token(body: EvalProfile) -> dict:
    """Automated tests: create a fresh user with this profile, return an MCP bearer token."""
    return {"token": auth.create_eval_user(body.diet, body.allergens, body.city, body.budget)}


@router.post("/auth/signup", status_code=201, dependencies=[Depends(rate_limit("signup", 20))])
def signup(body: Signup) -> dict:
    return {"token": auth.signup(**body.model_dump())}


@router.post("/auth/login", dependencies=[Depends(rate_limit("login", 20))])
def login(body: Credentials) -> dict:
    return {"token": auth.login(body.email, body.password)}


@router.post("/auth/logout", status_code=204)
def logout(token: Annotated[str, Depends(bearer_token)]) -> None:
    auth.logout(token)


@router.get("/me")
def me(user: User) -> dict:
    return {**user, "usual": orders.usual(user)}


@router.patch("/me")
def update_me(body: ProfileUpdate, user: User) -> dict:
    return auth.update_profile(user["id"], body.model_dump(exclude_unset=True))


# ---- commerce

@router.get("/restaurants")
def search(
    user: User, query: str | None = None, cuisine: str | None = None, veg_only: bool = False,
    max_price: int | None = None, min_rating: float | None = None, max_eta_minutes: int | None = None,
    min_spice: int | None = None, max_spice: int | None = None, include_closed: bool = False,
    include_blocked: bool = False,
    sort_by: Literal["relevance", "rating", "price", "eta"] = "relevance",
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
) -> dict:
    return catalog.search(
        user, query=query, cuisine=cuisine, veg_only=veg_only, max_price=max_price,
        min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice,
        max_spice=max_spice, include_closed=include_closed, include_blocked=include_blocked,
        sort_by=sort_by, limit=limit)


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, user: User) -> dict:
    return catalog.menu(user, restaurant_id)


@router.get("/cart")
def cart(user: User) -> dict:
    return orders.view_cart(user)


@router.post("/cart/items")
def change_cart(body: CartChange, user: User) -> dict:
    return orders.add_to_cart(user, body.dish_id, body.quantity, body.mode, body.replace_cart)


@router.delete("/cart")
def clear_cart(user: User) -> dict:
    return orders.clear_cart(user)


@router.post("/orders/preview")
def preview(body: PreviewRequest, user: User) -> dict:
    return orders.preview_order(user, body.max_total, body.max_eta_minutes)


@router.post("/orders", status_code=201)
def place(body: PlaceOrder, user: User) -> dict:
    return orders.place_order(user, body.confirmation_id)


@router.get("/orders")
def my_orders(user: User) -> list[dict]:
    return orders.list_orders(user)


@router.get("/orders/{order_id}")
def track(order_id: str, user: User) -> dict:
    return orders.track_order(user, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, user: User) -> dict:
    return orders.cancel_order(user, order_id)


@router.get("/orders/{order_id}/events")
async def order_events(order_id: str, user: User) -> StreamingResponse:
    """Server-sent events: one message each time the status changes, until it is final."""
    first = await run_in_threadpool(orders.track_order, user, order_id)

    async def stream():
        order, last = first, None
        while True:
            if order["status"] != last:
                last = order["status"]
                yield f"data: {json.dumps(order)}\n\n"
            else:
                yield ": keep-alive\n\n"
            if last in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(2)
            order = await run_in_threadpool(orders.track_order, user, order_id)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/guard-events")
def guard_events(user: User) -> list[dict]:
    """What the guardrails blocked for this user, newest first."""
    return orders.guard_log(user)
