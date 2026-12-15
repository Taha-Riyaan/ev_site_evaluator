"""Single-station regression snapshot (stage 2 of several stations in sequence, 2026-12-15).

Stage 2 changed what the rubric, RelativeFacts and Agents 5 and 6's checks read (a study view built from a GridResult
or a SequenceResult). A single-station run must behave exactly as before. `snapshot()` computes, for the ok_600 and
ok_2400 fixtures and variants of them, everything a single run's behaviour depends on:
- the rule evaluation (fired rules, allowed choices, required statements with templates and must_cover);
- RelativeFacts as JSON;
- Agent 5's check results on valid and broken answers, and the names, numbers and elements the checks accept;
- Agent 6's check results and edited copies on the planted problems;
- the code rounding of the delivered answer;
- the messages Agents 5 and 6 send their LLM (hashes; the prompt files' `version:` line is ignored);
- the Orchestrator's routes and final outputs for a set of scripted runs.

The golden file fixtures/regression/single_station.json was written by the code BEFORE stage 2 (`python -m
agent1.testing.single_station_regression --write`); agent1/testing/test_single_station_regression.py compares a fresh
snapshot with it. Scripted agents only: no LLM, no grid, no cost.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from agent4.models import CheckRequest, CheckResult, CheckWarning
from agent4.runner import run_result_checker
from agent4.settings import load_settings as load4
from agent4.testing.standin import ScriptedReviewer
from fixtures import load_grid_result
from station import StationProfile

GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "regression" / "single_station.json"
PROFILES = {"ok_600": {"station_type": "dc_fast", "ports": 4, "kw_per_port": 150.0},
            "ok_2400": {"station_type": "dc_fast", "ports": 16, "kw_per_port": 150.0}}
RUN_ID = "20261215T000000Z_regr01"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _no_version(text: str) -> str:
    """A prompt file's text without its `version:` line (the version is bumped; the text sent must not change)."""
    return re.sub(r"(?m)^\s*version:.*$", "", text)


def _check_result(gr, profile: StationProfile, reviewer=None) -> CheckResult:
    with tempfile.TemporaryDirectory() as t:
        return asyncio.run(run_result_checker(CheckRequest(run_id=RUN_ID, grid_result=gr, station_profile=profile),
                                              runs_root=Path(t), settings=load4(),
                                              llm=reviewer or ScriptedReviewer()))


# --------------------------------------------------------------------------
# The cases: (name, GridResult, CheckResult, StationProfile)
# --------------------------------------------------------------------------


def cases() -> list[tuple[str, Any, CheckResult, StationProfile]]:
    from agent3.models import ViolationRow
    from agent5.testing.test_interpreter import with_caveats, with_preexisting_thermal_violation, with_violations

    out = []
    base = {}
    for case in ("ok_600", "ok_2400"):
        gr, sp = load_grid_result(case), StationProfile(**PROFILES[case])
        cr = _check_result(gr, sp)
        base[case] = (gr, cr, sp)
        out.append((case, gr, cr, sp))
    g6, c6, s6 = base["ok_600"]
    g3, c3, s3 = base["ok_2400"]
    real = dict(drop=["placeholder_line_ratings"])
    review = c6.model_copy(update={"needs_review": True})
    warned = c6.model_copy(update={"warnings": [CheckWarning(source="code", check_id="C04", message="x is odd."),
                                                CheckWarning(source="llm", check_id="Q2", message="unsure.")],
                                   "outcome": "proceed_with_warnings"})
    implausible = _check_result(g6, s6, ScriptedReviewer(ratings={"Q3": "implausible"}))
    under_new = ViolationRow(element="83.1", kind="undervoltage", baseline_value=None, with_charger_value=0.94,
                             label="new")
    over_worse = ViolationRow(element="83.1", kind="overvoltage", baseline_value=1.051, with_charger_value=1.06,
                              label="made_worse")
    s6_partial = StationProfile(station_type="dc_fast", ports=4, kw_per_port=150.0, simultaneity=0.8)
    out += [
        ("600_va1_under", with_violations(g6, [under_new]), c6, s6),
        ("600_va2", with_violations(g6, [over_worse]), c6, s6),
        ("2400_va3_real_ratings", with_caveats(g3, **real), c3, s3),
        ("600_va4_real_ratings", with_caveats(g6, **real), c6, s6),
        ("600_needs_review", g6, review, s6),
        ("600_implausible", g6, implausible, s6),
        ("600_warnings", g6, warned, s6),
        ("600_controls_not_settled", with_caveats(g6, add=[("controls_not_settled", "hit the control limit")]), c6, s6),
        ("600_value_unavailable_and_losses",
         with_caveats(g6, add=[("value_unavailable", "largest_voltage_drop: table unreadable"),
                               ("losses_decreased", "losses 96.0 -> 95.0 kW; reg1a tapped")]), c6, s6),
        ("600_partial_simultaneity", g6, c6, s6_partial),
        ("600_preexisting_thermal", with_preexisting_thermal_violation(g6), c6, s6),
        ("600_load_level_0.7", g6.model_copy(update={"request": g6.request.model_copy(update={"load_level": "0.7"})}),
         c6, s6),
    ]
    return out


# --------------------------------------------------------------------------
# The snapshot
# --------------------------------------------------------------------------


def _rules_part(all_cases) -> dict:
    from rubric import build_relative_facts, evaluate_rules
    out = {}
    for name, gr, cr, sp in all_cases:
        out[name] = {"evaluation": evaluate_rules(gr, cr, sp).model_dump(mode="json"),
                     "relative_facts": build_relative_facts(gr).model_dump(mode="json")}
    return out


def _request(gr, cr, sp, **kw):
    from agent5.models import InterpretRequest
    return InterpretRequest(run_id=RUN_ID, grid_result=gr, check_result=cr, station_profile=sp, **kw)


def _answers(name: str, ev) -> dict[str, dict]:
    from agent5.testing.test_interpreter import valid_2400, valid_600
    if name == "ok_600":
        valid = valid_600(ev)
    elif name == "ok_2400":
        valid = valid_2400(ev)
    else:
        return {}
    lf = valid.get("limiting_factor") or {"element": "60.1", "kind": "other", "value": 1.0, "description": "x"}
    return {
        "valid": valid,
        "verdict_good": {**valid, "verdict": "good"},
        "confidence_high": {**valid, "confidence": "high"},
        "bad_no_factor": {**valid, "verdict": "bad", "limiting_factor": None},
        "factor_case": {**valid, "verdict": "bad", "limiting_factor": {**lf, "element": lf["element"].upper()}},
        "factor_reg": {**valid, "verdict": "bad", "limiting_factor": {**lf, "element": "reg1a"}},
        "factor_unchanged_line": {**valid, "verdict": "bad", "limiting_factor": {**lf, "element": "line.l115"}},
        "factor_charger_bus": {**valid, "verdict": "bad", "limiting_factor": {**lf, "element": "60.1"}},
        "rounded_value": {**valid, "points": [{**valid["points"][0], "values": [{"name": "w", "value": 0.9491}]}]},
        "invented_116": {**valid, "points": [{**valid["points"][0], "values": [{"name": "w", "value": 116.0}]}]},
        "missing_statement": {**valid, "required_statements": valid["required_statements"][:-1]},
        "no_points": {**valid, "points": []},
        "empty_relative": {**valid, "relative_summary": ""},
        "all_overall": {**valid, "points": [{**p, "section": "overall"} for p in valid["points"]]},
        "factor_id_not_fired": {**valid, "points": [{**valid["points"][0], "factor_id": "V-A4"}]},
    }


def _checks_part(all_cases) -> dict:
    from agent1.escalation import input_names
    from agent5.checks import check_submission, input_elements, input_numbers
    from agent5.models import InterpretationSubmission
    from rubric import build_relative_facts, evaluate_rules
    out = {}
    for name, gr, cr, sp in all_cases:
        request = _request(gr, cr, sp)
        ev = evaluate_rules(gr, cr, sp)
        numbers = sorted(input_numbers(request))
        part = {"input_elements": sorted(input_elements(gr)),
                "input_numbers": {"count": len(numbers), "sha": _sha(repr(numbers))},
                "input_names": sorted(input_names(request))}
        results = {}
        for label, sub in _answers(name, ev).items():
            parsed = InterpretationSubmission.model_validate(sub)
            results[label] = check_submission(parsed, ev, request, build_relative_facts(gr))
        part["check_submission"] = results
        out[name] = part
    return out


def _result_from(sub: dict, ev):
    from agent5.models import InterpretationResult
    return InterpretationResult(status="ok", rules_applied=ev.fired_rules, allowed_verdicts=ev.allowed_verdicts,
                                allowed_confidence=ev.allowed_confidence, attempts=1, llm_model="regression", **sub)


def _review_part(base: dict) -> dict:
    from agent1.rounding import round_sentences
    from agent6.checks import check_review
    from agent6.models import ReviewSubmission
    from agent6.testing.planted import PLANTED
    from rubric import build_relative_facts, evaluate_rules
    out = {}
    for p in PLANTED:
        gr, cr, sp = base[p.case]
        if p.warnings:
            cr = _check_result(gr, sp, ScriptedReviewer(ratings={"Q2": "unsure"}))
        ev = evaluate_rules(gr, cr, sp)
        request = _request(gr, cr, sp)
        original = _result_from(p.answer(ev), ev)
        sub = ReviewSubmission(outcome="edited", edits=[p.fix], issue=None)
        problems, edited = check_review(sub, original, ev, request, build_relative_facts(gr))
        rounded, changes = round_sentences(edited or original, request)
        out[p.name] = {"problems": problems, "edited": edited.model_dump(mode="json") if edited else None,
                       "rounded": [list(c) for c in changes],
                       "locked_edit": check_review(ReviewSubmission.model_validate(
                           {"outcome": "edited", "edits": [{"field": "verdict", "new_value": "bad", "kind": "factual",
                                                            "reason": "x"}], "issue": None}),
                           original, ev, request)[0]}
    return out


def _messages_part(base: dict) -> dict:
    """The messages Agents 5 and 6 send their LLM, through their real runners with scripted stand-ins."""
    from agent5.runner import run_interpreter
    from agent5.settings import load_settings as load5
    from agent5.testing.standin import ScriptedInterpreter
    from agent5.testing.test_interpreter import valid_2400, valid_600
    from agent6.models import ReviewRequest
    from agent6.runner import run_reviewer
    from agent6.settings import load_settings as load6
    from agent6.testing.standin import ScriptedResponseReviewer
    from rubric import evaluate_rules
    out = {}
    for case, valid in (("ok_600", valid_600), ("ok_2400", valid_2400)):
        gr, cr, sp = base[case]
        ev = evaluate_rules(gr, cr, sp)
        for guidance in (None, "Fix the summary."):
            interpreter = ScriptedInterpreter([valid(ev)])
            reviewer = ScriptedResponseReviewer()
            with tempfile.TemporaryDirectory() as t:
                ir = asyncio.run(run_interpreter(_request(gr, cr, sp, guidance=guidance), runs_root=Path(t),
                                                 settings=load5(), llm=interpreter))
                rr = asyncio.run(run_reviewer(ReviewRequest(run_id=RUN_ID, interpretation=ir, grid_result=gr,
                                                            check_result=cr, station_profile=sp, review_pass=1),
                                              runs_root=Path(t), settings=load6(), llm=reviewer))
            system5, human5 = (m.content for m in interpreter.prompts[0])
            system6, human6 = (m.content for m in reviewer.prompts[0])
            key = f"{case}{'_guidance' if guidance else ''}"
            out[key] = {"agent5_system": _sha(_no_version(system5)), "agent5_human": _sha(human5),
                        "agent6_system": _sha(_no_version(system6)), "agent6_human": _sha(human6),
                        "agent5_result": ir.model_dump(mode="json"), "agent6_status": rr.status}
    return out


# --------------------------------------------------------------------------
# Routes: scripted runs through the graph
# --------------------------------------------------------------------------


def _runs() -> dict:
    import agent1.nodes as nodes_module
    from agent1.graph import run_evaluation
    from agent1.settings import load_settings
    from agent1.testing.standins import (
        FEEDER, ScriptedGrid, ScriptedRouter, dev_form, gr_broken, gr_ok, make_agents, rules_for,
    )
    from agent5.testing.standin import ScriptedInterpreter
    from agent5.testing.test_interpreter import valid_2400, valid_600
    from agent6.testing.standin import APPROVE, ScriptedResponseReviewer

    ev6, ev3 = rules_for("ok_600"), rules_for("ok_2400")
    implausible = ScriptedReviewer(ratings={"Q3": "implausible"})
    ev6r = rules_for("ok_600", implausible)
    gr6 = gr_ok()
    marginal = {**valid_600(ev6r), "verdict": "marginal", "confidence": "low",
                "limiting_factor": {"element": "reg1a", "kind": "other", "value": gr6.with_charger.v_max_pu,
                                    "description": "The numbers were flagged for review."}}
    forbidden = {**valid_2400(ev3), "verdict": "good"}
    issue = {"outcome": "major_issue", "edits": [], "issue": {"reason": "The relative summary argues from the "
                                                                        "unchanged baseline thermal overloads."}}
    edit = {"outcome": "edited", "edits": [{"field": "summary", "new_value": "Voltage stays within limits.",
                                            "kind": "clarity", "reason": "shorter"}], "issue": None}
    scenarios = {
        "600_approved": dict(case="ok_600", grid=[gr_ok()], answers=[valid_600(ev6)]),
        "2400_approved": dict(case="ok_2400", grid=[gr_ok("ok_2400")], answers=[valid_2400(ev3)]),
        "600_needs_review": dict(case="ok_600", grid=[gr_ok()], answers=[marginal], reviewer=implausible),
        "600_blocked_then_ok": dict(case="ok_600", grid=[gr_broken(), gr_ok()], answers=[valid_600(ev6)]),
        "600_edited": dict(case="ok_600", grid=[gr_ok()], answers=[valid_600(ev6)], reviews=[edit]),
        "600_issue_then_approved": dict(case="ok_600", grid=[gr_ok()], answers=[valid_600(ev6)] * 2,
                                        reviews=[issue, APPROVE]),
        "2400_rule_assigned": dict(case="ok_2400", grid=[gr_ok("ok_2400")], answers=[forbidden] * 9),
        "2400_guidance_then_ok": dict(case="ok_2400", grid=[gr_ok("ok_2400")],
                                      answers=[forbidden] * 3 + [valid_2400(ev3)]),
        "600_bounded_llm": dict(case="ok_600", grid=[gr_ok()], answers=[{**valid_600(ev6), "verdict": "bad"}] * 3,
                                router=[{"action": "stop", "reason": "no fix"}], no_template=True),
    }
    out = {}
    for name, sc in scenarios.items():
        with tempfile.TemporaryDirectory() as t:
            settings = load_settings(default_model_file=FEEDER, runs_dir=Path(t) / "runs", retry_wait_seconds=0,
                                     checkpoint_path=Path(t) / "checkpoints.sqlite")
            router = ScriptedRouter(*sc.get("router", []))
            agents = make_agents(ScriptedGrid(*sc["grid"]), reviewer=sc.get("reviewer"),
                                 interpreter=ScriptedInterpreter(sc["answers"]), router=router,
                                 response_reviewer=ScriptedResponseReviewer(sc.get("reviews")))
            saved = nodes_module.guidance_for
            if sc.get("no_template"):
                nodes_module.guidance_for = lambda *a, **k: None
            try:
                s = asyncio.run(run_evaluation(dev_form(sc["case"]), settings=settings, agents=agents,
                                               run_id=RUN_ID))
            finally:
                nodes_module.guidance_for = saved
        out[name] = {
            "history": [[e.agent, e.attempt, e.outcome, e.route, e.note, e.site_step] for e in s.history],
            "final_output": s.final_output.model_dump(mode="json"),
            "router_allowed": [q.allowed_actions for q in router.questions],
        }
    return out


def snapshot() -> dict:
    all_cases = cases()
    base = {name: (gr, cr, sp) for name, gr, cr, sp in all_cases if name in ("ok_600", "ok_2400")}
    return {"rules": _rules_part(all_cases), "checks": _checks_part(all_cases), "review": _review_part(base),
            "messages": _messages_part(base), "runs": _runs()}


def main(argv: list[str]) -> int:
    if argv != ["--write"]:
        print("usage: python -m agent1.testing.single_station_regression --write   (only with the pre-change code)")
        return 2
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(json.dumps(snapshot(), indent=1, sort_keys=True), encoding="utf-8")
    print(f"written: {GOLDEN}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
