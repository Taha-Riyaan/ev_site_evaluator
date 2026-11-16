"""Orchestrator intake (contract §2.1, §4.1): validate the form, check the connection is three-phase,
fill in the default feeder, and build the requests for Agents 2 and 3. Pure apart from settings.

Order: form validation (invalid_input) -> three-phase check (not_three_phase) -> default feeder.
All of it happens before any agent runs.
"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, ValidationError

from agent1.models import EvaluationRequest, StopReason
from agent2.models import SiteRequest, SiteResult
from agent3.models import ChargerSpec, GridRequest, Limits
from config import FlowSettings
from station import StationProfile


class IntakeResult(BaseModel):
    """Either a usable request, or a stop reason with a one-line detail."""

    model_config = ConfigDict(extra="forbid")

    request: Optional[EvaluationRequest] = None
    stop_reason: Optional[StopReason] = None
    detail: Optional[str] = None
    profile: Optional[StationProfile] = None  # the validated profile, also when the three-phase check fails

    @property
    def ok(self) -> bool:
        return self.request is not None


def _errors(e: ValidationError) -> str:
    out = []
    for x in e.errors():
        where = ".".join(str(p) for p in x["loc"])
        msg = x["msg"].removeprefix("Value error, ")
        out.append(f"{where}: {msg}" if where else msg)
    return "; ".join(out)


def intake(form: Any, settings: FlowSettings) -> IntakeResult:
    """Validate the form (a dict, JSON text or an EvaluationRequest) and run the pre-agent checks."""
    try:
        if isinstance(form, EvaluationRequest):
            request = form
        elif isinstance(form, (str, bytes)):
            request = EvaluationRequest.model_validate_json(form)
        else:
            request = EvaluationRequest.model_validate(form)
    except ValidationError as e:
        return IntakeResult(stop_reason="invalid_input", detail=_errors(e))

    sp = request.station_profile
    if sp.phases != 3:
        return IntakeResult(stop_reason="not_three_phase", profile=sp,
                            detail=f"station_type '{sp.station_type}' needs a {sp.phases}-phase connection; "
                                   "only three-phase stations are supported for now")

    if request.mode == "developer" and request.model_file is None:
        if settings.default_model_file is None:
            return IntakeResult(stop_reason="invalid_input",
                                detail="no model_file was given and no default feeder is configured "
                                       "(FLOW_DEFAULT_MODEL_FILE)")
        request = request.model_copy(update={"model_file": settings.default_model_file.as_posix()})
    return IntakeResult(request=request, profile=sp)


def site_request(request: EvaluationRequest, run_id: str) -> SiteRequest:
    """Agent 2's input, from the validated form."""
    return SiteRequest(run_id=run_id, mode=request.mode, bus=request.bus, model_file=request.model_file,
                       demo_location=request.demo_location)


def grid_request(site: SiteResult, profile: StationProfile, settings: FlowSettings, *,
                 load_level: Optional[str] = None, level_model_file: Optional[str] = None) -> GridRequest:
    """Agent 3's input: the resolved bus and feeder, the charger from the station profile (kw = total_kw),
    and the limits from configuration. For a load level other than as modelled, `level_model_file` (the
    generated master) replaces the resolved feeder; `load_level` is passed on for tracing ('as_modelled' if empty)."""
    if site.status != "ok":
        raise ValueError(f"Agent 3 needs a resolved site; Agent 2 returned '{site.status}'")
    return GridRequest(
        model_file=level_model_file or site.model_file, bus=site.bus, charger=ChargerSpec(kw=profile.total_kw),
        limits=Limits(v_min_pu=settings.v_min_pu, v_max_pu=settings.v_max_pu,
                      thermal_limit_pct=settings.thermal_limit_pct),
        load_level=load_level or "as_modelled",
    )
