"""Agent 3 (Grid Agent) settings.

Inherits every shared FLOW_ setting from `config.FlowSettings` and adds Agent 3's
own settings, read from AGENT3_* variables (explicit aliases, not the FLOW_ prefix).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import SettingsConfigDict

import config
from config import FlowSettings


class Agent3Settings(FlowSettings):
    model_config = SettingsConfigDict(**FlowSettings.model_config, populate_by_name=True)

    # --- Agent rules ---
    max_tool_calls: int = Field(default=40, validation_alias="AGENT3_MAX_TOOL_CALLS")
    max_attempts: int = Field(  # shared counter: failed submissions count here too
        default=3, validation_alias="AGENT3_MAX_ATTEMPTS"
    )
    skill_path: Path = Field(
        default=Path(__file__).resolve().parent / "SKILL.md", validation_alias="AGENT3_SKILL_PATH"
    )

    # --- Testing: the IEEE 123-bus master file used by testing/checklist.py ---
    test_feeder: Optional[Path] = Field(default=None, validation_alias="AGENT3_TEST_FEEDER")

    @field_validator("skill_path", "test_feeder")
    @classmethod
    def _relative_to_root(cls, v: Optional[Path]) -> Optional[Path]:
        """Relative paths mean relative to the project root, not the folder the command runs in."""
        if v is not None and not Path(v).is_absolute():
            return config.ROOT / v  # read at call time, like load_env(), so tests can monkeypatch it
        return v


def load_settings(**overrides) -> Agent3Settings:
    config.load_env()
    return Agent3Settings(**overrides)
