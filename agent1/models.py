"""Agent 1 (Orchestrator) models. Orchestrator contract §4.1, §4.4 (counters), §4.5 and §4.6.

RunState itself (§4.4) is built in phase 4 (state.py).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_serializer, model_validator

from agent3.models import (
    ConnectionPlan, Comparison, Label, Snapshot, TapChange, ViolationKind, ViolationRow, omit_when_empty,
)
from agent4.models import CheckWarning
from agent5.models import InterpretationResult
from station import StationProfile

AgentName = Literal["orchestrator", "agent3", "agent4", "agent5", "agent6"]

StopReason = Literal[
    "invalid_input", "setup_problem", "bus_not_found", "phase_mismatch",
    "multiple_service_transformers", "bus_level_not_supported", "station_too_large",
    "charger_not_converged", "base_not_converged", "blocked_by_checker", "limit_reached", "service_unavailable",
    "interpretation_failed", "grid_study_failed",
]
# run_status 'failed' for these; 'stopped' for every other stop reason (contract §4.6, decided in phase 0)
FAILED_STOP_REASONS: frozenset[str] = frozenset(
    {"setup_problem", "service_unavailable", "interpretation_failed", "grid_study_failed"})

# not_reviewed was removed with Agent 6 (2026-12-07); review_flagged_issue and review_unavailable came with it
# sequence_facts_only (2026-12-15, stage 1 of several stations in sequence): temporary, removed in stage 2
Notice = Literal["review_flagged_issue", "review_unavailable", "needs_review", "rule_assigned_verdict",
                 "level2_power_above_208v", "sequence_facts_only"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------
# The form (§4.1)
# --------------------------------------------------------------------------


NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _FormCommon(_Strict):
    model_file: Optional[NonEmpty] = Field(
        default=None, description="The feeder's master .dss file, the same for every station. "
                                  "Default: FLOW_DEFAULT_MODEL_FILE.")
    load_levels: Literal["as_modelled", "standard"] = Field(
        default="as_modelled",
        description="'as_modelled': one study at the model's own load level. 'standard': three "
                    "independent studies, as modelled and with the model's loads scaled by 0.7 and 0.4 "
                    "(agent1/load_levels.py: LEVEL_SETS). Not with `stations` (stage 1).")


class _SingleSiteForm(_FormCommon):
    """The single-station form as it was before `stations` existed: used only to validate a single-station form,
    so its errors (and their locations) are exactly as before."""

    bus: NonEmpty
    station_profile: StationProfile


class StationEntry(_Strict):
    """One station of a sequence (2026-12-15): its bus and its station profile."""

    bus: NonEmpty = Field(description="The bus to test, passed to Agent 3 as given (surrounding spaces removed).")
    station_profile: StationProfile


class EvaluationRequest(_FormCommon):
    """The user's form: the bus to test, optionally the feeder, and the station. Or (2026-12-15) `stations`:
    several stations studied in sequence, in the list's order, on the same feeder. Exactly one of `stations` or
    (`bus` + `station_profile`). The number of stations (2 to AGENT1_MAX_STATIONS) is checked by the intake."""

    bus: Optional[NonEmpty] = Field(
        default=None, description="The bus to test, passed to Agent 3 as given (surrounding spaces removed).")
    station_profile: Optional[StationProfile] = None
    stations: Optional[list[StationEntry]] = Field(
        default=None, description="Several stations in sequence: each is studied with the earlier ones already "
                                  "connected. The same bus may appear more than once. Not with bus or "
                                  "station_profile, nor with load_levels 'standard'.")

    @model_validator(mode="wrap")
    @classmethod
    def _single_site_errors_as_before(cls, data, handler):
        if isinstance(data, dict) and data.get("stations") is None:
            _SingleSiteForm.model_validate({k: v for k, v in data.items() if k != "stations"})
        return handler(data)

    @model_validator(mode="after")
    def _one_kind_of_form(self) -> "EvaluationRequest":
        if self.stations is not None:
            both = [f for f in ("bus", "station_profile") if getattr(self, f) is not None]
            if both:
                raise ValueError(f"give either stations or bus and station_profile, not both (also given: "
                                 f"{', '.join(both)})")
            if self.load_levels != "as_modelled":
                raise ValueError("stations can't be combined with load_levels 'standard' (only 'as_modelled' for a "
                                 "sequence of stations)")
        return self

    @model_serializer(mode="wrap")
    def _omit_empty_stations(self, handler):
        return omit_when_empty(handler(self), ("stations",))

    @property
    def is_sequence(self) -> bool:
        return self.stations is not None


# --------------------------------------------------------------------------
# Counters (§2.6, §4.4) and history (§4.5)
# --------------------------------------------------------------------------


class Counters(_Strict):
    agent3_reruns: int = 0
    agent5_reruns: int = 0
    reroutes: int = 0


class ModelTokens(_Strict):
    input_tokens: int = Field(default=0, description="All input tokens, cache reads and writes included (as "
                                                     "LangChain reports them).")
    output_tokens: int = 0
    cache_read_tokens: int = Field(default=0, description="The part of input_tokens read from the prompt cache.")
    cache_write_tokens: int = Field(default=0, description="The part of input_tokens written to the prompt cache "
                                                           "(5-minute writes).")


class HistoryEntry(_Strict):
    """One step of the run. Token totals, plus the per-model breakdown when one is reported (a step can use
    more than one model, e.g. Agent 5 on an escalation model); cost is priced per model from it."""

    step: int = Field(ge=1, description="Order in the run.")
    agent: AgentName
    attempt: int = Field(ge=1, description="1 for the first run of that agent, 2 for a rerun...")
    started_at: datetime
    ended_at: datetime
    outcome: str = Field(description="The agent's status or outcome.")
    route: str = Field(description="Where the run went next, and the rule that sent it there.")
    input_tokens: Optional[int] = Field(default=None, description="From LangChain's usage report. Empty without an LLM.")
    output_tokens: Optional[int] = None
    llm_model: Optional[str] = Field(
        default=None, description="The model(s) the tokens belong to, as the provider reports them ('a+b' for two).")
    tokens_by_model: Optional[dict[str, ModelTokens]] = Field(
        default=None, description="Per-model usage from LangChain's usage report; FLOW_LLM_PRICES keys on these names.")
    note: Optional[str] = Field(default=None, description="e.g. the guidance used for an Agent 5 rerun.")
    site_step: Optional[int] = Field(
        default=None, ge=1, description="In a sequence of stations: the step this entry belongs to. Empty outside a "
                                        "step (and for a single station, when it is left out of the JSON).")

    @model_serializer(mode="wrap")
    def _omit_empty_site_step(self, handler):
        return omit_when_empty(handler(self), ("site_step",))


# --------------------------------------------------------------------------
# The final output (§4.6)
# --------------------------------------------------------------------------


class RuleAssignment(_Strict):
    """The escalation's last resort (§2.5): only when a violation rule (V-A1 to V-A4) fired."""

    verdict: Literal["bad"] = "bad"
    confidence: Literal["low"] = "low"
    reason: str = Field(description="One line naming the violation rule(s) and the numbers.")


class FailedStep(_Strict):
    """The step of a sequence that stopped the run (or the station the up-front check stopped at)."""

    step: int = Field(ge=1)
    bus: str


class FinalOutput(_Strict):
    """The envelope around the answer: Agent 5's response as reviewed by Agent 6. The envelope never rewrites it.

    A sequence of stations (stage 1) has no interpretation and no verdict: a completed sequence carries the notice
    sequence_facts_only, the steps' summary line and one connection line per station; a stopped one names the
    failed step. These fields are left out of the JSON when empty."""

    run_id: str
    run_status: Literal["completed", "stopped", "failed"]
    interpretation: Optional[InterpretationResult] = Field(
        default=None, description="The answer itself: Agent 5's response as Agent 6 approved or edited it (or as Agent 5 "
                                  "wrote it, with a review notice). Unchanged by the envelope.")
    verdict_source: Optional[Literal["agent5", "rule_assigned"]] = None
    assigned_verdict: Optional[Literal["bad"]] = None
    assigned_reason: Optional[str] = None
    assigned_confidence: Optional[Literal["low"]] = None
    needs_review: bool = Field(description="From Agent 4.")
    notices: list[Notice]
    stop_reason: Optional[StopReason] = None
    user_message: Optional[str] = Field(default=None, description="Plain language: what happened and what to do next.")
    connection_summary: Optional[str] = Field(
        default=None, description="One line, built by code from Agent 3's connection plan: where and how the station "
                                  "was connected. Empty when no plan was built (e.g. the run stopped at the bus check).")
    run_folder: str = Field(description="Relative to the runs folder.")
    steps: int = Field(ge=0, description="The number of history entries.")
    failed_step: Optional[FailedStep] = Field(
        default=None, description="A sequence that stopped: the step (or the station the up-front check stopped at) "
                                  "and its bus.")
    steps_summary: Optional[str] = Field(
        default=None, description="A sequence: the code-built summary line of steps.json.")

    @model_serializer(mode="wrap")
    def _omit_sequence_fields(self, handler):
        return omit_when_empty(handler(self), ("failed_step", "steps_summary"))

    @model_validator(mode="after")
    def _consistent(self) -> "FinalOutput":
        assigned = (self.assigned_verdict, self.assigned_reason, self.assigned_confidence)
        if self.run_status == "completed" and "sequence_facts_only" in self.notices:
            # a completed sequence (stage 1): facts only, no interpretation and no verdict
            if (self.stop_reason is not None or self.verdict_source is not None or self.interpretation is not None
                    or any(a is not None for a in assigned) or not self.steps_summary):
                raise ValueError("a completed sequence has a steps_summary and no interpretation, verdict or "
                                 "stop_reason")
        elif self.run_status == "completed":
            if self.stop_reason is not None or self.verdict_source is None:
                raise ValueError("a completed run has a verdict_source and no stop_reason")
            if self.verdict_source == "agent5" and (self.interpretation is None or self.interpretation.status != "ok"
                                                    or any(a is not None for a in assigned)):
                raise ValueError("verdict_source 'agent5' needs an ok interpretation and no assigned verdict")
            if self.verdict_source == "rule_assigned" and any(a is None for a in assigned):
                raise ValueError("verdict_source 'rule_assigned' needs assigned_verdict, _reason and _confidence")
        else:
            if self.stop_reason is None or not self.user_message:
                raise ValueError("a run without a verdict needs a stop_reason and a user_message")
            if self.verdict_source is not None or any(a is not None for a in assigned):
                raise ValueError("a run without a verdict has no verdict_source or assigned verdict")
            expected = "failed" if self.stop_reason in FAILED_STOP_REASONS else "stopped"
            if self.run_status != expected:
                raise ValueError(f"stop_reason '{self.stop_reason}' means run_status '{expected}'")
        return self


# --------------------------------------------------------------------------
# Several stations in sequence (stage 1, 2026-12-15): the step records and the sequence result
# --------------------------------------------------------------------------


class AgentUsage(_Strict):
    """One agent's tokens and cost over one step (reruns included). Cost from FLOW_LLM_PRICES at the time."""

    input_tokens: Optional[int] = Field(default=None, description="Empty: no LLM ran.")
    output_tokens: Optional[int] = None
    cost_usd: Optional[float] = Field(default=None, description="Empty: no LLM ran, or a price is missing.")
    cost_notes: list[str] = Field(default_factory=list, description="Why cost_usd is empty: a missing price.")


class StepComparison(_Strict):
    """A step's own comparison (its baseline: the earlier stations; with its station), summarised."""

    violation_counts: dict[Label, dict[ViolationKind, int]]
    violation_counts_by_level: dict[str, dict[Label, dict[ViolationKind, int]]] = Field(default_factory=dict)
    worst: list[ViolationRow] = Field(description="Agent 3's worst-10 table (per label, kind and level).")
    delta_feeder_kw: float
    delta_losses_kw: float
    site_bus_v_pu: dict[str, float] = Field(description="The station's bus, per node, with the station.")
    site_bus_delta_v_pu: dict[str, float] = Field(description="The station's bus, per node, with - without.")
    building_bus_v_pu: Optional[dict[str, float]] = Field(default=None, description="With the station.")
    tap_changes: dict[str, TapChange] = Field(default_factory=dict)
    capacitor_changes: dict[str, str] = Field(default_factory=dict)


class ChangedRow(_Strict):
    """A violation a step's own comparison labelled new, made_worse or resolved (every one, not just the worst)."""

    element: str = Field(description="Voltage: the node '<bus>.<n>'. Thermal: the element.")
    kind: ViolationKind
    label: Label


class StepRecord(_Strict):
    """One completed step of a sequence: what was studied, how it was checked, and its own comparison."""

    step: int = Field(ge=1)
    bus: str
    station_profile: StationProfile
    connection: Optional[ConnectionPlan] = None
    agent3_status: str
    agent4_outcome: str
    warnings: list[CheckWarning] = Field(default_factory=list, description="Agent 4's warnings for this step.")
    needs_review: bool
    notices: list[Notice] = Field(default_factory=list, description="The intake's warnings for this station.")
    comparison: StepComparison
    changed: list[ChangedRow] = Field(default_factory=list)
    consistency_check_passed: Optional[bool] = Field(
        default=None, description="Step 2 on: this step's baseline equals the previous step's with-station result. "
                                  "Empty for step 1.")
    grid_result_path: str = Field(description="Relative to the run folder: step_NN/agent3/grid_result.json.")
    check_result_path: str = Field(description="Relative to the run folder: step_NN/agent4/check_result.json.")
    usage: dict[str, AgentUsage] = Field(default_factory=dict, description="Per agent (agent3, agent4).")


class StepRow(_Strict):
    """One row of steps.json and of the sequence result's step table."""

    step: int
    bus: str
    station_type: str
    total_kw: float
    agent3_status: str
    agent4_outcome: str
    warnings: int
    needs_review: bool
    new: int
    made_worse: int
    resolved: int
    notices: list[Notice] = Field(default_factory=list)
    cost_usd: Optional[float] = None
    cost_notes: list[str] = Field(default_factory=list)


class SequenceRow(ViolationRow):
    """A row of the original-vs-final comparison, with the step that first gave it."""

    first_step: Optional[int] = Field(
        default=None, description="new, made_worse and resolved rows: the first step whose own comparison gave the "
                                  "same element (and node and kind) the same label. Empty when no single step did "
                                  "(the change built up across steps), and for unchanged rows.")


class SequenceComparison(Comparison):
    violation_table: list[SequenceRow]


class SequenceStation(_Strict):
    """One station of a completed sequence, with its bus voltages before any station and after all of them."""

    step: int
    bus: str
    connection: Optional[ConnectionPlan] = None
    site_bus_v_pu_original: Optional[dict[str, float]] = Field(default=None, description="Before any station.")
    site_bus_v_pu_final: Optional[dict[str, float]] = Field(default=None, description="With every station.")
    building_bus_v_pu_final: Optional[dict[str, float]] = None
    note: Optional[str] = Field(default=None, description="Why a value is empty (e.g. a voltage table that "
                                                          "couldn't be read).")


class SequenceResult(_Strict):
    """runs/<run_id>/sequence/sequence_result.json: the original grid against the grid with every station."""

    run_id: str
    original: Snapshot = Field(description="Step 1's baseline: the feeder without any station.")
    final: Snapshot = Field(description="The last step's with-station result: every station connected.")
    comparison: SequenceComparison = Field(
        description="Agent 3's comparison code on original and final, with the request's limits. Its chosen-bus and "
                    "building-bus deltas are left empty (the two snapshots are at different stations' buses); "
                    "`stations` holds each station's bus voltages.")
    stations: list[SequenceStation]
    step_table: list[StepRow]
