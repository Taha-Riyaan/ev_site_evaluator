"""Orchestrator intake (contract §2.1, §4.1): validate the form, warn about a Level 2 power above 208 V's
limit, fill in the default feeder, and build Agent 3's request. Pure apart from settings.

Order: form validation (invalid_input) -> the Level 2 power warning (a notice; the run continues) -> default
feeder. All of it happens before any agent runs. Every station type is three-phase (station.py); the intake's
three-phase check (not_three_phase) was removed on 2026-12-06 with level2_home, the only type that reached it.

Several stations in sequence (2026-12-15): `stations` holds 2 to AGENT1_MAX_STATIONS entries (else invalid_input);
each station profile is validated and completed as for one station, and the Level 2 power warning applies per
station (`station_notices`). `grid_request` builds step k's request: station k, with the earlier stations and
station k's plan from the up-front check.
"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, ValidationError

from agent1.models import EvaluationRequest, Notice, StopReason
from agent3.models import ChargerSpec, ConnectionPlan, GridRequest, Limits, PriorStation
from config import FlowSettings
from station import StationProfile


# 80 A Level 2 maximum (SAE J1772, per NREL) x 208 V (three-phase business service; Con Edison, NREL) = 16,640 W
LEVEL2_MAX_KW_PER_PORT_208V = 16.64

LEVEL2_POWER_NOTICE: Notice = "level2_power_above_208v"


def intake_notices(profile: StationProfile) -> list[Notice]:
    """Warnings for the run's notices. The run continues."""
    if profile.station_type == "level2_commercial" and profile.kw_per_port > LEVEL2_MAX_KW_PER_PORT_208V:
        return [LEVEL2_POWER_NOTICE]
    return []


def station_notices(request: EvaluationRequest) -> dict[int, list[Notice]]:
    """A sequence's intake warnings per station (1-based), for the stations that have any."""
    out = {k: intake_notices(e.station_profile) for k, e in enumerate(request.stations or [], start=1)}
    return {k: n for k, n in out.items() if n}


DEFAULT_MAX_STATIONS = 5  # AGENT1_MAX_STATIONS's default (agent1/settings.py), for settings without it


class IntakeResult(BaseModel):
    """Either a usable request, or a stop reason with a one-line detail."""

    model_config = ConfigDict(extra="forbid")

    request: Optional[EvaluationRequest] = None
    stop_reason: Optional[StopReason] = None
    detail: Optional[str] = None
    profile: Optional[StationProfile] = None  # the validated profile
    notices: list[Notice] = []  # warnings for the final output (the run continues)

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

    if request.stations is not None:
        n, most = len(request.stations), getattr(settings, "max_stations", DEFAULT_MAX_STATIONS)
        if not 2 <= n <= most:
            return IntakeResult(stop_reason="invalid_input",
                                detail=f"stations: give 2 to {most} stations (AGENT1_MAX_STATIONS), not {n}; a single "
                                       "station uses bus and station_profile")
    sp = request.station_profile if request.stations is None else request.stations[0].station_profile
    if request.model_file is None:
        if settings.default_model_file is None:
            return IntakeResult(stop_reason="invalid_input",
                                detail="no model_file was given and no default feeder is configured "
                                       "(FLOW_DEFAULT_MODEL_FILE)")
        request = request.model_copy(update={"model_file": settings.default_model_file.as_posix()})
    if request.stations is not None:  # each station's warning; the notice code appears once
        found = [x for ns in station_notices(request).values() for x in ns]
        return IntakeResult(request=request, profile=sp, notices=list(dict.fromkeys(found)))
    return IntakeResult(request=request, profile=sp, notices=intake_notices(sp))


def charger_spec(profile: StationProfile) -> ChargerSpec:
    """Agent 3's station from a station profile: kw = total_kw, plus its type, ports, kW per port and
    simultaneity, from which Agent 3 builds the connection plan."""
    return ChargerSpec(kw=profile.total_kw, station_type=profile.station_type, ports=profile.ports,
                       kw_per_port=profile.kw_per_port, simultaneity=profile.simultaneity)


def grid_request(request: EvaluationRequest, profile: StationProfile, settings: FlowSettings, *,
                 load_level: Optional[str] = None, level_model_file: Optional[str] = None,
                 bus: Optional[str] = None, prior_stations: Optional[list[PriorStation]] = None,
                 planned_connection: Optional[ConnectionPlan] = None) -> GridRequest:
    """Agent 3's input: the form's bus and feeder (the default feeder filled in by intake), the station from the
    station profile (kw = total_kw, plus its type, ports, kW per port and simultaneity, from which Agent 3 builds
    the connection plan), and the limits from configuration. For a load level other than as modelled,
    `level_model_file` (the generated master) replaces the form's feeder; `load_level` is passed on for tracing
    ('as_modelled' if empty).

    A step of a sequence: `bus` is the step's station's bus (the form has no single bus), `prior_stations` the
    earlier stations with their plans, and `planned_connection` the station's plan from the up-front check."""
    return GridRequest(
        model_file=level_model_file or request.model_file, bus=bus or request.bus,
        charger=charger_spec(profile),
        limits=Limits(v_min_pu=settings.v_min_pu, v_max_pu=settings.v_max_pu,
                      thermal_limit_pct=settings.thermal_limit_pct),
        load_level=load_level or "as_modelled",
        prior_stations=list(prior_stations or []), planned_connection=planned_connection,
    )
