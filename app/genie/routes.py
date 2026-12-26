"""Chat endpoints for the web app."""
from __future__ import annotations

import json
import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..api import User, bearer_token
from ..ratelimit import rate_limit
from . import agent, llm

router = APIRouter(prefix="/api/chat")
log = logging.getLogger("genie")


class Message(BaseModel):
    message: str = Field(min_length=1, max_length=500)


@router.post("", dependencies=[Depends(rate_limit("chat", 30))])
async def chat(body: Message, user: User, token: Annotated[str, Depends(bearer_token)]) -> StreamingResponse:
    """One chat turn as server-sent events."""

    async def stream():
        try:
            async for event in agent.run_turn(user, token, body.message.strip()):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception:
            log.exception("chat turn failed")
            error = {"type": "error", "message": "Something went wrong. Nothing was ordered; please try again."}
            yield f"data: {json.dumps(error)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("")
def history(user: User) -> dict:
    return {"messages": agent.load_state(user["id"])["messages"],
            "models": [model for _, _, model in llm.providers()]}


@router.delete("", status_code=204)
def reset(user: User) -> None:
    agent.reset(user["id"])
