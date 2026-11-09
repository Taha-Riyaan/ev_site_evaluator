"""Offline tests for agent1/recheck.py (rerun Agents 4 and 5 on a saved GridResult). Free: --standin.

    python -m pytest agent1/testing/test_recheck.py -q
"""

from __future__ import annotations

import asyncio
import json

import pytest

from agent1.recheck import main, prose_numbers_not_in_data, saved_grid_result, saved_station_profile
from agent1.settings import load_settings
from agent4.models import CheckRequest
from agent4.runner import run_result_checker
from agent4.settings import load_settings as load_agent4_settings
from agent4.testing.standin import ScriptedReviewer
from agent5.models import InterpretRequest
from agent5.runner import run_interpreter
from agent5.settings import load_settings as load_agent5_settings
from agent5.testing.standin import ScriptedInterpreter
from agent5.testing.test_interpreter import valid_600
from fixtures import load_grid_result
from station import StationProfile

from agent1.testing.standins import PROFILES, rules_for

SOURCE = "20261109T000000Z_src001"


@pytest.fixture
def source_run(tmp_path):
    """A source run folder as the graph leaves it: Agent 3's transcript (with a superseded first attempt) and Agent 4's."""
    run = tmp_path / "runs" / SOURCE
    gr = load_grid_result("ok_600")
    (run / "agent3" / "attempt_2").mkdir(parents=True)
    (run / "agent3" / "transcript.jsonl").write_text(json.dumps({"kind": "result", "data": {"status": "stale"}}) + "\n")
    (run / "agent3" / "attempt_2" / "transcript.jsonl").write_text(
        json.dumps({"kind": "request", "data": {}}) + "\n" + json.dumps({"kind": "result", "data": gr.model_dump(mode="json")}) + "\n")
    (run / "agent4").mkdir()
    (run / "agent4" / "transcript.jsonl").write_text(json.dumps(
        {"kind": "request", "data": {"run_id": SOURCE, "station_profile": StationProfile(**PROFILES["ok_600"]).model_dump(mode="json")}}) + "\n")
    return run


def test_reads_the_saved_grid_result_and_profile(source_run):
    assert saved_grid_result(source_run) == load_grid_result("ok_600")          # the newest attempt, not the stale one
    assert saved_station_profile(source_run).total_kw == 600.0


def test_recheck_standin_writes_a_new_test_run_and_never_calls_agent3(source_run, tmp_path, capsys):
    settings = load_settings(runs_dir=tmp_path / "runs")
    assert main([SOURCE, "--standin"], settings=settings) == 0
    out = capsys.readouterr().out
    assert "Agent 4: proceed" in out and "Agent 5: ok" in out and "Verdict: good   Confidence: limited" in out
    assert "Numbers in sentences not found in the data (even rounded): none" in out and "Warnings: none" in out
    [new] = list((tmp_path / "runs" / "tests" / f"recheck_{SOURCE}").iterdir())
    assert sorted(p.name for p in new.iterdir()) == ["agent4", "agent5", "recheck.json"]     # no agent3 folder
    saved = json.loads((new / "recheck.json").read_text(encoding="utf-8"))
    assert saved["source_run_id"] == SOURCE and saved["interpretation"]["verdict"] == "good"


def test_calculated_numbers_in_sentences_are_listed(tmp_path):
    gr, sp = load_grid_result("ok_600"), StationProfile(**PROFILES["ok_600"])
    cr = asyncio.run(run_result_checker(CheckRequest(run_id="r", grid_result=gr, station_profile=sp), runs_root=tmp_path,
                                        settings=load_agent4_settings(), llm=ScriptedReviewer()))
    req = InterpretRequest(run_id="r", grid_result=gr, check_result=cr, station_profile=sp)
    loading = next(t.loading_pct for t in gr.with_charger.thermal_violations if t.element == "line.l115")
    answer = {**valid_600(rules_for("ok_600")),
              "summary": f"line.l115 went to {round(loading, 1)}%, a rise of about 21 points; minimum 0.9706 pu."}
    r = asyncio.run(run_interpreter(req, runs_root=tmp_path, settings=load_agent5_settings(),
                                    llm=ScriptedInterpreter([answer])))
    assert prose_numbers_not_in_data(r, req) == [("summary", 21.0)]       # the rounded values pass; the difference doesn't
