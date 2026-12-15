"""The interpretation rubric's rules: one shared module (Agent 5 contract §3.3 and §4).

Pure functions, no I/O. Agent 5 evaluates them before its LLM is called; the Reviewer
(Agent 6) can import the same module later.

- Verdict rules (V-A1, V-A2, V-A3, V-A4, V-C2, V-C3) and confidence rules (C-1 .. C-5) only
  RULE OUT options. They combine; `bad` and `low` are never ruled out, so a choice always remains.
- Required statements (R-B2, R-B3, R-B4, R-B5, R-C1, R-C2, R-C6, R-TX, R-LIM): fixed template text supplied
  by code, plus the items each must cover. Since Agent 3 v0.4.0 the station connects through a transformer:
  R-LIM states how it was connected (connection_text), and R-TX the assumed specs of any transformer the
  study added (with their sources, from Agent 3's connection plan).

Several stations in sequence (stage 2, 2026-12-15): every function reads a study view (study_view.py), built from one
station's GridResult or from a SequenceResult. The rule logic is unchanged; on a sequence:
- V-A1 to V-A4 read the combined comparison (original vs final);
- V-C2 and C-5 fire if any step's Agent 4 set needs_review, C-2 if any step had warnings (naming the steps and the
  count for each); V-C3, C-1, C-3 and C-4 if any step's caveats include theirs (the caveat's steps are named);
- the required statements name the stations by step and bus (R-B2, R-B3, R-C1, R-C2, R-C6, R-TX, R-LIM), R-B4 says
  the verdict covers the listed stations in the order given, and R-SEQ is always required.
RelativeFacts gains `stations` and `step_table` on a sequence (left out of the JSON for one station).

The rules are about kinds of outcome, so they apply to any feeder. The values come in from
outside: limits from `grid_result.request.limits`, feeder facts from Agent 3's caveats, thresholds
from Agent 3's labels. Nothing feeder-specific is written here. No rounding: numbers are quoted
exactly as received.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from agent3.models import (
    LEVELS_ASSESSED, THERMAL_WORSE_THRESHOLD_PCT, VOLTAGE_WORSE_THRESHOLD_PU, AssessedLevel, Caveat,
    Comparison, ConnectionPlan, GridResult, Label, TapChange, ViolationKind, ViolationRow, VoltageChange,
    omit_when_empty,
)
from agent4.models import CheckResult
from station import StationProfile
from study_view import StudyStation, StudyView, and_list, as_view, from_grid, steps_text

Verdict = Literal["good", "marginal", "bad"]
Confidence = Literal["high", "limited", "low"]
VERDICTS: tuple[str, ...] = ("good", "marginal", "bad")
CONFIDENCE_LEVELS: tuple[str, ...] = ("high", "limited", "low")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", ser_json_inf_nan="constants")


class FiredRule(_Strict):
    """A verdict or confidence rule that applies to this case."""

    rule_id: str = Field(description="The ID from the rubric, e.g. 'V-A1' or 'C-1'.")
    rules_out: list[Literal["good", "marginal", "bad", "high", "limited", "low"]] = Field(
        description="The verdicts or confidence levels it removes.")
    reason: str = Field(description="One line, with the numbers, taken from the input.")
    values: dict[str, float] = Field(description="The values the rule used, exactly as received.")


class RequiredStatement(_Strict):
    """A statement that must be made, with code's wording and the items it must keep."""

    statement_id: str = Field(description="The ID from the rubric, e.g. 'R-LIM'.")
    template: str = Field(description="Code's wording. The LLM may adjust it.")
    must_cover: list[str] = Field(description="The items the statement must keep.")


class RuleEvaluation(_Strict):
    """Step 1 of Agent 5, built by code before the LLM is called."""

    fired_rules: list[FiredRule] = Field(description="Every verdict or confidence rule that applies.")
    allowed_verdicts: list[Verdict] = Field(description="What the LLM may choose. Always contains 'bad'.")
    allowed_confidence: list[Confidence] = Field(description="What the LLM may choose. Always contains 'low'.")
    required_statements: list[RequiredStatement]

    @model_validator(mode="after")
    def _invariants(self) -> "RuleEvaluation":
        if "bad" not in self.allowed_verdicts:
            raise ValueError("invariant broken: 'bad' must always be allowed")
        if "low" not in self.allowed_confidence:
            raise ValueError("invariant broken: 'low' confidence must always be allowed")
        return self


class StationFacts(_Strict):
    """A sequence (stage 2): one station's bus voltages, code-built from the sequence result."""

    step: int
    bus: str = Field(description="The station's bus (the chosen bus).")
    site_bus_delta_v_pu: dict[str, float] = Field(
        description="Per node: the station's bus with every station (final) minus before any station (original).")
    building_bus: Optional[str] = Field(default=None, description="The station's building bus.")
    building_bus_v_pu: dict[str, float] = Field(description="Its building bus, per node, with every station (final).")


class StepFacts(_Strict):
    """A sequence (stage 2): what one step's own comparison labelled (its baseline: the earlier stations), by kind."""

    step: int
    bus: str
    new: dict[ViolationKind, int]
    made_worse: dict[ViolationKind, int]
    resolved: dict[ViolationKind, int]


class RelativeFacts(_Strict):
    """Code-built changes from baseline to with-charger, supplied to the Interpreter and Reviewer. A sequence: from
    the original grid to the grid with every station (the combined comparison)."""

    violation_counts: dict[Label, dict[ViolationKind, int]] = Field(
        description="All assessed violation counts by change label and kind; reused from Agent 3's comparison."
    )
    violation_counts_by_level: dict[AssessedLevel, dict[Label, dict[ViolationKind, int]]] = Field(
        description="Assessed voltage violation counts by level, label and kind; reused from Agent 3's comparison."
    )
    worst_new_rows: dict[ViolationKind, ViolationRow] = Field(
        description="Worst available new row per kind, selected from the comparison table; includes before/after values."
    )
    worst_made_worse_rows: dict[ViolationKind, ViolationRow] = Field(
        description="Worst available made-worse row per kind, selected from the comparison table; includes before/after values."
    )
    charger_bus_delta_v_pu: dict[str, float] = Field(
        description="Per-node voltage changes at the chosen bus (the form's bus); reused from Agent 3's comparison."
    )
    building_bus_delta_v_pu: dict[str, float] = Field(
        default_factory=dict,
        description="Per-node voltage changes at the building bus, when it existed before the station; reused from "
                    "Agent 3's comparison. Empty when the study added the building bus."
    )
    largest_voltage_drop: Optional[VoltageChange] = Field(
        description="The largest voltage drop, including baseline and with-charger values; reused from the comparison."
    )
    tap_changes: dict[str, TapChange] = Field(description="Regulator tap changes; reused from the comparison.")
    capacitor_changes: dict[str, str] = Field(description="Capacitor state changes; reused from the comparison.")
    delta_feeder_kw: float = Field(description="Feeder kW change; reused from the comparison.")
    delta_feeder_kvar: float = Field(description="Feeder kvar change; reused from the comparison.")
    delta_losses_kw: float = Field(description="Losses kW change; reused from the comparison.")
    delta_losses_kvar: float = Field(description="Losses kvar change, computed from the two snapshots.")
    baseline_violation_counts: dict[ViolationKind, int] = Field(
        description="Baseline counts by kind, including assessed voltage and thermal violations."
    )
    baseline_violation_counts_by_level: dict[
        AssessedLevel, dict[Literal["undervoltage", "overvoltage"], int]
    ] = Field(description="Baseline assessed voltage violation counts by service, primary and unknown level.")
    stations: list[StationFacts] = Field(
        default_factory=list, description="A sequence only: each station's site-bus voltage change from original to "
                                          "final and its building-bus voltages in final (they replace "
                                          "charger_bus_delta_v_pu, which is empty). Left out of the JSON when empty.")
    step_table: list[StepFacts] = Field(
        default_factory=list, description="A sequence only: per step, its bus and its own new, made-worse and resolved "
                                          "counts by kind. Left out of the JSON when empty.")

    @model_serializer(mode="wrap")
    def _omit_sequence_fields(self, handler):
        return omit_when_empty(handler(self), ("stations", "step_table"))


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def caveats_with(source: Any, code: str) -> list[Caveat]:
    """The caveats with this code (`source`: a study view or a GridResult)."""
    return [c for c in as_view(source).caveats if c.code == code]


def caveat_text(v: StudyView, c: Caveat) -> str:
    """A caveat's detail; on a sequence, prefixed with where it comes from ('step 2: ...', 'original vs final: ...')."""
    if not v.is_sequence:
        return c.detail
    steps = getattr(c, "steps", [])
    return f"{steps_text(steps) if steps else 'original vs final'}: {c.detail}"


def _count(v: StudyView, label: str, kind: str) -> int:
    return v.comparison.violation_counts.get(label, {}).get(kind, 0)


def _worst(v: StudyView, label: str, kind: str) -> ViolationRow:
    """The worst listed row of one label and kind, by its with-charger value."""
    rows = [r for r in v.comparison.violation_table if r.label == label and r.kind == kind]
    pick = min if kind == "undervoltage" else max
    return pick(rows, key=lambda r: (r.with_charger_value, r.element))


def _limit(v: StudyView, kind: str) -> tuple[str, float, str]:
    lim = v.limits
    return {"overvoltage": ("v_max_pu", lim.v_max_pu, ">"),
            "undervoltage": ("v_min_pu", lim.v_min_pu, "<"),
            "thermal": ("thermal_limit_pct", lim.thermal_limit_pct, ">")}[kind]


def _unit(kind: str) -> str:
    return "%" if kind == "thermal" else " pu"


def _row_with_charger_value(row: ViolationRow) -> float:
    if row.with_charger_value is None:
        raise ValueError(f"{row.element}: a new or made-worse violation needs a with-charger value")
    return row.with_charger_value


def _worst_rows_by_kind(comparison: Comparison, label: Label) -> dict[ViolationKind, ViolationRow]:
    result: dict[ViolationKind, ViolationRow] = {}
    for kind in ("undervoltage", "overvoltage", "thermal"):
        rows = [r for r in comparison.violation_table if r.label == label and r.kind == kind]
        if rows:
            pick = min if kind == "undervoltage" else max
            result[kind] = pick(rows, key=lambda r: (_row_with_charger_value(r), r.element))
    return result


def build_relative_facts(source: Any) -> RelativeFacts:
    """Build relative facts from an ok GridResult (or a study view) without rounding or recomputing comparison values.
    A sequence adds `stations` and `step_table` (code-built from the sequence result).

    Not-assessed voltage nodes stay outside these counts and remain context in the source snapshots.
    """
    if isinstance(source, GridResult) and (source.status != "ok" or source.comparison is None
                                           or source.baseline is None or source.with_charger is None):
        raise ValueError("relative facts need an 'ok' GridResult with both snapshots and a comparison")
    v = as_view(source)
    if v.comparison is None or v.baseline is None or v.with_station is None:
        raise ValueError("relative facts need both snapshots and a comparison")

    baseline_counts: dict[ViolationKind, int] = {
        "undervoltage": 0, "overvoltage": 0, "thermal": 0,
    }
    baseline_by_level: dict[AssessedLevel, dict[Literal["undervoltage", "overvoltage"], int]] = {
        level: {"undervoltage": 0, "overvoltage": 0} for level in LEVELS_ASSESSED
    }
    for violation in v.baseline.voltage_violations:
        if violation.level not in baseline_by_level:
            continue
        baseline_counts[violation.kind] += 1
        baseline_by_level[violation.level][violation.kind] += 1
    baseline_counts["thermal"] = len(v.baseline.thermal_violations)

    c = v.comparison
    return RelativeFacts(
        violation_counts=c.violation_counts,
        violation_counts_by_level=c.violation_counts_by_level,
        worst_new_rows=_worst_rows_by_kind(c, "new"),
        worst_made_worse_rows=_worst_rows_by_kind(c, "made_worse"),
        charger_bus_delta_v_pu=c.charger_bus_delta_v_pu,
        building_bus_delta_v_pu=c.building_bus_delta_v_pu,
        largest_voltage_drop=c.largest_voltage_drop,
        tap_changes=c.tap_changes,
        capacitor_changes=c.capacitor_changes,
        delta_feeder_kw=c.delta_feeder_kw,
        delta_feeder_kvar=c.delta_feeder_kvar,
        delta_losses_kw=c.delta_losses_kw,
        delta_losses_kvar=v.with_station.losses_kvar - v.baseline.losses_kvar,
        baseline_violation_counts=baseline_counts,
        baseline_violation_counts_by_level=baseline_by_level,
        stations=[_station_facts(s) for s in v.stations] if v.is_sequence else [],
        step_table=[_step_facts(r) for r in v.step_table] if v.is_sequence else [],
    )


def _station_facts(s: StudyStation) -> StationFacts:
    before, after = s.site_bus_v_pu_original or {}, s.site_bus_v_pu_final or {}
    return StationFacts(step=s.step, bus=s.bus,
                        site_bus_delta_v_pu={n: after[n] - before[n] for n in after if n in before},
                        building_bus=s.building_bus, building_bus_v_pu=dict(s.building_bus_v_pu_final or {}))


def _step_facts(row) -> StepFacts:
    counts = row.violation_counts
    return StepFacts(step=row.step, bus=row.bus, new=dict(counts.get("new", {})),
                     made_worse=dict(counts.get("made_worse", {})), resolved=dict(counts.get("resolved", {})))


def _violation_rule(v: StudyView, rule_id: str, label: str, kinds: tuple[str, ...]) -> Optional[FiredRule]:
    """A rule that fires when any violation of these kinds carries this label."""
    parts, values = [], {}
    for kind in kinds:
        n = _count(v, label, kind)
        if not n:
            continue
        w = _worst(v, label, kind)
        limit_name, limit, sign = _limit(v, kind)
        u = _unit(kind)
        values[f"{label}_{kind}_count"] = n
        values[limit_name] = limit
        if label == "new":
            values[f"worst_{kind}_value"] = w.with_charger_value
            parts.append(f"{n} new {kind}(s); worst at {w.element}: {w.with_charger_value}{u} {sign} {limit}{u}")
        else:
            threshold = THERMAL_WORSE_THRESHOLD_PCT if kind == "thermal" else VOLTAGE_WORSE_THRESHOLD_PU
            values[f"worst_{kind}_baseline_value"] = w.baseline_value
            values[f"worst_{kind}_with_charger_value"] = w.with_charger_value
            values[f"{kind}_worse_threshold"] = threshold
            parts.append(f"{n} {kind}(s) made worse by more than {threshold}{' points' if kind == 'thermal' else ' pu'}; "
                         f"worst at {w.element}: {w.baseline_value}{u} -> {w.with_charger_value}{u}")
    if not parts:
        return None
    return FiredRule(rule_id=rule_id, rules_out=["good"], reason="; ".join(parts), values=values)


def _caveat_rule(v: StudyView, rule_id: str, code: str, rules_out: list[str]) -> Optional[FiredRule]:
    """On a sequence, a caveat from any step counts; the reason names its step(s)."""
    found = caveats_with(v, code)
    if not found:
        return None
    return FiredRule(rule_id=rule_id, rules_out=rules_out,
                     reason=f"{code} caveat: " + " | ".join(caveat_text(v, c) for c in found), values={})


def _implausible_items(cr: CheckResult) -> str:
    r = cr.llm_review
    if r is None:
        return ""
    items = [(a.question_id, a.reason) for a in r.answers if a.rating == "implausible"]
    if r.overall.rating == "implausible":
        items.append(("overall", r.overall.reason))
    return "; ".join(f"{q}: {reason}" for q, reason in items)


# --------------------------------------------------------------------------
# Verdict rules (§4.2): each rules out 'good'
# --------------------------------------------------------------------------


def rule_v_a1(v: StudyView) -> Optional[FiredRule]:
    """A new voltage violation (outside the request's limits)."""
    return _violation_rule(v, "V-A1", "new", ("overvoltage", "undervoltage"))


def rule_v_a2(v: StudyView) -> Optional[FiredRule]:
    """A voltage violation made worse by the charger (Agent 3's threshold: more than 0.001 pu)."""
    return _violation_rule(v, "V-A2", "made_worse", ("overvoltage", "undervoltage"))


def rule_v_a3(v: StudyView) -> Optional[FiredRule]:
    """A new thermal overload, only if the ratings are real (no placeholder_line_ratings caveat)."""
    if caveats_with(v, "placeholder_line_ratings"):
        return None
    return _violation_rule(v, "V-A3", "new", ("thermal",))


def rule_v_a4(v: StudyView) -> Optional[FiredRule]:
    """A thermal overload made worse (more than 1 percentage point), only if the ratings are real."""
    if caveats_with(v, "placeholder_line_ratings"):
        return None
    return _violation_rule(v, "V-A4", "made_worse", ("thermal",))


def _flagged_steps(v: StudyView) -> str:
    """A sequence: the steps whose Agent 4 set needs_review, e.g. 'step 2 (bus 67) and step 3 (bus 76)'."""
    return and_list([_step_name(v, c.step) for c in v.step_checks if c.needs_review])


def _step_name(v: StudyView, step: int) -> str:
    s = v.station_of_step(step)
    return s.name if s is not None else f"step {step}"


def _needs_review_rule(v: StudyView, rule_id: str, rules_out: list[str]) -> Optional[FiredRule]:
    if v.is_sequence:
        if not any(c.needs_review for c in v.step_checks):
            return None
        return FiredRule(rule_id=rule_id, rules_out=rules_out,
                         reason=f"the result checker flagged the numbers for review (needs_review) at "
                                f"{_flagged_steps(v)}", values={})
    cr = v.check_result
    if not cr.needs_review:
        return None
    detail = _implausible_items(cr)
    return FiredRule(rule_id=rule_id, rules_out=rules_out,
                     reason="the result checker flagged the numbers for review (needs_review)"
                            + (f": {detail}" if detail else ""), values={})


def rule_v_c2(v: StudyView) -> Optional[FiredRule]:
    """Agent 4 set needs_review (its LLM rated the numbers implausible); a sequence: at any step. Assumption, not
    sourced."""
    return _needs_review_rule(v, "V-C2", ["good"])


def rule_v_c3(v: StudyView) -> Optional[FiredRule]:
    """Agent 3's caveat controls_not_settled: the results may not be final. Assumption, not sourced."""
    return _caveat_rule(v, "V-C3", "controls_not_settled", ["good"])


# --------------------------------------------------------------------------
# Confidence rules (§4.3)
# --------------------------------------------------------------------------


def rule_c_1(v: StudyView) -> Optional[FiredRule]:
    return _caveat_rule(v, "C-1", "placeholder_line_ratings", ["high"])


def rule_c_2(v: StudyView) -> Optional[FiredRule]:
    if v.is_sequence:
        warned = [c for c in v.step_checks if c.warnings]
        if not warned:
            return None
        return FiredRule(rule_id="C-2", rules_out=["high"],
                         reason="; ".join(f"{_step_name(v, c.step)}: {len(c.warnings)} result-checker warning(s): "
                                          + ", ".join(w.check_id for w in c.warnings) for c in warned),
                         values={f"step_{c.step}_checker_warnings": len(c.warnings) for c in warned})
    cr = v.check_result
    if not cr.warnings:
        return None
    ids = ", ".join(w.check_id for w in cr.warnings)
    return FiredRule(rule_id="C-2", rules_out=["high"],
                     reason=f"{len(cr.warnings)} result-checker warning(s): {ids}",
                     values={"checker_warnings": len(cr.warnings)})


def rule_c_3(v: StudyView) -> Optional[FiredRule]:
    return _caveat_rule(v, "C-3", "value_unavailable", ["high"])


def rule_c_4(v: StudyView) -> Optional[FiredRule]:
    return _caveat_rule(v, "C-4", "controls_not_settled", ["high"])


def rule_c_5(v: StudyView) -> Optional[FiredRule]:
    return _needs_review_rule(v, "C-5", ["high", "limited"])


VERDICT_RULE_IDS = ("V-A1", "V-A2", "V-A3", "V-A4", "V-C2", "V-C3")
VIOLATION_RULE_IDS = ("V-A1", "V-A2", "V-A3", "V-A4")  # the ones a rule-assigned verdict may rest on
CONFIDENCE_RULE_IDS = ("C-1", "C-2", "C-3", "C-4", "C-5")


def fired_rules(v: StudyView) -> list[FiredRule]:
    found = [rule_v_a1(v), rule_v_a2(v), rule_v_a3(v), rule_v_a4(v), rule_v_c2(v), rule_v_c3(v),
             rule_c_1(v), rule_c_2(v), rule_c_3(v), rule_c_4(v), rule_c_5(v)]
    return [f for f in found if f is not None]


# --------------------------------------------------------------------------
# Required statements (§4.5)
# --------------------------------------------------------------------------


def required_statements(source: Any, cr: Optional[CheckResult] = None,
                        sp: Optional[StationProfile] = None) -> list[RequiredStatement]:
    """The required statements for a study view, or (as before stage 2) for a GridResult, CheckResult and profile."""
    v = source if isinstance(source, StudyView) else from_grid(source, cr, sp)
    return _sequence_statements(v) if v.is_sequence else _single_statements(v)


def _single_statements(v: StudyView) -> list[RequiredStatement]:
    cr, station = v.check_result, v.stations[0]
    sp = station.profile
    out: list[RequiredStatement] = []
    if sp.simultaneity == 1.0:
        out.append(RequiredStatement(
            statement_id="R-B2",
            template=(f"This verdict assumes the worst case: all {sp.ports} ports drawing their full "
                      f"{sp.kw_per_port} kW at the same time ({sp.total_kw} kW in total)."),
            must_cover=["the verdict assumes the worst case", "every port drawing full power at once"]))
    else:
        out.append(RequiredStatement(
            statement_id="R-B3",
            template=(f"This study assumes a simultaneity of {sp.simultaneity}: {sp.total_kw} kW of the "
                      f"{sp.ports} x {sp.kw_per_port} kW installed. The real peak could be higher if more ports "
                      "charge at the same time."),
            must_cover=["the assumed simultaneity below 1.0", "the real peak could be higher if more ports charge at once"]))
    out.append(RequiredStatement(
        statement_id="R-B4",
        template=(f"This verdict covers the requested station only ({sp.station_type}, {sp.total_kw} kW at bus "
                  f"{station.bus}). Other new loads or stations are not included."),
        must_cover=["the verdict covers the requested station only"]))
    baseline_voltage_counts = _baseline_voltage_counts(v)
    if baseline_voltage_counts:
        out.append(RequiredStatement(
            statement_id="R-B5",
            template=("Voltage violations existed before the charger: " + "; ".join(baseline_voltage_counts)
                      + ". This site did not cause them."),
            must_cover=["violations existed before the charger", "the counts", "this site did not cause them"]))
    if cr.warnings:  # each warning in plain words, without its check ID (2026-12-07)
        listed = "; ".join(w.message.rstrip().rstrip(".") for w in cr.warnings)
        out.append(RequiredStatement(
            statement_id="R-C1",
            template=f"The result checker raised {len(cr.warnings)} warning(s): {listed}.",
            must_cover=["each warning, in plain words"]))
    if cr.needs_review:
        out.append(RequiredStatement(
            statement_id="R-C2",
            template=("Important: the result checker flagged these numbers for review. Treat this verdict with "
                      "caution until they have been checked."),
            must_cover=["a prominent notice that the numbers were flagged for review"]))
    r_c6 = _r_c6(v)
    if r_c6 is not None:
        out.append(r_c6)
    plan = station.connection
    if plan is not None and plan.transformers:
        specs = "; ".join(_transformer_spec(t) for t in plan.transformers)
        out.append(RequiredStatement(
            statement_id="R-TX",
            template=(f"The station connects through a transformer added by the study, with assumed specs: {specs}. "
                      "A real site's transformer could differ."),
            must_cover=["the transformer was added by the study", "its assumed size, voltages, impedance and "
                        "connection", "the sources of those specs"]))
    if plan is None:  # results from before Agent 3 v0.4.0: one load on the chosen bus
        how = "The charger is modelled directly on the primary feeder with no service transformer"
        how_item = "no service transformer"
    else:
        how = connection_text(plan)
        how_item = "how the station was connected"
    out.append(RequiredStatement(
        statement_id="R-LIM",
        template=(f"This is a single snapshot study ({loading_condition(v)}) on a test "
                  f"feeder, not a real utility network. {how}, at an assumed power factor of "
                  f"{station.power_factor}. Distance to existing charging stations was not evaluated."),
        must_cover=["one snapshot at the stated load level", "a test feeder", how_item,
                    "the assumed power factor", "distance to existing stations not evaluated"]))
    return out


def _baseline_voltage_counts(v: StudyView) -> list[str]:
    relative = build_relative_facts(v)
    return [f"{level}: {count} {kind} violation(s)"
            for level, counts in relative.baseline_violation_counts_by_level.items()
            for kind, count in counts.items()
            if count]


def _r_c6(v: StudyView) -> Optional[RequiredStatement]:
    missing, fell = caveats_with(v, "value_unavailable"), caveats_with(v, "losses_decreased")
    if not (missing or fell):
        return None
    text, cover = [], []
    if missing:
        text.append("Not every value could be obtained: " + " | ".join(caveat_text(v, c) for c in missing))
        cover.append("what is missing")
    if fell:
        text.append("Losses fell with the charger: " + " | ".join(caveat_text(v, c) for c in fell))
        cover.append("why losses fell")
    return RequiredStatement(statement_id="R-C6", template=" ".join(text), must_cover=cover)


def _transformer_spec(t) -> str:
    return (f"{t.name}: {t.kva:g} kVA, {t.kv_hv_ll:g} kV to {t.kv_lv_ll:g} kV line-to-line, {t.xhl_pct:g}% impedance, "
            f"winding connection {t.connection} (sizes: {t.size_basis}; impedance: {t.impedance_basis})")


# --------------------------------------------------------------------------
# Required statements for several stations in sequence (stage 2)
# --------------------------------------------------------------------------

R_SEQ_TEMPLATE = ("The stations were added one at a time, in the order listed. What each step added depends on that "
                  "order; the comparison with the original grid covers all the stations together.")
R_SEQ_MUST_COVER = ["stations added one at a time in the listed order", "what each step added depends on the order",
                    "the comparison with the original grid covers all stations together"]


def _station_load(s: StudyStation) -> str:
    sp = s.profile
    return f"{s.name}: {sp.ports} x {sp.kw_per_port} kW ({sp.total_kw} kW in total)"


def _sequence_statements(v: StudyView) -> list[RequiredStatement]:
    out: list[RequiredStatement] = []
    full = [s for s in v.stations if s.profile.simultaneity == 1.0]
    partial = [s for s in v.stations if s.profile.simultaneity != 1.0]
    if full:
        who = "every station" if not partial else and_list([s.name for s in full])
        out.append(RequiredStatement(
            statement_id="R-B2",
            template=(f"This verdict assumes the worst case for {who}: every port drawing its full power at the same "
                      f"time ({'; '.join(_station_load(s) for s in full)})."),
            must_cover=["the verdict assumes the worst case", "every port drawing full power at once",
                        "the stations it applies to, by step and bus"]))
    if partial:
        each = "; ".join(f"{s.name}: a simultaneity of {s.profile.simultaneity}, {s.profile.total_kw} kW of the "
                         f"{s.profile.ports} x {s.profile.kw_per_port} kW installed" for s in partial)
        out.append(RequiredStatement(
            statement_id="R-B3",
            template=(f"This study assumes a simultaneity below 1.0 for {and_list([s.name for s in partial])} "
                      f"({each}). The real peak could be higher if more ports charge at the same time."),
            must_cover=["the assumed simultaneity below 1.0", "the real peak could be higher if more ports charge at once",
                        "the stations it applies to, by step and bus"]))
    out.append(RequiredStatement(
        statement_id="R-B4",
        template="The verdict covers the listed stations only, added in the order given.",
        must_cover=["the verdict covers the listed stations only", "added in the order given"]))
    baseline_voltage_counts = _baseline_voltage_counts(v)
    if baseline_voltage_counts:
        out.append(RequiredStatement(
            statement_id="R-B5",
            template=("Voltage violations existed before any station was added: " + "; ".join(baseline_voltage_counts)
                      + ". These stations did not cause them."),
            must_cover=["violations existed before the stations", "the counts", "these stations did not cause them"]))
    warned = [c for c in v.step_checks if c.warnings]
    if warned:
        sentences = [f"At {_step_name(v, c.step)}, the result checker raised {len(c.warnings)} warning(s): "
                     + "; ".join(w.message.rstrip().rstrip(".") for w in c.warnings) + "." for c in warned]
        out.append(RequiredStatement(
            statement_id="R-C1", template=" ".join(sentences),
            must_cover=["each warning, in plain words", "the step of each warning"]))
    if any(c.needs_review for c in v.step_checks):
        out.append(RequiredStatement(
            statement_id="R-C2",
            template=(f"Important: the result checker flagged the numbers of {_flagged_steps(v)} for review. Treat "
                      "this verdict with caution until they have been checked."),
            must_cover=["a prominent notice that the numbers were flagged for review", "the step(s) flagged"]))
    r_c6 = _r_c6(v)
    if r_c6 is not None:
        out.append(r_c6)
    added = [(s, t) for s in v.stations if s.connection is not None for t in s.connection.transformers]
    if added:
        sentences = " ".join(f"{s.name[:1].upper() + s.name[1:]}: {_transformer_spec(t)}." for s, t in added)
        out.append(RequiredStatement(
            statement_id="R-TX",
            template=(f"The stations connect through transformers added by the study, with assumed specs. {sentences} "
                      "A real site's transformer could differ."),
            must_cover=["each transformer was added by the study, with its step",
                        "each one's assumed size, voltages, impedance and connection", "the sources of those specs"]))
    hows = []
    for s in v.stations:
        how = (connection_text(s.connection) if s.connection is not None
               else "The charger is modelled directly on the primary feeder with no service transformer")
        hows.append(f"Step {s.step}: {how}.")
    factors = sorted({s.power_factor for s in v.stations})
    if len(factors) == 1:
        pf = f"Every station is modelled at an assumed power factor of {factors[0]}."
    else:
        pf = ("The stations are modelled at assumed power factors of "
              + "; ".join(f"{s.power_factor} ({s.name})" for s in v.stations) + ".")
    out.append(RequiredStatement(
        statement_id="R-LIM",
        template=(f"This is a single snapshot study ({loading_condition(v)}) on a test feeder, not a real utility "
                  f"network. {' '.join(hows)} {pf} Distance to existing charging stations was not evaluated."),
        must_cover=["one snapshot at the stated load level", "a test feeder", "how each station was connected, by step",
                    "the assumed power factor", "distance to existing stations not evaluated"]))
    out.append(RequiredStatement(statement_id="R-SEQ", template=R_SEQ_TEMPLATE, must_cover=list(R_SEQ_MUST_COVER)))
    return out


def connection_text(plan: ConnectionPlan) -> str:
    """How the station was connected, in one sentence without a final full stop (Agent 3's connection plan)."""
    level = "feeder" if plan.chosen_bus_level == "feeder" else "low-voltage"
    if plan.action == "direct":
        how = (f"The station is connected directly at bus {plan.chosen_bus}, a three-phase {level} bus, which is "
               "its building bus")
    elif plan.action == "existing_transformer":
        how = (f"The station is connected at bus {plan.chosen_bus} (a {level} bus) through the existing transformer "
               f"{plan.existing_transformer}, with its loads on building bus {plan.building_bus}")
    else:
        names = ", ".join(t.name for t in plan.transformers)
        how = (f"The station is connected at bus {plan.chosen_bus} (a {level} bus) through a new transformer added "
               f"by the study ({names}), with its loads on the new building bus {plan.building_bus}")
    if any(ld.pair for ld in plan.loads):
        how += (", as single-phase loads on the wire pairs "
                + ", ".join(f"{ld.pair} ({ld.kw:g} kW)" for ld in plan.loads))
    else:
        how += ", as one three-phase load"
    return how


def loading_condition(source: Any) -> str:
    """R-LIM's load level, from the request (D4). A missing level (older results, and a sequence: load levels can't
    be combined with one) means as modelled."""
    level = as_view(source).load_level
    if level is None or level == "as_modelled":
        return "one loading condition: the model's own load level"
    return f"one loading condition: the model's loads scaled by {level}"


# --------------------------------------------------------------------------
# All of step 1
# --------------------------------------------------------------------------


def evaluate_rules(source: Any, cr: Optional[CheckResult] = None,
                   sp: Optional[StationProfile] = None) -> RuleEvaluation:
    """Evaluate every rule for one case: a study view, or (as before stage 2) an 'ok' GridResult with its CheckResult
    and station profile."""
    if isinstance(source, StudyView):
        v = source
    else:
        if source.status != "ok" or source.comparison is None:
            raise ValueError(f"the rules need an 'ok' GridResult with a comparison; got status '{source.status}'")
        v = from_grid(source, cr, sp)
    if v.comparison is None:
        raise ValueError("the rules need a comparison")
    fired = fired_rules(v)
    out = {o for f in fired for o in f.rules_out}
    return RuleEvaluation(
        fired_rules=fired,
        allowed_verdicts=[x for x in VERDICTS if x not in out],
        allowed_confidence=[c for c in CONFIDENCE_LEVELS if c not in out],
        required_statements=required_statements(v),
    )


def ruled_out_by(evaluation: RuleEvaluation) -> dict[str, list[FiredRule]]:
    """For each ruled-out option, the rules that removed it."""
    out: dict[str, list[FiredRule]] = {}
    for f in evaluation.fired_rules:
        for o in f.rules_out:
            out.setdefault(o, []).append(f)
    return out
