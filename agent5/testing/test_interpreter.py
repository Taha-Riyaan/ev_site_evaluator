"""Offline tests for Agent 5 (Interpreter) and the shared rubric. No API key, no LLM, no grid.

    python -m pytest agent5/testing -q

Fixtures: the frozen ok_600 / ok_2400 GridResults (fixtures/), and CheckResults from Agent 4's
runner with its scripted reviewer (all plausible). Rule cases are built with model_copy (no
validation) from those fixtures.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import ValidationError

from agent3.compare import build_comparison
from agent3.models import (
    Caveat, ChargerSpec, GridRequest, GridResult, RunFacts, ThermalViolation, ViolationRow, VoltageViolation,
)
from agent4.models import CheckRequest, CheckResult, CheckWarning
from agent4.runner import run_result_checker
from agent4.settings import load_settings as load_agent4_settings
from agent4.testing.standin import ScriptedReviewer
from agent5.checks import check_submission, input_elements, input_numbers
from agent5.models import InterpretationResult, InterpretationSubmission, InterpretRequest, submission_model
from agent5.runner import run_interpreter
from agent5.settings import load_settings
from agent5.testing.standin import ScriptedInterpreter
from fixtures import load_grid_result
from rubric import RuleEvaluation, build_relative_facts, evaluate_rules
from station import StationProfile

S = load_settings()
RUN_ID = "20261109T000000Z_test05"
PROFILES = {"ok_600": StationProfile(station_type="dc_fast", ports=4, kw_per_port=150.0),
            "ok_2400": StationProfile(station_type="dc_fast", ports=16, kw_per_port=150.0)}


@pytest.fixture(scope="module")
def check_results(tmp_path_factory) -> dict[str, CheckResult]:
    """Agent 4 run with its scripted reviewer (all plausible) on each fixture."""
    s4 = load_agent4_settings()
    root = tmp_path_factory.mktemp("agent4_runs")
    return {case: asyncio.run(run_result_checker(
        CheckRequest(run_id=RUN_ID, grid_result=load_grid_result(case), station_profile=PROFILES[case]),
        runs_root=root, settings=s4, llm=ScriptedReviewer())) for case in PROFILES}


def gr_of(case: str) -> GridResult:
    return load_grid_result(case)


def with_caveats(gr: GridResult, add=(), drop=()) -> GridResult:
    kept = [c for c in gr.caveats if c.code not in drop]
    return gr.model_copy(update={"caveats": kept + [Caveat(code=code, detail=detail) for code, detail in add]})


def with_violations(gr: GridResult, rows: list[ViolationRow]) -> GridResult:
    counts: dict = {}
    for r in rows:
        counts.setdefault(r.label, {}).setdefault(r.kind, 0)
        counts[r.label][r.kind] += 1
    return gr.model_copy(update={"comparison": gr.comparison.model_copy(
        update={"violation_counts": counts, "violation_table": rows})})


def with_preexisting_thermal_violation(gr: GridResult, *, resolved: bool = False) -> GridResult:
    baseline, with_charger = gr.baseline, gr.with_charger
    assert baseline is not None and with_charger is not None and gr.comparison is not None
    row = ThermalViolation(element="line.l999", loading_pct=110.0)
    baseline = baseline.model_copy(update={"thermal_violations": [*baseline.thermal_violations, row]})
    if not resolved:
        with_charger = with_charger.model_copy(update={"thermal_violations": [*with_charger.thermal_violations, row]})
    comparison = build_comparison(baseline, with_charger, gr.largest_voltage_drop, gr.request.limits)
    return gr.model_copy(update={"baseline": baseline, "with_charger": with_charger, "comparison": comparison})


def ids(ev: RuleEvaluation) -> list[str]:
    return [f.rule_id for f in ev.fired_rules]


def statement_ids(ev: RuleEvaluation) -> list[str]:
    return [s.statement_id for s in ev.required_statements]


def worst_new_undervoltage(gr: GridResult) -> ViolationRow:
    return min((r for r in gr.comparison.violation_table if r.label == "new" and r.kind == "undervoltage"),
               key=lambda r: r.with_charger_value)


# ---------------------------------------------------------------- the worked examples (§10)


def test_worked_example_600(check_results):
    ev = evaluate_rules(gr_of("ok_600"), check_results["ok_600"], PROFILES["ok_600"])
    assert ids(ev) == ["C-1"]
    assert ev.allowed_verdicts == ["good", "marginal", "bad"] and ev.allowed_confidence == ["limited", "low"]
    assert statement_ids(ev) == ["R-B2", "R-B4", "R-TX", "R-LIM"]


def test_worked_example_2400(check_results):
    """2,400 kW DC fast: the new 480 V building bus's node 1 falls below 0.95 (service level): V-A1."""
    gr = gr_of("ok_2400")
    ev = evaluate_rules(gr, check_results["ok_2400"], PROFILES["ok_2400"])
    assert ids(ev) == ["V-A1", "C-1"]
    assert ev.allowed_verdicts == ["marginal", "bad"] and ev.allowed_confidence == ["limited", "low"]
    va1 = ev.fired_rules[0]
    w = worst_new_undervoltage(gr)
    assert va1.values == {"new_undervoltage_count": 1, "v_min_pu": 0.95, "worst_undervoltage_value": w.with_charger_value}
    assert w.element == "ev_bldg_60.1" and w.level == "service"
    assert w.with_charger_value == gr.with_charger.v_min_pu == 0.9491399551275245  # exact
    assert "1 new undervoltage(s); worst at ev_bldg_60.1: 0.9491399551275245 pu < 0.95 pu" in va1.reason


def test_relative_facts_reuse_comparison_and_compute_missing_losses_kvar():
    gr600 = gr_of("ok_600")
    facts600 = build_relative_facts(gr600)
    assert facts600.delta_losses_kw == gr600.comparison.delta_losses_kw == 37.69056514391215
    assert facts600.delta_losses_kvar == gr600.with_charger.losses_kvar - gr600.baseline.losses_kvar
    assert facts600.baseline_violation_counts["thermal"] == 5
    assert facts600.violation_counts["new"]["thermal"] == 3
    assert facts600.charger_bus_delta_v_pu == gr600.comparison.charger_bus_delta_v_pu
    assert facts600.building_bus_delta_v_pu == gr600.comparison.building_bus_delta_v_pu == {}   # the building bus is new
    assert facts600.largest_voltage_drop == gr600.comparison.largest_voltage_drop
    assert facts600.tap_changes == gr600.comparison.tap_changes
    assert facts600.capacitor_changes == gr600.comparison.capacitor_changes

    gr2400 = gr_of("ok_2400")
    facts2400 = build_relative_facts(gr2400)
    assert facts2400.violation_counts["new"]["undervoltage"] == 1
    assert facts2400.violation_counts_by_level["service"]["new"]["undervoltage"] == 1
    assert facts2400.worst_new_rows["undervoltage"].element == "ev_bldg_60.1"
    assert facts2400.worst_new_rows["undervoltage"].baseline_value is None
    assert facts2400.worst_new_rows["undervoltage"].with_charger_value == 0.9491399551275245
    worst_worse_thermal = facts2400.worst_made_worse_rows["thermal"]
    assert worst_worse_thermal.element == "line.l115"
    assert worst_worse_thermal.baseline_value == 157.8598929480138
    assert worst_worse_thermal.with_charger_value == 246.1170397243681
    assert facts2400.tap_changes == gr2400.comparison.tap_changes
    assert facts2400.delta_feeder_kw == gr2400.comparison.delta_feeder_kw
    assert facts2400.delta_feeder_kvar == gr2400.comparison.delta_feeder_kvar


def test_relative_facts_keep_heavy_baseline_violations_as_unchanged():
    gr = gr_of("ok_600")
    baseline, with_charger = gr.baseline, gr.with_charger
    assert baseline is not None and with_charger is not None
    with_charger = with_charger.model_copy(update={
        "thermal_violations": [v.model_copy(update={"loading_pct": v.loading_pct + 0.25})
                              for v in baseline.thermal_violations],
        "voltage_violations": list(baseline.voltage_violations),
    })
    comparison = build_comparison(baseline, with_charger, gr.largest_voltage_drop, gr.request.limits)
    heavy_baseline = gr.model_copy(update={"with_charger": with_charger, "comparison": comparison})
    facts = build_relative_facts(heavy_baseline)
    assert facts.baseline_violation_counts["thermal"] == 5
    assert facts.violation_counts["unchanged"]["thermal"] == 5
    assert "thermal" not in facts.violation_counts.get("new", {})
    assert "thermal" not in facts.violation_counts.get("made_worse", {})


# ---------------------------------------------------------------- one firing and one non-firing case per rule


def _cases(cr: CheckResult):
    """rule_id -> (firing (gr, cr), non-firing (gr, cr))."""
    g6, g3 = gr_of("ok_600"), gr_of("ok_2400")
    under_new = ViolationRow(element="83.1", kind="undervoltage", baseline_value=None, with_charger_value=0.94, label="new")
    over_worse = ViolationRow(element="83.1", kind="overvoltage", baseline_value=1.051, with_charger_value=1.06,
                              label="made_worse")
    over_same = ViolationRow(element="83.1", kind="overvoltage", baseline_value=1.051, with_charger_value=1.0515,
                             label="unchanged")
    real = dict(drop=["placeholder_line_ratings"])
    review = cr.model_copy(update={"needs_review": True})
    warned = cr.model_copy(update={"warnings": [CheckWarning(source="code", check_id="C04", message="x")],
                                   "outcome": "proceed_with_warnings"})
    return {
        "V-A1": ((g3, cr), (g6, cr)),
        "V-A1_under": ((with_violations(g6, [under_new]), cr), (g6, cr)),
        "V-A2": ((with_violations(g6, [over_worse]), cr), (with_violations(g6, [over_same]), cr)),
        "V-A3": ((with_caveats(g3, **real), cr), (g3, cr)),          # 7 new thermal (incl. reg1a); not with placeholders
        "V-A4": ((with_caveats(g6, **real), cr), (g6, cr)),          # 5 made worse thermal
        "V-C2": ((g6, review), (g6, cr)),
        "V-C3": ((with_caveats(g6, add=[("controls_not_settled", "hit the control iteration limit")]), cr), (g6, cr)),
        "C-1": ((g6, cr), (with_caveats(g6, **real), cr)),
        "C-2": ((g6, warned), (g6, cr)),
        "C-3": ((with_caveats(g6, add=[("value_unavailable", "largest_voltage_drop: table unreadable")]), cr), (g6, cr)),
        "C-4": ((with_caveats(g6, add=[("controls_not_settled", "hit the control iteration limit")]), cr), (g6, cr)),
        "C-5": ((g6, review), (g6, cr)),
    }


RULES = ["V-A1", "V-A1_under", "V-A2", "V-A3", "V-A4", "V-C2", "V-C3", "C-1", "C-2", "C-3", "C-4", "C-5"]


@pytest.mark.parametrize("rule", RULES)
def test_rule_fires_and_does_not_fire(rule, check_results):
    (g_on, c_on), (g_off, c_off) = _cases(check_results["ok_600"])[rule]
    rule_id = rule.split("_")[0]
    assert rule_id in ids(evaluate_rules(g_on, c_on, PROFILES["ok_600"]))
    assert rule_id not in ids(evaluate_rules(g_off, c_off, PROFILES["ok_600"]))


def test_verdict_rules_rule_out_good_only(check_results):
    cr = check_results["ok_600"].model_copy(update={"needs_review": True})
    gr = with_caveats(gr_of("ok_2400"), add=[("controls_not_settled", "x")], drop=["placeholder_line_ratings"])
    ev = evaluate_rules(gr, cr, PROFILES["ok_2400"])
    for f in ev.fired_rules:
        assert f.rules_out == (["high", "limited"] if f.rule_id == "C-5" else ["good"] if f.rule_id.startswith("V-")
                               else ["high"])
        assert f.reason


def test_va2_reason_quotes_both_values(check_results):
    row = ViolationRow(element="83.1", kind="overvoltage", baseline_value=1.051, with_charger_value=1.06, label="made_worse")
    ev = evaluate_rules(with_violations(gr_of("ok_600"), [row]), check_results["ok_600"], PROFILES["ok_600"])
    va2 = next(f for f in ev.fired_rules if f.rule_id == "V-A2")
    assert "worst at 83.1: 1.051 pu -> 1.06 pu" in va2.reason and va2.values["overvoltage_worse_threshold"] == 0.001


# ---------------------------------------------------------------- invariants


def test_invariants_hold_when_every_rule_fires(check_results):
    cr = check_results["ok_600"].model_copy(update={
        "needs_review": True, "outcome": "proceed_with_warnings",
        "warnings": [CheckWarning(source="llm", check_id="Q1", message="implausible: x")]})
    gr = with_caveats(gr_of("ok_2400"), add=[("controls_not_settled", "x"), ("value_unavailable", "x")])
    ev = evaluate_rules(gr, cr, PROFILES["ok_2400"])
    assert ev.allowed_verdicts == ["marginal", "bad"] and ev.allowed_confidence == ["low"]


def test_rule_evaluation_rejects_a_broken_invariant():
    with pytest.raises(ValidationError, match="'bad' must always be allowed"):
        RuleEvaluation(fired_rules=[], allowed_verdicts=["good"], allowed_confidence=["low"], required_statements=[])
    with pytest.raises(ValidationError, match="'low' confidence"):
        RuleEvaluation(fired_rules=[], allowed_verdicts=["bad"], allowed_confidence=["high"], required_statements=[])


# ---------------------------------------------------------------- required statements


def test_statements_partial_simultaneity(check_results):
    sp = StationProfile(station_type="dc_fast", ports=8, kw_per_port=150.0, simultaneity=0.5)
    ev = evaluate_rules(gr_of("ok_600"), check_results["ok_600"], sp)
    assert statement_ids(ev) == ["R-B3", "R-B4", "R-TX", "R-LIM"]
    assert "simultaneity of 0.5" in ev.required_statements[0].template


def test_statement_for_preexisting_assessed_voltage_violations(check_results):
    gr = gr_of("ok_600")
    baseline = gr.baseline.model_copy(update={
        "voltage_violations": [VoltageViolation(node="83.1", kind="overvoltage", value_pu=1.06, level="primary")]
    })
    gr = gr.model_copy(update={"baseline": baseline})
    ev = evaluate_rules(gr, check_results["ok_600"], PROFILES["ok_600"])
    r_b5 = next(s for s in ev.required_statements if s.statement_id == "R-B5")
    assert "primary: 1 overvoltage violation(s)" in r_b5.template
    assert "This site did not cause them." in r_b5.template
    assert r_b5.must_cover == ["violations existed before the charger", "the counts", "this site did not cause them"]


def test_statements_with_warnings_review_and_missing_values(check_results):
    cr = check_results["ok_600"].model_copy(update={
        "needs_review": True, "outcome": "proceed_with_warnings",
        "warnings": [CheckWarning(source="code", check_id="C10", message="rose"),
                     CheckWarning(source="llm", check_id="Q2", message="unsure: x.")]})
    gr = with_caveats(gr_of("ok_600"), add=[("value_unavailable", "largest_voltage_drop: unreadable"),
                                            ("losses_decreased", "losses 96.0 -> 95.0 kW; reg1a tapped")])
    ev = evaluate_rules(gr, cr, PROFILES["ok_600"])
    assert statement_ids(ev) == ["R-B2", "R-B4", "R-C1", "R-C2", "R-C6", "R-TX", "R-LIM"]
    st = {s.statement_id: s for s in ev.required_statements}
    assert st["R-C1"].must_cover == ["each warning, in plain words"]
    assert st["R-C1"].template == "The result checker raised 2 warning(s): rose; unsure: x."
    assert "C10" not in st["R-C1"].template and "Q2" not in st["R-C1"].template
    assert st["R-C6"].must_cover == ["what is missing", "why losses fell"]
    assert "reg1a tapped" in st["R-C6"].template


def test_r_lim_template(check_results):
    ev = evaluate_rules(gr_of("ok_600"), check_results["ok_600"], PROFILES["ok_600"])
    lim = ev.required_statements[-1]
    assert lim.must_cover == ["one snapshot at the stated load level", "a test feeder", "how the station was connected",
                              "the assumed power factor", "distance to existing stations not evaluated"]
    assert ("The station is connected at bus 60 (a feeder bus) through a new transformer added by the study "
            "(ev_tx_60), with its loads on the new building bus ev_bldg_60, as one three-phase load, at an assumed "
            "power factor of 1.0.") in lim.template
    assert "no service transformer" not in lim.template
    assert "(one loading condition: the model's own load level)" in lim.template
    assert "peak load" not in lim.template


def test_r_lim_for_a_result_from_before_the_connection_plan(check_results):
    """A GridResult from before Agent 3 v0.4.0 has no connection: R-LIM keeps the old wording, and no R-TX."""
    gr = gr_of("ok_600")
    gr = gr.model_copy(update={"run_facts": gr.run_facts.model_copy(update={"connection": None})})
    ev = evaluate_rules(gr, check_results["ok_600"], PROFILES["ok_600"])
    lim = ev.required_statements[-1]
    assert "no service transformer" in lim.must_cover and "with no service transformer" in lim.template
    assert "R-TX" not in statement_ids(ev)


def test_r_tx_names_the_assumed_specs_and_their_sources(check_results):
    ev = evaluate_rules(gr_of("ok_600"), check_results["ok_600"], PROFILES["ok_600"])
    tx = next(s for s in ev.required_statements if s.statement_id == "R-TX")
    assert "added by the study" in tx.template and "ev_tx_60: 750 kVA, 4.16 kV to 0.48 kV line-to-line" in tx.template
    assert "5.75% impedance" in tx.template and "winding connection OpenDSS default" in tx.template
    assert "EO-6229" in tx.template and "EO-5015" in tx.template
    assert tx.must_cover == ["the transformer was added by the study", "its assumed size, voltages, impedance and "
                             "connection", "the sources of those specs"]


def test_r_lim_names_level2_wire_pairs(check_results):
    """Business Level 2 through a new transformer: R-LIM lists the wire pairs and their kW."""
    from agent3.models import ConnectionPlan
    gr = gr_of("ok_600")
    plan = gr.run_facts.connection.model_dump()
    plan["loads"] = [dict(name=f"ev_charger_60_{s}", bus1=f"ev_bldg_60.{n}", phases=1, kv=0.208, kw=kw, pair=pair,
                          ports=ports)
                     for s, n, kw, pair, ports in (("ab", "1.2", 14.0, "A-B", 2), ("bc", "2.3", 14.0, "B-C", 2),
                                                   ("ca", "3.1", 7.0, "C-A", 1))]
    gr = gr.model_copy(update={"run_facts": gr.run_facts.model_copy(
        update={"connection": ConnectionPlan.model_validate(plan)})})
    lim = evaluate_rules(gr, check_results["ok_600"], PROFILES["ok_600"]).required_statements[-1]
    assert "as single-phase loads on the wire pairs A-B (14 kW), B-C (14 kW), C-A (7 kW)" in lim.template


@pytest.mark.parametrize("level,text", [
    ("as_modelled", "(one loading condition: the model's own load level)"),
    ("0.4", "(one loading condition: the model's loads scaled by 0.4)"),
])
def test_r_lim_names_the_load_level(check_results, level, text):
    gr = gr_of("ok_600")
    gr = gr.model_copy(update={"request": gr.request.model_copy(update={"load_level": level})})
    lim = evaluate_rules(gr, check_results["ok_600"], PROFILES["ok_600"]).required_statements[-1]
    assert lim.statement_id == "R-LIM" and text in lim.template


# ---------------------------------------------------------------- submissions used below


def statements(ev: RuleEvaluation) -> list[dict]:
    return [{"statement_id": s.statement_id, "text": s.template} for s in ev.required_statements]


def valid_600(ev: RuleEvaluation) -> dict:
    gr = gr_of("ok_600")
    return {
        "verdict": "good", "confidence": "limited",
        "summary": "Voltage stays within limits with the charger; the thermal results can't be trusted because "
                   "the line ratings are placeholders.",
        "relative_summary": "No new voltage violations appear; the charger increases feeder load and losses.",
        "points": [
            {"kind": "reason", "section": "overall", "text": "Voltage stays between 0.9678 and 1.0497 pu with the charger.",
             "values": [{"name": "v_min_pu", "value": gr.with_charger.v_min_pu}, {"name": "v_max_pu", "value": gr.with_charger.v_max_pu}],
             "in_summary": True, "factor_id": "F-A8"},
            {"kind": "caveat", "section": "overall", "text": "Thermal overloads appear on placeholder ratings.", "in_summary": True,
             "factor_id": "C-1"},
            {"kind": "context", "section": "relative", "text": "Losses rose.", "values": [{"name": "delta_losses_kw", "value": gr.comparison.delta_losses_kw}],
             "in_summary": False, "factor_id": "F-A11"},
        ],
        "limiting_factor": None,
        "required_statements": statements(ev),
    }


def valid_2400(ev: RuleEvaluation) -> dict:
    gr = gr_of("ok_2400")
    w = worst_new_undervoltage(gr)
    return {
        "verdict": "bad", "confidence": "limited",
        "summary": "With the station, its new building bus has 1 service-level undervoltage.",
        "relative_summary": "The station creates 1 new service-level undervoltage at its building bus, which drives "
                            "the bad verdict.",
        "points": [{"kind": "reason", "section": "relative", "text": "1 new service undervoltage.", "in_summary": True,
                    "factor_id": "V-A1",
                    "values": [{"name": "new undervoltages", "value": 1}, {"name": "worst", "value": w.with_charger_value}]}],
        "limiting_factor": {"element": w.element, "kind": "undervoltage", "value": w.with_charger_value,
                            "description": "Lowest new undervoltage."},
        "required_statements": statements(ev),
    }


def request_for(case: str, check_results, **kw) -> InterpretRequest:
    return InterpretRequest(run_id=RUN_ID, grid_result=gr_of(case), check_result=check_results[case],
                            station_profile=PROFILES[case], **kw)


def interpret(request: InterpretRequest, llm, tmp_path, **kw) -> InterpretationResult:
    return asyncio.run(run_interpreter(request, runs_root=tmp_path, settings=S, llm=llm, **kw))


# ---------------------------------------------------------------- the code checks (§8), each rejected and accepted


@pytest.fixture
def ctx(check_results):
    req = request_for("ok_2400", check_results)
    ev = evaluate_rules(req.grid_result, req.check_result, req.station_profile)
    return req, ev


def _problems(sub: dict, ctx) -> list[str]:
    req, ev = ctx
    return check_submission(InterpretationSubmission.model_validate(sub), ev, req)


def test_valid_submission_passes_every_check(ctx):
    req, ev = ctx
    submission = valid_2400(ev)
    assert submission["limiting_factor"]["element"] == "ev_bldg_60.1"
    assert submission["limiting_factor"]["value"] == 0.9491399551275245
    assert _problems(submission, ctx) == []


@pytest.mark.parametrize("check,breaks", [
    ("1", lambda s: {**s, "verdict": "good"}),
    ("1", lambda s: {**s, "confidence": "high"}),
    ("2", lambda s: {**s, "limiting_factor": None}),
    ("3", lambda s: {**s, "limiting_factor": {**s["limiting_factor"], "element": "EV_BLDG_60.1"}}),  # case matters
    ("4", lambda s: {**s, "points": [{**s["points"][0], "values": [{"name": "worst", "value": 0.9491}]}]}),        # rounded
    ("4", lambda s: {**s, "limiting_factor": {**s["limiting_factor"], "value": 0.9123}}),
    ("5", lambda s: {**s, "required_statements": s["required_statements"][:-1]}),
    ("5", lambda s: {**s, "required_statements": [{**x, "text": " "} for x in s["required_statements"]]}),
    ("6", lambda s: {**s, "points": []}),
    ("6", lambda s: {**s, "summary": ""}),
    ("8", lambda s: {**s, "relative_summary": ""}),
    ("9", lambda s: {**s, "points": [{**p, "section": "overall"} for p in s["points"]]}),
])
def test_check_rejects(check, breaks, ctx):
    problems = _problems(breaks(valid_2400(ctx[1])), ctx)
    assert any(p.startswith(check + " ") for p in problems), problems


def test_check_1_names_the_rule(ctx):
    [p] = _problems({**valid_2400(ctx[1]), "verdict": "good"}, ctx)
    assert "V-A1" in p and "Choose one of marginal, bad" in p


def test_check_3_accepts_known_elements_and_check_10_limits_bad_factors(ctx):
    req, ev = ctx
    gr = req.grid_result
    known = input_elements(gr)
    assert {"60.1", "60.2", "60.3", "reg1a", "c83", gr.comparison.largest_voltage_drop.node, "line.l116",
            "ev_bldg_60.1", "ev_bldg_60.2", "ev_bldg_60.3"} <= known
    for element in ("reg1a", "c83"):
        sub = {**valid_2400(ev), "limiting_factor": {"element": element, "kind": "other",
                                                     "value": gr.with_charger.v_max_pu, "description": "x"}}
        assert _problems(sub, ctx) == []
    charger_bus = {**valid_2400(ev), "limiting_factor": {"element": "60.1", "kind": "other",
                                                          "value": gr.with_charger.v_max_pu, "description": "x"}}
    assert not any(p.startswith("3 ") for p in _problems(charger_bus, ctx))
    assert any(p.startswith("10 ") for p in _problems(charger_bus, ctx))


@pytest.mark.parametrize("resolved,label", [(False, "unchanged"), (True, "resolved")])
def test_check_10_rejects_preexisting_violation_rows(check_results, resolved, label):
    req = request_for("ok_2400", check_results)
    gr = with_preexisting_thermal_violation(req.grid_result, resolved=resolved)
    req = req.model_copy(update={"grid_result": gr})
    ev = evaluate_rules(gr, req.check_result, req.station_profile)
    sub = {
        **valid_2400(ev),
        "limiting_factor": {"element": "line.l999", "kind": "thermal", "value": 110.0,
                            "description": "Unchanged pre-existing overload."},
    }
    problems = check_submission(InterpretationSubmission.model_validate(sub), ev, req)
    [problem] = [p for p in problems if p.startswith("10 ")]
    assert "line.l999" in problem and label in problem


def test_check_10_accepts_new_limiting_factor_from_the_2400_kw_example(ctx):
    req, ev = ctx
    sub = InterpretationSubmission.model_validate(valid_2400(ev))
    assert sub.limiting_factor.element == "ev_bldg_60.1"
    assert sub.limiting_factor.value == 0.9491399551275245
    assert check_submission(sub, ev, req) == []


def test_check_4_finds_numbers_anywhere_in_the_input(ctx):
    req, ev = ctx
    known = input_numbers(req)
    assert 2400.0 in known                                   # station profile total_kw
    assert 0.8 in known                                      # check_result settings_used (C04 sanity range)
    assert 400.0 in known                                    # inside the placeholder caveat's text
    sub = {**valid_2400(ev), "points": [{"kind": "context", "section": "relative", "text": "x", "in_summary": False,
                                         "values": [{"name": "total", "value": 2400}, {"name": "sanity", "value": 0.8}]}]}
    assert _problems(sub, ctx) == []


@pytest.mark.parametrize("text,found", [
    ("All lines have norm amps 400.0 (min = max).", {400.0}),
    ("losses 96.0 -> 95.0 kW; reg1a tapped.", {96.0, 95.0}),
    ("a drop of -0.0087 pu, then 1e-3.", {-0.0087, 0.001}),
    ("worst at 150r.2", set()),                # digits inside a node name don't count
    ("line.l116 and reg1a", set()),
    ("run 20261108T171900Z_4fbe57", set()),
    ("node 83.2 is fine", {83.2}),             # a standalone number does
])
def test_check_4_text_numbers_are_standalone_only(text, found):
    from agent5.checks import _walk_numbers
    got: set = set()
    _walk_numbers(text, got)
    assert got == found


def test_check_4_accepts_code_built_relative_facts(ctx):
    req, ev = ctx
    facts = build_relative_facts(req.grid_result)
    sub = {
        **valid_2400(ev),
        "points": [{"kind": "context", "section": "relative", "text": "Code supplied the losses-kvar change.",
                    "in_summary": False,
                    "values": [{"name": "delta_losses_kvar", "value": facts.delta_losses_kvar}]}],
    }
    assert facts.delta_losses_kvar in input_numbers(req, facts)
    assert check_submission(InterpretationSubmission.model_validate(sub), ev, req, facts) == []


def test_check_4_rejects_an_invented_116(check_results):
    """116 appears only inside the element name 'line.l116', so it's invented."""
    req = request_for("ok_2400", check_results)
    ev = evaluate_rules(req.grid_result, req.check_result, req.station_profile)
    assert any(r.element == "line.l116" for r in req.grid_result.comparison.violation_table)
    assert 116.0 not in input_numbers(req)
    sub = {**valid_2400(ev), "points": [{"kind": "reason", "section": "relative", "text": "x", "in_summary": True,
                                         "values": [{"name": "line", "value": 116}]}]}
    [p] = check_submission(InterpretationSubmission.model_validate(sub), ev, req)
    assert p.startswith("4 points[0].values['line'] = 116")


def test_check_4_ignores_booleans():
    from agent5.checks import _walk_numbers
    found: set = set()
    _walk_numbers({"a": True, "b": [False, 2]}, found)
    assert found == {2.0}


def test_check_2_not_needed_for_good(check_results):
    req = request_for("ok_600", check_results)
    ev = evaluate_rules(req.grid_result, req.check_result, req.station_profile)
    assert check_submission(InterpretationSubmission.model_validate(valid_600(ev)), ev, req) == []


# ---------------------------------------------------------------- the per-call schema


def test_schema_limits_verdict_and_confidence():
    schema = submission_model(["marginal", "bad"], ["limited", "low"]).model_json_schema()
    assert schema["properties"]["verdict"]["enum"] == ["marginal", "bad"]
    assert schema["properties"]["confidence"]["enum"] == ["limited", "low"]
    full = InterpretationSubmission.model_json_schema()["properties"]["verdict"]["enum"]
    assert full == ["good", "marginal", "bad"]


# ---------------------------------------------------------------- the LLM stand-in through the runner


def _ev(req):
    return evaluate_rules(req.grid_result, req.check_result, req.station_profile)


def test_valid_pick_is_accepted_first_time(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    llm = ScriptedInterpreter([valid_600(_ev(req))])
    r = interpret(req, llm, tmp_path)
    assert r.status == "ok" and r.verdict == "good" and r.confidence == "limited" and r.attempts == 1
    assert [f.rule_id for f in r.rules_applied] == ["C-1"] and r.allowed_confidence == ["limited", "low"]
    assert r.followup_request is None and r.contract_version == "0.2.0"
    assert r.llm_model == "scripted-interpreter" and r.failure is None
    first = llm.prompts[0][1].content
    assert "'high' is ruled out: C-1" in first and "R-LIM" in first and "## The data" in first
    assert '"relative_facts"' in first and '"delta_losses_kvar"' in first


def test_forbidden_pick_then_valid(check_results, tmp_path):
    req = request_for("ok_2400", check_results)
    good = valid_2400(_ev(req))
    llm = ScriptedInterpreter([{**good, "verdict": "good"}, good])
    r = interpret(req, llm, tmp_path)
    assert r.status == "ok" and r.verdict == "bad" and r.attempts == 2
    assert llm.schemas[0].model_json_schema()["properties"]["verdict"]["enum"] == ["marginal", "bad"]
    retry = llm.prompts[1][-1].content
    assert "1 verdict 'good' isn't allowed" in retry and "V-A1" in retry and "attempt 1 of 3" in retry


def test_missing_relative_summary_is_fed_back_then_fixed(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    good = valid_600(_ev(req))
    llm = ScriptedInterpreter([{**good, "relative_summary": ""}, good])
    result = interpret(req, llm, tmp_path)
    assert result.status == "ok" and result.attempts == 2
    assert "8 relative_summary is empty" in llm.prompts[1][-1].content


def test_unchanged_limiting_factor_is_fed_back_then_fixed(check_results, tmp_path):
    req = request_for("ok_2400", check_results)
    gr = with_preexisting_thermal_violation(req.grid_result)
    req = req.model_copy(update={"grid_result": gr})
    good = valid_2400(_ev(req))
    unchanged = {
        **good,
        "limiting_factor": {"element": "line.l999", "kind": "thermal", "value": 110.0,
                            "description": "Unchanged pre-existing overload."},
    }
    llm = ScriptedInterpreter([unchanged, good])
    result = interpret(req, llm, tmp_path)
    assert result.status == "ok" and result.attempts == 2
    retry = llm.prompts[1][-1].content
    assert "10 limiting_factor.element 'line.l999' is labelled unchanged" in retry


@pytest.mark.parametrize("problem,breaks", [
    ("2 verdict 'bad' needs a limiting_factor", lambda s: {**s, "limiting_factor": None}),
    ("4 points[0].values['worst'] = 1.0562", lambda s: {**s, "points": [{**s["points"][0], "values": [{"name": "worst", "value": 1.0562}]}]}),
    ("5 required statement R-LIM is missing", lambda s: {**s, "required_statements": s["required_statements"][:-1]}),
])
def test_output_error_is_fed_back_then_fixed(problem, breaks, check_results, tmp_path):
    req = request_for("ok_2400", check_results)
    good = valid_2400(_ev(req))
    llm = ScriptedInterpreter([breaks(good), good])
    r = interpret(req, llm, tmp_path)
    assert r.status == "ok" and r.attempts == 2
    assert problem in llm.prompts[1][-1].content


def test_output_errors_on_every_attempt_fail_as_output(check_results, tmp_path):
    req = request_for("ok_2400", check_results)
    bad = {**valid_2400(_ev(req)), "limiting_factor": None}
    r = interpret(req, ScriptedInterpreter([bad, bad, bad]), tmp_path)
    assert r.status == "failed" and r.attempts == 3 and r.verdict is None
    assert r.failure.failure_type == "output" and len(r.failure.attempt_errors) == 3
    assert r.failure.last_output["verdict"] == "bad" and [f.rule_id for f in r.failure.fired_rules] == ["V-A1", "C-1"]


def test_service_errors_on_every_attempt_fail_as_service(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    llm = ScriptedInterpreter([RuntimeError("429 rate limit")] * 3)
    r = interpret(req, llm, tmp_path)
    assert r.status == "failed" and r.failure.failure_type == "service" and r.attempts == 3
    assert all("429 rate limit" in e for e in r.failure.attempt_errors) and r.failure.last_output is None


def test_mixed_errors_fail_as_output(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    bad = {**valid_600(_ev(req)), "points": []}
    r = interpret(req, ScriptedInterpreter([RuntimeError("timeout"), bad, RuntimeError("timeout")]), tmp_path)
    assert r.status == "failed" and r.failure.failure_type == "output"
    assert [e.split(":")[0] for e in r.failure.attempt_errors] == ["service", "output", "service"]


def test_service_error_then_success(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    r = interpret(req, ScriptedInterpreter([RuntimeError("timeout"), valid_600(_ev(req))]), tmp_path)
    assert r.status == "ok" and r.attempts == 2


def test_unparseable_reply_is_an_output_error(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    llm = ScriptedInterpreter([{"verdict": "good"}, valid_600(_ev(req))])  # most fields missing
    r = interpret(req, llm, tmp_path)
    assert r.status == "ok" and r.attempts == 2 and "schema summary" in llm.prompts[1][-1].content


def test_max_attempts_setting(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    s = S.model_copy(update={"max_attempts": 1})
    r = asyncio.run(run_interpreter(req, runs_root=tmp_path, settings=s, llm=ScriptedInterpreter([RuntimeError("x")])))
    assert r.status == "failed" and r.attempts == 1


# ---------------------------------------------------------------- guidance and the model override


def test_guidance_is_passed_and_recorded(check_results, tmp_path):
    note = "Your verdict 'good' isn't allowed: rule V-A1 fired (new overvoltage). Choose marginal or bad."
    req = request_for("ok_2400", check_results, guidance=note)
    llm = ScriptedInterpreter([valid_2400(_ev(req))])
    r = interpret(req, llm, tmp_path)
    assert r.guidance_used == note and note in llm.prompts[0][1].content
    assert r.allowed_verdicts == ["marginal", "bad"]  # guidance can't change the allowed set


def test_model_override_is_used(check_results, tmp_path):
    req = request_for("ok_600", check_results, llm_model="openai:other-model")
    r = interpret(req, ScriptedInterpreter([valid_600(_ev(req))], model_label=None), tmp_path)
    assert r.llm_model == "openai:other-model"
    r = interpret(request_for("ok_600", check_results), ScriptedInterpreter([valid_600(_ev(req))], model_label=None),
                  tmp_path)
    assert r.llm_model == S.llm_model


def test_settings_override(monkeypatch):
    monkeypatch.setenv("AGENT5_LLM_MODEL", "openai:some-model")
    monkeypatch.setenv("AGENT5_MAX_ATTEMPTS", "2")
    s = load_settings()
    assert s.llm_model == "openai:some-model" and s.max_attempts == 2


# ---------------------------------------------------------------- calling errors


def test_non_ok_grid_result_raises(check_results, tmp_path):
    failed = GridResult(status="phase_mismatch", failed_stage="bus_check", reason="bus 26 has nodes [1, 3]",
                        run_facts=RunFacts(procedure_version="0.2.0"),
                        request=GridRequest(model_file="IEEE123Master.dss", bus="26", charger=ChargerSpec(kw=600)),
                        tool_calls_used=4, submission_attempts=1, llm_model="scripted-standin")
    req = InterpretRequest(run_id=RUN_ID, grid_result=failed, check_result=check_results["ok_600"],
                           station_profile=PROFILES["ok_600"])
    with pytest.raises(ValueError, match="phase_mismatch"):
        interpret(req, ScriptedInterpreter([]), tmp_path)


def test_blocked_check_result_raises(tmp_path):
    gr = gr_of("ok_600")
    broken = gr.model_copy(update={"with_charger": gr.with_charger.model_copy(update={"v_max_pu": 1.06})})
    blocked = asyncio.run(run_result_checker(
        CheckRequest(run_id=RUN_ID, grid_result=broken, station_profile=PROFILES["ok_600"]),
        runs_root=tmp_path, settings=load_agent4_settings(), llm=ScriptedReviewer()))
    assert blocked.outcome == "blocked"
    req = InterpretRequest(run_id=RUN_ID, grid_result=gr, check_result=blocked, station_profile=PROFILES["ok_600"])
    with pytest.raises(ValueError, match="blocked"):
        interpret(req, ScriptedInterpreter([]), tmp_path)


# ---------------------------------------------------------------- models and tracing


def test_interpretation_result_json_round_trip(check_results, tmp_path):
    req = request_for("ok_2400", check_results)
    ok = interpret(req, ScriptedInterpreter([valid_2400(_ev(req))]), tmp_path)
    failed = interpret(req, ScriptedInterpreter([RuntimeError("x")] * 3), tmp_path)
    for r in (ok, failed):
        assert InterpretationResult.model_validate(r.model_dump(mode="json")) == r
        assert InterpretationResult.model_validate_json(r.model_dump_json()) == r


def test_legacy_interpretation_result_defaults_to_overall_section(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    result = interpret(req, ScriptedInterpreter([valid_600(_ev(req))]), tmp_path)
    legacy = result.model_dump(mode="json")
    legacy.pop("relative_summary")
    for point in legacy["points"]:
        point.pop("section")
    legacy["contract_version"] = "0.1.0"
    loaded = InterpretationResult.model_validate(legacy)
    assert loaded.relative_summary == ""
    assert all(point.section == "overall" for point in loaded.points)
    assert loaded.contract_version == "0.1.0"


def test_new_interpretation_submissions_require_relative_summary_and_point_section(check_results):
    ev = evaluate_rules(gr_of("ok_600"), check_results["ok_600"], PROFILES["ok_600"])
    missing_relative = valid_600(ev)
    missing_relative.pop("relative_summary")
    with pytest.raises(ValidationError, match="relative_summary"):
        InterpretationSubmission.model_validate(missing_relative)

    missing_section = valid_600(ev)
    missing_section["points"][0].pop("section")
    with pytest.raises(ValidationError, match="section"):
        InterpretationSubmission.model_validate(missing_section)


def test_result_status_consistency():
    with pytest.raises(ValidationError, match="needs a failure report"):
        InterpretationResult(status="failed", rules_applied=[], allowed_verdicts=["bad"], allowed_confidence=["low"],
                             attempts=3, llm_model="x")
    with pytest.raises(ValidationError, match="status 'ok' needs"):
        InterpretationResult(status="ok", rules_applied=[], allowed_verdicts=["bad"], allowed_confidence=["low"],
                             attempts=1, llm_model="x")


def test_reserved_field_says_so():
    props = InterpretationResult.model_json_schema()["properties"]
    assert "Reserved for later; always empty" in props["followup_request"]["description"]


def test_transcript_and_attempt_folder(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    good = valid_600(_ev(req))
    interpret(req, ScriptedInterpreter([{**good, "points": []}, good]), tmp_path)
    interpret(req, ScriptedInterpreter([good]), tmp_path, attempt=2)
    base = tmp_path / RUN_ID / "agent5"
    kinds = [json.loads(x)["kind"] for x in (base / "transcript.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kinds == ["request", "rule_evaluation", "relative_facts", "llm_prompt", "llm_reply", "checks",
                     "llm_prompt", "llm_reply", "checks", "result"]
    assert (base / "attempt_2" / "transcript.jsonl").is_file()


# ---------------------------------------------------------------- after the first live run: check 7


def test_check_7_rejects_a_rule_that_did_not_fire(check_results):
    req = request_for("ok_600", check_results)
    ev = evaluate_rules(req.grid_result, req.check_result, req.station_profile)      # only C-1 fired
    sub = valid_600(ev)
    sub["points"][1] = {**sub["points"][1], "factor_id": "V-A1"}                      # what the live run did
    [p] = check_submission(InterpretationSubmission.model_validate(sub), ev, req)
    assert p.startswith("7 points[1].factor_id 'V-A1' names a rule that didn't fire") and "fired: C-1" in p


@pytest.mark.parametrize("factor_id", ["C-1", "F-A7", "F-A11", None])
def test_check_7_accepts_fired_rules_and_factors(factor_id, check_results):
    req = request_for("ok_600", check_results)
    ev = evaluate_rules(req.grid_result, req.check_result, req.station_profile)
    sub = valid_600(ev)
    sub["points"][1] = {**sub["points"][1], "factor_id": factor_id}
    assert check_submission(InterpretationSubmission.model_validate(sub), ev, req) == []


def test_check_7_is_an_output_failure_that_is_retried(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    good = valid_600(_ev(req))
    bad = {**good, "points": [{**good["points"][0], "factor_id": "V-C2"}]}
    llm = ScriptedInterpreter([bad, good])
    r = interpret(req, llm, tmp_path)
    assert r.status == "ok" and r.attempts == 2 and "7 points[0].factor_id 'V-C2'" in llm.prompts[1][-1].content


def test_prompt_states_the_placeholder_and_number_rules():
    from agent5.runner import PROMPT_PATH
    text = PROMPT_PATH.read_text(encoding="utf-8")
    assert "The thermal results must not drive the verdict" in text
    assert "Choose the limiting factor (if one is needed) from the voltage results" in text
    assert "Never calculate a difference, sum, ratio or percentage change yourself" in text
    assert "code has already supplied that exact number in `relative_facts`" in text


def test_prompt_states_the_writing_standard():
    """The standard Agent 6 enforces, in Agent 6's wording (v0.4.0, 2026-12-07; v0.5.0 added the several-stations
    section, 2026-12-15)."""
    from agent5.runner import PROMPT_PATH
    text = PROMPT_PATH.read_text(encoding="utf-8")
    assert "version: 0.5.0" in text
    for phrase in ("## How the text is written", "technical reader with a low power-systems background",
                   "don't over-explain", "Details are fine and wanted",
                   "no rule, check or factor IDs in sentences", "they belong in `factor_id` only",
                   "no wording about the tool's internal steps", "a thermal \"row\", the violation \"table\"",
                   "counts and sums are calculated numbers too",
                   "\"21 new and 61 made worse thermal violations\", not \"82 thermal violations\"",
                   "a data value rounded more coarsely is fine", "only with the data value it came from right beside it",
                   "about 8% below normal voltage (0.9158 pu)",
                   "a voltage drop is written as a positive amount with a direction word", "fell by 0.0212 pu",
                   "(factor F-A5) **always goes in RELATIVE**", "must match the rules that fired",
                   "No wording that clashes with the verdict", "R-C1 still lists the result checker's warnings, in plain words"):
        assert phrase in text, phrase


# ---------------------------------------------------------------- json_schema: Point.values as a list


def test_interpreter_uses_native_json_schema_output(check_results, tmp_path):
    req = request_for("ok_600", check_results)
    llm = ScriptedInterpreter([valid_600(_ev(req))])
    interpret(req, llm, tmp_path)
    assert llm.structured_kwargs == {"method": "json_schema"}


@pytest.mark.parametrize("allowed", [(["good", "marginal", "bad"], ["high", "limited", "low"]),
                                     (["marginal", "bad"], ["limited", "low"]), (["bad"], ["low"])])
def test_schema_survives_the_anthropic_transform(allowed):
    """Strict mode rewrites the schema: every field must survive, the per-call Literals too, and Point.values
    must stay a list of {name, value} (a free-form map would be forced to an empty object)."""
    from anthropic import transform_schema
    t = transform_schema(submission_model(*allowed))
    assert set(t["properties"]) == set(InterpretationSubmission.model_fields)
    assert t["properties"]["verdict"]["enum"] == allowed[0] and t["properties"]["confidence"]["enum"] == allowed[1]
    point = t["$defs"]["Point"]["properties"]
    assert set(point) == {"kind", "section", "text", "values", "in_summary", "factor_id"}
    assert point["section"]["enum"] == ["overall", "relative"]
    assert "section" in t["$defs"]["Point"]["required"]
    assert point["values"]["anyOf"][0] == {"type": "array", "items": {"$ref": "#/$defs/NamedValue"}}
    assert set(t["$defs"]["NamedValue"]["properties"]) == {"name", "value"}
    assert set(t["$defs"]["LimitingFactor"]["properties"]) == {"element", "kind", "value", "description"}
    assert set(t["$defs"]["StatementText"]["properties"]) == {"statement_id", "text"}
    assert "additionalProperties\": {" not in json.dumps(t)          # no free-form map anywhere


def test_check_4_reads_the_list_form(ctx):
    req, ev = ctx
    sub = {**valid_2400(ev), "points": [{"kind": "reason", "section": "relative", "text": "x", "in_summary": True,
                                         "values": [{"name": "a", "value": 2400}, {"name": "b", "value": 1.07}]}]}
    [p] = _problems(sub, ctx)
    assert p.startswith("4 points[0].values['b'] = 1.07")
