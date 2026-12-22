"""Shared settings for the whole EV site evaluator (all agents).

Shared values use the FLOW_ prefix; each agent adds its own settings in
`agentN/settings.py` with its own prefix (e.g. AGENT3_). All machine-specific
values come from environment variables or the repo-root `.env` file, so nothing
is hard-coded to one machine. See `.env.example`.

API key: the Anthropic key is read by LangChain from ANTHROPIC_API_KEY. Put it in
this project's `.env`, NOT as a system-wide variable, otherwise Claude Code would
start billing your Pro usage to the API.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent
FILTER_SCRIPT = ROOT / "mcp_stdio_filter.py"


class ModelPrice(BaseModel):
    """Price of one model, in US dollars per million tokens. Empty = unknown (the cost is then empty, not zero).

    A field is only needed when a step used those tokens (agent1/history.py): a model without prompt caching
    needs no cache prices."""

    input_usd_per_mtok: Optional[float] = Field(default=None, description="Uncached input tokens.")
    output_usd_per_mtok: Optional[float] = None
    cache_read_usd_per_mtok: Optional[float] = Field(default=None, description="Input tokens read from the cache.")
    cache_write_usd_per_mtok: Optional[float] = Field(
        default=None, description="Input tokens written to the cache, at the 5-minute rate (the only one requested).")


class FlowSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLOW_", env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- LLM (provider-neutral: any LangChain "provider:model" string) ---
    llm_model: str = Field(default="anthropic:claude-sonnet-5-5")
    llm_max_tokens: int = Field(default=8192, description="Room for the submit_result payload.")

    # --- PowerMCP OpenDSS server, launched per run over stdio ---
    mcp_command: str = Field(default=sys.executable, description="Usually the Python that has PowerMCP installed.")
    mcp_args: list[str] = Field(
        default_factory=list,
        description='JSON list, e.g. ["C:/path/to/PowerMCP/OpenDSS/opendss_mcp.py"] or ["run", "opendss"] with mcp_command=powermcp.',
    )
    filter_server_stdout: bool = Field(
        default=True, description="Wrap the server with mcp_stdio_filter.py (OpenDSS prints text on stdout)."
    )
    allowed_roots: list[str] = Field(
        default_factory=list,
        description="JSON list of folders the server may read. Passed as POWERIO_MCP_ALLOWED_ROOTS.",
    )

    # --- Study limits used to build requests ---
    # Voltage: ANSI C84.1 Range A, 114-126 V on a 120 V base (quoted in USDA RUS Bulletin 1724D-113).
    # Applying that band at every node on the feeder (primary nodes included), and the thermal limit of 100% of the
    # normal rating: K. Coogan, M. J. Reno and S. Grijalva, "Locational Dependence of PV Hosting Capacity Correlated
    # with Feeder Load," Sandia report SAND2013-7058C, https://www.osti.gov/servlets/purl/1107705
    v_min_pu: float = 0.95
    v_max_pu: float = 1.05
    thermal_limit_pct: float = 100.0

    # --- Logs: one folder per run, runs/<run_id>/<agent>/... ---
    runs_dir: Path = ROOT / "runs"

    # --- The default feeder: used when a request names no model file ---
    default_model_file: Optional[Path] = Field(
        default=None, description="Master .dss file. Absolute, or relative to the project root.")

    # Generated model files (load levels, station models) go in a _derived folder next to each feeder's master
    # (derived_models.py): no setting. FLOW_DERIVED_MODELS_DIR was removed on 2026-12-06.

    # --- Prices for cost reporting: {"<model name>": {"input_usd_per_mtok": ..., "output_usd_per_mtok": ...,
    #     "cache_read_usd_per_mtok": ..., "cache_write_usd_per_mtok": ...}} ---
    llm_prices: dict[str, ModelPrice] = Field(
        default_factory=dict,
        description="JSON. Keyed by the model name the provider reports in its usage data. Left for the user to fill in.",
    )

    @field_validator("runs_dir")
    @classmethod
    def _runs_dir_relative_to_root(cls, v: Path) -> Path:
        """A relative FLOW_RUNS_DIR means relative to the project root, not the folder the command runs in."""
        if not Path(v).is_absolute():
            return ROOT / v  # module global, read at call time (tests can monkeypatch config.ROOT)
        return v

    @field_validator("default_model_file")
    @classmethod
    def _model_file_relative_to_root(cls, v: Optional[Path]) -> Optional[Path]:
        if v is not None and not Path(v).is_absolute():
            return ROOT / v
        return v

    def server_env(self) -> dict[str, str]:
        """Environment for the MCP server process (inherits the current env, adds allowed roots)."""
        env = dict(os.environ)
        if self.allowed_roots:
            env["POWERIO_MCP_ALLOWED_ROOTS"] = os.pathsep.join(self.allowed_roots)
        return env


def load_env() -> None:
    # Put provider keys from .env (ANTHROPIC_API_KEY, OPENAI_API_KEY, ...) into this
    # process only, where LangChain looks for them. Existing variables win. Nothing
    # is set system-wide, so Claude Code in other terminals keeps using your Pro plan.
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)  # ROOT read at call time so tests can monkeypatch it
