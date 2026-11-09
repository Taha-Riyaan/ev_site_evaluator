"""Offline tests for the command-line entry point (phase 5). Free: stand-in agents, no LLM call.

    python -m pytest agent1/testing/test_run.py -q
"""

from __future__ import annotations

import json
from pathlib import Path

# The MCP stdio client binds `sys.stderr` as a default argument when it is first imported. Import it now (while
# pytest's session-wide capture is in place), not inside a test's capfd, whose file is closed afterwards and would
# break every later PowerMCP run in the session (e.g. Agent 3's tests).
import mcp.client.stdio  # noqa: F401
import pytest

from agent1.run import form_from_args, main, parse_args
from agent1.settings import load_settings
from agent3.settings import load_settings as load_agent3_settings
from agent4.testing.standin import ScriptedReviewer
from agent5.testing.standin import ScriptedInterpreter
from agent5.testing.test_interpreter import valid_3000, valid_600
from config import ModelPrice

from agent1.testing.standins import FEEDER, ScriptedGrid, gr_fail, gr_ok, make_agents, rules_for

A3 = load_agent3_settings()
needs_feeder = pytest.mark.skipif(not A3.test_feeder or not Path(A3.test_feeder).is_file(),
                                  reason="AGENT3_TEST_FEEDER not set (the stand-in run uses the real PowerMCP server)")
STATION = ["--station-type", "dc_fast", "--ports", "4", "--kw-per-port", "150"]


@pytest.fixture
def settings(tmp_path):
    return load_settings(default_model_file=FEEDER, runs_dir=tmp_path / "runs", retry_wait_seconds=0,
                         checkpoint_path=tmp_path / "checkpoints.sqlite")


def agents_600():
    return make_agents(ScriptedGrid(gr_ok()), interpreter=ScriptedInterpreter([valid_600(rules_for("ok_600"))]))


def test_forms_from_arguments():
    assert form_from_args(parse_args(["--demo", "demo_site_a", *STATION])) == {
        "mode": "demo", "demo_location": "demo_site_a",
        "station_profile": {"station_type": "dc_fast", "ports": 4, "kw_per_port": 150.0}}
    assert form_from_args(parse_args(["--bus", "60", "--model-file", "x.dss", "--simultaneity", "0.5", *STATION])) == {
        "mode": "developer", "bus": "60", "model_file": "x.dss",
        "station_profile": {"station_type": "dc_fast", "ports": 4, "kw_per_port": 150.0, "simultaneity": 0.5}}


def test_developer_mode_through_the_entry_point(settings, capsys):
    code = main(["--bus", "60", *STATION, "--run-id", "20261109T000000Z_cli001"], agents=agents_600(),
                settings=settings)
    out = capsys.readouterr().out
    assert code == 0
    assert "Run 20261109T000000Z_cli001: COMPLETED" in out and "Verdict: GOOD   Confidence: limited" in out
    assert "Notices: not_reviewed" in out and "R-LIM:" in out and "Rules applied: C-1 rules out high" in out
    assert "-> agent4 (R-A3-OK)" in out
    assert f"Run folder: {settings.runs_dir / '20261109T000000Z_cli001'}" in out


def test_demo_mode_through_the_entry_point(settings, capsys):
    code = main(["--demo", "demo_site_a", *STATION], agents=agents_600(), settings=settings)
    out = capsys.readouterr().out
    assert code == 0 and "Notices: not_reviewed, illustrative_mapping" in out


def test_form_file_and_a_stop(settings, tmp_path, capsys):
    form = tmp_path / "site.json"
    form.write_text(json.dumps({"mode": "demo", "demo_location": "demo_site_b",
                                "station_profile": {"station_type": "dc_fast", "ports": 4, "kw_per_port": 150}}))
    agents = make_agents(ScriptedGrid(gr_fail("phase_mismatch", "bus_check", "bus '26' has nodes [1, 3]")))
    code = main(["--form", str(form)], agents=agents, settings=settings)
    out = capsys.readouterr().out
    assert code == 2 and "STOPPED" in out and "No verdict (phase_mismatch)." in out
    assert "Bus '26' doesn't have all three phases" in out


def test_failed_run_exit_code(settings, capsys):
    agents = make_agents(ScriptedGrid(gr_fail("model_not_found", "compile", "model file not found: x.dss")))
    assert main(["--bus", "60", *STATION], agents=agents, settings=settings) == 1
    assert "No verdict (setup_problem)." in capsys.readouterr().out


def test_invalid_arguments_stop_at_intake(settings, capsys):
    assert main(["--bus", "60", "--station-type", "dc_fast"], agents=agents_600(), settings=settings) == 2
    out = capsys.readouterr().out
    assert "No verdict (invalid_input)." in out and "ports" in out


def test_rule_assigned_verdict_is_shown(settings, capsys):
    forbidden = {**valid_3000(rules_for("ok_3000")), "verdict": "good"}
    agents = make_agents(ScriptedGrid(gr_ok("ok_3000")), interpreter=ScriptedInterpreter([forbidden] * 9))
    code = main(["--bus", "60", "--station-type", "dc_fast", "--ports", "20", "--kw-per-port", "150"],
                agents=agents, settings=settings)
    out = capsys.readouterr().out
    assert code == 0 and "Verdict: BAD (rule-assigned)   Confidence: low" in out and "V-A1" in out


def test_costs_are_shown_from_the_price_table(settings, capsys):
    from agent1.models import HistoryEntry, ModelTokens
    from agent1.run import render
    from agent1.final_output import build_final_output
    from datetime import datetime, timezone
    t = datetime(2026, 11, 9, tzinfo=timezone.utc)
    h = [HistoryEntry(step=1, agent="agent3", attempt=1, started_at=t, ended_at=t, outcome="ok", route="-> agent4",
                      input_tokens=1_000_000, output_tokens=0, llm_model="m",
                      tokens_by_model={"m": ModelTokens(input_tokens=1_000_000)})]
    fo = build_final_output(run_id="r", mode="developer", steps=1, stop_reason="service_unavailable")
    priced = settings.model_copy(update={"llm_prices": {"m": ModelPrice(input_usd_per_mtok=3.0, output_usd_per_mtok=15.0)}})
    assert "Total cost: $3.0000" in render(fo, h, priced)
    assert "Total cost: -  (a model is missing from FLOW_LLM_PRICES)" in render(fo, h, settings)


def test_resume_through_the_entry_point(settings, capsys):
    grid = ScriptedGrid(gr_ok())
    calls = {"n": 0}
    good = make_agents(grid, interpreter=ScriptedInterpreter([valid_600(rules_for("ok_600"))]))

    async def flaky(request, *, runs_root, attempt):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("interrupted")
        return await good.agent4(request, runs_root=runs_root, attempt=attempt)

    agents = make_agents(grid, interpreter=ScriptedInterpreter([valid_600(rules_for("ok_600"))]), agent4=flaky)
    with pytest.raises(ConnectionError):
        main(["--bus", "60", *STATION, "--run-id", "20261109T000000Z_cli002"], agents=agents, settings=settings)
    capsys.readouterr()
    assert main(["--resume", "20261109T000000Z_cli002"], agents=agents, settings=settings) == 0
    assert "COMPLETED" in capsys.readouterr().out and len(grid.calls) == 1


@needs_feeder
def test_standin_end_to_end_with_the_real_powermcp_server(settings, capfd):
    """--standin: Agent 3's scripted stand-in through the real PowerMCP server, Agents 4 and 5 real with scripted
    LLMs. Free. Developer mode with the Agent 3 test feeder (the 123-bus), bus 60, 4 x 150 kW.
    (capfd, not capsys: the MCP client hands sys.stderr to the server process, which needs a real file handle.)"""
    code = main(["--bus", "60", "--model-file", str(A3.test_feeder), *STATION, "--standin"], settings=settings)
    out = capfd.readouterr().out
    assert code == 0, out
    assert "COMPLETED" in out and "Verdict: GOOD   Confidence: limited" in out
    run_dir = next((settings.runs_dir).iterdir())
    assert (run_dir / "agent3" / "transcript.jsonl").is_file() and (run_dir / "agent4" / "transcript.jsonl").is_file()
    assert (run_dir / "agent5" / "transcript.jsonl").is_file() and (run_dir / "orchestrator" / "final_output.json").is_file()
