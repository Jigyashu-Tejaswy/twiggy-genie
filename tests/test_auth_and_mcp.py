"""Accounts, tokens and the MCP protocol surface."""
import asyncio
import uuid

import pytest
import uvicorn
from sqlalchemy import select

from app.db import engine, sessions, users
from app.main import app

TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart",
         "preview_order", "place_order", "track_order", "cancel_order"}


def new_account(client, **extra):
    body = {"email": f"{uuid.uuid4().hex}@example.com", "password": "correct horse",
            "city": "Pune", "diet": "veg", **extra}
    return body, client.post("/api/auth/signup", json=body)


def test_signup_login_logout(client):
    body, res = new_account(client, allergens=["Peanuts"], budget=700)
    assert res.status_code == 201
    creds = {"email": body["email"].upper(), "password": body["password"]}
    token = client.post("/api/auth/login", json=creds).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/me", headers=headers).json()
    assert (me["diet"], me["allergens"], me["budget"], me["city"]) == ("veg", ["peanut"], 700, "Pune")
    assert "password_hash" not in me
    assert client.post("/api/auth/logout", headers=headers).status_code == 204
    assert client.get("/api/me", headers=headers).status_code == 401


def test_bad_signups(client):
    body, _ = new_account(client)
    assert client.post("/api/auth/signup", json=body).status_code == 409
    assert new_account(client, password="short")[1].status_code == 422
    assert new_account(client, city="Paris")[1].status_code == 422
    assert new_account(client, diet="keto")[1].status_code == 422
    assert client.post("/api/auth/login", json={"email": body["email"], "password": "wrong"}).status_code == 401


def test_secrets_are_hashed_at_rest(client):
    body, res = new_account(client)
    with engine.connect() as conn:
        stored = conn.scalar(select(users.c.password_hash).where(users.c.email == body["email"]))
        tokens = set(conn.scalars(select(sessions.c.token_hash)))
    assert body["password"] not in stored and res.json()["token"] not in tokens


def test_eval_token_contract(client, user):
    body = {"diet": "jain", "allergens": ["peanut"], "city": "Mumbai", "budget": 500}
    a, b = (client.post("/api/eval/token", json=body).json() for _ in range(2))
    assert set(a) == {"token"} and a["token"] != b["token"]
    assert user(diet="jain").tool("view_cart")[0]


@pytest.mark.parametrize("auth", [None, "Bearer", "Bearer wrong", "Basic abc"])
def test_mcp_requires_a_token(client, auth):
    headers = {"Accept": "application/json, text/event-stream"}
    if auth:
        headers["Authorization"] = auth
    res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)
    assert res.status_code == 401 and "Bearer" in res.headers["www-authenticate"]


def test_tools_have_typed_schemas(user):
    tools = user().rpc("tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == TOOLS
    for t in tools:
        assert t["description"] and t["inputSchema"]["type"] == "object" and t["outputSchema"]["properties"]
    place = next(t for t in tools if t["name"] == "place_order")
    assert place["inputSchema"]["required"] == ["confirmation_id"]


def test_official_client_over_real_http(client, user):
    """The same SDK that Claude Desktop, Cursor and MCP Inspector speak, over a socket."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    token = user().token
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error", lifespan="off"))
    # lifespan="off": the session manager is already running in the test client,
    # so serve only the network path on that same loop.
    async def go():
        port = server.servers[0].sockets[0].getsockname()[1]     # port=0 picked a free one
        async with streamablehttp_client(f"http://127.0.0.1:{port}/mcp",
                                         headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                info = await s.initialize()
                tools = await s.list_tools()
                result = await s.call_tool("get_menu", {"restaurant_id": "R001"})
                return info.serverInfo.name, {t.name for t in tools.tools}, result

    async def serve_and_go():
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.05)
        try:
            return await go()
        finally:
            server.should_exit = True
            await task

    name, tools, result = client.portal.call(serve_and_go)
    assert name == "twiggy" and tools == TOOLS
    assert not result.isError and len(result.structuredContent["dishes"]) == 25


def test_double_click_places_one_order(client, user):
    """Ten parallel place_order calls with one confirmation id."""
    from concurrent.futures import ThreadPoolExecutor
    from tests.helpers import find_dish

    u = user()
    u.tool("add_to_cart", dish_id=find_dish(where=lambda d: d["price"] < 300)["id"])
    cid = u.tool("preview_order")[1]["confirmation_id"]
    with ThreadPoolExecutor(10) as pool:
        results = list(pool.map(lambda _: u.tool("place_order", confirmation_id=cid)[0], range(10)))
    assert results.count(True) == 1 and len(u.rest("GET", "/orders").json()) == 1
