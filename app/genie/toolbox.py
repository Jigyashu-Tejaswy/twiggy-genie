"""Genie's hands: a real MCP client session, authenticated as the chatting user.

Genie has no private shortcut. It speaks the same protocol to the same /mcp
endpoint with the same bearer token as Claude Desktop or Cursor would.
"""
from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from ..config import settings


def _client_factory(headers=None, timeout=None, auth=None) -> httpx.AsyncClient:
    """In-process transport by default: full HTTP semantics without a network hop."""
    from ..mcp_server import mcp_app
    transport = None if settings.mcp_url else httpx.ASGITransport(app=mcp_app)
    return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth, transport=transport)


class ToolResult:
    def __init__(self, ok: bool, data: dict):
        self.ok, self.data = ok, data

    @property
    def code(self) -> str:
        return "OK" if self.ok else self.data.get("code", "ERROR")


class Toolbox:
    def __init__(self, session: ClientSession):
        self._session = session
        self.calls = 0
        self.events: list[dict] = []        # drained by the agent and streamed to the browser
        self.cart: dict | None = None
        self.preview: dict | None = None    # set by preview_order, cleared by cart changes
        self.cart_changed = False

    async def specs(self) -> list[dict]:
        """Tool definitions for the LLM, taken from the server's own tools/list.
        place_order is withheld: only the user's own "yes" can trigger it (agent.py)."""
        tools = (await self._session.list_tools()).tools
        return [{"type": "function", "function": {
            "name": t.name, "description": t.description, "parameters": t.inputSchema}}
            for t in tools if t.name != "place_order"]

    async def call(self, name: str, **args: Any) -> ToolResult:
        args = {k: v for k, v in args.items() if v not in (None, [], "")}
        self.calls += 1
        call_id = self.calls
        self.events.append({"type": "tool_call", "id": call_id, "name": name, "args": args})
        started = time.perf_counter()
        raw = await self._session.call_tool(name, args)
        if raw.isError:
            text = raw.content[0].text if raw.content else ""
            try:
                data = json.loads(text[text.index("{"):])
            except ValueError:              # e.g. a schema validation message
                data = {"code": "INVALID_ARGUMENTS", "message": text[:300]}
            result = ToolResult(False, data)
        else:
            result = ToolResult(True, raw.structuredContent or {})
        self._track(name, result)
        self.events.append({
            "type": "tool_result", "id": call_id, "name": name, "ok": result.ok, "code": result.code,
            "summary": summarise(name, result), "ms": round((time.perf_counter() - started) * 1000)})
        return result

    def _track(self, name: str, result: ToolResult) -> None:
        if not result.ok:
            return
        if name == "add_to_cart":
            self.cart, self.preview, self.cart_changed = result.data, None, True
        elif name == "view_cart":
            self.cart = result.data
        elif name == "preview_order":
            self.cart = self.preview = result.data
        elif name in ("place_order", "track_order", "cancel_order"):
            self.events.append({"type": "order", "order": result.data})
        if name in ("add_to_cart", "view_cart", "preview_order"):
            self.events.append({"type": "cart", "cart": self.cart})

    def drain(self) -> list[dict]:
        out, self.events = self.events, []
        return out


@asynccontextmanager
async def open_toolbox(token: str) -> AsyncIterator[Toolbox]:
    async with streamablehttp_client(settings.mcp_url or "http://twiggy.internal/mcp",
                                     headers={"Authorization": f"Bearer {token}"},
                                     httpx_client_factory=_client_factory) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield Toolbox(session)


def summarise(name: str, result: ToolResult) -> str:
    """One readable line for the tool trace."""
    d = result.data
    if not result.ok:
        return d.get("message", "Failed")
    if name == "search_restaurants":
        hidden = d["dishes_hidden_by_your_profile"]
        note = f"; {hidden} dishes hidden by your diet or allergies" if hidden else ""
        return f"{d['total_matches']} restaurants match{note}"
    if name == "get_menu":
        ok = sum(x["allowed_for_you"] for x in d["dishes"])
        return f"{d['restaurant']['name']}: {ok} of {len(d['dishes'])} dishes are safe for you"
    if name in ("add_to_cart", "view_cart"):
        return ", ".join(f"{i['quantity']} × {i['name']}" for i in d["items"]) or "Cart is empty"
    if name == "preview_order":
        return f"₹{d['total']}, about {d['eta_minutes']} min"
    return f"{d['order_id']}: {d['status'].replace('_', ' ').lower()}"


def for_model(name: str, result: ToolResult) -> str:
    """Compact text version of a result. Saves tokens, and marks third-party text as data."""
    d = result.data
    if not result.ok:
        return json.dumps({"error": d}, ensure_ascii=False)
    if name == "search_restaurants":
        body: Any = {
            "total_matches": d["total_matches"],
            "hidden_by_diet_or_allergy": d["dishes_hidden_by_your_profile"],
            "restaurants": [{"id": r["id"], "name": r["name"], "cuisine": r["cuisine"], "rating": r["rating"],
                             "dishes": [_dish(x) for x in r["top_dishes"]]} for r in d["restaurants"]]}
    elif name == "get_menu":
        body = {"restaurant": d["restaurant"]["name"], "is_open": d["restaurant"]["is_open"],
                "about": d["restaurant"]["description"],
                "dishes": [_dish(x) for x in d["dishes"] if x["allowed_for_you"]],
                "not_allowed_for_user": [x["name"] for x in d["dishes"] if not x["allowed_for_you"]]}
    elif name in ("add_to_cart", "view_cart", "preview_order"):
        body = {"restaurant": d["restaurant"], "total": d["total"], "eta_minutes": d["eta_minutes"],
                "items": [{k: i[k] for k in ("dish_id", "name", "quantity", "line_total", "spice_level")}
                          for i in d["items"]]}
    else:
        body = {k: d[k] for k in ("order_id", "status", "minutes_left", "total", "can_cancel")}
    return "<data>" + json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "</data>"


def _dish(d: dict) -> dict:
    return {"id": d["id"], "name": d["name"], "price": d["price"], "eta": d["eta_minutes"],
            "spice": d["spice_level"], "type": d["veg_type"], "rating": d["rating"]}
