"""Agent 3 (Grid Agent): input and output models.

Pydantic models for what Agent 3 receives (GridRequest) and returns (GridResult).

Since v0.3.0 (the wrapper) the LLM writes no facts except 8 "headline" numbers:
- AgentSubmission is what the LLM fills in through the `submit_result` tool: a status,
  POINTERS to the tool-result artifacts saved on disk (IDs such as "A015"), the 8
  headline numbers as a cross-check, recovery actions and its own caveats. Its JSON
  Schema is that tool's input schema. Schema errors and pointer-check errors
  (agent3/extract.py) go back to the LLM (they count against the 3-attempt limit).
- GridFacts is what code builds from the pointed artifacts (agent3/extract.py): the
  same content and JSON shape as the v0.2.0 submission (run facts, both snapshots with
  their full violation lists, the largest voltage drop, caveats). Its validators check
  that the facts are consistent with themselves (V1-V8); limit-dependent checks read
  the study limits from the validation context: model_validate(data, context={"limits": ...}).
- GridResult is what Agent 3 hands back to the orchestrator: GridFacts plus fields the
  runner owns (the original request, tool-call count, model id, the artifacts used, and
  the comparison, which code computes from the two snapshots: agent3/compare.py).
  The runner also builds a GridResult itself when the LLM can't submit
  (step limit reached, or no submission after one reminder), and when its preflight
  stops the run before any LLM call (including the bus check: bus_not_found,
  phase_mismatch, stage bus_check).

v0.2.0 GridResult JSON (saved runs, old fixtures) still loads: every field added in
v0.3.0 or v0.4.0 is optional with a default.

v0.4.0 (2026-11-30): every station connects through a transformer (a new one, an existing one, or
directly at a three-phase low-voltage bus), and business Level 2 is single-phase loads on wire pairs.
Code builds the connection plan in the preflight (agent3/connection.py: ConnectionPlan) and writes
the station model, a derived master holding the station's elements; the LLM compiles it for the
with-station run. The baseline still uses the request's own model file.

v0.5.0 (2026-12-15): several stations in sequence. GridRequest.prior_stations lists the stations already
studied in earlier steps (each with its connection plan); they are part of this step's baseline, a combined
model code writes (agent3/connection.py). GridRequest.planned_connection is this station's plan from the
up-front check; the preflight's re-plan must equal it. Both are empty for a single station and are then left
out of the JSON, so single-station results are unchanged.

Scope: three-phase sites only; constant power (OpenDSS model=1), power factor 1.0, LN voltage
limits 0.95-1.05 pu, thermal limit 100% of the normal rating.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import (
    BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_serializer, model_validator,
)

PROCEDURE_VERSION = "0.5.0"  # fallback only: the runner reads the version from SKILL.md's metadata

# Thresholds for the "made_worse" label.
VOLTAGE_WORSE_THRESHOLD_PU = 0.001
THERMAL_WORSE_THRESHOLD_PCT = 1.0
WORST_N_PER_LABEL = 10  # applied per label AND per kind, and for voltage rows per level (see Comparison.violation_table)

# Voltage levels: ANSI C84.1 system-voltage classes, by line-to-line kV (= kv_base x sqrt(3)).
# <= SERVICE_MAX: low voltage ('service'); above it and below PRIMARY_MAX: medium voltage ('primary');
# >= PRIMARY_MAX: high voltage and above ('not_assessed'). These are the defaults of
# AGENT3_SERVICE_MAX_KV_LL and AGENT3_PRIMARY_MAX_KV_LL (agent3/settings.py).
DEFAULT_SERVICE_MAX_KV_LL = 1.0
DEFAULT_PRIMARY_MAX_KV_LL = 100.0


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------


StationKind = Literal["dc_fast", "level2_commercial"]


class ChargerSpec(_Strict):
    """The station to test. Built by the orchestrator from the user's station profile.

    Since v0.4.0 it carries the station type and ports, from which code builds the connection plan
    (agent3/connection.py). Without a station_type (results from before v0.4.0) the station was one
    three-phase load of `kw` on the chosen bus."""

    kw: float = Field(gt=0, description="Total station power in kW (ports x kw_per_port x simultaneity).")
    power_factor: float = Field(
        default=1.0, gt=0, le=1,
        description="Default 1.0. Set explicitly: the OpenDSS default is 0.88.",
    )
    phases: Literal[3] = Field(default=3, description="3-phase only for now.")
    conn: Literal["wye"] = Field(default="wye", description="Wiring. Wye is also the OpenDSS default.")
    load_model: Literal[1] = Field(default=1, description="OpenDSS load model 1 = constant power.")
    name: Optional[str] = Field(
        default=None,
        description="Name (prefix) for the station's load elements. If missing, Agent 3 uses ev_charger_<bus>.",
    )
    station_type: Optional[StationKind] = Field(
        default=None, description="dc_fast or level2_commercial. Empty only in results from before v0.4.0.")
    ports: Optional[int] = Field(default=None, ge=1, description="Number of ports. Required with station_type.")
    kw_per_port: Optional[float] = Field(default=None, gt=0, description="kW per port. Required with station_type.")
    simultaneity: float = Field(default=1.0, gt=0, le=1,
                                description="Share of ports at full power at once, applied per port.")

    @model_validator(mode="after")
    def _station_consistent(self) -> "ChargerSpec":
        if self.station_type is None:
            return self
        if self.ports is None or self.kw_per_port is None:
            raise ValueError("station_type needs ports and kw_per_port")
        total = self.ports * self.kw_per_port * self.simultaneity
        if abs(total - self.kw) > 1e-9 * max(abs(total), 1.0):
            raise ValueError(f"kw {self.kw} disagrees with ports x kw_per_port x simultaneity = {total}")
        return self


class Limits(_Strict):
    """Study limits. Filled from configuration, passed explicitly to the tools."""

    v_min_pu: float = Field(
        default=0.95, description="NY DPS interconnection criteria: undervoltage > 95% / overvoltage < 105% at primary nodes."
    )
    v_max_pu: float = Field(
        default=1.05, description="NY DPS interconnection criteria: undervoltage > 95% / overvoltage < 105% at primary nodes."
    )
    thermal_limit_pct: float = Field(default=100.0, description="Percent of the element's rating.")
    current_limit_type: Literal["norm_amps"] = Field(
        default="norm_amps", description="Normal rating. Emergency rating is a future option."
    )


class PriorStation(_Strict):
    """A station studied in an earlier step of a sequence (v0.5.0). It is part of this step's baseline."""

    bus: str = Field(description="The bus from the form, as entered.")
    charger: ChargerSpec
    connection: "ConnectionPlan" = Field(description="Its plan from the up-front check, used unchanged.")


def omit_when_empty(data: dict, fields: tuple[str, ...]) -> dict:
    """Serialization helper: drop the named fields when they are empty, so JSON written before they existed is
    unchanged (a single-station result has no prior stations)."""
    for f in fields:
        if f in data and not data[f]:
            del data[f]
    return data


class GridRequest(_Strict):
    """What the orchestrator sends Agent 3."""

    model_file: str = Field(description="Path to the master .dss file, under the configured allowed roots. In a "
                                        "sequence: the original feeder (the combined models are built from it).")
    bus: str = Field(description="Bus from the user's form. The runner's preflight checks it is in the model "
                                 "and three-phase before any LLM call.")
    charger: ChargerSpec
    limits: Limits = Field(default_factory=Limits)
    load_level: Optional[str] = Field(
        default=None,
        description="For tracing and for Agent 5 only; Agent 3 doesn't act on it. 'as_modelled', or the multiplier "
                    "the model's loads were scaled by (e.g. '0.7'; model_file is then a generated master). "
                    "Empty (older results) = as modelled.")
    prior_stations: list[PriorStation] = Field(
        default_factory=list,
        description="v0.5.0: the earlier stations of a sequence, in order. Empty for a single station (and then left "
                    "out of the JSON).")
    planned_connection: Optional["ConnectionPlan"] = Field(
        default=None,
        description="v0.5.0: this station's plan from the up-front check. The preflight's re-plan must equal it. "
                    "Empty for a single station (and then left out of the JSON).")

    @model_serializer(mode="wrap")
    def _omit_sequence_fields(self, handler):
        return omit_when_empty(handler(self), ("prior_stations", "planned_connection"))


# --------------------------------------------------------------------------
# Output pieces
# --------------------------------------------------------------------------

Status = Literal[
    "ok",
    "model_not_found",
    "compile_failed",
    "bus_not_found",
    "phase_mismatch",
    "multiple_service_transformers",  # v0.4.0: the bus feeds several suitable transformers; the user picks one
    "bus_level_not_supported",        # v0.4.0: the bus's voltage doesn't suit this station type
    "station_too_large",              # v0.4.0: above the largest standard transformer size
    "charger_add_failed",
    "base_not_converged",
    "charger_not_converged",
    "step_limit_reached",
    "unexpected_error",
]

FailedStage = Literal[
    "compile", "bus_check", "baseline", "charger_add", "charger_run", "submission", "agent_loop"
]

# What the LLM may submit. The bus check and the connection plan are code's (the runner's preflight, before
# any LLM call), so their statuses and the bus_check stage are not among the LLM's options.
SubmissionStatus = Literal[
    "ok",
    "model_not_found",
    "compile_failed",
    "charger_add_failed",
    "base_not_converged",
    "charger_not_converged",
    "step_limit_reached",
    "unexpected_error",
]

SubmissionStage = Literal["compile", "baseline", "charger_add", "charger_run", "submission", "agent_loop"]

Label = Literal["new", "made_worse", "unchanged", "resolved"]
ViolationKind = Literal["undervoltage", "overvoltage", "thermal"]

# Voltage level of a node (agent3/extract.py: classify_level). 'not_assessed' nodes are outside a
# distribution study: they are listed in Snapshot.voltage_not_assessed, never compared or counted.
# 'unknown': the bus's kv_base is missing or 0; assessed against the request's limits, and flagged.
Level = Literal["service", "primary", "not_assessed", "unknown"]
AssessedLevel = Literal["service", "primary", "unknown"]
LEVELS_ASSESSED = ("service", "primary", "unknown")

CaveatCode = Literal[
    "placeholder_line_ratings",   # all lines share one rating (e.g. OpenDSS default 400 A)
    "regulator_at_tap_limit",     # a regulator sits at its max or min tap
    "controls_not_settled",       # solve converged but hit the control-iteration limit
    "no_service_transformer",     # retired in v0.4.0 (a transformer is always in the path); kept for old results
    "assumed_service_transformer",  # v0.4.0: the study added a transformer with assumed specs
    "assumed_power_factor",       # assumed power factor (default 1.0)
    "charger_name_changed",       # a planned name was taken, suffix added (raised by code since v0.4.0)
    "value_unavailable",          # a value could not be obtained from the tools
    "losses_decreased",           # losses fell with the charger; controls changed
    "other",
]


# Codes only code may raise (agent3/extract.py). The LLM may annotate them (caveat_notes), not submit them.
CODE_ONLY_CAVEATS = (
    "placeholder_line_ratings", "regulator_at_tap_limit", "controls_not_settled",
    "losses_decreased", "no_service_transformer", "assumed_service_transformer", "assumed_power_factor",
    "charger_name_changed",
)
LLM_CAVEAT_CODES = ("value_unavailable", "other")
LLMCaveatCode = Literal["value_unavailable", "other"]


class Caveat(_Strict):
    """A factual flag. No judgement about whether the site is good."""

    code: CaveatCode
    detail: str = Field(description="One factual sentence, with the numbers that triggered it.")
    source: Literal["code", "llm"] = Field(
        default="llm", description="'code': detected by code from the artifacts. 'llm': written by Agent 3's LLM. "
        "Results from before v0.3.0 have only LLM caveats, hence the default.",
    )
    llm_note: Optional[str] = Field(
        default=None, description="Agent 3's LLM's comment on a code caveat. A comment, not a fact.",
    )


class RecoveryAction(_Strict):
    stage: FailedStage
    problem: str = Field(description="What went wrong, e.g. 'baseline solve did not converge'.")
    action: str = Field(description="What was tried, e.g. 'solve_snapshot(max_iterations=50)'.")
    attempt: int = Field(ge=1, le=3, description="Which attempt at this problem (max 3).")
    succeeded: bool


# --------------------------------------------------------------------------
# The connection plan (v0.4.0): built by code in the preflight (agent3/connection.py)
# --------------------------------------------------------------------------

BusLevel = Literal["low_voltage", "feeder"]
ConnectionAction = Literal["direct", "existing_transformer", "new_transformer"]
WirePair = Literal["A-B", "B-C", "C-A"]


class PlannedTransformer(_Strict):
    """A transformer the study adds. Every value is code's (agent3/connection.py), with its basis."""

    name: str
    role: Literal["feeder_to_building", "building_to_208v"] = Field(
        description="feeder_to_building: pad-mounted, from the feeder bus to a new building bus. "
                    "building_to_208v: in-building dry-type, from a low-voltage bus above 240 V to a new 208 V bus.")
    phases: Literal[3] = 3
    windings: Literal[2] = 2
    hv_bus: str = Field(description="High-voltage bus (an existing bus).")
    lv_bus: str = Field(description="Low-voltage bus (a new bus, the building bus).")
    kv_hv_ll: float = Field(description="High-side kV line-to-line: the high-voltage bus's kv_base x sqrt(3).")
    kv_lv_ll: float = Field(description="Low-side kV line-to-line: 0.208 or 0.48.")
    kva: float = Field(description="Rating: the smallest standard size >= the station's full load.")
    xhl_pct: float = Field(description="Impedance entered as XHL, % (resistance left at the OpenDSS default).")
    connection: str = Field(default="OpenDSS default", description="Winding connection: not set, OpenDSS default.")
    size_basis: str = Field(description="Where the standard sizes come from.")
    impedance_basis: str = Field(description="Where the impedance comes from.")


class PlannedLoad(_Strict):
    """One load of the station: DC fast has one three-phase load; business Level 2 one load per wire pair."""

    name: str
    bus1: str = Field(description="'<building bus>.1.2.3' (three-phase) or '<building bus>.<a>.<b>' (a wire pair).")
    phases: Literal[1, 3]
    kv: float = Field(description="kV: line-to-line for the three-phase load; the actual voltage across a "
                                  "single-phase load (line-to-line across its wire pair).")
    kw: float
    pf: float = 1.0
    model: Literal[1] = 1
    status: Literal["fixed"] = "fixed"
    pair: Optional[WirePair] = Field(default=None, description="Business Level 2: the wire pair.")
    ports: int = Field(ge=1, description="Number of ports this load stands for.")


class ConnectionPlan(_Strict):
    """Where and how the station connects. Built by code before any LLM call."""

    chosen_bus: str = Field(description="The bus from the form.")
    chosen_bus_kv_ll: float = Field(description="Its kV line-to-line (kv_base x sqrt(3)).")
    chosen_bus_level: BusLevel = Field(description="low_voltage: <= 1 kV line-to-line; feeder: > 1 and <= 33 kV.")
    action: ConnectionAction
    building_bus: str = Field(description="The low-voltage bus the station's loads connect to.")
    building_bus_kv_ll: float
    existing_transformer: Optional[str] = Field(default=None, description="For existing_transformer: its name.")
    transformers: list[PlannedTransformer] = Field(default_factory=list, description="New transformers, in order.")
    loads: list[PlannedLoad]
    new_buses: dict[str, float] = Field(default_factory=dict,
                                        description="New bus -> its kV line-to-line (set with SetkVBase).")
    names_changed: list[str] = Field(default_factory=list,
                                     description="Planned names that were taken, as 'old -> new'.")
    station_master: Optional[str] = Field(
        default=None, description="The derived master holding the station (written by the runner).")


PriorStation.model_rebuild()
GridRequest.model_rebuild()


class RunFacts(_Strict):
    """Facts about the run. Every value must come from a tool result."""

    procedure_version: str = Field(description="The `metadata.version` from SKILL.md.")
    bus_nodes: Optional[list[int]] = Field(default=None, description="'nodes' of the bus from get_buses_records.")
    bus_kv_base_ln: Optional[float] = Field(default=None, description="'kv_base' from get_buses_records (line-to-neutral).")
    charger_kv_ll: Optional[float] = Field(
        default=None, description="kV of the station's loads (v0.4.0: 0.48 DC fast, 0.208 Level 2). Before v0.4.0: "
        "the chosen bus's kv_base x sqrt(3).")
    charger_name: Optional[str] = Field(default=None, description="Name of the station's first load.")
    control_mode: str = Field(default="Static", description="Regulator control mode used in the solves.")
    baseline_max_iterations: Optional[int] = Field(default=None, description="max_iterations of the baseline solve that was kept.")
    charger_max_iterations: Optional[int] = Field(default=None, description="max_iterations of the with-charger solve that was kept.")
    baseline_max_control_iter: Optional[int] = Field(
        default=None, description="Control-iteration limit of the baseline solve that was kept, as the solve reported it "
        "('max_control_iterations'). None in results from before v0.3.3.")
    charger_max_control_iter: Optional[int] = Field(
        default=None, description="Control-iteration limit of the with-charger solve that was kept, as the solve "
        "reported it ('max_control_iterations'). None in results from before v0.3.3.")
    baseline_converged: Optional[bool] = None
    charger_converged: Optional[bool] = None
    charger_confirmed_in_model: Optional[bool] = Field(
        default=None, description="v0.4.0: every station element read back from the station model matches the "
        "connection plan. Before: the charger load read back matches the request.")
    connection: Optional[ConnectionPlan] = Field(
        default=None, description="v0.4.0: where and how the station connects. Empty in older results.")
    recovery_actions: list[RecoveryAction] = Field(default_factory=list)


class VoltageViolation(_Strict):
    """One node value outside the voltage limits."""

    node: str = Field(description="'<bus>.<node>', e.g. '83.2'.")
    kind: Literal["undervoltage", "overvoltage"]
    value_pu: float = Field(description="LN voltage in pu, exactly as the tool returned it.")
    level: Level = Field(
        default="primary",
        description="Voltage level of the node's bus, by its line-to-line kV (kv_base x sqrt(3)): 'service' (<= 1 kV, "
        "ANSI low voltage, ANSI C84.1 Range A at the service point), 'primary' (> 1 and < 100 kV, medium voltage, "
        "NY DPS criteria at primary nodes), 'not_assessed' (>= 100 kV), 'unknown' (kv_base missing or 0). "
        "Default 'primary': results from before this field existed.",
    )


class ThermalViolation(_Strict):
    """One element over the thermal limit."""

    element: str = Field(description="Element name as the tools give it, e.g. 'line.l115'.")
    loading_pct: float = Field(
        description="% of the normal rating from get_current_loading_percent_records: "
        "the highest value across the element's terminals and phases."
    )


class Snapshot(_Strict):
    """One solved state of the feeder (baseline, or with the charger)."""

    feeder_kw: float = Field(description="'P feeder (kW)' from get_results_summary_records.")
    feeder_kvar: float = Field(description="'Q feeder (kvar)'.")
    losses_kw: float = Field(description="'P losses (kW)'.")
    losses_kvar: float = Field(description="'Q losses (kvar)'.")
    v_max_pu: float = Field(description="'max voltage (pu)'. Value only, no location.")
    v_min_pu: float = Field(description="'min voltage (pu)'. Value only, no location.")
    charger_bus_v_pu: dict[str, float] = Field(
        description="LN voltage at the chosen bus (the form's bus) per node, e.g. {'1': 0.98, '2': 1.01, '3': 0.99}."
    )
    building_bus_v_pu: Optional[dict[str, float]] = Field(
        default=None, description="v0.4.0: LN voltage at the building bus per node. Empty in the baseline when the "
        "building bus is new, and in older results.")
    voltage_violations: list[VoltageViolation] = Field(
        description="EVERY node value outside the voltage limits at the assessed levels (service, primary, unknown; "
        "not a top N). Only the out-of-limit node values: the voltage tool lists every node of a violating bus. "
        "Empty list if none."
    )
    voltage_not_assessed: list[VoltageViolation] = Field(
        default_factory=list,
        description="Node values outside the voltage limits at 'not_assessed' buses (>= 100 kV line-to-line, outside "
        "a distribution study). Context only: left out of the comparison, its counts and the table.",
    )
    thermal_violations: list[ThermalViolation] = Field(
        description="EVERY element over the thermal limit (not a top N). Empty list if none."
    )
    regulator_taps: dict[str, float] = Field(
        description="Regulator transformer name -> 'tap' from get_transformers_records."
    )
    capacitor_states: dict[str, list[int]] = Field(
        description="Capacitor name -> 'states' from get_element_data (1 = step on)."
    )


class ViolationRow(_Strict):
    """One violation, compared between the baseline and the run with the charger."""

    element: str = Field(description="Voltage: '<bus>.<node>', e.g. '83.2'. Thermal: element, e.g. 'line.l115'.")
    kind: ViolationKind
    baseline_value: Optional[float] = Field(
        description="pu for voltage, % of normal rating for thermal. null if not a violation in the baseline."
    )
    with_charger_value: Optional[float] = Field(
        description="Same units. null if not a violation with the charger."
    )
    label: Label
    level: Optional[AssessedLevel] = Field(
        default=None,
        description="Voltage rows: the node's level. Null for thermal rows (and for results from before levels).",
    )

    @model_validator(mode="after")
    def _label_matches_values(self) -> "ViolationRow":
        b, c = self.baseline_value, self.with_charger_value
        if b is None and c is None:
            raise ValueError(f"{self.element}: baseline_value and with_charger_value cannot both be null")
        if self.label == "new" and not (b is None and c is not None):
            raise ValueError(f"{self.element}: 'new' needs baseline_value null and with_charger_value set")
        if self.label == "resolved" and not (b is not None and c is None):
            raise ValueError(f"{self.element}: 'resolved' needs baseline_value set and with_charger_value null")
        if self.label in ("made_worse", "unchanged"):
            if b is None or c is None:
                raise ValueError(f"{self.element}: '{self.label}' needs both values")
            worsening = {"undervoltage": b - c, "overvoltage": c - b, "thermal": c - b}[self.kind]
            threshold = THERMAL_WORSE_THRESHOLD_PCT if self.kind == "thermal" else VOLTAGE_WORSE_THRESHOLD_PU
            if self.label == "made_worse" and worsening <= threshold:
                raise ValueError(
                    f"{self.element}: labelled made_worse but got worse by {worsening:.4g} "
                    f"(needs > {threshold}); use 'unchanged'"
                )
            if self.label == "unchanged" and worsening > threshold:
                raise ValueError(
                    f"{self.element}: labelled unchanged but got worse by {worsening:.4g} "
                    f"(> {threshold}); use 'made_worse'"
                )
        return self


class LargestDropInput(_Strict):
    """What the LLM reports for the largest voltage drop. Code computes the difference."""

    node: str = Field(description="'<bus>.<node>' whose LN voltage fell the most (with_charger - baseline most negative).")
    baseline_pu: float = Field(description="Its value in the baseline LN voltage table.")
    with_charger_pu: float = Field(description="Its value in the with-charger LN voltage table.")


class VoltageChange(_Strict):
    node: str = Field(description="'<bus>.<node>'.")
    baseline_pu: float
    with_charger_pu: float
    delta_pu: float = Field(description="with_charger_pu - baseline_pu (negative = drop).")


class TapChange(_Strict):
    baseline: float
    with_charger: float


class Comparison(_Strict):
    delta_feeder_kw: float = Field(description="with_charger.feeder_kw - baseline.feeder_kw (should be close to the charger kW).")
    delta_feeder_kvar: float
    delta_losses_kw: float
    charger_bus_delta_v_pu: dict[str, float] = Field(description="Chosen bus, per node, with_charger - baseline.")
    building_bus_delta_v_pu: dict[str, float] = Field(
        default_factory=dict, description="Building bus, per node, with_charger - baseline. Empty when the building "
        "bus is new (it has no baseline value).")
    largest_voltage_drop: Optional[VoltageChange] = Field(
        default=None, description="Node with the most negative change across the feeder, from the two LN voltage tables."
    )
    tap_changes: dict[str, TapChange] = Field(default_factory=dict, description="Only regulators whose tap changed.")
    capacitor_changes: dict[str, str] = Field(
        default_factory=dict, description="Only capacitors whose state changed, e.g. {'c83': '[1] -> [0]'}."
    )
    violation_counts: dict[Label, dict[ViolationKind, int]] = Field(
        description="Total violations per label and kind over the assessed levels (all of them, not just the rows "
        "listed; 'not_assessed' nodes are not included), e.g. {'new': {'thermal': 7, 'overvoltage': 13}}. "
        "Omit zero entries."
    )
    violation_counts_by_level: dict[AssessedLevel, dict[Label, dict[ViolationKind, int]]] = Field(
        default_factory=dict,
        description="The voltage part of violation_counts split by level, e.g. "
        "{'primary': {'new': {'overvoltage': 13}}}. Summed over the levels it gives the voltage entries of "
        "violation_counts. Omit zero entries. Empty in results from before levels.",
    )
    violation_table: list[ViolationRow] = Field(
        description=f"For each label and kind (voltage rows: and level): the worst {WORST_N_PER_LABEL} "
        "(fewer if there are fewer)."
    )

    @model_validator(mode="after")
    def _table_matches_counts(self) -> "Comparison":
        by_level = self.violation_counts_by_level
        for label in ("new", "made_worse", "unchanged", "resolved"):
            for kind in ("undervoltage", "overvoltage", "thermal"):
                total = self.violation_counts.get(label, {}).get(kind, 0)
                rows = [r for r in self.violation_table if r.label == label and r.kind == kind]
                if kind == "thermal" or not by_level:
                    # thermal rows have no level; results from before levels have no by-level counts
                    groups = [(f"'{label}' {kind}", total, rows)]
                else:
                    per_level = {lv: by_level.get(lv, {}).get(label, {}).get(kind, 0) for lv in LEVELS_ASSESSED}
                    if sum(per_level.values()) != total:
                        raise ValueError(f"'{label}' {kind}: violation_counts says {total} but "
                                         f"violation_counts_by_level adds up to {sum(per_level.values())}")
                    if any(r.level is None for r in rows):
                        raise ValueError(f"'{label}' {kind}: every voltage row needs a level")
                    groups = [(f"'{label}' {kind} at level '{lv}'", n, [r for r in rows if r.level == lv])
                              for lv, n in per_level.items()]
                for where, group_total, group in groups:
                    listed = len(group)
                    if listed > WORST_N_PER_LABEL:
                        raise ValueError(f"{where}: list at most {WORST_N_PER_LABEL} rows, got {listed}")
                    if listed > group_total:
                        raise ValueError(f"{where}: {listed} rows listed but the counts say {group_total}")
                    if listed < min(group_total, WORST_N_PER_LABEL):
                        raise ValueError(
                            f"{where}: the counts say {group_total} but only {listed} rows listed "
                            f"(list min({group_total}, {WORST_N_PER_LABEL}))"
                        )
        return self


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


REQUIRED_OK_RUN_FACTS = (
    "bus_nodes", "bus_kv_base_ln", "charger_kv_ll", "charger_name", "baseline_max_iterations",
    "charger_max_iterations", "baseline_converged", "charger_converged", "charger_confirmed_in_model",
    "connection",
)
CONNECTION_FROM_VERSION = (0, 4, 0)  # results from earlier procedures have no connection plan, and still load


def _version(text: str) -> tuple:
    try:
        return tuple(int(x) for x in str(text).split(".")[:3])
    except ValueError:
        return CONNECTION_FROM_VERSION  # an unreadable version: hold it to the current rule


def required_ok_run_facts(procedure_version: str) -> tuple[str, ...]:
    """V5's required run facts for a result of this procedure version."""
    if _version(procedure_version) < CONNECTION_FROM_VERSION:
        return tuple(f for f in REQUIRED_OK_RUN_FACTS if f != "connection")
    return REQUIRED_OK_RUN_FACTS


def _snapshot_problems(name: str, s: Snapshot, lim: Optional[Limits]) -> list[str]:
    """V1, V2, V7, V8 for one snapshot. V8 needs the limits; it is skipped if they are unknown."""
    out = []
    # V1: signs
    if not s.feeder_kw > 0:
        out.append(f"V1 {name}.feeder_kw is {s.feeder_kw}; it must be > 0 (recheck the results summary)")
    if not s.losses_kw >= 0:
        out.append(f"V1 {name}.losses_kw is {s.losses_kw}; it must be >= 0 (recheck the results summary)")
    # V2: the chosen bus and the building bus lie within the feeder's own min/max
    for field, values in (("charger_bus_v_pu", s.charger_bus_v_pu), ("building_bus_v_pu", s.building_bus_v_pu or {})):
        for node, v in values.items():
            if not s.v_min_pu <= v <= s.v_max_pu:
                out.append(f"V2 {name}.{field}['{node}'] = {v} is outside this snapshot's "
                           f"v_min_pu {s.v_min_pu} .. v_max_pu {s.v_max_pu}; recheck both values")
    # V7: no duplicates (voltage_violations and voltage_not_assessed together)
    all_voltage = list(s.voltage_violations) + list(s.voltage_not_assessed)
    nodes = [v.node for v in all_voltage]
    dup_nodes = sorted({n for n in nodes if nodes.count(n) > 1})
    if dup_nodes:
        out.append(f"V7 {name}.voltage_violations / voltage_not_assessed list these nodes more than once: "
                   f"{dup_nodes}; list each node once")
    els = [t.element for t in s.thermal_violations]
    dup_els = sorted({e for e in els if els.count(e) > 1})
    if dup_els:
        out.append(f"V7 {name}.thermal_violations lists these elements more than once: {dup_els}; list each element once")
    # V8: every listed violation is really outside its limit (a value exactly at a limit is not a violation)
    if lim is not None:
        for v in all_voltage:  # V8 applies to both lists
            if v.kind == "undervoltage" and not v.value_pu < lim.v_min_pu:
                out.append(f"V8 {name}.voltage_violations: {v.node} undervoltage {v.value_pu} is not below "
                           f"v_min_pu {lim.v_min_pu}; remove it. The voltage tool lists every node of a violating "
                           "bus, so only the out-of-limit node values belong in the list")
            if v.kind == "overvoltage" and not v.value_pu > lim.v_max_pu:
                out.append(f"V8 {name}.voltage_violations: {v.node} overvoltage {v.value_pu} is not above "
                           f"v_max_pu {lim.v_max_pu}; remove it. The voltage tool lists every node of a violating "
                           "bus, so only the out-of-limit node values belong in the list")
        for t in s.thermal_violations:
            if not t.loading_pct > lim.thermal_limit_pct:
                out.append(f"V8 {name}.thermal_violations: {t.element} at {t.loading_pct}% is not over "
                           f"thermal_limit_pct {lim.thermal_limit_pct}; remove it")
    return out


class GridFacts(_Strict):
    """The facts of one study, built by code from the artifacts (agent3/extract.py). No verdict.

    Until v0.2.0 this was the LLM's submission (AgentSubmission); the content, field names
    and validators V1-V8 are unchanged, so the JSON shape of GridResult is unchanged."""

    status: Status
    failed_stage: Optional[FailedStage] = Field(default=None, description="Required when status is not 'ok'.")
    reason: Optional[str] = Field(default=None, description="One line. Required when status is not 'ok'.")
    run_facts: RunFacts
    baseline: Optional[Snapshot] = Field(default=None, description="Include whenever the baseline solved, even on failure.")
    with_charger: Optional[Snapshot] = None
    largest_voltage_drop: Optional[LargestDropInput] = Field(
        default=None,
        description="From the two LN voltage tables. If unavailable: null plus a value_unavailable caveat naming largest_voltage_drop.",
    )
    caveats: list[Caveat] = Field(default_factory=list)

    @model_validator(mode="after")
    def _status_consistency(self) -> "GridFacts":
        if self.status == "ok":
            missing = [n for n in ("baseline", "with_charger") if getattr(self, n) is None]
            if missing:
                raise ValueError(f"status 'ok' requires: {', '.join(missing)}")
            if self.failed_stage is not None:
                raise ValueError("status 'ok' must not have failed_stage")
        else:
            if self.failed_stage is None or not self.reason:
                raise ValueError(f"status '{self.status}' requires failed_stage and reason")
        if self.status == "charger_not_converged" and self.baseline is None:
            raise ValueError("charger_not_converged: include the baseline snapshot as a partial result")
        return self

    @model_validator(mode="after")
    def _internal_consistency(self, info: ValidationInfo) -> "GridFacts":
        """V1-V8: is the submission consistent with itself? All problems are reported at once.

        The study limits (for V8) come from the validation context ({"limits": Limits}), or, for a
        GridResult, from its own request. If neither is available, V8 is skipped.
        """
        lim = (info.context or {}).get("limits") if info is not None else None
        if isinstance(lim, dict):
            lim = Limits(**lim)
        if lim is None and getattr(self, "request", None) is not None:
            lim = self.request.limits

        problems: list[str] = []
        for name in ("baseline", "with_charger"):
            snap = getattr(self, name)
            if snap is not None:
                problems += _snapshot_problems(name, snap, lim)

        b, c = self.baseline, self.with_charger
        if b is not None and c is not None:
            # V3: adding a load must raise feeder power
            if not c.feeder_kw > b.feeder_kw:
                problems.append(f"V3 feeder power did not rise after adding the charger (baseline {b.feeder_kw} kW, "
                                f"with_charger {c.feeder_kw} kW): the two snapshots may be swapped; check which run each came from")
            # V4: losses rise, unless controls changed (then a losses_decreased caveat is required)
            if not c.losses_kw > b.losses_kw:
                controls_changed = b.regulator_taps != c.regulator_taps or b.capacitor_states != c.capacitor_states
                if not controls_changed:
                    problems.append(f"V4 losses fell or stayed the same with the charger (baseline {b.losses_kw} kW, "
                                    f"with_charger {c.losses_kw} kW) and no regulator tap or capacitor changed: "
                                    "recheck both values; a fall is almost certainly a recording error")
                elif not any(cv.code == "losses_decreased" for cv in self.caveats):
                    problems.append(f"V4 losses fell or stayed the same with the charger (baseline {b.losses_kw} kW, "
                                    f"with_charger {c.losses_kw} kW) while regulator taps or capacitors changed: "
                                    "add a losses_decreased caveat with both values and what changed")

        if self.status == "ok":
            # V5: required run facts
            missing = [f for f in required_ok_run_facts(self.run_facts.procedure_version)
                       if getattr(self.run_facts, f) is None]
            if missing:
                problems.append(f"V5 status 'ok' requires these run_facts: {', '.join(missing)}")
            # V6: a missing largest drop must be explained
            if self.largest_voltage_drop is None and not any(
                cv.code == "value_unavailable" and "largest_voltage_drop" in cv.detail for cv in self.caveats
            ):
                problems.append("V6 largest_voltage_drop is null: fill it from the two LN voltage tables, or add a "
                                "value_unavailable caveat whose detail names largest_voltage_drop and says why")

        if problems:
            raise ValueError("; ".join(problems))
        return self


class ArtifactRef(_Strict):
    """A file on disk that a result was built from (design decisions §3.7)."""

    path: str = Field(description="Relative to the run folder (runs/<run_id>/), e.g. 'agent3/artifacts/A008_solve_snapshot.json'.")
    kind: Literal["table", "figure", "json", "model"] = "json"
    description: str
    rows: Optional[int] = None


class GridResult(GridFacts):
    """What Agent 3 returns to the orchestrator. Any status other than 'ok' is the failure flag."""

    artifacts: list[ArtifactRef] = Field(
        default_factory=list,
        description="Set by the runner: the tool-result artifacts code built the facts from. Empty before v0.3.0.",
    )
    comparison: Optional[Comparison] = Field(
        default=None,
        description="Computed by the runner from the two snapshots (agent3/compare.py), never by the LLM. "
        "Present when status is 'ok', otherwise null.",
    )
    request: GridRequest = Field(description="Set by the runner, not the LLM.")
    tool_calls_used: int = Field(ge=0, description="Counted by the runner.")
    submission_attempts: int = Field(ge=0, description="Counted by the runner.")
    llm_model: str = Field(description="From configuration, e.g. 'anthropic:claude-sonnet-5-5'.")
    llm_call_failed: bool = Field(
        default=False,
        description="Set by the runner, never by the LLM: the LLM call itself failed (API, credits, network, "
        "rate limit). Only with status 'unexpected_error'. The orchestrator retries only these.",
    )

    @model_validator(mode="after")
    def _comparison_only_when_ok(self) -> "GridResult":
        if self.status == "ok" and self.comparison is None:
            raise ValueError("status 'ok' requires the comparison (computed by the runner)")
        if self.status != "ok" and self.comparison is not None:
            raise ValueError(f"status '{self.status}' must not carry a comparison")
        if self.llm_call_failed and self.status != "unexpected_error":
            raise ValueError(f"llm_call_failed is only set with status 'unexpected_error', not '{self.status}'")
        return self


# --------------------------------------------------------------------------
# What the LLM submits (v0.3.0): pointers to artifacts, plus 8 headline numbers
# --------------------------------------------------------------------------

_ID = "Artifact ID from a tool-result header, e.g. 'A015'."


class FeederPointers(_Strict):
    """The feeder look-ups (steps 1-2)."""

    model_summary: Optional[str] = Field(default=None, description="ID of get_model_summary_records.")
    buses: Optional[str] = Field(default=None, description="ID of get_buses_records.")
    regcontrols: Optional[str] = Field(default=None, description="ID of get_regcontrols_records.")
    pd_elements: Optional[str] = Field(default=None, description="ID of get_pd_elements_records.")


class Headline(_Strict):
    """Copied EXACTLY from the results summary this snapshot points to (every digit). Code checks them."""

    feeder_kw: float = Field(description="'P feeder (kW)'.")
    losses_kw: float = Field(description="'P losses (kW)'.")
    v_min_pu: float = Field(description="'min voltage (pu)'.")
    v_max_pu: float = Field(description="'max voltage (pu)'.")


class SnapshotPointers(_Strict):
    """One solved state: the solve and the readings taken after it, all from the same solve."""

    solve: str = Field(description="ID of the converged solve_snapshot that was kept.")
    summary: str = Field(description="ID of get_results_summary_records.")
    voltage_violations: str = Field(description="ID of get_violation_voltage_ln_nodes_records.")
    loading: str = Field(description="ID of get_current_loading_percent_records.")
    voltages: str = Field(description="ID of get_voltage_mag_ln_nodes_records.")
    transformers: str = Field(description="ID of get_transformers_records.")
    capacitors: list[str] = Field(description="IDs of get_element_data(capacitor), one per capacitor.")
    headline: Headline


class StationPointers(_Strict):
    """The station model (v0.4.0): read after compiling the station model."""

    model_summary: str = Field(description="ID of get_model_summary_records after compiling the station model.")
    buses: str = Field(description="ID of get_buses_records after compiling the station model.")
    loads: list[str] = Field(description="IDs of get_element_data(load, <name>), one per planned load, each taken "
                                         "after the last compile of the station model and the last edit.")


class LLMCaveat(_Strict):
    """A caveat only the LLM can know. Code adds the others itself."""

    code: LLMCaveatCode
    detail: str = Field(description="One factual sentence.")

    @field_validator("code", mode="before")
    @classmethod
    def _not_code_only(cls, v):
        if v in CODE_ONLY_CAVEATS:
            raise ValueError(f"'{v}' is added by code, not by you; to comment on it, use caveat_notes")
        return v


class CaveatNote(_Strict):
    code: CaveatCode = Field(description="Code of a code caveat shown in a tool-result header.")
    llm_note: str = Field(description="Your comment on it. It is kept as a comment, not a fact.")


class AgentSubmission(_Strict):
    """Arguments of the `submit_result` tool: pointers to artifacts. No numbers except the headlines."""

    status: SubmissionStatus
    failed_stage: Optional[SubmissionStage] = Field(default=None, description="Required when status is not 'ok'.")
    reason: Optional[str] = Field(default=None, description="One line. Required when status is not 'ok'.")
    feeder: Optional[FeederPointers] = Field(default=None, description="Required for 'ok' (all four IDs).")
    baseline: Optional[SnapshotPointers] = Field(default=None, description="Include whenever the baseline solved, even on failure.")
    with_charger: Optional[SnapshotPointers] = None
    station: Optional[StationPointers] = Field(default=None, description="Required for 'ok'.")
    recovery_actions: list[RecoveryAction] = Field(default_factory=list)
    caveats: list[LLMCaveat] = Field(default_factory=list)
    caveat_notes: list[CaveatNote] = Field(default_factory=list)

    @model_validator(mode="after")
    def _status_consistency(self) -> "AgentSubmission":
        if self.status == "ok":
            problems = []
            missing = [n for n in ("feeder", "baseline", "with_charger", "station") if getattr(self, n) is None]
            if missing:
                problems.append(f"status 'ok' requires: {', '.join(missing)}")
            if self.feeder is not None:
                gaps = [f"feeder.{n}" for n in ("model_summary", "buses", "regcontrols", "pd_elements")
                        if getattr(self.feeder, n) is None]
                if gaps:
                    problems.append(f"status 'ok' requires: {', '.join(gaps)}")
            if self.failed_stage is not None:
                problems.append("status 'ok' must not have failed_stage")
            if problems:
                raise ValueError("; ".join(problems))
        else:
            if self.failed_stage is None or not self.reason:
                raise ValueError(f"status '{self.status}' requires failed_stage and reason")
        if self.status == "charger_not_converged" and self.baseline is None:
            raise ValueError("charger_not_converged: include the baseline pointers as a partial result")
        return self
