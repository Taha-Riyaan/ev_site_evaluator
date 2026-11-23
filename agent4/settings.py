"""Agent 4 (Result Checker) settings.

Inherits every shared FLOW_ setting from `config.FlowSettings` and adds Agent 4's own,
read from AGENT4_* variables (explicit aliases, the same pattern as Agent 3). Contract §4.

The voltage and thermal limits are NOT Agent 4 settings: they come from
`grid_result.request.limits`, so every agent uses the same values.
"""

from __future__ import annotations

from pydantic import AliasChoices, Field
from pydantic_settings import SettingsConfigDict

import config
from config import FlowSettings


class Agent4Settings(FlowSettings):
    model_config = SettingsConfigDict(**FlowSettings.model_config, populate_by_name=True)

    # --- LLM: AGENT4_LLM_MODEL if set, otherwise the system-wide FLOW_LLM_MODEL (first match wins). No effort setting ---
    llm_model: str = Field(
        default=FlowSettings.model_fields["llm_model"].default,
        validation_alias=AliasChoices("AGENT4_LLM_MODEL", "FLOW_LLM_MODEL"),
    )

    # --- C04: physical plausibility range (placeholder, no source). Outside it -> a warning. How severe a
    # voltage violation is stays with Agent 5's F-A7 ---
    sanity_v_min_pu: float = Field(default=0.8, validation_alias="AGENT4_SANITY_V_MIN_PU")
    sanity_v_max_pu: float = Field(default=1.2, validation_alias="AGENT4_SANITY_V_MAX_PU")

    # --- C10: the same value as Agent 3's voltage threshold for made_worse ---
    v_rise_tolerance_pu: float = Field(default=0.001, validation_alias="AGENT4_V_RISE_TOLERANCE_PU")


def load_settings(**overrides) -> Agent4Settings:
    config.load_env()
    return Agent4Settings(**overrides)
