"""Several stations in sequence, stage 2 (2026-12-15): one verdict on the whole sequence (Agents 5 and 6).

Free: scripted Agent 3 (gr_chain), the real Agents 4-6 runners with scripted LLMs or code-built answers, and (marked)
stand-in runs through the real PowerMCP server. Stage 1's tests are in test_sequence.py; single-station runs are
compared with their pre-stage-2 behaviour in test_single_station_regression.py.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace as dc_replace
from pathlib import Path

import mcp.client.stdio  # noqa: F401  (see test_run.py: bind the MCP client's stderr while pytest's capture is up)
import pytest

import agent1.nodes as nodes_module
from agent1.graph import resume_evaluation, run_evaluation
from agent1.models import SequenceCaveat, StepCheck
from agent1.recheck import recheck
from agent1.run import main
from agent1.sequence import combined_losses, sequence_caveats, step_checks
from agent1.settings import load_settings
from agent3.models import Caveat, ThermalViolation, ViolationRow
from agent3.compare import build_comparison
from agent3.settings import load_settings as load_agent3_settings
from agent4.models import CheckWarning
from agent5.checks import check_submission, input_elements, input_numbers
from agent5.models import InterpretationSubmission, InterpretRequest
from agent5.runner import run_interpreter
from agent5.settings import load_settings as load_agent5_settings
from agent5.testing.standin import ScriptedInterpreter
from agent6.models import ReviewRequest
from agent6.runner import run_reviewer
from agent6.settings import load_settings as load_agent6_settings
from agent6.testing.standin import ScriptedResponseReviewer
from rubric import build_relative_facts, evaluate_rules
from station import StationProfile
from study_view import from_sequence

from agent1.testing.standins import FEEDER, PROFILES, ScriptedGrid, ScriptedRouter, auto_answer, gr_chain, make_agents

A3 = load_agent3_settings()
needs_feeder = pytest.mark.skipif(not A3.test_feeder or not Path(A3.test_feeder).is_file(),
                                  reason="AGENT3_TEST_FEEDER not set (the stand-in run uses the real PowerMCP server)")
FEEDER_8500 = os.environ.get("AGENT1_TEST_FEEDER_8500")   # optional: the IEEE 8500-node Master.dss
needs_8500 = pytest.mark.skipif(not FEEDER_8500 or not Path(FEEDER_8500).is_file(),
                                reason="AGENT1_TEST_FEEDER_8500 not set (the 8500-node feeder's Master.dss)")
DC = PROFILES["ok_600"]
BUSES = ("60", "67", "76")


@pytest.fixture
def settings(tmp_path):
    return load_settings(default_model_file=FEEDER, runs_dir=tmp_path / "runs", retry_wait_seconds=0,
                         checkpoint_path=tmp_path / "checkpoints.sqlite")


def stations(*buses: str, profiles=None) -> dict:
    profiles = profiles or [DC] * len(buses)
    return {"stations": [{"bus": b, "station_profile": p} for b, p in zip(buses, profiles)]}


def run(form, settings, agents, run_id=None):
    return asyncio.run(run_evaluation(form, settings=settings, agents=agents, run_id=run_id))


@pytest.fixture
def done(settings):
    """A completed scripted 3-station sequence (60, 67, 76): its state."""
    s = run(stations(*BUSES), settings, make_agents(ScriptedGrid(*gr_chain(3))))
    assert s.final_output.run_status == "completed", s.final_output.user_message
    return s


@pytest.fixture
def parts(done):
    """(sequence result, step checks, profiles) of the completed sequence, to change per test."""
    return done.sequence_result, step_checks(done.steps), [StationProfile(**DC) for _ in BUSES]


def view(seq, checks, profiles):
    return from_sequence(seq, checks, profiles)


def request(seq, checks, profiles) -> InterpretRequest:
    return InterpretRequest(run_id="r", sequence_result=seq, step_checks=checks, station_profiles=profiles)


def fired(ev) -> dict:
    return {f.rule_id: f for f in ev.fired_rules}


def statements(ev) -> dict:
    return {s.statement_id: s for s in ev.required_statements}


def with_caveat(seq, code: str, steps: list[int], detail: str = "a detail"):
    return seq.model_copy(update={"caveats": [*seq.caveats, SequenceCaveat(code=code, detail=detail, source="llm",
                                                                           steps=steps)]})


WARN = CheckWarning(source="code", check_id="C04", message="Feeder power rose by more than the charger.")


# ---------------------------------------------------------------- the rules, triggered from a step other than 1


def test_v_c2_and_c5_fire_from_step_2_and_name_it(parts):
    seq, checks, profiles = parts
    checks[1] = checks[1].model_copy(update={"needs_review": True})
    ev = evaluate_rules(view(seq, checks, profiles))
    f = fired(ev)
    for rule in ("V-C2", "C-5"):
        assert f[rule].reason.endswith("(needs_review) at step 2 (bus 67)")
    assert "good" not in ev.allowed_verdicts and ev.allowed_confidence == ["low"]
    r_c2 = statements(ev)["R-C2"]
    assert "the numbers of step 2 (bus 67) for review" in r_c2.template and "the step(s) flagged" in r_c2.must_cover


@pytest.mark.parametrize("rule_ids", [("V-C3", "C-4")])
def test_controls_not_settled_at_step_3_fires_v_c3_and_c4(rule_ids, parts):
    seq, checks, profiles = parts
    ev = evaluate_rules(view(with_caveat(seq, "controls_not_settled", [3], "taps still moving"), checks, profiles))
    for rule in rule_ids:
        assert fired(ev)[rule].reason == "controls_not_settled caveat: step 3: taps still moving"


def test_c1_and_c3_fire_from_a_later_step(parts):
    seq, checks, profiles = parts
    seq = seq.model_copy(update={"caveats": [c for c in seq.caveats if c.code != "placeholder_line_ratings"]})
    assert "C-1" not in fired(evaluate_rules(view(seq, checks, profiles)))
    seq = with_caveat(with_caveat(seq, "placeholder_line_ratings", [2], "ratings"), "value_unavailable", [3], "no kvar")
    ev = evaluate_rules(view(seq, checks, profiles))
    assert fired(ev)["C-1"].reason == "placeholder_line_ratings caveat: step 2: ratings"
    assert fired(ev)["C-3"].reason == "value_unavailable caveat: step 3: no kvar"
    assert statements(ev)["R-C6"].template == "Not every value could be obtained: step 3: no kvar"


def test_c2_names_the_steps_and_counts_each(parts):
    seq, checks, profiles = parts
    checks[1] = checks[1].model_copy(update={"warnings": [WARN]})
    checks[2] = checks[2].model_copy(update={"warnings": [WARN, WARN.model_copy(update={"check_id": "C07"})]})
    ev = evaluate_rules(view(seq, checks, profiles))
    c2 = fired(ev)["C-2"]
    assert c2.reason == ("step 2 (bus 67): 1 result-checker warning(s): C04; "
                         "step 3 (bus 76): 2 result-checker warning(s): C04, C07")
    assert c2.values == {"step_2_checker_warnings": 1, "step_3_checker_warnings": 2}
    r_c1 = statements(ev)["R-C1"].template
    assert r_c1 == ("At step 2 (bus 67), the result checker raised 1 warning(s): Feeder power rose by more than the "
                    "charger. At step 3 (bus 76), the result checker raised 2 warning(s): Feeder power rose by more "
                    "than the charger; Feeder power rose by more than the charger.")


def test_violation_rules_read_the_combined_comparison(parts):
    """V-A1: a new overvoltage original vs final (the combined comparison, not any one step's)."""
    seq, checks, profiles = parts
    comp = seq.comparison
    row = comp.violation_table[0].model_copy(update={"element": "83.2", "kind": "overvoltage", "label": "new",
                                                     "baseline_value": None, "with_charger_value": 1.052,
                                                     "first_step": 3})
    counts = {**comp.violation_counts, "new": {**comp.violation_counts["new"], "overvoltage": 1}}
    seq = seq.model_copy(update={"comparison": comp.model_copy(update={
        "violation_table": [*comp.violation_table, row], "violation_counts": counts})})
    ev = evaluate_rules(view(seq, checks, profiles))
    assert fired(ev)["V-A1"].reason.startswith("1 new overvoltage(s); worst at 83.2: 1.052 pu > 1.05 pu")
    assert "good" not in ev.allowed_verdicts


# ---------------------------------------------------------------- the required statements


def test_r_b2_and_r_b3_with_mixed_simultaneity(parts):
    seq, checks, _ = parts
    half = StationProfile(**{**DC, "simultaneity": 0.5})
    st = statements(evaluate_rules(view(seq, checks, [StationProfile(**DC), half, StationProfile(**DC)])))
    assert st["R-B2"].template == (
        "This verdict assumes the worst case for step 1 (bus 60) and step 3 (bus 76): every port drawing its full "
        "power at the same time (step 1 (bus 60): 4 x 150.0 kW (600.0 kW in total); step 3 (bus 76): 4 x 150.0 kW "
        "(600.0 kW in total)).")
    assert st["R-B3"].template.startswith(
        f"This study assumes a simultaneity below 1.0 for step 2 (bus 67) (step 2 (bus 67): a simultaneity of 0.5, "
        f"{half.total_kw} kW of the 4 x 150.0 kW installed).")
    assert "the stations it applies to, by step and bus" in st["R-B3"].must_cover


def test_r_b2_says_every_station_when_all_are_full(parts):
    st = statements(evaluate_rules(view(*parts)))
    assert "worst case for every station" in st["R-B2"].template and "R-B3" not in st


def test_r_b4_and_r_seq_always(parts):
    st = statements(evaluate_rules(view(*parts)))
    assert st["R-B4"].template == "The verdict covers the listed stations only, added in the order given."
    assert st["R-SEQ"].template == ("The stations were added one at a time, in the order listed. What each step added "
                                    "depends on that order; the comparison with the original grid covers all the "
                                    "stations together.")
    assert st["R-SEQ"].must_cover == ["stations added one at a time in the listed order",
                                      "what each step added depends on the order",
                                      "the comparison with the original grid covers all stations together"]


def test_r_tx_one_sentence_per_transformer_with_its_step(parts):
    template = statements(evaluate_rules(view(*parts)))["R-TX"].template
    assert template.startswith("The stations connect through transformers added by the study, with assumed specs. ")
    assert template.endswith(" A real site's transformer could differ.")
    for k, bus in enumerate(BUSES, start=1):
        assert f"Step {k} (bus {bus}): ev_tx_{bus}: 750 kVA, 4.16 kV to 0.48 kV line-to-line" in template


def test_r_lim_connects_each_station_by_step(parts):
    seq, checks, profiles = parts
    template = statements(evaluate_rules(view(seq, checks, profiles)))["R-LIM"].template
    assert "(one loading condition: the model's own load level)" in template
    for k, bus in enumerate(BUSES, start=1):
        assert f"Step {k}: The station is connected at bus {bus} (a feeder bus) through a new transformer" in template
    assert "Every station is modelled at an assumed power factor of 1.0." in template
    mixed = seq.model_copy(update={"stations": [seq.stations[0].model_copy(update={"power_factor": 0.95}),
                                                *seq.stations[1:]]})
    template = statements(evaluate_rules(view(mixed, checks, profiles)))["R-LIM"].template
    assert ("The stations are modelled at assumed power factors of 0.95 (step 1 (bus 60)); 1.0 (step 2 (bus 67)); "
            "1.0 (step 3 (bus 76)).") in template


# ---------------------------------------------------------------- caveats and combined losses


def test_caveats_union_merges_exact_duplicates(done):
    records = done.steps
    other = Caveat(code="value_unavailable", detail="no kvar", source="llm")
    records = [records[0], records[1].model_copy(update={"caveats": [*records[1].caveats, other]}),
               records[2].model_copy(update={"caveats": [*records[2].caveats,
                                                         other.model_copy(update={"detail": "no kw"})]})]
    out = sequence_caveats(records)
    shared = [c for c in out if c.code == "placeholder_line_ratings"]
    assert len(shared) == 1 and shared[0].steps == [1, 2, 3]
    assert [(c.detail, c.steps) for c in out if c.code == "value_unavailable"] == [("no kvar", [2]), ("no kw", [3])]


def test_combined_losses_fell_with_a_tap_change_is_a_caveat(parts):
    seq = parts[0]
    lower = seq.final.model_copy(update={"losses_kw": seq.original.losses_kw - 1.0})
    caveat, problem = combined_losses(seq.original, lower, seq.comparison)
    assert problem is None and caveat.code == "losses_decreased" and caveat.steps == [] and caveat.source == "code"
    assert "reg4a tap 1.0625 -> 1.06875" in caveat.detail


def test_combined_losses_fell_without_a_control_change_is_inconsistent(parts):
    seq = parts[0]
    lower = seq.final.model_copy(update={"losses_kw": seq.original.losses_kw - 1.0})
    caveat, problem = combined_losses(seq.original, lower, seq.comparison.model_copy(
        update={"tap_changes": {}, "capacitor_changes": {}}))
    assert caveat is None and "no regulator tap or capacitor changed" in problem
    assert combined_losses(seq.original, seq.final, seq.comparison) == (None, None)    # losses rose: nothing


def _chain_with_lower_final_losses(keep_taps: bool):
    """Two steps whose final losses are below the original's. keep_taps: step 2 returns every tap to the original
    feeder's (no control change original vs final); else the taps stay changed."""
    chain = gr_chain(2)
    original = chain[0].baseline
    wc = chain[1].with_charger.model_copy(update={"losses_kw": original.losses_kw - 1.0})
    if keep_taps:
        wc = wc.model_copy(update={"regulator_taps": original.regulator_taps,
                                   "capacitor_states": original.capacitor_states})
    else:   # step 2 moves the taps one more step (test data: Agent 3's own rule needs a control change in the step)
        wc = wc.model_copy(update={"regulator_taps": {r: x + 0.00625 for r, x in wc.regulator_taps.items()}})
    caveats = [*chain[1].caveats, Caveat(code="losses_decreased", source="llm",
                                         detail="Losses fell with the station while taps changed.")]
    s2 = chain[1].model_copy(update={"with_charger": wc, "caveats": caveats, "comparison": build_comparison(
        chain[1].baseline, wc, chain[0].largest_voltage_drop, chain[0].request.limits)})
    return [chain[0], s2]


def test_the_orchestrator_stops_when_combined_losses_fall_without_a_control_change(settings):
    s = run(stations("60", "67"), settings, make_agents(ScriptedGrid(*_chain_with_lower_final_losses(True))))
    fo = s.final_output
    assert (fo.stop_reason, fo.failed_step) == ("grid_study_failed", None)
    assert s.history[-1].route == "stop: grid_study_failed (combined comparison: original vs final)"
    assert fo.user_message.startswith("All 2 steps passed, but the original feeder and the feeder with every station "
                                      "don't compare consistently.")
    assert not any(e.agent == "agent5" for e in s.history)
    assert fo.steps_summary.endswith("original vs final: stopped (grid_study_failed)")


def test_combined_losses_fell_with_a_tap_change_reaches_a_verdict(settings):
    s = run(stations("60", "67"), settings, make_agents(ScriptedGrid(*_chain_with_lower_final_losses(False))))
    assert s.final_output.run_status == "completed" and s.final_output.verdict_source == "agent5"
    combined = [c for c in s.sequence_result.caveats if c.code == "losses_decreased" and c.steps == []]
    assert len(combined) == 1
    r_c6 = next(r for r in s.interpretation.required_statements if r.statement_id == "R-C6")
    assert "original vs final: Losses fell or stayed the same with every station connected" in r_c6.text


# ---------------------------------------------------------------- RelativeFacts


def test_relative_facts_on_a_sequence(parts):
    seq, checks, profiles = parts
    rf = build_relative_facts(view(seq, checks, profiles))
    data = rf.model_dump(mode="json")
    assert data["charger_bus_delta_v_pu"] == {}
    assert [s["step"] for s in data["stations"]] == [1, 2, 3]
    assert [s["step"] for s in data["step_table"]] == [1, 2, 3]
    assert data["delta_feeder_kw"] == seq.comparison.delta_feeder_kw


def test_relative_facts_for_one_station_have_no_sequence_keys():
    from fixtures import load_grid_result
    data = build_relative_facts(load_grid_result("ok_600")).model_dump(mode="json")
    assert "stations" not in data and "step_table" not in data


# ---------------------------------------------------------------- Agent 5's checks on a sequence


def _sub(req, **changes) -> InterpretationSubmission:
    return InterpretationSubmission.model_validate({**auto_answer(req), **changes})


def test_check_3_accepts_a_later_stations_building_bus_node(parts):
    req = request(*parts)
    assert {"ev_bldg_76.1", "76.1"} <= input_elements(view(*parts))
    ev = evaluate_rules(view(*parts))
    sub = _sub(req, verdict="marginal", limiting_factor={
        "element": "ev_bldg_76.1", "kind": "other", "value": parts[0].stations[2].building_bus_v_pu_final["1"],
        "description": "The third station's building bus."})
    assert not [p for p in check_submission(sub, ev, req) if p.startswith("3 ")]
    bad = _sub(req, verdict="marginal", limiting_factor={**sub.limiting_factor.model_dump(), "element": "ev_bldg_99.1"})
    assert [p for p in check_submission(bad, ev, req) if p.startswith("3 ")]


def test_check_4_accepts_a_step_table_value_and_rejects_a_sum_of_steps(parts):
    req = request(*parts)
    ev = evaluate_rules(view(*parts))
    worse = [r.made_worse for r in parts[0].step_table]
    total = float(sum(worse))
    assert total not in input_numbers(req)                    # the precondition: the sum isn't in the data
    point = {"kind": "context", "section": "relative", "text": "Step 2 made rows worse.", "in_summary": False}
    ok = _sub(req, points=[*auto_answer(req)["points"],
                           {**point, "values": [{"name": "step_2_made_worse", "value": float(worse[1])}]}])
    assert not [p for p in check_submission(ok, ev, req) if p.startswith("4 ")]
    summed = _sub(req, points=[*auto_answer(req)["points"],
                               {**point, "values": [{"name": "made_worse_all_steps", "value": total}]}])
    assert [p for p in check_submission(summed, ev, req) if p.startswith("4 ")] == [
        f"4 points[2].values['made_worse_all_steps'] = {total} doesn't appear in the input: copy numbers exactly as "
        "they appear (every digit), and don't compute new ones"]


def test_check_10_rejects_an_unchanged_combined_row(parts):
    seq, checks, profiles = parts
    comp = seq.comparison
    # line.l115 is made worse original vs final; relabelled unchanged here (made worse only within steps)
    table = [r.model_copy(update={"label": "unchanged", "first_step": None}) if r.element == "line.l115" else r
             for r in comp.violation_table]
    row = next(r for r in table if r.element == "line.l115")
    seq = seq.model_copy(update={"comparison": comp.model_copy(update={"violation_table": table})})
    req = request(seq, checks, profiles)
    ev = evaluate_rules(view(seq, checks, profiles))
    sub = _sub(req, verdict="marginal", limiting_factor={"element": "line.l115", "kind": "thermal",
                                                         "value": row.with_charger_value, "description": "x"})
    assert ("10 limiting_factor.element 'line.l115' is labelled unchanged; choose a new or made_worse violation, or a "
            "regulator or capacitor") in check_submission(sub, ev, req)


# ---------------------------------------------------------------- Agents 5 and 6 with stand-ins on a sequence


def interpret(req, replies, tmp_path):
    return asyncio.run(run_interpreter(req, runs_root=tmp_path, settings=load_agent5_settings(),
                                       llm=ScriptedInterpreter(replies)))


def review(req, result, replies, tmp_path):
    rr = ReviewRequest(run_id=req.run_id, interpretation=result, sequence_result=req.sequence_result,
                       step_checks=req.step_checks, station_profiles=req.station_profiles, review_pass=1)
    llm = ScriptedResponseReviewer(replies)
    return asyncio.run(run_reviewer(rr, runs_root=tmp_path, settings=load_agent6_settings(), llm=llm)), llm


def test_agent5_accepts_a_valid_sequence_answer_and_sees_the_sequence(parts, tmp_path):
    req = request(*parts)
    llm = ScriptedInterpreter([auto_answer(req)])
    r = asyncio.run(run_interpreter(req, runs_root=tmp_path, settings=load_agent5_settings(), llm=llm))
    assert r.status == "ok" and r.attempts == 1
    system, human = llm.prompts[0][0].content, llm.prompts[0][1].content
    assert "## Several stations" in system
    assert '"sequence_result"' in human and '"step_checks"' in human and '"grid_result"' not in human


def test_agent6_edits_a_per_station_verdict(parts, tmp_path):
    req = request(*parts)
    answer = auto_answer(req)
    answer["points"][0]["text"] = "Station 2 on its own would be fine."           # a per-station verdict
    result = interpret(req, [answer], tmp_path)
    assert result.status == "ok"
    fix = {"field": "points[0].text", "new_value": "With every station, voltage stays between these values.",
           "kind": "factual", "reason": "One verdict covers the whole sequence; no per-station verdicts."}
    rr, llm = review(req, result, [{"outcome": "edited", "edits": [fix], "issue": None}], tmp_path)
    assert rr.status == "edited" and rr.interpretation.points[0].text == fix["new_value"]
    assert "## Several stations" in llm.prompts[0][0].content


def test_agent6_fixes_a_wrong_first_step_claim(parts, tmp_path):
    req = request(*parts)
    answer = auto_answer(req)
    answer["relative_summary"] = "Step 2 (bus 67) first overloaded line.l116."      # the step table says step 1
    result = interpret(req, [answer], tmp_path)
    fix = {"field": "relative_summary", "new_value": "Step 1 (bus 60) first overloaded line.l116.",
           "kind": "factual", "reason": "first_step of line.l116 is 1."}
    rr, _ = review(req, result, [{"outcome": "edited", "edits": [fix], "issue": None}], tmp_path)
    assert rr.status == "edited" and rr.interpretation.relative_summary == fix["new_value"]
    assert rr.edits[0].kind == "factual"


def test_a_request_is_one_kind_only(parts):
    from fixtures import load_grid_result
    with pytest.raises(ValueError):
        InterpretRequest(run_id="r", grid_result=load_grid_result("ok_600"), sequence_result=parts[0],
                         step_checks=parts[1], station_profiles=parts[2])


# ---------------------------------------------------------------- the Orchestrator


def test_a_completed_sequence_has_a_verdict(done, settings):
    fo = done.final_output
    assert (fo.run_status, fo.verdict_source, fo.notices) == ("completed", "agent5", [])
    assert "sequence_facts_only" not in json.dumps(fo.model_dump(mode="json"))
    assert any(e.route.startswith("-> agent5 (R-SEQ-COMPLETE)") for e in done.history)
    ids = [s.statement_id for s in fo.interpretation.required_statements]
    assert {"R-B2", "R-B4", "R-TX", "R-LIM", "R-SEQ"} <= set(ids)
    assert fo.steps_summary and len(fo.connection_summary.splitlines()) == 3
    assert fo.needs_review is False
    saved = json.loads((Path(settings.runs_dir) / done.run_id / "sequence" / "sequence_result.json")
                       .read_text(encoding="utf-8"))
    assert saved["limits"] and saved["caveats"]


def test_needs_review_at_any_step_reaches_the_final_output(settings):
    from agent4.testing.standin import ScriptedReviewer

    class FlagsStep2(ScriptedReviewer):          # Agent 4's LLM rates step 2's numbers implausible
        async def ainvoke(self, messages):
            self.ratings["overall"] = "implausible" if self.calls == 1 else "plausible"
            return await super().ainvoke(messages)

    s = run(stations("60", "67"), settings, make_agents(ScriptedGrid(*gr_chain(2)), reviewer=FlagsStep2()))
    fo = s.final_output
    assert fo.run_status == "completed" and fo.needs_review is True and "needs_review" in fo.notices
    assert "C-5" in [f.rule_id for f in fo.interpretation.rules_applied]


def _agent5_from(make_reply):
    """Agent 5's runner with a scripted LLM whose 3 replies come from make_reply(request, call)."""
    calls = {"n": 0}

    async def run5(req, *, runs_root, attempt):
        calls["n"] += 1
        reply = make_reply(req, calls["n"])
        return await run_interpreter(req, runs_root=runs_root, settings=load_agent5_settings(),
                                     llm=ScriptedInterpreter([reply] * 3), attempt=attempt)
    return run5, calls


def test_the_bounded_llm_after_agent5_in_a_sequence_may_only_rerun_agent5_or_stop(settings, monkeypatch):
    monkeypatch.setattr(nodes_module, "guidance_for", lambda result, req: None)
    run5, _ = _agent5_from(lambda req, n: {**auto_answer(req), "points": []} if n == 1 else auto_answer(req))
    router = ScriptedRouter({"action": "rerun_agent5", "reason": "try again"})
    agents = dc_replace(make_agents(ScriptedGrid(*gr_chain(2)), router=router), agent5=run5)
    s = run(stations("60", "67"), settings, agents)
    assert router.questions[0].allowed_actions == ["rerun_agent5", "stop"]
    assert s.final_output.run_status == "completed" and s.final_output.verdict_source == "agent5"


def test_a_back_to_pick_after_agent5_in_a_sequence_stops(settings, monkeypatch):
    monkeypatch.setattr(nodes_module, "guidance_for", lambda result, req: None)
    run5, _ = _agent5_from(lambda req, n: {**auto_answer(req), "points": []})
    router = ScriptedRouter({"action": "back_to_agent3", "reason": "study again"})
    agents = dc_replace(make_agents(ScriptedGrid(*gr_chain(2)), router=router), agent5=run5)
    s = run(stations("60", "67"), settings, agents)
    assert (s.final_output.stop_reason, s.final_output.verdict_source) == ("interpretation_failed", None)
    assert "input_value='back_to_agent3'" in s.history[-1].route        # outside the allowed list: a clean stop
    assert [e.agent for e in s.history].count("agent3") == 3            # the up-front check and 2 steps; no rerun


def test_rule_assigned_last_resort_on_a_sequence(settings):
    """A new overvoltage original vs final: V-A1 rules out 'good'; Agent 5 insists on 'good' every time."""
    chain = gr_chain(2)
    from agent3.models import VoltageViolation
    s2 = chain[1]
    wc = s2.with_charger.model_copy(update={
        "voltage_violations": [*s2.with_charger.voltage_violations,
                               VoltageViolation(node="83.2", value_pu=1.052, kind="overvoltage", level="primary")],
        "v_max_pu": max(s2.with_charger.v_max_pu, 1.052)})
    s2 = s2.model_copy(update={"with_charger": wc, "comparison": build_comparison(
        s2.baseline, wc, chain[0].largest_voltage_drop, chain[0].request.limits)})
    run5, calls = _agent5_from(lambda req, n: {**auto_answer(req), "verdict": "good", "limiting_factor": None})
    agents = dc_replace(make_agents(ScriptedGrid(chain[0], s2)), agent5=run5)
    s = run(stations("60", "67"), settings, agents)
    fo = s.final_output
    assert (fo.run_status, fo.verdict_source, fo.assigned_verdict) == ("completed", "rule_assigned", "bad")
    assert fo.assigned_reason.startswith("V-A1: 1 new overvoltage(s)") and "rule_assigned_verdict" in fo.notices
    assert fo.steps_summary and calls["n"] >= 2


def test_resume_during_agent5_in_a_sequence(settings):
    good = make_agents(ScriptedGrid(*gr_chain(2)))
    calls = {"n": 0}

    async def flaky5(req, *, runs_root, attempt):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("the machine went to sleep")
        return await good.agent5(req, runs_root=runs_root, attempt=attempt)

    agents = dc_replace(good, agent5=flaky5)
    run_id = "20261215T000000Z_seq5rs"
    with pytest.raises(ConnectionError):
        run(stations("60", "67"), settings, agents, run_id=run_id)
    final = asyncio.run(resume_evaluation(run_id, settings=settings, agents=agents))
    assert final.final_output.run_status == "completed" and final.final_output.verdict_source == "agent5"
    assert len(good.agent3.calls) == 2                       # no step repeated


# ---------------------------------------------------------------- recheck


def test_recheck_on_a_saved_sequence_reruns_agents_5_and_6_only(done, settings):
    out = asyncio.run(recheck(done.run_id, settings, standin=True))
    assert [e.agent for e in out["steps"]] == ["agent5", "agent6"]
    assert out["interpretation"].status == "ok" and out["review"].status == "approved"
    assert [c.step for c in out["step_checks"]] == [1, 2, 3]
    assert "R-SEQ" in [s.statement_id for s in out["final_interpretation"].required_statements]


def test_recheck_completes_a_sequence_result_written_before_stage_2(done, settings):
    path = Path(settings.runs_dir) / done.run_id / "sequence" / "sequence_result.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for key in ("limits", "caveats"):
        del data[key]
    for s in data["stations"]:
        del s["power_factor"]
    for r in data["step_table"]:
        del r["violation_counts"]
    path.write_text(json.dumps(data), encoding="utf-8")
    out = asyncio.run(recheck(done.run_id, settings, standin=True))
    assert out["interpretation"].status == "ok"
    assert "C-1" in [f.rule_id for f in out["interpretation"].rules_applied]      # the caveats came back


def test_recheck_of_a_sequence_through_the_entry_point(done, settings, capsys):
    from agent1.recheck import main as recheck_main
    assert recheck_main([done.run_id, "--standin"], settings=settings) == 0
    out = capsys.readouterr().out
    assert "Agent 4 (each step's saved result; not rerun):" in out and "step 3 (bus 76): proceed" in out
    assert "R-SEQ:" in out


# ---------------------------------------------------------------- stand-in runs through the real PowerMCP server


def _standin_run(settings, tmp_path, capfd, buses, model_file):
    f = tmp_path / "stations.json"
    f.write_text(json.dumps(stations(*buses)["stations"]))
    code = main(["--stations-file", str(f), "--model-file", str(model_file), "--standin"], settings=settings)
    out = capfd.readouterr().out
    assert code == 0, out
    run_dir = next(Path(settings.runs_dir).iterdir())
    fo = json.loads((run_dir / "orchestrator" / "final_output.json").read_text(encoding="utf-8"))
    history = json.loads((run_dir / "orchestrator" / "history.json").read_text(encoding="utf-8"))
    assert fo["run_status"] == "completed" and fo["verdict_source"] == "agent5", out
    assert "sequence_facts_only" not in fo["notices"]
    assert any((e.get("route") or "").startswith("-> agent5 (R-SEQ-COMPLETE)") for e in history)
    assert "\nVerdict: " in out and "R-SEQ:" in out
    return run_dir, fo


@needs_feeder
def test_standin_three_stations_on_the_123_bus(settings, tmp_path, capfd):
    _standin_run(settings, tmp_path, capfd, BUSES, A3.test_feeder)


@needs_8500
def test_standin_three_stations_on_the_8500(settings, tmp_path, capfd):
    _standin_run(settings, tmp_path, capfd, ("m1047325", "m1026891", "m1069468"), FEEDER_8500)


@needs_feeder
def test_standin_sequence_then_recheck(settings, tmp_path, capfd):
    run_dir, _ = _standin_run(settings, tmp_path, capfd, ("60", "67"), A3.test_feeder)
    out = asyncio.run(recheck(run_dir.name, settings, standin=True))
    assert out["interpretation"].status == "ok" and [e.agent for e in out["steps"]] == ["agent5", "agent6"]
