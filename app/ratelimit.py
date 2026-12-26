"""Small in-memory sliding-window limiter for public endpoints."""
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import Request

from .errors import TwiggyError

ENABLED = True      # the in-process evals switch this off
_hits: dict[tuple, deque] = defaultdict(deque)


def rate_limit(name: str, limit: int, window_seconds: int = 60):
    """FastAPI dependency: at most `limit` calls per client IP per window."""

    def check(request: Request) -> None:
        if not ENABLED:
            return
        now = time.monotonic()
        if len(_hits) > 10_000:
            _hits.clear()
        bucket = _hits[(name, request.client.host if request.client else "?")]
        while bucket and bucket[0] < now - window_seconds:
            bucket.popleft()
        if len(bucket) >= limit:
            raise TwiggyError("RATE_LIMITED", "Too many requests. Wait a minute and try again.", status=429)
        bucket.append(now)

    return check
