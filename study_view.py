"""The study view (several stations in sequence, stage 2, 2026-12-15): what the rubric, RelativeFacts and Agents 5 and
6's checks read. Internal: never serialised, never sent to an LLM.

It is built either from one station's GridResult (with its CheckResult and station profile), or from a sequence's
SequenceResult (with every step's Agent 4 result and every station's profile). It holds:
- the two snapshots compared: baseline and with-station (a sequence: original and final);
- the comparison (a sequence: the combined one, original vs final, with first_step on its rows);
- the caveats (a sequence: the union of every step's caveats, each with its steps, plus code's combined
  losses_decreased caveat; built into the SequenceResult by agent1/sequence.py);
- the request's limits and load level;
- the stations: one for a single run, all of them for a sequence (profile, connection plan, site and building bus);
- a single run's CheckResult, or a sequence's step checks and step table.

Built from a GridResult, every value is the GridResult's own, so the rules, RelativeFacts and checks come out exactly
as before stage 2 (agent1/testing/test_single_station_regression.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from pydantic import BaseModel

from agent3.models import Caveat, Comparison, ConnectionPlan, GridResult, Limits, Snapshot
from agent4.models import CheckResult
from sequence_models import SequenceResult, StepCheck, StepRow
from station import StationProfile


@dataclass(frozen=True)
class StudyStation:
    """One station of the study."""

    step: Optional[int]                       # None: a single station
    bus: str                                  # the form's bus (Agent 3's chosen bus)
    profile: Optional[StationProfile]
    connection: Optional[ConnectionPlan]
    power_factor: float
    site_bus_v_pu_original: Optional[dict[str, float]] = None   # a sequence: before any station
    site_bus_v_pu_final: Optional[dict[str, float]] = None      # a sequence: with every station
    building_bus_v_pu_final: Optional[dict[str, float]] = None  # a sequence: with every station

    @property
    def building_bus(self) -> Optional[str]:
        return self.connection.building_bus if self.connection is not None else None

    @property
    def name(self) -> str:
        """'step k (bus X)' in a sequence; 'bus X' for a single station."""
        return f"step {self.step} (bus {self.bus})" if self.step is not None else f"bus {self.bus}"


@dataclass(frozen=True)
class StudyView:
    baseline: Snapshot
    with_station: Snapshot
    comparison: Optional[Comparison]
    caveats: list[Caveat]
    limits: Limits
    load_level: Optional[str]
    stations: list[StudyStation]
    check_result: Optional[CheckResult] = None               # a single station
    step_checks: list[StepCheck] = field(default_factory=list)   # a sequence
    step_table: list[StepRow] = field(default_factory=list)      # a sequence
    grid_result: Optional[GridResult] = None
    sequence_result: Optional[SequenceResult] = None

    @property
    def is_sequence(self) -> bool:
        return self.sequence_result is not None

    def station_of_step(self, step: int) -> Optional[StudyStation]:
        return next((s for s in self.stations if s.step == step), None)


def from_grid(gr: GridResult, cr: Optional[CheckResult] = None, sp: Optional[StationProfile] = None) -> StudyView:
    """One station: every value straight from the GridResult (the snapshots may be missing on a non-ok result)."""
    station = StudyStation(step=None, bus=gr.request.bus, profile=sp, connection=gr.run_facts.connection,
                           power_factor=gr.request.charger.power_factor)
    return StudyView(baseline=gr.baseline, with_station=gr.with_charger, comparison=gr.comparison,
                     caveats=list(gr.caveats), limits=gr.request.limits, load_level=gr.request.load_level,
                     stations=[station], check_result=cr, grid_result=gr)


def from_sequence(seq: SequenceResult, step_checks: list[StepCheck], profiles: list[StationProfile]) -> StudyView:
    """A sequence: original vs final, the combined comparison, the caveats' union, every station in step order."""
    stations = [StudyStation(step=s.step, bus=s.bus, profile=profiles[i] if i < len(profiles) else None,
                             connection=s.connection, power_factor=s.power_factor,
                             site_bus_v_pu_original=s.site_bus_v_pu_original, site_bus_v_pu_final=s.site_bus_v_pu_final,
                             building_bus_v_pu_final=s.building_bus_v_pu_final)
                for i, s in enumerate(seq.stations)]
    return StudyView(baseline=seq.original, with_station=seq.final, comparison=seq.comparison,
                     caveats=list(seq.caveats), limits=seq.limits, load_level=None, stations=stations,
                     step_checks=list(step_checks), step_table=list(seq.step_table), sequence_result=seq)


def from_request(request: Any) -> StudyView:
    """From Agent 5's InterpretRequest (or Agent 6's ReviewRequest): the sequence when it has one, else the single
    station's GridResult."""
    if getattr(request, "sequence_result", None) is not None:
        return from_sequence(request.sequence_result, request.step_checks, request.station_profiles)
    return from_grid(request.grid_result, request.check_result, request.station_profile)


def as_view(source: Any) -> StudyView:
    """A StudyView as is; a GridResult as one station (no CheckResult or profile)."""
    if isinstance(source, StudyView):
        return source
    if isinstance(source, GridResult):
        return from_grid(source)
    raise TypeError(f"expected a StudyView or a GridResult, not {type(source).__name__}")


def request_parts(request: Any) -> list[BaseModel]:
    """The data parts of Agent 5's input, in order: a single station's GridResult, CheckResult and station profile, or
    a sequence's SequenceResult, step checks and station profiles. (Their numbers and names are what the checks
    accept.)"""
    if getattr(request, "sequence_result", None) is not None:
        return [request.sequence_result, *request.step_checks, *request.station_profiles]
    return [request.grid_result, request.check_result, request.station_profile]


def steps_text(steps: list[int]) -> str:
    """'step 2', 'steps 1 and 3', 'steps 1, 2 and 3'."""
    if len(steps) == 1:
        return f"step {steps[0]}"
    return "steps " + ", ".join(map(str, steps[:-1])) + f" and {steps[-1]}"


def and_list(items: list[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" and {items[-1]}"
