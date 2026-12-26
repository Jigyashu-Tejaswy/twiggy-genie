"""Group orders, suggestions, demo logins and the web pages."""
from app import catalog
from app.extras import suggest
from app.policy import blocked_reasons
from tests.helpers import contains, find_dish


def test_group_order(client, user):
    host = user(allergens=["peanut"], budget=5000)
    assert host.rest("POST", "/group").status_code == 409          # nothing in the cart yet
    host.tool("add_to_cart", dish_id=find_dish(restaurant="R001", where=lambda d: not contains("peanut")(d))["id"])
    _, preview = host.tool("preview_order")
    link = f"/api/group/{host.rest('POST', '/group').json()['id']}"

    menu = client.get(link).json()["menu"]
    assert client.post(link + "/items", json={"name": "Ravi", "dish_id": menu[-1]["id"]}).status_code == 200
    assert client.get(link).json()["activity"][0]["name"] == "Ravi"
    # The host's old confirmation does not cover the friend's dish.
    assert host.tool("place_order", confirmation_id=preview["confirmation_id"])[1]["code"] == "CART_CHANGED"
    # The host's allergies apply to friends too, and the address stays private.
    peanut = find_dish(where=contains("peanut"))["id"]
    assert client.post(link + "/items", json={"name": "Ravi", "dish_id": peanut}).json()["error"]["code"] == "ALLERGEN_BLOCKED"
    assert "address" not in client.get(link).text
    assert client.get("/api/group/wrong").status_code == 404


def test_suggestions_are_safe_all_day(client):
    me = {"id": 0, "city": "Delhi", "lat": 28.62, "lng": 77.21, "diet": "jain", "allergens": ["gluten"], "budget": 400}
    for hour in range(24):
        picks = suggest(me, hour)["dishes"]
        assert picks and all(not blocked_reasons(me, catalog.DISHES[p["dish_id"]]) for p in picks)


def test_demo_login_and_pages(client):
    creds = {"email": "asha@twiggy.demo", "password": "twiggy-demo"}
    assert client.post("/api/auth/login", json=creds).status_code == 200
    assert "Twiggy Genie" in client.get("/").text
    assert client.get("/group/x").status_code == client.get("/static/app.js").status_code == 200
