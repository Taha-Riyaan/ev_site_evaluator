"""Offline tests for the Orchestrator's LangGraph wiring (phase 4). Stand-in agents: no LLM, no grid.

    python -m pytest agent1/testing -q
"""

from __future__ import annotations

import asyncio
import json

import pytest

import agent1.nodes as nodes_module
from agent1.agents import default_agents
from agent1.graph import build_graph, resume_evaluation, run_evaluation, sqlite_checkpointer
from agent1.settings import load_settings
from agent4.testing.standin import ScriptedReviewer
from agent5.testing.standin import ScriptedInterpreter
from agent5.testing.test_interpreter import valid_2400, valid_600
from state import RunState

from agent1.testing.standins import (
    FEEDER, ScriptedGrid, ScriptedRouter, dev_form, gr_broken, gr_fail, gr_ok, make_agents, rules_for,
)


@pytest.fixture
def settings(tmp_path):
    return load_settings(default_model_file=FEEDER, runs_dir=tmp_path / "runs", retry_wait_seconds=0.5,
                         checkpoint_path=tmp_path / "checkpoints.sqlite")


def run(form, settings, agents, run_id=None) -> RunState:
    return asyncio.run(run_evaluation(form, settings=settings, agents=agents, run_id=run_id))


def steps(state: RunState) -> list[tuple[str, int, str]]:
    return [(e.agent, e.attempt, e.outcome) for e in state.history]


def good_interpreter(case="ok_600", reviewer=None) -> ScriptedInterpreter:
    ev = rules_for(case, reviewer)
    return ScriptedInterpreter([(valid_600 if case == "ok_600" else valid_2400)(ev)])


# ---------------------------------------------------------------- the normal path


def test_normal_path_completes(settings):
    grid = ScriptedGrid(gr_ok())
    s = run(dev_form(), settings, make_agents(grid, interpreter=good_interpreter()))
    fo = s.final_output
    assert fo.run_status == "completed" and fo.verdict_source == "agent5" and fo.interpretation == s.interpretation
    assert fo.interpretation.verdict == "good" and fo.notices == [] and fo.steps == 5      # not_reviewed is gone
    assert steps(s) == [("orchestrator", 1, "ok"), ("agent3", 1, "ok"), ("agent4", 1, "proceed"), ("agent5", 1, "ok"),
                        ("agent6", 1, "approved")]
    assert s.history[0].route == "-> agent3 (R-INTAKE-OK)"
    assert [e.route for e in s.history][-2:] == ["-> agent6 (R-A5-OK)", "-> end (R-A6-APPROVED)"]
    assert s.counters.model_dump() == {"agent3_reruns": 0, "agent5_reruns": 0, "reroutes": 0}
    assert s.review.status == "approved" and s.review.interpretation == s.interpretation and s.followups == []
    assert grid.calls[0]["request"].charger.kw == 600.0 and grid.calls[0]["request"].model_file == FEEDER


def test_needs_review_reaches_the_final_output(settings):
    reviewer = ScriptedReviewer(ratings={"Q3": "implausible"})
    ev = rules_for("ok_600", reviewer)          # V-C2, C-1, C-2, C-5: marginal or bad, low confidence only
    gr = gr_ok()
    answer = {**valid_600(ev), "verdict": "marginal", "confidence": "low",
              "limiting_factor": {"element": "reg1a", "kind": "other", "value": gr.with_charger.v_max_pu,
                                  "description": "The numbers were flagged for review."}}
    s = run(dev_form(), settings, make_agents(ScriptedGrid(gr), reviewer=reviewer,
                                              interpreter=ScriptedInterpreter([answer])))
    fo = s.final_output
    assert fo.run_status == "completed" and (fo.interpretation.verdict, fo.interpretation.confidence) == ("marginal", "low")
    assert s.check_result.needs_review and fo.needs_review and fo.notices == ["needs_review"]


# ---------------------------------------------------------------- every stop route in Â§2.4


@pytest.mark.parametrize("form,stop_reason,status", [
    (dev_form(station_profile=None), "invalid_input", "stopped"),
    ({"station_profile": dev_form()["station_profile"]}, "invalid_input", "stopped"),   # no bus
    (dev_form(bus="   "), "invalid_input", "stopped"),
    ({"bus": "60", "station_profile": {"station_type": "level2_home", "ports": 1, "kw_per_port": 7.2}},
     "invalid_input", "stopped"),   # level2_home was removed (2026-11-30): an unknown station type
])
def test_intake_stops_before_any_agent(form, stop_reason, status, settings):
    grid = ScriptedGrid()
    s = run(form, settings, make_agents(grid))
    assert (s.final_output.run_status, s.final_output.stop_reason) == (status, stop_reason)
    assert steps(s) == [("orchestrator", 1, stop_reason)] and grid.calls == []


AGENT3_STOPS = [
    (gr_fail("model_not_found", "compile", "model file not found: x.dss"), "setup_problem", "failed"),
    (gr_fail("compile_failed", "compile", "compile error"), "setup_problem", "failed"),
    (gr_fail("bus_not_found", "bus_check", "bus '999' not found"), "bus_not_found", "stopped"),
    (gr_fail("phase_mismatch", "bus_check", "bus '26' has nodes [1, 3]"), "phase_mismatch", "stopped"),
    (gr_fail("multiple_service_transformers", "bus_check", "Bus 60 feeds several buildings. Rerun with one of these "
             "building buses: b1, b2"), "multiple_service_transformers", "stopped"),
    (gr_fail("bus_level_not_supported", "bus_check", "bus '610' is a low-voltage bus"), "bus_level_not_supported",
     "stopped"),
    (gr_fail("station_too_large", "bus_check", "above the largest standard pad-mounted transformer"),
     "station_too_large", "stopped"),
    (gr_fail("base_not_converged", "baseline", "baseline did not converge"), "base_not_converged", "stopped"),
    (gr_fail("charger_not_converged", "charger_run", "did not converge"), "charger_not_converged", "stopped"),
    (gr_fail("unexpected_error", "submission", "submission failed validation 3 times"), "grid_study_failed", "failed"),
    (gr_fail("unexpected_error", "agent_loop", "agent stopped without calling submit_result"), "grid_study_failed",
     "failed"),
]


@pytest.mark.parametrize("gr,stop_reason,status", AGENT3_STOPS)
def test_agent3_stops(gr, stop_reason, status, settings):
    grid = ScriptedGrid(gr)
    s = run(dev_form(), settings, make_agents(grid))
    fo = s.final_output
    assert (fo.run_status, fo.stop_reason) == (status, stop_reason) and fo.user_message
    assert len(grid.calls) == 1 and steps(s)[-1] == ("agent3", 1, gr.status)
    assert s.counters.reroutes == 0


def test_charger_not_converged_states_no_cause(settings):
    s = run(dev_form(), settings, make_agents(ScriptedGrid(gr_fail("charger_not_converged", "charger_run", "x"))))
    assert s.final_output.user_message.startswith("The feeder could not be solved with this charger")


@pytest.mark.parametrize("status", ["charger_add_failed", "step_limit_reached"])
def test_agent3_rerun_once_then_ok(status, settings):
    grid = ScriptedGrid(gr_fail(status, "charger_add", "x"), gr_ok())
    s = run(dev_form(), settings, make_agents(grid, interpreter=good_interpreter()))
    assert s.final_output.run_status == "completed" and len(grid.calls) == 2
    assert s.counters.model_dump() == {"agent3_reruns": 1, "agent5_reruns": 0, "reroutes": 1}
    assert [c["run_dir"].name for c in grid.calls] == ["agent3", "attempt_2"]
    assert all(c["run_id"] == s.run_id for c in grid.calls)


def test_agent3_llm_call_failure_waits_and_retries(settings):
    agents = make_agents(ScriptedGrid(gr_fail("unexpected_error", "agent_loop", "LLM call failed: 529",
                                              llm_call_failed=True), gr_ok()), interpreter=good_interpreter())
    s = run(dev_form(), settings, agents)
    assert s.final_output.run_status == "completed" and agents.sleep.waits == [0.5]
    assert s.history[1].route == "wait, then retry agent3 (R-A3-UNEXPECTED-LLM-CALL)"


def test_agent4_blocked_reruns_agent3_once(settings):
    grid = ScriptedGrid(gr_broken(), gr_ok())
    s = run(dev_form(), settings, make_agents(grid, interpreter=good_interpreter()))
    assert s.final_output.run_status == "completed" and len(grid.calls) == 2
    assert steps(s)[2:5] == [("agent4", 1, "blocked"), ("agent3", 2, "ok"), ("agent4", 2, "proceed")]
    assert s.counters.agent3_reruns == 1 and s.counters.reroutes == 1


def test_agent4_blocked_again_stops_with_blocked_by_checker(settings):
    grid = ScriptedGrid(gr_broken(), gr_broken())
    s = run(dev_form(), settings, make_agents(grid))
    fo = s.final_output
    assert (fo.run_status, fo.stop_reason) == ("stopped", "blocked_by_checker") and len(grid.calls) == 2
    assert "C09" in fo.user_message and "1.06 > 1.05" in fo.user_message
    assert s.history[-1].route.endswith("limit reached: Agent 3 reruns (1) -> stop: blocked_by_checker")


# ---------------------------------------------------------------- limits


def test_agent3_that_keeps_failing_stops_at_the_limit(settings):
    grid = ScriptedGrid(gr_fail("charger_add_failed", "charger_add", "add failed"),
                        gr_fail("charger_add_failed", "charger_add", "add failed again"))
    s = run(dev_form(), settings, make_agents(grid))
    fo = s.final_output
    assert (fo.run_status, fo.stop_reason) == ("stopped", "limit_reached") and len(grid.calls) == 2
    assert "Agent 3 reruns (1)" in fo.user_message
    assert "the grid study couldn't add the charger to the feeder model (add failed again)" in fo.user_message


def test_agent5_reruns_stop_at_2(settings):
    interpreter = ScriptedInterpreter([RuntimeError("429")] * 9)  # 3 runs x 3 attempts, all service errors
    agents = make_agents(ScriptedGrid(gr_ok()), interpreter=interpreter)
    s = run(dev_form(), settings, agents)
    assert [a for a, _, _ in steps(s)].count("agent5") == 3 and s.counters.agent5_reruns == 2
    assert s.final_output.stop_reason == "service_unavailable" and s.final_output.run_status == "failed"
    assert agents.sleep.waits == [0.5, 0.5]                          # held off before each service rerun


def test_total_reroutes_stop_at_3(settings):
    settings = settings.model_copy(update={"max_agent5_reruns": 10})
    interpreter = ScriptedInterpreter([RuntimeError("429")] * 12)
    s = run(dev_form("ok_2400"), settings, make_agents(ScriptedGrid(gr_ok("ok_2400")), interpreter=interpreter))
    assert s.counters.reroutes == 3 and [a for a, _, _ in steps(s)].count("agent5") == 4
    assert "limit reached: total reroutes (3)" in s.history[-1].route
    assert s.final_output.verdict_source == "rule_assigned"         # V-A1 fired, so the last resort applies


# ---------------------------------------------------------------- clearing (Â§2.8), from the checkpoint history


def _history(settings, agents, form):
    async def go():
        async with sqlite_checkpointer(settings.checkpoint_file()) as cp:
            final = await run_evaluation(form, settings=settings, agents=agents, checkpointer=cp)
            graph = build_graph(settings, agents, cp)
            snaps = [snap async for snap in graph.aget_state_history({"configurable": {"thread_id": final.run_id}})]
        return final, list(reversed(snaps))
    return asyncio.run(go())


def test_going_back_to_agent3_clears_the_later_slots(settings):
    agents = make_agents(ScriptedGrid(gr_broken(), gr_ok()), interpreter=good_interpreter())
    final, snaps = _history(settings, agents, dev_form())
    before_rerun = next(s for s in snaps if s.next == ("agent3",) and s.values.get("attempts", {}).get("agent3") == 1
                        and s.values.get("attempts", {}).get("agent4") == 1)
    assert before_rerun.values["check_result"] is None and before_rerun.values["interpretation"] is None
    assert before_rerun.values["grid_result"] is not None              # the target's own slot stays until replaced
    assert final.final_output.run_status == "completed"


def test_an_agent5_rerun_leaves_agent3_and_agent4_alone(settings):
    interpreter = ScriptedInterpreter([RuntimeError("429")] * 3 + [valid_600(rules_for("ok_600"))])
    final, snaps = _history(settings, make_agents(ScriptedGrid(gr_ok()), interpreter=interpreter), dev_form())
    before_rerun = next(s for s in snaps if s.next == ("agent5",) and s.values.get("attempts", {}).get("agent5") == 1)
    assert before_rerun.values["grid_result"] is not None and before_rerun.values["check_result"] is not None
    assert final.final_output.run_status == "completed" and final.counters.agent5_reruns == 1


# ---------------------------------------------------------------- the Agent 5 escalation (Â§2.5)


def test_service_failure_then_success(settings):
    interpreter = ScriptedInterpreter([RuntimeError("timeout")] * 3 + [valid_600(rules_for("ok_600"))])
    s = run(dev_form(), settings, make_agents(ScriptedGrid(gr_ok()), interpreter=interpreter))
    assert s.final_output.run_status == "completed" and s.final_output.verdict_source == "agent5"
    assert [e.route for e in s.history if e.agent == "orchestrator"][-1] == "wait, then rerun agent5 (escalation)"


def test_output_failure_with_guidance_then_success(settings):
    good = valid_2400(rules_for("ok_2400"))
    interpreter = ScriptedInterpreter([{**good, "verdict": "good"}] * 3 + [good])
    s = run(dev_form("ok_2400"), settings, make_agents(ScriptedGrid(gr_ok("ok_2400")), interpreter=interpreter))
    assert s.final_output.run_status == "completed" and s.interpretation.verdict == "bad"
    assert s.interpretation.guidance_used.startswith("Your verdict 'good' isn't allowed: rule V-A1 fired")
    assert s.interpretation.guidance_used in interpreter.prompts[3][1].content   # the rerun's prompt carries it
    rerun = [e for e in s.history if e.agent == "agent5"][-1]
    assert rerun.attempt == 2 and rerun.note.startswith("guidance: Your verdict 'good'")


def test_escalation_model_override(settings):
    settings = settings.model_copy(update={"escalation_model": "openai:bigger-model"})
    good = valid_2400(rules_for("ok_2400"))
    interpreter = ScriptedInterpreter([{**good, "verdict": "good"}] * 3 + [good], model_label=None)
    s = run(dev_form("ok_2400"), settings, make_agents(ScriptedGrid(gr_ok("ok_2400")), interpreter=interpreter))
    rerun = [e for e in s.history if e.agent == "agent5"][-1]
    assert s.interpretation.llm_model == "openai:bigger-model" and "model override" in rerun.note


def test_all_failing_with_a_violation_rule_is_rule_assigned(settings):
    forbidden = {**valid_2400(rules_for("ok_2400")), "verdict": "good"}
    s = run(dev_form("ok_2400"), settings, make_agents(ScriptedGrid(gr_ok("ok_2400")),
                                                       interpreter=ScriptedInterpreter([forbidden] * 9)))
    fo = s.final_output
    assert (fo.run_status, fo.verdict_source, fo.assigned_verdict, fo.assigned_confidence) == (
        "completed", "rule_assigned", "bad", "low")
    assert fo.assigned_reason.startswith("V-A1: 1 new undervoltage(s)") and "rule_assigned_verdict" in fo.notices
    assert fo.interpretation == s.interpretation and fo.interpretation.status == "failed"   # kept unchanged


def test_all_failing_without_a_violation_rule_is_interpretation_failed(settings):
    forbidden = {**valid_600(rules_for("ok_600")), "confidence": "high"}       # only C-1 fired
    s = run(dev_form(), settings, make_agents(ScriptedGrid(gr_ok()), interpreter=ScriptedInterpreter([forbidden] * 9)))
    fo = s.final_output
    assert (fo.run_status, fo.stop_reason) == ("failed", "interpretation_failed") and fo.verdict_source is None
    assert s.counters.agent5_reruns == 2


# ---------------------------------------------------------------- the bounded LLM (Â§2.7)


@pytest.fixture
def no_match_for_agent3(monkeypatch):
    """Make Agent 3's charger_add_failed an outcome no rule covers."""
    real = nodes_module.lookup
    monkeypatch.setattr(nodes_module, "lookup",
                        lambda agent, outcome, **kw: None if (agent, outcome) == ("agent3", "charger_add_failed")
                        else real(agent, outcome, **kw))


def test_bounded_llm_picks_a_rerun(settings, no_match_for_agent3):
    router = ScriptedRouter({"action": "rerun_agent3", "reason": "a one-off add failure"})
    grid = ScriptedGrid(gr_fail("charger_add_failed", "charger_add", "x"), gr_ok())
    s = run(dev_form(), settings, make_agents(grid, router=router, interpreter=good_interpreter()))
    assert s.final_output.run_status == "completed" and len(grid.calls) == 2 and s.counters.agent3_reruns == 1
    q = router.questions[0]
    assert q.allowed_actions == ["rerun_agent3", "stop"] and q.outcome == "charger_add_failed"
    llm_step = next(e for e in s.history if e.outcome.startswith("llm_choice"))
    assert llm_step.route == "rerun agent3 (llm_choice)" and llm_step.note == "a one-off add failure"


def test_bounded_llm_picks_back_to_an_earlier_agent(settings, monkeypatch):
    monkeypatch.setattr(nodes_module, "guidance_for", lambda result, request: None)
    good = valid_600(rules_for("ok_600"))
    router = ScriptedRouter({"action": "back_to_agent3", "reason": "study again"})
    grid = ScriptedGrid(gr_ok(), gr_ok())
    interpreter = ScriptedInterpreter([{**good, "points": []}] * 3 + [good])
    s = run(dev_form(), settings, make_agents(grid, router=router, interpreter=interpreter))
    assert len(grid.calls) == 2 and [a for a, _, _ in steps(s)].count("agent3") == 2
    assert s.final_output.run_status == "completed" and s.counters.agent3_reruns == 1


def test_bounded_llm_picks_stop(settings, no_match_for_agent3):
    router = ScriptedRouter({"action": "stop", "reason": "nothing to gain"})
    s = run(dev_form(), settings, make_agents(ScriptedGrid(gr_fail("charger_add_failed", "charger_add", "x")),
                                              router=router))
    assert s.final_output.stop_reason == "grid_study_failed" and s.history[-1].route == "stop: grid_study_failed (llm_choice)"


@pytest.mark.parametrize("reply", [{"action": "rerun_agent9", "reason": "x"}, {"action": "back_to_agent4", "reason": "x"},
                                   {"action": "back_to_agent2", "reason": "x"}, RuntimeError("router down")])
def test_bounded_llm_bad_pick_or_failed_call_stops(reply, settings, no_match_for_agent3):
    grid = ScriptedGrid(gr_fail("charger_add_failed", "charger_add", "x"))
    s = run(dev_form(), settings, make_agents(grid, router=ScriptedRouter(reply)))
    assert s.final_output.stop_reason == "grid_study_failed" and len(grid.calls) == 1
    assert "llm_choice failed" in s.history[-1].route


def test_bounded_llm_picks_count_against_the_limits(settings, no_match_for_agent3):
    router = ScriptedRouter({"action": "rerun_agent3", "reason": "x"}, {"action": "rerun_agent3", "reason": "x"})
    grid = ScriptedGrid(gr_fail("charger_add_failed", "charger_add", "a"), gr_fail("charger_add_failed", "charger_add", "b"))
    s = run(dev_form(), settings, make_agents(grid, router=router))
    assert s.final_output.stop_reason == "limit_reached" and len(grid.calls) == 2


def test_agent5_output_failure_without_a_template_goes_to_the_bounded_llm(settings, monkeypatch):
    monkeypatch.setattr(nodes_module, "guidance_for", lambda result, request: None)
    good = valid_600(rules_for("ok_600"))
    router = ScriptedRouter({"action": "rerun_agent5", "reason": "try again",
                             "note": "Include every required statement."})
    interpreter = ScriptedInterpreter([{**good, "points": []}] * 3 + [good])
    s = run(dev_form(), settings, make_agents(ScriptedGrid(gr_ok()), router=router, interpreter=interpreter))
    assert router.questions[0].allowed_actions == ["rerun_agent5", "back_to_agent3", "back_to_agent4", "stop"]
    assert s.final_output.run_status == "completed" and s.interpretation.guidance_used == "Include every required statement."


# ---------------------------------------------------------------- checkpointing


def test_interrupted_run_resumes_without_calling_agent3_again(settings):
    grid = ScriptedGrid(gr_ok())
    calls = {"n": 0}
    good = make_agents(grid, interpreter=good_interpreter())

    async def flaky_agent4(request, *, runs_root, attempt):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("the machine went to sleep")
        return await good.agent4(request, runs_root=runs_root, attempt=attempt)

    agents = make_agents(grid, interpreter=good_interpreter(), agent4=flaky_agent4)
    run_id = "20261109T000000Z_resume"
    with pytest.raises(ConnectionError):
        run(dev_form(), settings, agents, run_id=run_id)
    assert len(grid.calls) == 1
    final = asyncio.run(resume_evaluation(run_id, settings=settings, agents=agents))
    assert final.final_output.run_status == "completed" and len(grid.calls) == 1   # Agent 3 not called again
    assert calls["n"] == 2 and [a for a, _, _ in steps(final)].count("agent3") == 1


# ---------------------------------------------------------------- the real Agent 3 adapter (mocked, never run)


def test_agent3_real_runner_gets_the_run_id_and_folder(settings, monkeypatch):
    import agent3.runner
    seen = {}

    class FakeRun:
        def __init__(self, result): self.result = result

    async def fake_run_grid_agent(request, settings3=None, llm=None, run_id=None, runs_root=None, run_dir=None):
        seen.update(run_id=run_id, run_dir=run_dir, bus=request.bus)
        return FakeRun(gr_fail("bus_not_found", "bus_check", "no bus"))

    monkeypatch.setattr(agent3.runner, "run_grid_agent", fake_run_grid_agent)
    agents = default_agents(settings)
    s = run(dev_form(), settings, agents, run_id="20261109T000000Z_a3real")
    assert seen == {"run_id": "20261109T000000Z_a3real", "bus": "60",
                    "run_dir": settings.runs_dir / "20261109T000000Z_a3real" / "agent3"}
    assert s.final_output.stop_reason == "bus_not_found"


# ---------------------------------------------------------------- tokens, files and settings


def test_token_use_is_logged_without_changing_any_agent(settings):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    class TokenGrid(ScriptedGrid):
        async def __call__(self, request, *, run_id, run_dir):
            fake = GenericFakeChatModel(messages=iter([AIMessage(
                content="ok", usage_metadata={"input_tokens": 1200, "output_tokens": 34, "total_tokens": 1234},
                response_metadata={"model_name": "fake-model"})]))
            await fake.ainvoke("hello")                       # what a real LLM call inside an agent looks like
            return await super().__call__(request, run_id=run_id, run_dir=run_dir)

    s = run(dev_form(), settings, make_agents(TokenGrid(gr_ok()), interpreter=good_interpreter()))
    a3 = next(e for e in s.history if e.agent == "agent3")
    assert (a3.input_tokens, a3.output_tokens, a3.llm_model) == (1200, 34, "fake-model")
    intake_step = s.history[0]
    assert intake_step.agent == "orchestrator"
    assert (intake_step.input_tokens, intake_step.output_tokens, intake_step.llm_model) == (None, None, None)  # no LLM


def test_final_output_and_history_are_written_to_the_run_folder(settings):
    s = run(dev_form(), settings, make_agents(ScriptedGrid(gr_ok()), interpreter=good_interpreter()))
    folder = settings.runs_dir / s.run_id
    written = json.loads((folder / "orchestrator" / "final_output.json").read_text(encoding="utf-8"))
    assert written["run_status"] == "completed" and written["run_folder"] == f"{s.run_id}/"
    assert len(json.loads((folder / "orchestrator" / "history.json").read_text(encoding="utf-8"))) == 5
    assert (folder / "agent4" / "transcript.jsonl").is_file() and (folder / "agent5" / "transcript.jsonl").is_file()
    assert (folder / "agent6" / "transcript.jsonl").is_file()


def test_run_id_format_and_settings_defaults():
    from agent1.graph import new_run_id
    import re
    assert re.fullmatch(r"\d{8}T\d{6}Z_[0-9a-f]{6}", new_run_id())
    s = load_settings(checkpoint_path=None)
    assert s.human_checkpoint is False                                  # off by default
    assert s.checkpoint_file() == s.runs_dir / "checkpoints.sqlite"     # under the runs folder by default


# ---------------------------------------------------------------- before phase 5: guardrail 2 and multi-model cost


def _llm_note_run(settings, monkeypatch, note):
    monkeypatch.setattr(nodes_module, "guidance_for", lambda result, request: None)
    good = valid_600(rules_for("ok_600"))
    router = ScriptedRouter({"action": "rerun_agent5", "reason": "try again", "note": note})
    interpreter = ScriptedInterpreter([{**good, "points": []}] * 3 + [good])
    return run(dev_form(), settings, make_agents(ScriptedGrid(gr_ok()), router=router, interpreter=interpreter)), interpreter


def test_llm_note_with_an_invented_number_is_rejected(settings, monkeypatch):
    s, interpreter = _llm_note_run(settings, monkeypatch, "Voltage reached 1.07 pu; say so.")
    assert s.final_output.run_status == "completed" and s.interpretation.guidance_used is None   # rerun without it
    assert "1.07" not in interpreter.prompts[3][1].content
    llm_step = next(e for e in s.history if e.outcome.startswith("llm_choice"))
    assert "note rejected (numbers not in the run: 1.07), rerun without guidance" in llm_step.route


def test_llm_note_with_only_known_numbers_is_passed_on(settings, monkeypatch):
    v = gr_ok().with_charger.v_min_pu
    s, _ = _llm_note_run(settings, monkeypatch, f"List at least one point, e.g. the minimum of {v} pu.")
    assert s.interpretation.guidance_used == f"List at least one point, e.g. the minimum of {v} pu."


def test_a_step_using_two_models_is_priced_per_model(settings):
    from agent1.history import run_cost, step_cost
    from config import ModelPrice
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    def fake(model, n_in, n_out):
        return GenericFakeChatModel(messages=iter([AIMessage(
            content="ok", usage_metadata={"input_tokens": n_in, "output_tokens": n_out, "total_tokens": n_in + n_out},
            response_metadata={"model_name": model})]))

    class TwoModelGrid(ScriptedGrid):
        async def __call__(self, request, *, run_id, run_dir):
            await fake("model-a", 1_000_000, 0).ainvoke("x")
            await fake("model-b", 0, 1_000_000).ainvoke("y")
            return await super().__call__(request, run_id=run_id, run_dir=run_dir)

    s = run(dev_form(), settings, make_agents(TwoModelGrid(gr_ok()), interpreter=good_interpreter()))
    a3 = next(e for e in s.history if e.agent == "agent3")
    assert a3.llm_model == "model-a+model-b" and (a3.input_tokens, a3.output_tokens) == (1_000_000, 1_000_000)
    prices = {"model-a": ModelPrice(input_usd_per_mtok=2.0, output_usd_per_mtok=8.0),
              "model-b": ModelPrice(input_usd_per_mtok=1.0, output_usd_per_mtok=5.0)}
    assert step_cost(a3, prices) == 2.0 + 5.0 and run_cost(s.history, prices) == 7.0
    assert step_cost(a3, {"model-a": prices["model-a"]}) is None      # model-b missing: empty
