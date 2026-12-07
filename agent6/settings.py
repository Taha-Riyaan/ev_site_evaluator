"""Agent 6 (Reviewer) settings.

Inherits every shared FLOW_ setting from `config.FlowSettings` and adds Agent 6's own,
read from AGENT6_* variables (explicit aliases, the same pattern as Agents 3-5). Contract §3.
A per-call model override can also come in the request (`ReviewRequest.llm_model`).
"""

from __future__ import annotations

from pydantic import AliasChoices, Field
from pydantic_settings import SettingsConfigDict

import config
from config import FlowSettings


class Agent6Settings(FlowSettings):
    model_config = SettingsConfigDict(**FlowSettings.model_config, populate_by_name=True)

    # --- LLM: AGENT6_LLM_MODEL if set, otherwise the system-wide FLOW_LLM_MODEL (first match wins). No effort setting ---
    llm_model: str = Field(
        default=FlowSettings.model_fields["llm_model"].default,
        validation_alias=AliasChoices("AGENT6_LLM_MODEL", "FLOW_LLM_MODEL"),
    )

    # --- Attempts per call, each retry with the exact errors from the previous one (convention, as Agents 3 and 5) ---
    max_attempts: int = Field(default=3, ge=1, validation_alias="AGENT6_MAX_ATTEMPTS")


def load_settings(**overrides) -> Agent6Settings:
    config.load_env()
    return Agent6Settings(**overrides)
