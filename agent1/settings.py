"""Agent 1 (Orchestrator) settings: the shared FLOW_ ones plus AGENT1_* (explicit aliases).

The limits are conventions, not sourced numbers (Orchestrator contract §2.6).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import SettingsConfigDict

import config
from config import FlowSettings


class Agent1Settings(FlowSettings):
    model_config = SettingsConfigDict(**FlowSettings.model_config, populate_by_name=True)

    # --- LLM for the bounded routing choice (phase 4): AGENT1_LLM_MODEL, else FLOW_LLM_MODEL ---
    llm_model: str = Field(
        default=FlowSettings.model_fields["llm_model"].default,
        validation_alias=AliasChoices("AGENT1_LLM_MODEL", "FLOW_LLM_MODEL"),
    )

    # --- Limits per run (§2.6). Reaching one stops the run with limit_reached ---
    max_agent3_reruns: int = Field(default=1, ge=0, validation_alias="AGENT1_MAX_AGENT3_RERUNS")
    max_agent5_reruns: int = Field(default=2, ge=0, validation_alias="AGENT1_MAX_AGENT5_RERUNS")
    max_reroutes: int = Field(default=3, ge=0, validation_alias="AGENT1_MAX_REROUTES")

    # --- Several stations in sequence: at most this many stations in one request (at least 2; one station uses the
    #     single-station form). A convention, not a sourced number. In a sequence the limits above apply per step ---
    max_stations: int = Field(default=5, ge=2, validation_alias="AGENT1_MAX_STATIONS",
                              description="Convention (not sourced): the most stations one sequence may hold.")

    # --- Service problems: how long to hold off before a retry (Agent 3's LLM call, Agent 5's service failure).
    #     10 s is a placeholder convention, not a sourced number ---
    retry_wait_seconds: float = Field(
        default=10.0, ge=0, validation_alias="AGENT1_RETRY_WAIT_SECONDS",
        description="Placeholder convention (not sourced): seconds to wait before retrying after a service failure.")

    # --- Agent 5 escalation: a different model for an output-failure rerun. Empty = none ---
    escalation_model: Optional[str] = Field(default=None, validation_alias="AGENT1_ESCALATION_MODEL")

    # --- Checkpointing (LangGraph SQLite), keyed by run ID. Default: <runs_dir>/checkpoints.sqlite ---
    checkpoint_path: Optional[Path] = Field(default=None, validation_alias="AGENT1_CHECKPOINT_PATH")

    # --- Human checkpoint (§2.10): confirm the parsed input before the grid run. Off by default.
    #     Nothing to confirm until the free-text front end exists; see the marked place in agent1/nodes.py ---
    human_checkpoint: bool = Field(default=False, validation_alias="AGENT1_HUMAN_CHECKPOINT")

    @field_validator("checkpoint_path")
    @classmethod
    def _relative_to_root(cls, v: Optional[Path]) -> Optional[Path]:
        if v is not None and not Path(v).is_absolute():
            return config.ROOT / v
        return v

    def checkpoint_file(self) -> Path:
        return self.checkpoint_path or Path(self.runs_dir) / "checkpoints.sqlite"


def load_settings(**overrides) -> Agent1Settings:
    config.load_env()
    return Agent1Settings(**overrides)
