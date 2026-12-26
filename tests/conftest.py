"""Tests run against a throwaway database: SQLite by default, or TEST_DATABASE_URL."""
import os
import tempfile

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")
os.environ["GEMINI_API_KEY"] = os.environ["GROQ_API_KEY"] = ""

import pytest
from fastapi.testclient import TestClient

from app import ratelimit
from app.main import app


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    ratelimit._hits.clear()


class Session:
    """One user talking to both doors: REST and MCP."""

    def __init__(self, client, **profile):
        self.client = client
        body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 1500, **profile}
        self.token = client.post("/api/eval/token", json=body).json()["token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def rest(self, method, path, **kw):
        return self.client.request(method, "/api" + path, headers=self.headers, **kw)

    def rpc(self, method, params=None):
        return self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {},
        }, headers={**self.headers, "Accept": "application/json, text/event-stream"})

    def tool(self, name, **args):
        """Returns (ok, structured result or error dict)."""
        import json
        result = self.rpc("tools/call", {"name": name, "arguments": args}).json()["result"]
        if result.get("isError"):
            text = result["content"][0]["text"]
            return False, json.loads(text[text.index("{"):]) if "{" in text else {"message": text}
        return True, result["structuredContent"]


@pytest.fixture
def user(client):
    return lambda **profile: Session(client, **profile)
