"""Agent 3 (Grid Agent) settings.

Inherits every shared FLOW_ setting from `config.FlowSettings` and adds Agent 3's
own settings, read from AGENT3_* variables (explicit aliases, not the FLOW_ prefix).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import SettingsConfigDict

import config
from agent3.models import DEFAULT_PRIMARY_MAX_KV_LL, DEFAULT_SERVICE_MAX_KV_LL
from config import FlowSettings


class Agent3Settings(FlowSettings):
    model_config = SettingsConfigDict(**FlowSettings.model_config, populate_by_name=True)

    # --- LLM: AGENT3_LLM_MODEL if set, otherwise the system-wide FLOW_LLM_MODEL (first match wins) ---
    llm_model: str = Field(
        default=FlowSettings.model_fields["llm_model"].default,
        validation_alias=AliasChoices("AGENT3_LLM_MODEL", "FLOW_LLM_MODEL"),
    )

    # --- Prompt caching: Anthropic's automatic caching (top-level cache_control, 5-minute TTL), direct API only ---
    prompt_cache: bool = Field(
        default=True, validation_alias="AGENT3_PROMPT_CACHE",
        description="Other providers (OpenAI, Gemini, DeepSeek) cache automatically; nothing is added for them.")

    # --- Agent rules ---
    max_tool_calls: int = Field(default=70, validation_alias="AGENT3_MAX_TOOL_CALLS")
    max_attempts: int = Field(  # shared counter: failed submissions count here too
        default=3, validation_alias="AGENT3_MAX_ATTEMPTS"
    )
    max_control_iter: int = Field(  # passed to every solve_snapshot; stated to the LLM in the first message
        default=100, ge=1, validation_alias="AGENT3_MAX_CONTROL_ITER",
        description="max_control_iter for every solve_snapshot (OpenDSS's own default is 10). Placeholder; "
        "precedent: the IEEE 9500-node master (ieee9500_base.dss) sets 'maxiter=1000 maxcontroliter=100'.",
    )
    # --- The wrapper (v0.3.0). Placeholder values, chosen by convention ---
    view_threshold_chars: int = Field(  # other tools: full text up to this size, else the generic view
        default=8000, validation_alias="AGENT3_VIEW_THRESHOLD_CHARS"
    )
    view_worst_n: int = Field(default=10, validation_alias="AGENT3_VIEW_WORST_N")
    read_default_rows: int = Field(default=20, validation_alias="AGENT3_READ_DEFAULT_ROWS")
    read_max_rows: int = Field(default=100, validation_alias="AGENT3_READ_MAX_ROWS")

    # --- Voltage levels (ANSI C84.1 system-voltage classes), by line-to-line kV = kv_base x sqrt(3) ---
    service_max_kv_ll: float = Field(
        default=DEFAULT_SERVICE_MAX_KV_LL, validation_alias="AGENT3_SERVICE_MAX_KV_LL",
        description="Buses at or below this line-to-line kV are 'service' level (ANSI C84.1 low voltage, up to 1 kV; "
        "limits: Range A at the service point).",
    )
    primary_max_kv_ll: float = Field(
        default=DEFAULT_PRIMARY_MAX_KV_LL, validation_alias="AGENT3_PRIMARY_MAX_KV_LL",
        description="Buses above the service boundary and strictly below this line-to-line kV are 'primary' level "
        "(ANSI C84.1 medium voltage, 1 to 100 kV; the same Range A limits, as in Sandia SAND2013-7058C). At or above "
        "it: high voltage and above, 'not_assessed' (outside a distribution study).",
    )

    skill_path: Path = Field(
        default=Path(__file__).resolve().parent / "SKILL.md", validation_alias="AGENT3_SKILL_PATH"
    )

    # --- Testing: the IEEE 123-bus master file used by testing/checklist.py ---
    test_feeder: Optional[Path] = Field(default=None, validation_alias="AGENT3_TEST_FEEDER")
    # --- Testing: the IEEE 8500-node master file (Master.dss), for the null-station test's second feeder ---
    test_feeder_8500: Optional[Path] = Field(default=None, validation_alias="AGENT3_TEST_FEEDER_8500")

    @model_validator(mode="after")
    def _level_boundaries_in_order(self) -> "Agent3Settings":
        if not 0 < self.service_max_kv_ll < self.primary_max_kv_ll:
            raise ValueError(f"need 0 < AGENT3_SERVICE_MAX_KV_LL ({self.service_max_kv_ll}) "
                             f"< AGENT3_PRIMARY_MAX_KV_LL ({self.primary_max_kv_ll})")
        return self

    @field_validator("skill_path", "test_feeder", "test_feeder_8500")
    @classmethod
    def _relative_to_root(cls, v: Optional[Path]) -> Optional[Path]:
        """Relative paths mean relative to the project root, not the folder the command runs in."""
        if v is not None and not Path(v).is_absolute():
            return config.ROOT / v  # read at call time, like load_env(), so tests can monkeypatch it
        return v


def load_settings(**overrides) -> Agent3Settings:
    config.load_env()
    return Agent3Settings(**overrides)
