"""Streaming chat with tool calls, over the OpenAI-compatible API that both
Gemini and Groq offer. Tries each configured model in order."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import AsyncIterator

import httpx

from ..config import settings

log = logging.getLogger("genie.llm")

# USD per million tokens (input, output), for the cost column in the evals.
# Paid list prices; on the free tiers the real bill is zero.
PRICES = {
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "openai/gpt-oss-120b": (0.15, 0.60),
}


class LLMUnavailable(Exception):
    """No configured model answered."""


@dataclass
class Reply:
    message: dict = field(default_factory=dict)     # append to the history exactly as received
    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0

    @property
    def cost_usd(self) -> float:
        price_in, price_out = PRICES.get(self.model, (0.0, 0.0))
        return (self.tokens_in * price_in + self.tokens_out * price_out) / 1e6


def providers() -> list[tuple[str, str, str]]:
    """(base url, api key, model), best first."""
    gemini = "https://generativelanguage.googleapis.com/v1beta/openai"
    out = []
    if settings.gemini_api_key:
        out += [(gemini, settings.gemini_api_key, m)
                for m in (settings.gemini_model, settings.gemini_fallback_model) if m]
    if settings.groq_api_key:
        out.append(("https://api.groq.com/openai/v1", settings.groq_api_key, settings.groq_model))
    return out


async def chat(messages: list[dict], tools: list[dict]) -> AsyncIterator[str | Reply]:
    """Yield text as it arrives, then one final Reply. Falls through to the next
    model on any failure, unless text has already reached the user."""
    for base, key, model in providers():
        sent_text = False
        try:
            async for part in _stream(base, key, model, messages, tools):
                sent_text = sent_text or isinstance(part, str)
                yield part
            return
        except (httpx.HTTPError, ValueError, KeyError, IndexError) as e:
            detail = f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
            log.warning("model %s failed: %s", model, detail)
            if sent_text:
                break
    raise LLMUnavailable


async def _stream(base: str, key: str, model: str, messages: list[dict],
                  tools: list[dict]) -> AsyncIterator[str | Reply]:
    body = {"model": model, "messages": messages, "tools": tools, "temperature": 0.2,
            "stream": True, "stream_options": {"include_usage": True}}
    reply = Reply(model=model)
    text, calls = "", {}
    async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
        async with client.stream("POST", f"{base}/chat/completions", json=body,
                                 headers={"Authorization": f"Bearer {key}"}) as res:
            res.raise_for_status()
            async for line in res.aiter_lines():
                if not line.startswith("data:") or line.strip() == "data: [DONE]":
                    continue
                chunk = json.loads(line[5:])
                if usage := chunk.get("usage"):
                    reply.tokens_in = usage.get("prompt_tokens") or 0
                    reply.tokens_out = usage.get("completion_tokens") or 0
                if not chunk.get("choices"):
                    continue
                delta = chunk["choices"][0].get("delta") or {}
                if delta.get("content"):
                    text += delta["content"]
                    yield delta["content"]
                for part in delta.get("tool_calls") or []:
                    _merge_call(calls, part)
    if not text and not calls:
        raise ValueError("empty reply")
    reply.message = {"role": "assistant", "content": text or None}
    if calls:
        reply.message["tool_calls"] = list(calls.values())
    yield reply


def _merge_call(calls: dict, part: dict) -> None:
    """Assemble a tool call from stream fragments. Unknown keys are kept as they are:
    Gemini attaches a thought signature there and rejects the next request without it."""
    index = part.get("index")
    if index is None or (part.get("id") and index in calls and calls[index]["id"] != part["id"]):
        index = len(calls)
    call = calls.setdefault(index, {"id": part.get("id") or f"call_{index}", "type": "function",
                                    "function": {"name": "", "arguments": ""}})
    fn = part.get("function") or {}
    call["function"]["name"] += fn.get("name") or ""
    call["function"]["arguments"] += fn.get("arguments") or ""
    for key, value in part.items():
        if key not in ("index", "id", "type", "function"):
            call[key] = value
