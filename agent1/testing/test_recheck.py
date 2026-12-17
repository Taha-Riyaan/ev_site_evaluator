"""Offline tests for agent1/recheck.py (rerun Agents 4, 5 and 6 on a saved GridResult). Free: --standin.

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
from rubric import build_relative_facts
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
    assert sorted(p.name for p in new.iterdir()) == ["agent4", "agent5", "agent6", "recheck.json"]   # no agent3 folder
    saved = json.loads((new / "recheck.json").read_text(encoding="utf-8"))
    assert saved["source_run_id"] == SOURCE and saved["interpretation"]["verdict"] == "good"
    assert saved["review"]["status"] == "approved" and [s["agent"] for s in saved["steps"]] == ["agent4", "agent5", "agent6"]
    assert "Agent 6: approved   attempts: 1" in out and "The final response is Agent 5's, unchanged" in out
    assert "Final response: Rounded by code: " in out and isinstance(saved["rounded"], list)


def test_recheck_rounds_the_final_response_like_the_final_output(source_run, tmp_path, capsys, monkeypatch):
    import agent1.testing.standins as standins
    v = load_grid_result("ok_600").with_charger.v_min_pu
    scripted = {**valid_600(rules_for("ok_600")), "summary": f"The minimum is {v} pu."}   # built outside recheck's loop
    monkeypatch.setattr(standins, "auto_answer", lambda request: scripted)
    settings = load_settings(runs_dir=tmp_path / "runs")
    assert main([SOURCE, "--standin"], settings=settings) == 0
    out = capsys.readouterr().out
    assert f"Final response: Rounded by code: {v} pu -> {v:.4f} pu (summary)" in out
    [new] = list((tmp_path / "runs" / "tests" / f"recheck_{SOURCE}").iterdir())
    saved = json.loads((new / "recheck.json").read_text(encoding="utf-8"))
    assert saved["rounded"] == [["summary", f"{v} pu", f"{v:.4f} pu"]]
    assert saved["interpretation"]["summary"] == f"The minimum is {v} pu."     # Agent 5's own answer, as written


def test_calculated_numbers_in_sentences_are_listed(tmp_path):
    gr, sp = load_grid_result("ok_600"), StationProfile(**PROFILES["ok_600"])
    cr = asyncio.run(run_result_checker(CheckRequest(run_id="r", grid_result=gr, station_profile=sp), runs_root=tmp_path,
                                        settings=load_agent4_settings(), llm=ScriptedReviewer()))
    req = InterpretRequest(run_id="r", grid_result=gr, check_result=cr, station_profile=sp)
    loading = next(t.loading_pct for t in gr.with_charger.thermal_violations if t.element == "line.l115")
    delta_losses_kvar = build_relative_facts(gr).delta_losses_kvar
    answer = {**valid_600(rules_for("ok_600")),
              "summary": f"line.l115 went to {round(loading, 1)}%, a rise of about 21 points; minimum 0.9677 pu.",
              "relative_summary": f"Losses changed by {delta_losses_kvar} kvar."}
    r = asyncio.run(run_interpreter(req, runs_root=tmp_path, settings=load_agent5_settings(),
                                    llm=ScriptedInterpreter([answer])))
    assert prose_numbers_not_in_data(r, req) == [("summary", 21.0)]       # the rounded values pass; the difference doesn't


def test_a_magnitude_of_a_data_value_in_a_sentence_is_not_listed(tmp_path):
    """'fell by 0.0093' for a change of -0.0093... is the data value with its sign dropped; 0.0123 is invented."""
    gr, sp = load_grid_result("ok_600"), StationProfile(**PROFILES["ok_600"])
    cr = asyncio.run(run_result_checker(CheckRequest(run_id="r", grid_result=gr, station_profile=sp), runs_root=tmp_path,
                                        settings=load_agent4_settings(), llm=ScriptedReviewer()))
    req = InterpretRequest(run_id="r", grid_result=gr, check_result=cr, station_profile=sp)
    delta = gr.comparison.charger_bus_delta_v_pu["1"]
    assert delta < 0
    answer = {**valid_600(rules_for("ok_600")),
              "relative_summary": f"The chosen bus fell by {round(-delta, 4)} pu on phase 1 and by 0.0123 pu elsewhere."}
    r = asyncio.run(run_interpreter(req, runs_root=tmp_path, settings=load_agent5_settings(),
                                    llm=ScriptedInterpreter([answer])))
    assert prose_numbers_not_in_data(r, req) == [("relative_summary", 0.0123)]


# ---------------------------------------------------------------- a GridResult JSON file as the source


P2400 = ["--station-type", "dc_fast", "--ports", "16", "--kw-per-port", "150"]


@pytest.mark.parametrize("path", ["fixtures/grid_results/ok_2400.json", "fixtures/grid_results/ok_2400"])
def test_recheck_a_grid_file_standin(path, tmp_path, capsys):
    settings = load_settings(runs_dir=tmp_path / "runs")
    assert main(["--grid-file", path, *P2400, "--standin"], settings=settings) == 0
    out = capsys.readouterr().out
    assert out.startswith("Recheck of file_ok_2400 -> ")
    assert "Rules fired: V-A1 (rules out good): 1 new undervoltage(s)" in out and "C-1 (rules out high)" in out
    assert "Allowed: verdict marginal, bad; confidence limited, low" in out
    assert "Verdict: bad   Confidence: limited" in out and "C10 skipped" in out
    [new] = list((tmp_path / "runs" / "tests" / "recheck_file_ok_2400").iterdir())
    assert sorted(p.name for p in new.iterdir()) == ["agent4", "agent5", "agent6", "recheck.json"]


def test_grid_file_needs_a_matching_station_profile(tmp_path):
    settings = load_settings(runs_dir=tmp_path / "runs")
    with pytest.raises(SystemExit, match="needs the station profile"):
        main(["--grid-file", "fixtures/grid_results/ok_2400.json", "--standin"], settings=settings)
    with pytest.raises(SystemExit, match=r"total_kw \(600.0\) doesn't match the charger kW in the GridResult \(2400.0\)"):
        main(["--grid-file", "fixtures/grid_results/ok_2400.json", "--station-type", "dc_fast", "--ports", "4",
              "--kw-per-port", "150", "--standin"], settings=settings)


def test_grid_file_errors(tmp_path):
    settings = load_settings(runs_dir=tmp_path / "runs")
    with pytest.raises(SystemExit, match="not found"):
        main(["--grid-file", "fixtures/grid_results/nope", *P2400, "--standin"], settings=settings)
    with pytest.raises(SystemExit):                        # neither a run ID nor a file (argparse error)
        main([*P2400, "--standin"], settings=settings)
    with pytest.raises(SystemExit):                        # both
        main([SOURCE, "--grid-file", "fixtures/grid_results/ok_2400.json", *P2400], settings=settings)


def test_recheck_reports_agent6_edits_and_checks_the_final_response(source_run, tmp_path, capsys, monkeypatch):
    """Agent 6 edits the summary: the report lists the edit (field, kind, reason, old -> new), and the sentence-number
    check runs on the edited (final) response."""
    import agent6.testing.standin as standin6
    reply = {"outcome": "edited", "issue": None, "edits": [
        {"field": "summary", "new_value": "Voltage is about 0.123456 pu at its lowest.", "kind": "clarity",
         "reason": "the stand-in summary says nothing"}]}
    real = standin6.ScriptedResponseReviewer
    monkeypatch.setattr(standin6, "ScriptedResponseReviewer", lambda: real([reply]))
    settings = load_settings(runs_dir=tmp_path / "runs")
    assert main([SOURCE, "--standin"], settings=settings) == 0
    out = capsys.readouterr().out
    assert "Agent 6: edited   attempts: 1" in out and "edit summary (clarity): the stand-in summary says nothing" in out
    assert "    old: 'OVERALL stand-in: the feeder is described with the charger connected.'" in out
    assert "    new: 'Voltage is about 0.123456 pu at its lowest.'" in out and "The final response is the edited copy" in out
    assert "Final response: Numbers in sentences not found in the data (even rounded): 0.123456 (summary)" in out
    [new] = list((tmp_path / "runs" / "tests" / f"recheck_{SOURCE}").iterdir())
    saved = json.loads((new / "recheck.json").read_text(encoding="utf-8"))
    assert saved["review"]["status"] == "edited" and saved["review"]["interpretation"]["summary"].startswith("Voltage is")
