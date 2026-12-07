"""Offline tests for the Reviewer's routes through the Orchestrator's graph (Agent 6 contract §10). Stand-in agents:
no LLM, no grid. Agents 4, 5 and 6 are their real runners with scripted LLMs.

    python -m pytest agent1/testing/test_review.py -q
"""

from __future__ import annotations

import asyncio
import json

import pytest

from agent1.escalation import REVIEW_FAILED_GUIDANCE
from agent1.graph import build_graph, resume_evaluation, run_evaluation, run_evaluation_levels, sqlite_checkpointer
from agent1.settings import load_settings
from agent5.testing.standin import ScriptedInterpreter
from agent5.testing.test_interpreter import valid_2400, valid_600
from agent6.testing.standin import APPROVE, ScriptedResponseReviewer
from state import RunState

from agent1.testing.standins import FEEDER, ScriptedGrid, dev_form, gr_ok, make_agents, rules_for

REASON = "The relative summary argues from the unchanged baseline thermal overloads and never names the new ones."
ISSUE = {"outcome": "major_issue", "edits": [], "issue": {"reason": REASON}}
LOCKED_EDIT = {"outcome": "edited", "edits": [{"field": "verdict", "new_value": "bad", "kind": "factual",
                                               "reason": "x"}], "issue": None}


def edit_summary(text: str) -> dict:
    return {"outcome": "edited", "edits": [{"field": "summary", "new_value": text, "kind": "clarity",
                                            "reason": "shorter"}], "issue": None}


@pytest.fixture
def settings(tmp_path):
    return load_settings(default_model_file=FEEDER, runs_dir=tmp_path / "runs", retry_wait_seconds=0.5,
                         checkpoint_path=tmp_path / "checkpoints.sqlite")


def run(settings, *, answers, reviews, case="ok_600", run_id=None) -> tuple[RunState, ScriptedInterpreter,
                                                                         ScriptedResponseReviewer]:
    interpreter = ScriptedInterpreter(answers)
    reviewer = ScriptedResponseReviewer(reviews)
    agents = make_agents(ScriptedGrid(gr_ok(case)), interpreter=interpreter, response_reviewer=reviewer)
    s = asyncio.run(run_evaluation(dev_form(case), settings=settings, agents=agents, run_id=run_id))
    return s, interpreter, reviewer


def answers(case: str = "ok_600", n: int = 2) -> list[dict]:
    """Agent 5 answers that pass its checks, told apart by their summaries ('Answer 1: ...', 'Answer 2: ...')."""
    base = (valid_600 if case == "ok_600" else valid_2400)(rules_for(case))
    return [{**base, "summary": f"Answer {i + 1}: {base['summary']}"} for i in range(n)]


def steps(s: RunState) -> list[tuple[str, int, str]]:
    return [(e.agent, e.attempt, e.outcome) for e in s.history]


def routes(s: RunState, agent: str) -> list[str]:
    return [e.route for e in s.history if e.agent == agent]


# ---------------------------------------------------------------- approved / edited (either pass)


def test_edited_response_is_the_final_answer(settings):
    s, _, _ = run(settings, answers=answers(n=1), reviews=[edit_summary("Voltage stays within limits.")])
    fo = s.final_output
    assert fo.run_status == "completed" and fo.notices == [] and fo.verdict_source == "agent5"
    assert fo.interpretation == s.review.interpretation and fo.interpretation.summary == "Voltage stays within limits."
    assert s.interpretation.summary.startswith("Answer 1")                 # Agent 5's slot keeps its own reply
    assert routes(s, "agent6") == ["-> end (R-A6-EDITED)"] and s.history[-1].note == "1 edit(s): summary (clarity)"
    saved = json.loads((settings.runs_dir / s.run_id / "orchestrator" / "final_output.json").read_text(encoding="utf-8"))
    assert saved["interpretation"]["summary"] == "Voltage stays within limits."


# ---------------------------------------------------------------- pass 1: major issue or failed -> Agent 5 once more


def test_major_issue_on_pass_1_reruns_agent5_with_the_reason_then_pass_2_approves(settings):
    s, interpreter, reviewer = run(settings, answers=answers(), reviews=[ISSUE, APPROVE])
    fo = s.final_output
    assert steps(s) == [("orchestrator", 1, "ok"), ("agent3", 1, "ok"), ("agent4", 1, "proceed"), ("agent5", 1, "ok"),
                        ("agent6", 1, "major_issue"), ("agent5", 2, "ok"), ("agent6", 2, "approved")]
    assert routes(s, "agent6") == ["back to agent5 (R-A6-ISSUE-PASS1)", "-> end (R-A6-APPROVED)"]
    assert fo.run_status == "completed" and fo.notices == [] and fo.interpretation.summary.startswith("Answer 2")
    assert s.interpretation.guidance_used == REASON and REASON in interpreter.prompts[1][1].content
    assert [e.note for e in s.history if e.agent == "agent5"][-1] == f"guidance: {REASON}"
    assert s.counters.model_dump() == {"agent3_reruns": 0, "agent5_reruns": 1, "reroutes": 1}
    assert (s.review.review_pass, s.review_pass) == (2, 2)
    assert "pass 2 (the last one)" in reviewer.prompts[1][1].content
    folder = settings.runs_dir / s.run_id
    assert (folder / "agent5" / "attempt_2" / "transcript.jsonl").is_file()
    assert (folder / "agent6" / "transcript.jsonl").is_file() and (folder / "agent6" / "attempt_2" / "transcript.jsonl").is_file()


@pytest.mark.parametrize("pass1,kind", [([LOCKED_EDIT] * 3, "output"), ([RuntimeError("529 overloaded")] * 3, "service")])
def test_failed_review_on_pass_1_reruns_agent5_with_the_template_note(pass1, kind, settings):
    s, interpreter, _ = run(settings, answers=answers(), reviews=pass1 + [edit_summary("Short.")])
    assert steps(s)[4:] == [("agent6", 1, "failed"), ("agent5", 2, "ok"), ("agent6", 2, "edited")]
    assert routes(s, "agent6")[0] == "back to agent5 (R-A6-FAILED-PASS1)"
    assert s.history[4].note == f"review failed ({kind})"
    assert s.interpretation.guidance_used == REVIEW_FAILED_GUIDANCE == (
        "Agent 6 could not produce a valid review of this response; write it again, clearly and checked against "
        "the data.")
    assert s.final_output.interpretation.summary == "Short." and s.final_output.notices == []


# ---------------------------------------------------------------- pass 2: no further rerun, a notice instead


def test_major_issue_on_pass_2_delivers_agent5s_reply_with_review_flagged_issue(settings):
    s, _, _ = run(settings, answers=answers(), reviews=[ISSUE, ISSUE])
    fo = s.final_output
    assert routes(s, "agent6") == ["back to agent5 (R-A6-ISSUE-PASS1)",
                                   "-> end (R-A6-ISSUE-PASS2); notice review_flagged_issue"]
    assert fo.run_status == "completed" and fo.notices == ["review_flagged_issue"]
    assert fo.interpretation == s.interpretation and fo.interpretation.summary.startswith("Answer 2")   # as written
    assert s.counters.agent5_reruns == 1 and [a for a, _, _ in steps(s)].count("agent5") == 2


@pytest.mark.parametrize("pass2", [[LOCKED_EDIT] * 3, [RuntimeError("timeout")] * 3])
def test_failed_review_on_pass_2_delivers_agent5s_reply_with_review_unavailable(pass2, settings):
    s, _, _ = run(settings, answers=answers(), reviews=[ISSUE] + pass2)
    fo = s.final_output
    assert routes(s, "agent6")[-1] == "-> end (R-A6-FAILED-PASS2); notice review_unavailable"
    assert fo.notices == ["review_unavailable"] and fo.interpretation.summary.startswith("Answer 2")


def test_the_final_output_rounds_numbers_on_the_review_unavailable_path(settings):
    """Code rounding applies to whatever is delivered, here Agent 5's reply after a failed second review; Agent 5's
    slot and the transcripts keep the exact text."""
    v = gr_ok().with_charger.v_min_pu
    second = {**answers(n=2)[1], "summary": f"Answer 2: the minimum is {v} pu."}
    s, _, _ = run(settings, answers=[answers(n=1)[0], second], reviews=[ISSUE] + [LOCKED_EDIT] * 3)
    fo = s.final_output
    assert fo.notices == ["review_unavailable"]
    assert fo.interpretation.summary == f"Answer 2: the minimum is {v:.4f} pu."
    assert s.interpretation.summary == f"Answer 2: the minimum is {v} pu."
    saved = json.loads((settings.runs_dir / s.run_id / "orchestrator" / "final_output.json").read_text(encoding="utf-8"))
    assert saved["interpretation"]["summary"] == fo.interpretation.summary


# ---------------------------------------------------------------- the review-driven Agent 5 rerun fails


@pytest.mark.parametrize("rerun,kind", [
    ([{"verdict": "good", "confidence": "high"}] * 3, "output"),     # not a valid submission: every attempt fails
    ([RuntimeError("429")] * 3, "service"),
])
def test_failed_review_driven_rerun_delivers_the_pass_1_response(rerun, kind, settings):
    s, interpreter, reviewer = run(settings, answers=answers(n=1) + rerun, reviews=[ISSUE])
    fo = s.final_output
    assert steps(s)[3:] == [("agent5", 1, "ok"), ("agent6", 1, "major_issue"), ("agent5", 2, "failed")]
    assert routes(s, "agent5")[-1] == "-> end (R-A5-REVIEW-RERUN-FAILED); notice review_flagged_issue"
    assert fo.run_status == "completed" and fo.verdict_source == "agent5" and fo.notices == ["review_flagged_issue"]
    assert fo.interpretation == s.flagged_interpretation and fo.interpretation.summary.startswith("Answer 1")
    assert s.interpretation.status == "failed" and s.interpretation.failure.failure_type == kind   # kept for tracing
    assert "escalate" not in " ".join(e.route for e in s.history) and reviewer.calls == 1          # no ladder, no pass 2
    assert interpreter.calls == 4 and s.counters.agent5_reruns == 1


def test_failed_review_on_pass_1_then_failed_rerun_uses_review_unavailable(settings):
    """No review found an issue, so the pass-1 response goes out with review_unavailable, not review_flagged_issue."""
    s, _, _ = run(settings, answers=answers(n=1) + [RuntimeError("x")] * 3, reviews=[RuntimeError("y")] * 3)
    assert routes(s, "agent5")[-1] == "-> end (R-A5-REVIEW-RERUN-FAILED-NO-REVIEW); notice review_unavailable"
    assert s.final_output.notices == ["review_unavailable"]
    assert s.final_output.interpretation == s.flagged_interpretation
    assert s.final_output.interpretation.summary.startswith("Answer 1")


# ---------------------------------------------------------------- the limits (§2.6)


def test_review_rerun_counts_against_the_agent5_limit_and_delivers_rather_than_stops(settings):
    """Agent 5 used both its reruns in the escalation (two service failures), so the review can't rerun it: the
    pass-1 response goes out with review_flagged_issue."""
    first = answers(n=1)
    s, interpreter, reviewer = run(settings, answers=[RuntimeError("429")] * 6 + first, reviews=[ISSUE])
    fo = s.final_output
    assert s.counters.model_dump() == {"agent3_reruns": 0, "agent5_reruns": 2, "reroutes": 2}
    assert routes(s, "agent6") == ["back to agent5 (R-A6-ISSUE-PASS1); limit reached: Agent 5 reruns (2) -> end with "
                                   "notice review_flagged_issue"]
    assert fo.run_status == "completed" and fo.notices == ["review_flagged_issue"] and fo.stop_reason is None
    assert fo.interpretation == s.interpretation and fo.interpretation.summary.startswith("Answer 1")
    assert reviewer.calls == 1 and [a for a, _, _ in steps(s)].count("agent5") == 3


def test_review_rerun_counts_against_the_total_reroutes(settings):
    settings = settings.model_copy(update={"max_agent5_reruns": 5, "max_reroutes": 1})
    s, _, _ = run(settings, answers=[RuntimeError("429")] * 3 + answers(n=1), reviews=[RuntimeError("down")] * 3)
    # a failed review (not a major issue) past a limit: review_unavailable
    assert routes(s, "agent6")[0].endswith("limit reached: total reroutes (1) -> end with notice review_unavailable")
    assert s.final_output.notices == ["review_unavailable"] and s.counters.reroutes == 1


def test_only_one_review_driven_rerun_per_run(settings):
    s, _, reviewer = run(settings, answers=answers(), reviews=[ISSUE, ISSUE])
    assert s.counters.agent5_reruns == 1 and reviewer.calls == 2 and s.final_output.notices == ["review_flagged_issue"]


# ---------------------------------------------------------------- guidance: the number check (§2.7)


def test_a_reason_with_a_number_not_in_the_input_is_dropped(settings):
    bad = {**ISSUE, "issue": {"reason": "The summary should say the voltage fell to 0.93 pu."}}
    s, interpreter, _ = run(settings, answers=answers(), reviews=[bad, APPROVE])
    assert s.interpretation.guidance_used is None and "0.93" not in interpreter.prompts[1][1].content
    assert routes(s, "agent6")[0] == ("back to agent5 (R-A6-ISSUE-PASS1); reason rejected (numbers not in the input: "
                                      "0.93), rerun without guidance")
    assert s.final_output.run_status == "completed" and s.counters.agent5_reruns == 1


def test_a_reason_with_exact_data_numbers_is_passed_on(settings):
    v = gr_ok().with_charger.v_min_pu                   # a data value, every digit
    reason = f"The summary misstates the minimum voltage; the data gives {v} pu."
    s, _, _ = run(settings, answers=answers(), reviews=[{**ISSUE, "issue": {"reason": reason}}, APPROVE])
    assert s.interpretation.guidance_used == reason


def test_a_reason_with_a_rounded_data_value_is_passed_on(settings):
    v = gr_ok().with_charger.v_min_pu
    shown = round(v, 4)
    assert shown != v                                   # not an exact data value: only the rounding lets it pass
    reason = f"The summary misstates the minimum voltage; the data gives {shown} pu."
    s, _, _ = run(settings, answers=answers(), reviews=[{**ISSUE, "issue": {"reason": reason}}, APPROVE])
    assert s.interpretation.guidance_used == reason


def test_a_reason_with_a_magnitude_of_a_data_value_is_passed_on(settings):
    delta = gr_ok().comparison.charger_bus_delta_v_pu["1"]
    assert delta < 0                                    # the data holds the signed change
    reason = f"The relative summary says the chosen bus fell by {round(-delta, 4)} pu but blames the wrong phase."
    s, _, _ = run(settings, answers=answers(), reviews=[{**ISSUE, "issue": {"reason": reason}}, APPROVE])
    assert s.interpretation.guidance_used == reason


def test_a_reason_with_agent_names_rule_ids_and_element_names_is_passed_on(settings):
    reason = ("Agent 4 raised C-1 (Q2 unsure) and rule V-A1 fired for node 63.1, but the summary blames line.l115 "
              "and regulator reg4a and never names the new undervoltage.")
    s, _, _ = run(settings, answers=answers(), reviews=[{**ISSUE, "issue": {"reason": reason}}, APPROVE])
    assert s.interpretation.guidance_used == reason
    assert routes(s, "agent6")[0] == "back to agent5 (R-A6-ISSUE-PASS1)"


def _request(gr, tmp_path):
    """Agent 5's input for a GridResult (Agent 4's real runner with its scripted reviewer)."""
    from agent1.testing.standins import PROFILES
    from agent4.models import CheckRequest
    from agent4.runner import run_result_checker
    from agent4.settings import load_settings as load4
    from agent4.testing.standin import ScriptedReviewer
    from agent5.models import InterpretRequest
    from station import StationProfile
    profile = StationProfile(**PROFILES["ok_600"])
    cr = asyncio.run(run_result_checker(CheckRequest(run_id="x", grid_result=gr, station_profile=profile),
                                        runs_root=tmp_path, settings=load4(), llm=ScriptedReviewer()))
    return InterpretRequest(run_id="x", grid_result=gr, check_result=cr, station_profile=profile)


def test_identifier_digits_do_not_count_but_an_invented_number_still_does(tmp_path):
    """8500-style names (a dash and digits after the name, a dotted node) whose digits read as standalone numbers."""
    from agent1.escalation import guidance_numbers_not_in_input, input_names, strip_identifiers
    from agent5.checks import _walk_numbers
    gr = gr_ok()
    wc = gr.with_charger
    rows = [wc.thermal_violations[0].model_copy(update={"element": "line.ln6291242-17"})] + wc.thermal_violations[1:]
    gr = gr.model_copy(update={"with_charger": wc.model_copy(update={"thermal_violations": rows})})
    request = _request(gr, tmp_path)
    names = input_names(request)
    assert {"line.ln6291242-17", "ln6291242-17", "60.1", "reg4a"} <= names and "1" not in names
    reason = "Agent 4 and rule V-A1 point to line.ln6291242-17; Ln6291242-17 is new, as are C04 and R-B4."
    left: set[float] = set()
    _walk_numbers(strip_identifiers(reason, names), left)
    assert left == set()                                  # no digit of an identifier is read as a number
    assert guidance_numbers_not_in_input(reason, request) == []
    assert guidance_numbers_not_in_input(reason + " It fell to 0.913 pu.", request) == [0.913]
    stripped = strip_identifiers("Agent 6, V-A1, C-1, C04, Q2, R-LIM, F-A11, sx2748781a.1, 150r.2.",
                                 {"sx2748781a.1", "150r.2"})
    found: set[float] = set()
    _walk_numbers(stripped, found)
    assert found == set()


# ---------------------------------------------------------------- clearing (§2.8) and checkpoints


def _history(settings, agents, form):
    async def go():
        async with sqlite_checkpointer(settings.checkpoint_file()) as cp:
            final = await run_evaluation(form, settings=settings, agents=agents, checkpointer=cp)
            graph = build_graph(settings, agents, cp)
            snaps = [snap async for snap in graph.aget_state_history({"configurable": {"thread_id": final.run_id}})]
        return final, list(reversed(snaps))
    return asyncio.run(go())


def test_the_review_driven_rerun_clears_the_review_slot_and_keeps_the_pass_1_response(settings):
    agents = make_agents(ScriptedGrid(gr_ok()), interpreter=ScriptedInterpreter(answers()),
                         response_reviewer=ScriptedResponseReviewer([ISSUE, APPROVE]))
    final, snaps = _history(settings, agents, dev_form())
    before = next(s for s in snaps if s.next == ("agent5",) and s.values.get("attempts", {}).get("agent6") == 1)
    v = before.values
    assert v["review"] is None and v["review_pass"] == 2 and v["agent5_guidance"] == REASON
    assert v["flagged_interpretation"].summary.startswith("Answer 1")
    assert v["interpretation"] == v["flagged_interpretation"]          # the target's own slot stays until replaced
    assert v["grid_result"] is not None and v["check_result"] is not None   # clearing only goes downstream
    assert final.final_output.interpretation.summary.startswith("Answer 2")


def test_a_run_interrupted_before_pass_2_resumes_from_its_checkpoint(settings):
    calls = {"n": 0}
    base = make_agents(ScriptedGrid(gr_ok()), interpreter=ScriptedInterpreter(answers()),
                       response_reviewer=ScriptedResponseReviewer([ISSUE, APPROVE]))
    real6 = base.agent6

    async def flaky6(request, *, runs_root, attempt):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ConnectionError("the machine went to sleep")
        return await real6(request, runs_root=runs_root, attempt=attempt)

    base.agent6 = flaky6
    run_id = "20261207T000000Z_review"
    with pytest.raises(ConnectionError):
        asyncio.run(run_evaluation(dev_form(), settings=settings, agents=base, run_id=run_id))
    final = asyncio.run(resume_evaluation(run_id, settings=settings, agents=base))
    assert final.final_output.run_status == "completed" and final.review.review_pass == 2
    assert final.final_output.interpretation.summary.startswith("Answer 2") and calls["n"] == 3


# ---------------------------------------------------------------- no review for a rule-assigned verdict


def test_a_rule_assigned_verdict_skips_agent6(settings):
    forbidden = {**valid_2400(rules_for("ok_2400")), "verdict": "good"}
    s, _, reviewer = run(settings, answers=[forbidden] * 9, reviews=None, case="ok_2400")
    fo = s.final_output
    assert fo.verdict_source == "rule_assigned" and fo.notices == ["rule_assigned_verdict"]
    assert "agent6" not in [a for a, _, _ in steps(s)] and reviewer.calls == 0 and s.review is None


def test_a_stop_never_reaches_agent6(settings):
    from agent1.testing.standins import gr_fail
    reviewer = ScriptedResponseReviewer()
    agents = make_agents(ScriptedGrid(gr_fail("bus_not_found", "bus_check", "no bus")), response_reviewer=reviewer)
    s = asyncio.run(run_evaluation(dev_form(), settings=settings, agents=agents))
    assert s.final_output.stop_reason == "bus_not_found" and s.final_output.notices == [] and reviewer.calls == 0


# ---------------------------------------------------------------- load levels: one review per level


def test_each_load_level_is_reviewed(settings, tmp_path):
    model = tmp_path / "OpenDSS" / "123Bus" / "IEEE123Master.dss"
    model.parent.mkdir(parents=True)
    model.write_text("Clear\n", encoding="utf-8")
    settings = settings.model_copy(update={"allowed_roots": [(tmp_path / "OpenDSS").as_posix()]})
    reviewer = ScriptedResponseReviewer()
    agents = make_agents(ScriptedGrid(gr_ok(), gr_ok(), gr_ok()), interpreter=ScriptedInterpreter(answers(n=3)),
                         response_reviewer=reviewer)
    out = asyncio.run(run_evaluation_levels(dev_form(model_file=model.as_posix(), load_levels="standard"),
                                            settings=settings, agents=agents))
    assert [lr.state.history[-1].agent for lr in out.levels] == ["agent6"] * 3 and reviewer.calls == 3
    assert all(lr.state.final_output.notices == [] for lr in out.levels)
