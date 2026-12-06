"""The station profile: what the user wants to build. Shared by Agents 4 and 5 and the Orchestrator.

Defined by the Orchestrator contract §4.1. `total_kw` and `phases` are derived, not entered:
- total_kw = ports x kw_per_port x simultaneity
- phases from station_type: dc_fast -> 3, level2_commercial -> 3
  (basis: the station-type phase notes in the Agent 3 record §6.1; both need a three-phase site.
  level2_home was removed on 2026-11-30: an unknown station type is rejected)

They are ordinary fields filled in by a validator (not computed fields), so a dumped profile
validates again under extra="forbid": model_validate(m.model_dump(mode="json")) == m.
A value that is given must agree with the derived one; otherwise validation fails.

Every station type is three-phase; there is no single-phase type (level2_home was removed on 2026-11-30).
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

StationType = Literal["dc_fast", "level2_commercial"]

PHASES_BY_STATION_TYPE: dict[str, int] = {"dc_fast": 3, "level2_commercial": 3}


class StationProfile(BaseModel):
    """The station to test. total_kw and phases are filled in from the other fields."""

    model_config = ConfigDict(extra="forbid")

    station_type: StationType = Field(description="The kind of station.")
    ports: int = Field(ge=1, description="The number of ports.")
    kw_per_port: float = Field(gt=0, description="The power per port, in kW.")
    simultaneity: float = Field(
        default=1.0, gt=0, le=1,
        description="The share of ports drawing full power at once. 1.0 is the worst case.",
    )
    total_kw: Optional[float] = Field(
        default=None,
        description="Computed: ports x kw_per_port x simultaneity. Not entered; if given it must match.",
    )
    phases: Optional[Literal[1, 3]] = Field(
        default=None,
        description="Set from station_type (dc_fast 3, level2_commercial 3). "
        "Not entered; if given it must match.",
    )

    @model_validator(mode="after")
    def _derive(self) -> "StationProfile":
        total = self.ports * self.kw_per_port * self.simultaneity
        phases = PHASES_BY_STATION_TYPE[self.station_type]
        problems = []
        if self.total_kw is not None and self.total_kw != total:
            problems.append(f"total_kw {self.total_kw} disagrees with ports x kw_per_port x simultaneity = {total}")
        if self.phases is not None and self.phases != phases:
            problems.append(f"phases {self.phases} disagrees with station_type '{self.station_type}' ({phases})")
        if problems:
            raise ValueError("; ".join(problems) + " (leave total_kw and phases out; they are computed)")
        self.total_kw = total
        self.phases = phases
        return self
