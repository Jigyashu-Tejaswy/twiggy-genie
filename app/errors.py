"""One error type with a stable machine-readable code.

Every business-rule failure raises TwiggyError. REST turns it into an HTTP
status, MCP turns it into a structured tool result, and the agent reads
`code` and `hint` to decide what to do next.
"""
from __future__ import annotations

from typing import Any


class TwiggyError(Exception):
    def __init__(self, code: str, message: str, *, status: int = 400,
                 hint: str | None = None, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.hint = hint
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        if self.details:
            out["details"] = self.details
        return out
