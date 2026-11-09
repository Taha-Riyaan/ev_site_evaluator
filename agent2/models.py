"""Agent 2 (Site Resolver): input and output models. Orchestrator contract §4.2 and §4.3.

The output is defined now, although Agent 2 is parked, so the real one drops in without
changing the Orchestrator.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

Mode = Literal["developer", "demo"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SiteRequest(_Strict):
    run_id: str
    mode: Mode
    bus: Optional[str] = Field(default=None, description="developer mode: passed straight through.")
    model_file: Optional[str] = Field(default=None, description="developer mode: passed straight through.")
    demo_location: Optional[str] = Field(default=None, description="demo mode: looked up in the demo table.")


class SiteResult(_Strict):
    status: Literal["ok", "cannot_parse", "outside_coverage"]
    bus: Optional[str] = Field(default=None, description="The resolved bus. When ok.")
    model_file: Optional[str] = Field(default=None, description="The feeder the bus belongs to. When ok.")
    match_confidence: Optional[Literal["exact", "illustrative"]] = Field(
        default=None, description="exact in developer mode; illustrative for the demo table. When ok.")
    source: Literal["developer_input", "demo_table"] = Field(description="Where the answer came from.")
    reason: Optional[str] = Field(default=None, description="One line. When not ok.")
    coordinates: None = Field(default=None, description="Reserved for later; always empty.")

    @model_validator(mode="after")
    def _fields_match_status(self) -> "SiteResult":
        if self.status == "ok":
            missing = [n for n in ("bus", "model_file", "match_confidence") if getattr(self, n) is None]
            if missing:
                raise ValueError(f"status 'ok' requires: {', '.join(missing)}")
        elif not self.reason:
            raise ValueError(f"status '{self.status}' requires a reason")
        return self


class DemoLocation(_Strict):
    """One demo table entry. The name is deliberately invented, so it can't be mistaken for a real place."""

    name: str
    model_file: str
    bus: str
    note: str = Field(description="What the entry demonstrates.")
