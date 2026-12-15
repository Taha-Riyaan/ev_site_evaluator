"""Offline tests for several stations in sequence (stage 1, 2026-12-15): the input, the up-front check's stop, the
step loop (Agents 3 and 4 per step), the saved records and the CLI. Scripted agents: no LLM, no grid, no cost.
Stage 2 (one verdict on the sequence: Agents 5 and 6 after the last step) is tested in test_sequence_verdict.py; the
stage 1 tests here were updated where stage 2 changed the end of a completed sequence.
The stand-in runs through the real PowerMCP server need AGENT3_TEST_FEEDER (the 123-bus).

    python -m pytest agent1/testing/test_sequence.py -q
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import mcp.client.stdio  # noqa: F401  (see test_run.py: bind the MCP client's stderr while pytest's capture is up)
import pytest

from agent1.graph import build_graph, resume_evaluation, run_evaluation, sqlite_checkpointer, wants_levels
from agent1.intake import intake
from agent1.models import ChangedRow, EvaluationRequest, StepRecord
from agent1.run import main, parse_args, form_from_args
from agent1.sequence import first_step
from agent1.settings import load_settings
from agent3.models import ThermalViolation
from agent3.compare import build_comparison
from agent3.settings import load_settings as load_agent3_settings
from state import RunState

from agent1.testing.standins import (
    FEEDER, PROFILES, ScriptedGrid, ScriptedPlanner, gr_broken, gr_chain, gr_ok, make_agents,
)

A3 = load_agent3_settings()
needs_feeder = pytest.mark.skipif(not A3.test_feeder or not Path(A3.test_feeder).is_file(),
                                  reason="AGENT3_TEST_FEEDER not set (the stand-in run uses the real PowerMCP server)")
DC = PROFILES["ok_600"]
L2_HIGH = {"station_type": "level2_commercial", "ports": 5, "kw_per_port": 19.2}   # above 16.64 kW: the warning


@pytest.fixture
def settings(tmp_path):
    return load_settings(default_model_file=FEEDER, runs_dir=tmp_path / "runs", retry_wait_seconds=0,
                         checkpoint_path=tmp_path / "checkpoints.sqlite")


def stations(*buses: str, profile: dict = DC) -> dict:
    return {"stations": [{"bus": b, "station_profile": profile} for b in buses]}


def run(form, settings, agents, run_id=None) -> RunState:
    return asyncio.run(run_evaluation(form, settings=settings, agents=agents, run_id=run_id))


def steps(state: RunState) -> list[tuple]:
    return [(e.site_step, e.agent, e.attempt, e.outcome) for e in state.history]


def folder(settings, state) -> Path:
    return Path(settings.runs_dir) / state.run_id


# ---------------------------------------------------------------- the input


def test_a_list_of_stations_is_a_valid_form():
    req = EvaluationRequest.model_validate(stations("60", "67", "60"))     # the same bus may repeat
    assert req.is_sequence and [s.bus for s in req.stations] == ["60", "67", "60"]
    assert req.bus is None and req.station_profile is None
    assert "stations" not in EvaluationRequest.model_validate({"bus": "60", "station_profile": DC}).model_dump()


@pytest.mark.parametrize("form,expect", [
    ({**stations("60", "67"), "bus": "60"}, "stations"),                                  # both forms
    ({**stations("60", "67"), "station_profile": DC}, "stations"),
    ({"stations": [{"bus": "60", "station_profile": DC, "kw": 5}]}, "kw"),                 # an unknown field
    ({**stations("60", "67"), "colour": "red"}, "colour"),
    ({"stations": [{"bus": " ", "station_profile": DC}, {"bus": "67", "station_profile": DC}]}, "bus"),
    ({"station_profile": DC}, "bus"),                                                      # one station, no bus
])
def test_invalid_sequence_forms(form, expect, settings):
    out = intake(form, settings)
    assert out.stop_reason == "invalid_input" and expect in out.detail, out.detail


def test_a_single_station_form_keeps_its_old_error_location():
    from pydantic import ValidationError
    with pytest.raises(ValidationError) as e:
        EvaluationRequest.model_validate({"station_profile": DC})
    assert [err["loc"] for err in e.value.errors()] == [("bus",)]


@pytest.mark.parametrize("n,ok", [(1, False), (2, True), (5, True), (6, False)])
def test_the_number_of_stations(n, ok, settings):
    out = intake(stations(*(["60"] * n)), settings)
    if ok:
        assert out.stop_reason is None and len(out.request.stations) == n
    else:
        assert out.stop_reason == "invalid_input"
        assert out.detail == (f"stations: give 2 to 5 stations (AGENT1_MAX_STATIONS), not {n}; a single station "
                              "uses bus and station_profile")


def test_the_maximum_comes_from_the_setting(settings):
    assert settings.max_stations == 5
    assert intake(stations(*(["60"] * 6)), settings.model_copy(update={"max_stations": 6})).stop_reason is None


def test_standard_load_levels_with_stations_is_invalid(settings):
    form = {**stations("60", "67"), "load_levels": "standard"}
    assert not wants_levels(form)                                   # never the load-levels path
    out = intake(form, settings)
    assert out.stop_reason == "invalid_input" and "load_levels" in out.detail


def test_the_level2_warning_applies_per_station(settings):
    form = {"stations": [{"bus": "60", "station_profile": DC}, {"bus": "67", "station_profile": L2_HIGH}]}
    out = intake(form, settings)
    assert out.notices == ["level2_power_above_208v"] and out.profile.station_type == "dc_fast"


def test_an_invalid_sequence_stops_at_intake_before_any_agent(settings):
    grid, planner = ScriptedGrid(), ScriptedPlanner()
    s = run(stations("60"), settings, make_agents(grid, planner=planner))
    assert s.final_output.stop_reason == "invalid_input" and grid.calls == [] and planner.calls == []
    assert s.final_output.failed_step is None and s.steps_json is None


# ---------------------------------------------------------------- the up-front check


def test_a_bad_bus_as_station_3_stops_before_step_1(settings):
    planner = ScriptedPlanner(stop_at=3, stop=("bus_not_found", "bus_check", "bus 'zz9' is not in the model"))
    grid = ScriptedGrid()
    s = run(stations("60", "67", "zz9"), settings, make_agents(grid, planner=planner))
    fo = s.final_output
    assert grid.calls == [] and len(planner.calls) == 1                   # no study, so no LLM call
    assert [r.bus for r in planner.calls[0]["requests"]] == ["60", "67", "zz9"]
    assert (fo.run_status, fo.stop_reason) == ("stopped", "bus_not_found")
    assert fo.failed_step.model_dump() == {"step": 3, "bus": "zz9"}
    assert fo.user_message.startswith("Station 3 of 3 (bus zz9) stopped the up-front check, before any step ran.")
    last = s.history[-1]
    assert (last.agent, last.outcome, last.input_tokens, last.site_step) == ("agent3", "bus_not_found", None, None)
    assert last.note == "station 3: bus 'zz9' is not in the model" and "sequence check, station 3" in last.route
    record = json.loads((folder(settings, s) / "steps.json").read_text(encoding="utf-8"))
    assert record["steps"] == [] and record["failed_step"]["step"] == 3
    assert record["summary"] == ("up-front check, station 3 (bus zz9): stopped (bus_not_found); "
                                 "original vs final: not built")
    assert not (folder(settings, s) / "step_01").exists()


def test_an_upfront_stop_without_a_stop_row_is_a_failed_study(settings):
    planner = ScriptedPlanner(stop_at=1, stop=("unexpected_error", "bus_check", "a code bug"))
    s = run(stations("60", "67"), settings, make_agents(ScriptedGrid(), planner=planner))
    assert s.final_output.stop_reason == "grid_study_failed" and s.final_output.failed_step.step == 1


# ---------------------------------------------------------------- the step loop


@pytest.mark.parametrize("buses", [("60", "67"), ("60", "67", "76")])
def test_a_sequence_completes_step_by_step(buses, settings):
    n = len(buses)
    grid = ScriptedGrid(*gr_chain(n))
    s = run(stations(*buses), settings, make_agents(grid))
    fo = s.final_output
    assert (fo.run_status, fo.notices, fo.verdict_source) == ("completed", [], "agent5")      # stage 2: a verdict
    assert fo.interpretation is not None and fo.interpretation.status == "ok"
    assert [c["request"].bus for c in grid.calls] == list(buses)
    # step k's request: the earlier stations with their plans, and its own plan from the up-front check
    for k, call in enumerate(grid.calls, start=1):
        req = call["request"]
        assert [p.bus for p in req.prior_stations] == list(buses[:k - 1])
        assert req.planned_connection.chosen_bus == buses[k - 1]
        assert call["run_dir"] == folder(settings, s) / f"step_{k:02d}" / "agent3"
    expected = [(None, "orchestrator", 1, "ok"), (None, "agent3", 1, "ok")]
    for k in range(1, n + 1):
        expected += [(k, "agent3", 1, "ok"), (k, "agent4", 1, "proceed"), (k, "orchestrator", 1, "step_done")]
    expected += [(None, "agent5", 1, "ok"), (None, "agent6", 1, "approved")]   # stage 2: once, after the last step
    assert steps(s) == expected
    assert s.history[-3].route.startswith("-> agent5 (R-SEQ-COMPLETE)")
    assert [r.consistency_check_passed for r in s.steps] == [None] + [True] * (n - 1)
    assert fo.connection_summary.splitlines()[1].startswith(f"Step 2: Bus {buses[1]} ")
    assert len(fo.connection_summary.splitlines()) == n
    # files
    f = folder(settings, s)
    for k in range(1, n + 1):
        assert (f / f"step_{k:02d}" / "agent3" / "grid_result.json").is_file()
        assert (f / f"step_{k:02d}" / "agent4" / "check_result.json").is_file()
    assert json.loads((f / "steps.json").read_text(encoding="utf-8")) == s.steps_json
    assert s.steps_json["summary"] == fo.steps_summary
    seq = json.loads((f / "sequence" / "sequence_result.json").read_text(encoding="utf-8"))
    assert [st["bus"] for st in seq["stations"]] == list(buses)
    assert json.loads((f / "orchestrator" / "final_output.json").read_text(encoding="utf-8"))["steps_summary"]


def test_the_summary_line(settings):
    s = run(stations("60", "67"), settings, make_agents(ScriptedGrid(*gr_chain(2))))
    assert s.steps_json["summary"] == ("step 1 (bus 60): 3 new, 5 worse; step 2 (bus 67): 0 new, 8 worse; "
                                       "original vs final: 3 new, 5 worse")


def test_limits_reset_for_each_step(settings):
    """One Agent 4 block per step: each is the step's one Agent 3 rerun, so the run completes."""
    chain = gr_chain(2)
    broken2 = chain[1].model_copy(update={"with_charger": chain[1].with_charger.model_copy(
        update={"v_max_pu": 1.06})})
    grid = ScriptedGrid(gr_broken(), chain[0], broken2, chain[1])
    s = run(stations("60", "67"), settings, make_agents(grid))
    assert s.final_output.run_status == "completed" and len(grid.calls) == 4
    assert [(k, a, t, o) for k, a, t, o in steps(s) if a == "agent4"] == [
        (1, "agent4", 1, "blocked"), (1, "agent4", 2, "proceed"), (2, "agent4", 1, "blocked"),
        (2, "agent4", 2, "proceed")]
    # attempts are counted per step: step 2's rerun is attempt 2 in step 2's folder
    assert grid.calls[3]["run_dir"] == folder(settings, s) / "step_02" / "agent3" / "attempt_2"
    # stage 2: the counters are reset again before Agent 5 (Agents 5 and 6 get the normal limits, once)
    assert s.counters.model_dump() == {"agent3_reruns": 0, "agent5_reruns": 0, "reroutes": 0}


def test_a_second_block_at_step_2_stops_the_sequence_and_keeps_step_1(settings):
    chain = gr_chain(2)
    broken2 = chain[1].model_copy(update={"with_charger": chain[1].with_charger.model_copy(
        update={"v_max_pu": 1.06})})
    s = run(stations("60", "67", "76"), settings, make_agents(ScriptedGrid(chain[0], broken2, broken2)))
    fo = s.final_output
    assert (fo.run_status, fo.stop_reason) == ("stopped", "blocked_by_checker")
    assert fo.failed_step.model_dump() == {"step": 2, "bus": "67"}
    assert fo.user_message.startswith("Step 2 of 3 (bus 67) stopped the sequence. ")
    assert fo.user_message.endswith("The results of the earlier step (step 1) are in the run folder.")
    assert [r.step for r in s.steps] == [1]
    f = folder(settings, s)
    assert (f / "step_01" / "agent3" / "grid_result.json").is_file()
    assert not (f / "sequence" / "sequence_result.json").exists()
    record = json.loads((f / "steps.json").read_text(encoding="utf-8"))
    assert [r["step"] for r in record["steps"]] == [1] and record["combined"] is None
    assert record["summary"].endswith("step 2 (bus 67): stopped (blocked_by_checker); original vs final: not built")
    assert fo.connection_summary.splitlines()[1].startswith("Step 2: Bus 67 ")


def test_the_consistency_check_fails_when_the_steps_dont_chain(settings):
    """Step 2's baseline is the original feeder's again, not step 1's with-station result."""
    s = run(stations("60", "67"), settings, make_agents(ScriptedGrid(gr_ok(), gr_ok())))
    fo = s.final_output
    assert (fo.stop_reason, fo.failed_step.step) == ("grid_study_failed", 2)
    last = s.history[-1]
    assert last.outcome == "consistency_failed" and "feeder_kw" in last.note
    assert [r.step for r in s.steps] == [1]


def test_the_consistency_check_is_exact(settings):
    chain = gr_chain(2)
    nudged = chain[1].model_copy(update={"baseline": chain[1].baseline.model_copy(
        update={"feeder_kw": chain[1].baseline.feeder_kw + 1e-9})})
    s = run(stations("60", "67"), settings, make_agents(ScriptedGrid(chain[0], nudged)))
    assert s.final_output.stop_reason == "grid_study_failed"


def test_going_back_to_agent3_in_a_step_never_clears_the_steps(settings):
    chain = gr_chain(2)
    broken2 = chain[1].model_copy(update={"with_charger": chain[1].with_charger.model_copy(
        update={"v_max_pu": 1.06})})
    agents = make_agents(ScriptedGrid(chain[0], broken2, chain[1]))

    async def go():
        async with sqlite_checkpointer(settings.checkpoint_file()) as cp:
            final = await run_evaluation(stations("60", "67"), settings=settings, agents=agents, checkpointer=cp)
            graph = build_graph(settings, agents, cp)
            snaps = [snap async for snap in graph.aget_state_history({"configurable": {"thread_id": final.run_id}})]
        return final, list(reversed(snaps))

    final, snaps = asyncio.run(go())
    rerun = next(sn for sn in snaps if sn.next == ("agent3",) and sn.values.get("current_step") == 2
                 and sn.values.get("attempts", {}).get("agent4") == 1)
    assert rerun.values["check_result"] is None and len(rerun.values["steps"]) == 1
    assert final.final_output.run_status == "completed" and len(final.steps) == 2


def test_resume_in_the_middle_of_a_sequence(settings):
    grid = ScriptedGrid(*gr_chain(3))
    good = make_agents(grid)
    calls = {"n": 0}

    async def flaky_agent4(request, *, runs_root, attempt, run_dir=None):
        calls["n"] += 1
        if calls["n"] == 2:                                     # step 2's Agent 4
            raise ConnectionError("the machine went to sleep")
        return await good.agent4(request, runs_root=runs_root, attempt=attempt, run_dir=run_dir)

    agents = make_agents(grid, agent4=flaky_agent4)
    run_id = "20261215T000000Z_seqres"
    with pytest.raises(ConnectionError):
        run(stations("60", "67", "76"), settings, agents, run_id=run_id)
    assert len(grid.calls) == 2
    final = asyncio.run(resume_evaluation(run_id, settings=settings, agents=agents))
    assert final.final_output.run_status == "completed" and len(grid.calls) == 3    # step 2's Agent 3 not repeated
    assert [r.step for r in final.steps] == [1, 2, 3]


# ---------------------------------------------------------------- first_step


@pytest.fixture
def base_record(settings) -> StepRecord:
    """A StepRecord from a real (scripted) step 1, to renumber."""
    return run(stations("60", "67"), settings, make_agents(ScriptedGrid(*gr_chain(2)))).steps[0]


def _record(base: StepRecord, step: int, changed: list[tuple[str, str]]) -> StepRecord:
    return base.model_copy(update={"step": step, "changed": [ChangedRow(element=e, kind="thermal", label=lb)
                                                             for e, lb in changed]})


def test_first_step_is_the_first_step_that_gave_the_label(base_record):
    records = [_record(base_record, 1, [("line.a", "new")]),
               _record(base_record, 2, [("line.a", "made_worse"), ("line.b", "new")])]
    assert first_step("line.a", "thermal", "new", records) == 1
    assert first_step("line.a", "thermal", "made_worse", records) == 2
    assert first_step("line.b", "thermal", "new", records) == 2
    assert first_step("line.c", "thermal", "new", records) is None


def test_first_step_on_the_sequence_rows(settings):
    s = run(stations("60", "67"), settings, make_agents(ScriptedGrid(*gr_chain(2))))
    seq = json.loads((folder(settings, s) / "sequence" / "sequence_result.json").read_text(encoding="utf-8"))
    assert {r["label"]: r["first_step"] for r in seq["comparison"]["violation_table"]} == {"new": 1, "made_worse": 1}


def test_first_step_for_a_violation_built_up_over_two_steps(settings):
    """line.lx is under its limit after step 1 and over it after step 2: original vs final it is 'new', first
    over the limit at step 2 (step 1 alone didn't make it a violation)."""
    chain = gr_chain(2)
    s2 = chain[1]
    wc = s2.with_charger.model_copy(update={"thermal_violations": [
        *s2.with_charger.thermal_violations, ThermalViolation(element="line.lx", loading_pct=101.0)]})
    s2 = s2.model_copy(update={"with_charger": wc, "comparison": build_comparison(
        s2.baseline, wc, chain[0].largest_voltage_drop, chain[0].request.limits)})
    s = run(stations("60", "67"), settings, make_agents(ScriptedGrid(chain[0], s2)))
    assert s.final_output.run_status == "completed", s.final_output.user_message
    seq = json.loads((folder(settings, s) / "sequence" / "sequence_result.json").read_text(encoding="utf-8"))
    rows = {r["element"]: (r["label"], r["first_step"]) for r in seq["comparison"]["violation_table"]}
    assert rows["line.lx"] == ("new", 2) and rows["line.l52"] == ("new", 1)


# ---------------------------------------------------------------- the command line


def test_stations_file_builds_the_form(tmp_path):
    f = tmp_path / "stations.json"
    f.write_text(json.dumps(stations("60", "67")["stations"]))
    assert form_from_args(parse_args(["--stations-file", str(f)])) == stations("60", "67")
    assert form_from_args(parse_args(["--stations-file", str(f), "--model-file", "x.dss"])) == {
        **stations("60", "67"), "model_file": "x.dss"}


@pytest.mark.parametrize("extra", [["--bus", "60"], ["--ports", "4"], ["--station-type", "dc_fast"],
                                   ["--kw-per-port", "150"], ["--simultaneity", "0.5"], ["--form", "x.json"]])
def test_stations_file_cant_be_combined_with_a_single_station(extra, tmp_path):
    with pytest.raises(SystemExit):
        parse_args(["--stations-file", str(tmp_path / "s.json"), *extra])


def test_a_sequence_through_the_entry_point(settings, tmp_path, capsys):
    f = tmp_path / "stations.json"
    f.write_text(json.dumps([{"bus": "60", "station_profile": DC}, {"bus": "67", "station_profile": L2_HIGH}]))
    code = main(["--stations-file", str(f), "--run-id", "20261215T000000Z_cliseq"],
                agents=make_agents(ScriptedGrid(*gr_chain(2))), settings=settings)
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Run 20261215T000000Z_cliseq: COMPLETED (several stations in sequence)" in out
    assert "\nVerdict: " in out and "R-SEQ:" in out                    # stage 2: the verdict block first
    assert out.index("\nVerdict: ") < out.index("\nSteps:") < out.index("Original feeder vs all stations")
    assert "Step 1: Bus 60 " in out and "Step 2: Bus 67 " in out
    assert "- (step 2) " in out
    assert "Original feeder vs all stations: 3 new, 5 made worse" in out
    assert "Summary: step 1 (bus 60): 3 new, 5 worse" in out
    assert "-> step_end (R-A4-PROCEED-STEP)" in out
    assert f"Steps file: {settings.runs_dir / '20261215T000000Z_cliseq' / 'steps.json'}" in out


def test_a_stopped_sequence_through_the_entry_point(settings, tmp_path, capsys):
    f = tmp_path / "stations.json"
    f.write_text(json.dumps(stations("60", "zz9")["stations"]))
    planner = ScriptedPlanner(stop_at=2, stop=("bus_not_found", "bus_check", "bus 'zz9' is not in the model"))
    code = main(["--stations-file", str(f)], agents=make_agents(ScriptedGrid(), planner=planner), settings=settings)
    out = capsys.readouterr().out
    assert code == 2 and "STOPPED" in out and "Station 2 of 2 (bus zz9) stopped the up-front check" in out


# ---------------------------------------------------------------- stand-in runs through the real PowerMCP server


@needs_feeder
@pytest.mark.parametrize("buses", [("60", "67"), ("60", "67", "76")])
def test_standin_sequence_on_the_123_bus(buses, settings, tmp_path, capfd):
    """--standin: the up-front check and Agent 3's procedure stand-in through the real PowerMCP server, Agent 4 real
    with its scripted reviewer. Free. Every step must chain exactly (the consistency check)."""
    f = tmp_path / "stations.json"
    f.write_text(json.dumps(stations(*buses)["stations"]))
    code = main(["--stations-file", str(f), "--model-file", str(A3.test_feeder), "--standin"], settings=settings)
    out = capfd.readouterr().out
    assert code == 0, out
    run_dir = next(Path(settings.runs_dir).iterdir())
    record = json.loads((run_dir / "steps.json").read_text(encoding="utf-8"))
    assert [r["step"] for r in record["steps"]] == list(range(1, len(buses) + 1))
    assert (run_dir / "sequence" / "check" / "plans.json").is_file()
    history = json.loads((run_dir / "orchestrator" / "history.json").read_text(encoding="utf-8"))
    assert sum(1 for e in history if e.get("note") == "consistency check passed") == len(buses) - 1
