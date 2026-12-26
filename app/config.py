"""Runtime settings, read once from environment variables.

Every value has a working default, so `uvicorn app.main:app` runs with no setup.
"""
from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Minimal .env support for local runs. Real environment variables win."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


class Settings(BaseModel):
    database_url: str = f"sqlite:///{ROOT / 'twiggy.db'}"
    data_dir: str = str(ROOT / "data")

    # Guardrails (rupees and seconds)
    high_value_threshold: int = 2000
    confirmation_ttl_seconds: int = 300
    max_quantity_per_item: int = 50

    # Delivery
    delivery_fee: int = 30
    free_delivery_above: int = 499
    rider_speed_kmph: float = Field(25.0, gt=0)
    max_delivery_km: float = 25.0

    # Order simulator: 1 real second = SIM_SPEED simulated seconds.
    # At 10, a 30-minute delivery plays out in 3 minutes.
    sim_speed: float = Field(10.0, gt=0)

    session_ttl_days: int = 45

    # LLM for the Genie web agent. The MCP server itself never calls an LLM.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    gemini_fallback_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    llm_timeout_seconds: float = 25.0

    # Where Genie reaches the MCP server. Empty = this same process.
    mcp_url: str = ""


def load_settings() -> Settings:
    _load_dotenv()
    values = {
        name: os.environ[name.upper()]
        for name in Settings.model_fields
        if os.environ.get(name.upper(), "") != ""
    }
    return Settings(**values)


settings = load_settings()
