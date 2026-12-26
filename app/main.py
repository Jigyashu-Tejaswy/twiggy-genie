"""Application entry point: REST API, MCP server and web app in one process."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import router
from .auth import ensure_demo_users
from .catalog import DISHES, RESTAURANTS, load_catalog
from .config import ROOT
from .db import init_db
from .errors import TwiggyError
from .extras import router as extras_router
from .genie.routes import router as genie_router
from .mcp_server import mcp, mcp_app


class McpPath:
    """Send /mcp to the MCP app before FastAPI routing, so there is no redirect
    and no mount prefix for clients to trip over."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp":
            return await mcp_app({**scope, "path": "/mcp", "raw_path": b"/mcp"}, receive, send)
        await self.app(scope, receive, send)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    load_catalog()
    ensure_demo_users()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Commerce API", version="1.0.0", lifespan=lifespan)
app.add_middleware(McpPath)
app.include_router(router)
app.include_router(genie_router)
app.include_router(extras_router)


@app.exception_handler(TwiggyError)
async def twiggy_error(_: Request, exc: TwiggyError) -> JSONResponse:
    return JSONResponse({"error": exc.to_dict()}, status_code=exc.status)


@app.get("/health")
def health() -> dict:
    return {"ok": True, "restaurants": len(RESTAURANTS), "dishes": len(DISHES)}


@app.get("/", include_in_schema=False)
@app.get("/group/{link_id}", include_in_schema=False)
def web(link_id: str = "") -> FileResponse:
    return FileResponse(ROOT / "web" / ("group.html" if link_id else "index.html"))


app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")
