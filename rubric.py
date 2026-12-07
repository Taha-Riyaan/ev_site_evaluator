"""The interpretation rubric's rules: one shared module (Agent 5 contract §3.3 and §4).

Pure functions, no I/O. Agent 5 evaluates them before its LLM is called; the Reviewer
(Agent 6) can import the same module later.

- Verdict rules (V-A1, V-A2, V-A3, V-A4, V-C2, V-C3) and confidence rules (C-1 .. C-5) only
  RULE OUT options. They combine; `bad` and `low` are never ruled out, so a choice always remains.
- Required statements (R-B2, R-B3, R-B4, R-B5, R-C1, R-C2, R-C6, R-TX, R-LIM): fixed template text supplied
  by code, plus the items each must cover. Since Agent 3 v0.4.0 the station connects through a transformer:
  R-LIM states how it was connected (connection_text), and R-TX the assumed specs of any transformer the
  study added (with their sources, from Agent 3's connection plan).

The rules are about kinds of outcome, so they apply to any feeder. The values come in from
outside: limits from `grid_result.request.limits`, feeder facts from Agent 3's caveats, thresholds
from Agent 3's labels. Nothing feeder-specific is written here. No rounding: numbers are quoted
exactly as received.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent3.models import (
    LEVELS_ASSESSED, THERMAL_WORSE_THRESHOLD_PCT, VOLTAGE_WORSE_THRESHOLD_PU, AssessedLevel, Caveat,
    Comparison, ConnectionPlan, GridResult, Label, TapChange, ViolationKind, ViolationRow, VoltageChange,
)
from agent4.models import CheckResult
from station import StationProfile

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


class RelativeFacts(_Strict):
    """Code-built changes from baseline to with-charger, supplied to the Interpreter and Reviewer."""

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


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def caveats_with(gr: GridResult, code: str) -> list[Caveat]:
    return [c for c in gr.caveats if c.code == code]


def _count(gr: GridResult, label: str, kind: str) -> int:
    return gr.comparison.violation_counts.get(label, {}).get(kind, 0)


def _worst(gr: GridResult, label: str, kind: str) -> ViolationRow:
    """The worst listed row of one label and kind, by its with-charger value."""
    rows = [r for r in gr.comparison.violation_table if r.label == label and r.kind == kind]
    pick = min if kind == "undervoltage" else max
    return pick(rows, key=lambda r: (r.with_charger_value, r.element))


def _limit(gr: GridResult, kind: str) -> tuple[str, float, str]:
    lim = gr.request.limits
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


def build_relative_facts(gr: GridResult) -> RelativeFacts:
    """Build relative facts from an ok GridResult without rounding or recomputing comparison values.

    Not-assessed voltage nodes stay outside these counts and remain context in the source snapshots.
    """
    if gr.status != "ok" or gr.comparison is None or gr.baseline is None or gr.with_charger is None:
        raise ValueError("relative facts need an 'ok' GridResult with both snapshots and a comparison")

    baseline_counts: dict[ViolationKind, int] = {
        "undervoltage": 0, "overvoltage": 0, "thermal": 0,
    }
    baseline_by_level: dict[AssessedLevel, dict[Literal["undervoltage", "overvoltage"], int]] = {
        level: {"undervoltage": 0, "overvoltage": 0} for level in LEVELS_ASSESSED
    }
    for violation in gr.baseline.voltage_violations:
        if violation.level not in baseline_by_level:
            continue
        baseline_counts[violation.kind] += 1
        baseline_by_level[violation.level][violation.kind] += 1
    baseline_counts["thermal"] = len(gr.baseline.thermal_violations)

    return RelativeFacts(
        violation_counts=gr.comparison.violation_counts,
        violation_counts_by_level=gr.comparison.violation_counts_by_level,
        worst_new_rows=_worst_rows_by_kind(gr.comparison, "new"),
        worst_made_worse_rows=_worst_rows_by_kind(gr.comparison, "made_worse"),
        charger_bus_delta_v_pu=gr.comparison.charger_bus_delta_v_pu,
        building_bus_delta_v_pu=gr.comparison.building_bus_delta_v_pu,
        largest_voltage_drop=gr.comparison.largest_voltage_drop,
        tap_changes=gr.comparison.tap_changes,
        capacitor_changes=gr.comparison.capacitor_changes,
        delta_feeder_kw=gr.comparison.delta_feeder_kw,
        delta_feeder_kvar=gr.comparison.delta_feeder_kvar,
        delta_losses_kw=gr.comparison.delta_losses_kw,
        delta_losses_kvar=gr.with_charger.losses_kvar - gr.baseline.losses_kvar,
        baseline_violation_counts=baseline_counts,
        baseline_violation_counts_by_level=baseline_by_level,
    )


def _violation_rule(gr: GridResult, rule_id: str, label: str, kinds: tuple[str, ...]) -> Optional[FiredRule]:
    """A rule that fires when any violation of these kinds carries this label."""
    parts, values = [], {}
    for kind in kinds:
        n = _count(gr, label, kind)
        if not n:
            continue
        w = _worst(gr, label, kind)
        limit_name, limit, sign = _limit(gr, kind)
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


def _caveat_rule(gr: GridResult, rule_id: str, code: str, rules_out: list[str]) -> Optional[FiredRule]:
    found = caveats_with(gr, code)
    if not found:
        return None
    return FiredRule(rule_id=rule_id, rules_out=rules_out,
                     reason=f"{code} caveat: " + " | ".join(c.detail for c in found), values={})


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


def rule_v_a1(gr: GridResult) -> Optional[FiredRule]:
    """A new voltage violation (outside the request's limits)."""
    return _violation_rule(gr, "V-A1", "new", ("overvoltage", "undervoltage"))


def rule_v_a2(gr: GridResult) -> Optional[FiredRule]:
    """A voltage violation made worse by the charger (Agent 3's threshold: more than 0.001 pu)."""
    return _violation_rule(gr, "V-A2", "made_worse", ("overvoltage", "undervoltage"))


def rule_v_a3(gr: GridResult) -> Optional[FiredRule]:
    """A new thermal overload, only if the ratings are real (no placeholder_line_ratings caveat)."""
    if caveats_with(gr, "placeholder_line_ratings"):
        return None
    return _violation_rule(gr, "V-A3", "new", ("thermal",))


def rule_v_a4(gr: GridResult) -> Optional[FiredRule]:
    """A thermal overload made worse (more than 1 percentage point), only if the ratings are real."""
    if caveats_with(gr, "placeholder_line_ratings"):
        return None
    return _violation_rule(gr, "V-A4", "made_worse", ("thermal",))


def rule_v_c2(cr: CheckResult) -> Optional[FiredRule]:
    """Agent 4 set needs_review (its LLM rated the numbers implausible). Assumption, not sourced."""
    if not cr.needs_review:
        return None
    detail = _implausible_items(cr)
    return FiredRule(rule_id="V-C2", rules_out=["good"],
                     reason="the result checker flagged the numbers for review (needs_review)"
                            + (f": {detail}" if detail else ""), values={})


def rule_v_c3(gr: GridResult) -> Optional[FiredRule]:
    """Agent 3's caveat controls_not_settled: the results may not be final. Assumption, not sourced."""
    return _caveat_rule(gr, "V-C3", "controls_not_settled", ["good"])


# --------------------------------------------------------------------------
# Confidence rules (§4.3)
# --------------------------------------------------------------------------


def rule_c_1(gr: GridResult) -> Optional[FiredRule]:
    return _caveat_rule(gr, "C-1", "placeholder_line_ratings", ["high"])


def rule_c_2(cr: CheckResult) -> Optional[FiredRule]:
    if not cr.warnings:
        return None
    ids = ", ".join(w.check_id for w in cr.warnings)
    return FiredRule(rule_id="C-2", rules_out=["high"],
                     reason=f"{len(cr.warnings)} result-checker warning(s): {ids}",
                     values={"checker_warnings": len(cr.warnings)})


def rule_c_3(gr: GridResult) -> Optional[FiredRule]:
    return _caveat_rule(gr, "C-3", "value_unavailable", ["high"])


def rule_c_4(gr: GridResult) -> Optional[FiredRule]:
    return _caveat_rule(gr, "C-4", "controls_not_settled", ["high"])


def rule_c_5(cr: CheckResult) -> Optional[FiredRule]:
    if not cr.needs_review:
        return None
    detail = _implausible_items(cr)
    return FiredRule(rule_id="C-5", rules_out=["high", "limited"],
                     reason="the result checker flagged the numbers for review (needs_review)"
                            + (f": {detail}" if detail else ""), values={})


VERDICT_RULE_IDS = ("V-A1", "V-A2", "V-A3", "V-A4", "V-C2", "V-C3")
VIOLATION_RULE_IDS = ("V-A1", "V-A2", "V-A3", "V-A4")  # the ones a rule-assigned verdict may rest on
CONFIDENCE_RULE_IDS = ("C-1", "C-2", "C-3", "C-4", "C-5")


def fired_rules(gr: GridResult, cr: CheckResult) -> list[FiredRule]:
    found = [rule_v_a1(gr), rule_v_a2(gr), rule_v_a3(gr), rule_v_a4(gr), rule_v_c2(cr), rule_v_c3(gr),
             rule_c_1(gr), rule_c_2(cr), rule_c_3(gr), rule_c_4(gr), rule_c_5(cr)]
    return [f for f in found if f is not None]


# --------------------------------------------------------------------------
# Required statements (§4.5)
# --------------------------------------------------------------------------


def required_statements(gr: GridResult, cr: CheckResult, sp: StationProfile) -> list[RequiredStatement]:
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
                  f"{gr.request.bus}). Other new loads or stations are not included."),
        must_cover=["the verdict covers the requested station only"]))
    relative = build_relative_facts(gr)
    baseline_voltage_counts = [
        f"{level}: {count} {kind} violation(s)"
        for level, counts in relative.baseline_violation_counts_by_level.items()
        for kind, count in counts.items()
        if count
    ]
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
    missing, fell = caveats_with(gr, "value_unavailable"), caveats_with(gr, "losses_decreased")
    if missing or fell:
        text, cover = [], []
        if missing:
            text.append("Not every value could be obtained: " + " | ".join(c.detail for c in missing))
            cover.append("what is missing")
        if fell:
            text.append("Losses fell with the charger: " + " | ".join(c.detail for c in fell))
            cover.append("why losses fell")
        out.append(RequiredStatement(statement_id="R-C6", template=" ".join(text), must_cover=cover))
    plan = gr.run_facts.connection
    if plan is not None and plan.transformers:
        specs = "; ".join(
            f"{t.name}: {t.kva:g} kVA, {t.kv_hv_ll:g} kV to {t.kv_lv_ll:g} kV line-to-line, {t.xhl_pct:g}% impedance, "
            f"winding connection {t.connection} (sizes: {t.size_basis}; impedance: {t.impedance_basis})"
            for t in plan.transformers)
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
        template=(f"This is a single snapshot study ({loading_condition(gr)}) on a test "
                  f"feeder, not a real utility network. {how}, at an assumed power factor of "
                  f"{gr.request.charger.power_factor}. Distance to existing charging stations was not evaluated."),
        must_cover=["one snapshot at the stated load level", "a test feeder", how_item,
                    "the assumed power factor", "distance to existing stations not evaluated"]))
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


def loading_condition(gr: GridResult) -> str:
    """R-LIM's load level, from the request (D4). A missing level (older results) means as modelled."""
    level = gr.request.load_level
    if level is None or level == "as_modelled":
        return "one loading condition: the model's own load level"
    return f"one loading condition: the model's loads scaled by {level}"


# --------------------------------------------------------------------------
# All of step 1
# --------------------------------------------------------------------------


def evaluate_rules(gr: GridResult, cr: CheckResult, sp: StationProfile) -> RuleEvaluation:
    """Evaluate every rule for one case. Needs an 'ok' GridResult (with its comparison)."""
    if gr.status != "ok" or gr.comparison is None:
        raise ValueError(f"the rules need an 'ok' GridResult with a comparison; got status '{gr.status}'")
    fired = fired_rules(gr, cr)
    out = {o for f in fired for o in f.rules_out}
    return RuleEvaluation(
        fired_rules=fired,
        allowed_verdicts=[v for v in VERDICTS if v not in out],
        allowed_confidence=[c for c in CONFIDENCE_LEVELS if c not in out],
        required_statements=required_statements(gr, cr, sp),
    )


def ruled_out_by(evaluation: RuleEvaluation) -> dict[str, list[FiredRule]]:
    """For each ruled-out option, the rules that removed it."""
    out: dict[str, list[FiredRule]] = {}
    for f in evaluation.fired_rules:
        for o in f.rules_out:
            out.setdefault(o, []).append(f)
    return out
