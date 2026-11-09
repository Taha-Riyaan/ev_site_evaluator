"""Agent 2 (Site Resolver) settings: the shared FLOW_ ones plus AGENT2_* (explicit aliases).

The demo table names a feeder per entry; each feeder's master file comes from configuration,
so no path is written into code.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import SettingsConfigDict

import config
from config import FlowSettings


class Agent2Settings(FlowSettings):
    model_config = SettingsConfigDict(**FlowSettings.model_config, populate_by_name=True)

    # --- The demo table's feeder: the IEEE 123-bus master file (IEEE123Master.dss) ---
    ieee123_model_file: Optional[Path] = Field(default=None, validation_alias="AGENT2_IEEE123_MODEL_FILE")

    @field_validator("ieee123_model_file")
    @classmethod
    def _relative_to_root(cls, v: Optional[Path]) -> Optional[Path]:
        if v is not None and not Path(v).is_absolute():
            return config.ROOT / v
        return v


def load_settings(**overrides) -> Agent2Settings:
    config.load_env()
    return Agent2Settings(**overrides)
