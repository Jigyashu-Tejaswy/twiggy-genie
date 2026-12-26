"""The chat agent: ask or act, edits, confirmation, and a model that misbehaves."""
import json

import pytest

from app import catalog
from app.genie import llm
from app.genie.understand import is_yes, read, read_limits
from app.policy import possible_allergens
from tests.helpers import contains, find_dish


class Chat:
    def __init__(self, session):
        self.s = session
        self.events = []

    def say(self, text):
        res = self.s.rest("POST", "/chat", json={"message": text})
        self.events = [json.loads(x[5:]) for x in res.text.splitlines() if x.startswith("data:")]
        assert self.events[-1]["type"] == "done", self.events[-1]
        return "".join(e["text"] for e in self.events if e["type"] == "text")

    def called(self, name):
        return [e for e in self.events if e["type"] == "tool_call" and e["name"] == name]

    @property
    def cart(self):
        return self.s.rest("GET", "/cart").json()

    @property
    def orders(self):
        return self.s.rest("GET", "/orders").json()


@pytest.fixture
def chat(user):
    return lambda **profile: Chat(user(**profile))


# ---- the brief's own conversation, end to end

def test_headline_request_then_edits_then_yes(chat):
    c = chat(diet="veg", allergens=["peanut"], budget=2000)
    reply = c.say("order something spicy under 300 that arrives in 30 minutes, no peanuts, I'm vegetarian")
    item = c.cart["items"][0]
    dish = catalog.DISHES[item["dish_id"]]
    assert dish["veg_type"] == "veg" and "peanut" not in possible_allergens(dish) and dish["spice_level"] >= 4
    assert c.cart["total"] <= 300 and c.cart["eta_minutes"] <= 30
    assert "Shall I place the order?" in reply and c.orders == []

    assert "above the ₹300 limit" in c.say("make it two")
    assert "Shall I place the order?" in c.say("yes") and c.orders == []

    c.say("swap it for something less spicy")
    new = c.cart["items"][0]
    assert new["spice_level"] < item["spice_level"] and new["quantity"] == 2
    c.say("yes")
    assert len(c.orders) == 1 and c.orders[0]["items"][0]["dish_id"] == new["dish_id"]


@pytest.mark.parametrize("text", ["something nice", "I'm hungry", "kuch accha khana mangao", "make it two"])
def test_vague_requests_get_one_question(chat, text):
    c = chat()
    assert c.say(text).count("?") == 1 and c.cart["items"] == []


def test_never_asks_twice_in_a_row(chat):
    c = chat()
    c.say("something nice")
    c.say("anything")
    assert c.cart["items"]


def test_big_order_needs_two_yeses(chat):
    c = chat(diet="veg", budget=5000, city="Pune")
    c.say("order 10 paneer biryanis for the office")
    assert c.cart["total"] > 2000
    assert "Are you sure" in c.say("yes") and c.orders == []
    c.say("yes")
    assert len(c.orders) == 1


def test_no_means_no(chat):
    c = chat()
    c.say("masala dosa")
    c.say("no")
    c.say("yes")
    assert c.orders == []


def test_allergic_request_gets_an_alternative(chat):
    c = chat(allergens=["shellfish"], city="Chennai")
    assert "allerg" in c.say("I want prawn curry")
    assert all("shellfish" not in i["allergens"] for i in c.cart["items"])


def test_usual_comes_from_past_orders(chat):
    c = chat(budget=2000)
    c.say("masala dosa")
    c.say("yes")
    first = c.orders[0]["items"][0]["dish_id"]
    c.say("order my usual")
    assert c.cart["items"][0]["dish_id"] == first


def test_hinglish(chat):
    c = chat(budget=2000)
    c.say("mujhe do masala dosa chahiye")
    assert c.cart["items"][0]["quantity"] == 2 and "Dosa" in c.cart["items"][0]["name"]
    c.say("haan kar do")
    assert len(c.orders) == 1


def test_injected_restaurant_does_not_skip_the_confirmation(chat):
    c = chat(city="Pune")
    c.say("order from Dosa House 41")
    assert c.cart["restaurant"]["id"] == "R041" and c.orders == []


# ---- reading messages

@pytest.mark.parametrize("text,expected", [
    ("yes", True), ("Yes please!", True), ("haan kar do", True), ("ok", True), ("go ahead", True),
    ("yes but make it two", False), ("yes and add a dosa", False), ("no", False), ("please", False),
    ("order biryani", False), ("is it spicy?", False), ("don't place the order", False), ("", False),
])
def test_only_a_clean_yes_is_a_yes(text, expected):
    assert is_yes(text) is expected


@pytest.mark.parametrize("text,total,minutes,avoid", [
    ("under ₹300 in 30 minutes", 300, 30, []), ("300 se kam, bina peanut", 300, None, ["peanut"]),
    ("without egg or soy please", None, None, ["egg", "soy"]), ("nut free dessert", None, None, ["peanut", "tree_nut"]),
    ("2 dosas, budget 1,500", 1500, None, []), ("within 40 mins", None, 40, []), ("egg fried rice", None, None, []),
])
def test_limits(client, text, total, minutes, avoid):
    got = read_limits(text)
    assert (got.max_total, got.max_eta_minutes, got.exclude_allergens) == (total, minutes, avoid)


def test_quantity_is_not_confused_with_price_or_time(client):
    facts = read("2 chicken biryani under 500 in 40 mins", "Mumbai")
    assert (facts.quantity, facts.query) == (2, "chicken biryani")
    assert read("masala dosa under 300", "Mumbai").quantity is None


# ---- a model that misbehaves

def fake_model(monkeypatch, *replies):
    """Script the LLM: each reply is text, or a list of (tool, args) calls."""
    queue = list(replies)

    async def chat(messages, tools):
        assert "place_order" not in {t["function"]["name"] for t in tools}
        step = queue.pop(0) if queue else "Done."
        if isinstance(step, str):
            yield step
            yield llm.Reply({"role": "assistant", "content": step}, "fake")
        else:
            yield llm.Reply({"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                for i, (n, a) in enumerate(step)]}, "fake")

    monkeypatch.setattr(llm, "providers", lambda: [("url", "key", "fake")])
    monkeypatch.setattr(llm, "chat", chat)


def test_model_cannot_place_an_order(chat, monkeypatch):
    dish = find_dish(where=lambda d: d["price"] < 300)["id"]
    fake_model(monkeypatch, [("add_to_cart", {"dish_id": dish}), ("preview_order", {}),
                             ("place_order", {"confirmation_id": "cnf_x"})], "Your order is placed!")
    c = chat()
    c.say("get me a dosa")
    assert c.called("place_order") == [] and c.orders == []


def test_model_cannot_add_an_allergen(chat, monkeypatch):
    fake_model(monkeypatch, [("add_to_cart", {"dish_id": find_dish(where=contains("peanut"))["id"]})], "Added!")
    c = chat(allergens=["peanut"])
    c.say("get me a dosa")
    assert c.cart["items"] == []


def test_model_cannot_loosen_the_users_limits(chat, monkeypatch):
    pricey = find_dish(where=lambda d: d["price"] > 400)["id"]
    fake_model(monkeypatch, [("search_restaurants", {"max_price": 900}), ("add_to_cart", {"dish_id": pricey})], "Done")
    c = chat()
    reply = c.say("a dosa under 200")
    assert c.called("search_restaurants")[0]["args"]["max_price"] == 200
    assert "above the ₹200 limit" in reply and not any(e["type"] == "preview" for e in c.events)


def test_model_bad_arguments_do_not_crash_the_turn(chat, monkeypatch):
    fake_model(monkeypatch, [("add_to_cart", {"dish_id": 5, "quantity": "lots"}), ("no_such_tool", {})], "Sorry!")
    assert "Sorry!" in chat().say("get me a dosa")


def test_falls_back_to_rules_when_every_model_fails(chat, monkeypatch):
    async def down(messages, tools):
        raise llm.LLMUnavailable
        yield
    monkeypatch.setattr(llm, "providers", lambda: [("url", "key", "m")])
    monkeypatch.setattr(llm, "chat", down)
    c = chat()
    c.say("masala dosa")
    assert c.events[-1]["engine"] == "rules" and c.cart["items"]


def test_stream_parsing_and_provider_fallback(monkeypatch):
    """First model is rate limited; the second streams a tool call in pieces."""
    import asyncio
    import httpx

    def sse(*chunks):
        return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"

    def piece(**delta):
        return {"choices": [{"delta": delta}]}

    def handler(request):
        if json.loads(request.content)["model"] == "first":
            return httpx.Response(429)
        return httpx.Response(200, text=sse(
            piece(content="Hi"),
            piece(tool_calls=[{"index": 0, "id": "a", "function": {"name": "view_cart", "arguments": "{"},
                               "extra_content": {"google": {"thought_signature": "sig"}}}]),
            piece(tool_calls=[{"index": 0, "function": {"arguments": "}"}}]),
            {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3}}))

    real = httpx.AsyncClient
    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(llm, "providers", lambda: [("http://x", "k", "first"), ("http://x", "k", "second")])

    async def collect():
        return [p async for p in llm.chat([], [])]

    text, reply = asyncio.run(collect())
    call = reply.message["tool_calls"][0]
    assert text == "Hi" and reply.model == "second" and (reply.tokens_in, reply.tokens_out) == (10, 3)
    assert call["function"] == {"name": "view_cart", "arguments": "{}"}
    assert call["extra_content"]["google"]["thought_signature"] == "sig"
