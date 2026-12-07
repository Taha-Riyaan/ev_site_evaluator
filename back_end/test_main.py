"""Offline tests for the HTTP API. Every agent is a fake or a scripted stand-in: no LLM, no grid, no cost.

    python -m pytest back_end -q
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import back_end.main as api
from agent1.graph import LevelsOutcome
from agent1.load_levels import LevelRun
from agent1.models import FinalOutput, HistoryEntry, ModelTokens
from agent1.settings import load_settings
from config import ModelPrice

FORM = {"bus": "60", "station_profile": {"station_type": "dc_fast", "ports": 4, "kw_per_port": 150}}
T = datetime(2026, 11, 22, tzinfo=timezone.utc)


def stopped(run_id="api-test", stop_reason="phase_mismatch") -> FinalOutput:
    return FinalOutput(run_id=run_id, run_status="stopped", needs_review=False, notices=[],
                       stop_reason=stop_reason, user_message="Bus '26' doesn't have all three phases.",
                       run_folder=f"{run_id}/", steps=2)


def history() -> list[HistoryEntry]:
    return [HistoryEntry(step=1, agent="orchestrator", attempt=1, started_at=T, ended_at=T, outcome="ok",
                         route="-> agent3 (R-INTAKE-OK)"),
            HistoryEntry(step=2, agent="agent3", attempt=1, started_at=T, ended_at=T, outcome="phase_mismatch",
                         route="stop: phase_mismatch (R-A3-PHASE-MISMATCH)", input_tokens=1_000_000,
                         output_tokens=0, llm_model="m", tokens_by_model={"m": ModelTokens(input_tokens=1_000_000)})]


@pytest.fixture
def settings(tmp_path, monkeypatch):
    s = load_settings(runs_dir=tmp_path / "runs", checkpoint_path=tmp_path / "checkpoints.sqlite",
                      default_model_file="C:/feeders/123Bus/IEEE123Master.dss")
    s = s.model_copy(update={"llm_prices": {"m": ModelPrice(input_usd_per_mtok=3.0, output_usd_per_mtok=15.0)}})
    monkeypatch.setattr(api, "load_settings", lambda: s)
    return s


def post(form=FORM, standin=False):
    return TestClient(api.app).post("/api/evaluations" + ("?standin=true" if standin else ""), json=form)


def test_frontend_is_served_from_root():
    client = TestClient(api.app)
    response = client.get("/")
    assert response.status_code == 200
    assert "<title>EV Site Evaluator</title>" in response.text
    assert client.get("/styles.css").status_code == 200
    assert client.get("/script.js").status_code == 200


def test_the_form_offers_only_three_phase_station_types_and_shows_the_new_fields():
    client = TestClient(api.app)
    page = client.get("/").text
    assert 'value="dc_fast"' in page and 'value="level2_commercial"' in page and "level2_home" not in page
    script = client.get("/script.js").text
    assert "level2_power_above_208v" in script and "fo.connection_summary" in script


def test_a_run_returns_its_final_output_unchanged_with_steps_and_cost(settings, monkeypatch):
    seen = {}

    async def fake_run_evaluation(form, *, settings, agents, run_id):
        seen.update(form=form, agents=agents, run_id=run_id)
        return SimpleNamespace(final_output=stopped(run_id), history=history())

    monkeypatch.setattr(api, "run_evaluation", fake_run_evaluation)
    response = post()
    assert response.status_code == 200
    body = response.json()
    run = body["runs"][0]
    assert body["run_id"] == seen["run_id"] == run["run_id"] and body["test_mode"] is False
    assert FinalOutput.model_validate(run["final_output"]) == stopped(seen["run_id"])
    assert [s["agent"] for s in run["steps"]] == ["orchestrator", "agent3"]
    assert run["steps"][0]["cost_usd"] is None and run["steps"][1]["cost_usd"] == 3.0
    assert run["cost_usd"] == body["total_cost_usd"] == 3.0 and body["levels_summary"] is None
    assert run["run_folder"] == str(settings.runs_dir / seen["run_id"])
    assert seen["agents"] is None and seen["form"].bus == "60" and seen["form"].station_profile.total_kw == 600
    assert run["cost_notes"] == body["total_cost_notes"] == [] and run["steps"][1]["cost_notes"] == []


def test_a_missing_price_gives_empty_costs_with_notes(settings, monkeypatch):
    settings.llm_prices.clear()

    async def fake_run_evaluation(form, *, settings, agents, run_id):
        return SimpleNamespace(final_output=stopped(run_id), history=history())

    monkeypatch.setattr(api, "run_evaluation", fake_run_evaluation)
    body = post().json()
    run, note = body["runs"][0], "No entry in FLOW_LLM_PRICES for m."
    assert run["steps"][0]["cost_notes"] == [] and run["steps"][1] == {**run["steps"][1], "cost_usd": None,
                                                                       "cost_notes": [note]}
    assert (run["cost_usd"], run["cost_notes"]) == (body["total_cost_usd"], body["total_cost_notes"]) == (None, [note])


@pytest.mark.parametrize("form", [
    {"station_profile": FORM["station_profile"]},                       # no bus
    {**FORM, "mode": "developer"},                                      # the removed field
    {**FORM, "station_profile": {**FORM["station_profile"], "ports": 0}},
    {**FORM, "station_profile": {"station_type": "level2_home", "ports": 1, "kw_per_port": 7.2}},   # removed type
])
def test_invalid_forms_are_rejected_before_any_run(form, settings, monkeypatch):
    async def unexpected(*a, **kw):
        raise AssertionError("an invalid form must not start an evaluation")

    monkeypatch.setattr(api, "run_evaluation", unexpected)
    monkeypatch.setattr(api, "run_evaluation_levels", unexpected)
    assert post(form).status_code == 422


def test_standin_runs_are_marked_as_test_mode(settings, monkeypatch):
    import agent1.testing.standins as standins
    sentinel = object()
    monkeypatch.setattr(standins, "standin_agents", lambda s: sentinel)

    async def fake_run_evaluation(form, *, settings, agents, run_id):
        assert agents is sentinel
        return SimpleNamespace(final_output=stopped(run_id), history=history())

    monkeypatch.setattr(api, "run_evaluation", fake_run_evaluation)
    assert post(standin=True).json()["test_mode"] is True


def test_standard_load_levels_run_every_level(settings, monkeypatch):
    async def fake_levels(form, *, settings, agents, run_id):
        levels = [LevelRun(multiplier=m, run_id=f"{run_id}_{suffix}",
                           state=SimpleNamespace(final_output=stopped(f"{run_id}_{suffix}"), history=history()))
                  for m, suffix in ((None, "L100"), (0.7, "L070"))]
        levels.append(LevelRun(multiplier=0.4, run_id=f"{run_id}_L040", error="ConnectionError: server gone"))
        record = {"summary": "as modelled: stopped (phase_mismatch); 0.7: stopped (phase_mismatch); "
                             "0.4: failed (error: ConnectionError)", "total_cost_usd": None}
        return LevelsOutcome(run_id=run_id, level_set="standard", levels=levels, record=record)

    async def unexpected(*a, **kw):
        raise AssertionError("load levels must go to run_evaluation_levels")

    monkeypatch.setattr(api, "run_evaluation_levels", fake_levels)
    monkeypatch.setattr(api, "run_evaluation", unexpected)
    body = post({**FORM, "load_levels": "standard"}).json()
    assert [r["level"] for r in body["runs"]] == ["as modelled", "0.7", "0.4"]
    assert body["runs"][2]["final_output"] is None and body["runs"][2]["error"].startswith("ConnectionError")
    assert body["levels_summary"].startswith("as modelled: stopped") and body["total_cost_usd"] is None


def test_a_run_that_crashes_answers_500_with_its_message(settings, monkeypatch):
    async def crashing(form, *, settings, agents, run_id):
        raise ConnectionError("the PowerMCP server closed the connection")

    monkeypatch.setattr(api, "run_evaluation", crashing)
    response = post()
    body = response.json()
    assert response.status_code == 500 and body["detail"].startswith("ConnectionError: the PowerMCP server")
    assert body["run_folder"] == str(settings.runs_dir / body["run_id"])


def test_the_real_graph_through_the_api(settings, monkeypatch):
    """The real Orchestrator graph with scripted agents (no grid, no LLM), through the endpoint and its thread."""
    import agent1.testing.standins as standins
    from agent5.testing.standin import ScriptedInterpreter
    from agent5.testing.test_interpreter import valid_600

    agents = standins.make_agents(standins.ScriptedGrid(standins.gr_ok()),
                                  interpreter=ScriptedInterpreter([valid_600(standins.rules_for("ok_600"))]))
    monkeypatch.setattr(standins, "standin_agents", lambda s: agents)
    body = post(standin=True).json()
    fo = body["runs"][0]["final_output"]
    assert fo["run_status"] == "completed" and fo["verdict_source"] == "agent5"
    assert fo["interpretation"]["verdict"] == "good"
    assert [s["agent"] for s in body["runs"][0]["steps"]] == ["orchestrator", "agent3", "agent4", "agent5", "agent6"]
    assert fo["notices"] == []                                         # not_reviewed is gone


def test_the_form_lists_the_review_notices():
    """The web form's notice texts match the Orchestrator's, and not_reviewed is gone (Agent 6)."""
    from agent1.final_output import NOTICE_TEXT
    script = TestClient(api.app).get("/script.js").text
    assert "not_reviewed" not in script
    for notice in ("review_flagged_issue", "review_unavailable"):
        assert f'{notice}: "{NOTICE_TEXT[notice]}"' in script
