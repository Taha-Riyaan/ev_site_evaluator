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



def test_a_sequence_in_test_mode_returns_its_steps(settings, monkeypatch):
    """Several stations in sequence through the endpoint: the real graph with scripted agents; the response
    carries the content of steps.json. A single-station response has no `steps` key."""
    import json as _json
    import agent1.testing.standins as standins

    agents = standins.make_agents(standins.ScriptedGrid(*standins.gr_chain(2)))
    monkeypatch.setattr(standins, "standin_agents", lambda s: agents)
    form = {"stations": [{"bus": "60", "station_profile": FORM["station_profile"]},
                         {"bus": "67", "station_profile": FORM["station_profile"]}]}
    response = post(form, standin=True)
    assert response.status_code == 200, response.text
    body = response.json()
    fo = body["runs"][0]["final_output"]
    assert body["test_mode"] is True and fo["run_status"] == "completed" and fo["notices"] == []
    assert fo["verdict_source"] == "agent5" and fo["interpretation"]["status"] == "ok"      # stage 2: a verdict
    assert [r["step"] for r in body["steps"]["steps"]] == [1, 2] and body["steps"]["summary"] == fo["steps_summary"]
    assert body["steps"]["combined"]["new"] == 3 and body["steps"]["failed_step"] is None
    ids = [s["statement_id"] for s in fo["interpretation"]["required_statements"]]
    assert "R-SEQ" in ids and len(fo["connection_summary"].splitlines()) == 2
    saved = _json.loads((settings.runs_dir / body["run_id"] / "steps.json").read_text(encoding="utf-8"))
    assert saved == body["steps"]


def test_a_single_station_response_has_no_steps_key(settings, monkeypatch):
    async def fake_run_evaluation(form, *, settings, agents, run_id):
        return SimpleNamespace(final_output=stopped(run_id), history=history())

    monkeypatch.setattr(api, "run_evaluation", fake_run_evaluation)
    assert "steps" not in post().json()


@pytest.mark.parametrize("form", [
    {**FORM, "stations": [{"bus": "60", "station_profile": FORM["station_profile"]}] * 2},     # both forms
    {"stations": [{"bus": "60", "station_profile": FORM["station_profile"], "mode": "x"}] * 2},  # unknown field
])
def test_invalid_sequence_forms_are_rejected_before_any_run(form, settings, monkeypatch):
    async def unexpected(*a, **kw):
        raise AssertionError("an invalid form must not start an evaluation")

    monkeypatch.setattr(api, "run_evaluation", unexpected)
    assert post(form).status_code == 422


def test_the_form_lists_the_review_notices():
    """The web form's notice texts match the Orchestrator's (every notice), and not_reviewed and stage 1's
    sequence_facts_only are gone."""
    from agent1.final_output import NOTICE_TEXT
    script = TestClient(api.app).get("/script.js").text
    assert "not_reviewed" not in script and "sequence_facts_only" not in script
    for notice, text in NOTICE_TEXT.items():
        assert f'{notice}: "{text}"' in script


# --------------------------------------------------------------------------
# Several stations on the web form (stage 2)
# --------------------------------------------------------------------------


def test_the_form_offers_several_stations():
    client = TestClient(api.app)
    page = client.get("/").text
    assert 'name="mode" type="radio" value="single" checked' in page and 'value="several"' in page
    assert '<fieldset id="several" class="plain" hidden disabled>' in page and 'id="add_station"' in page
    row = page[page.index('<template id="station_row">'):page.index("</template>")]
    for name in ("s_bus", "s_station_type", "s_ports", "s_kw_per_port", "s_simultaneity"):
        assert f'name="{name}"' in row
    assert 'value="dc_fast"' in row and 'value="level2_commercial"' in row and "remove-station" in row
    script = client.get("/script.js").text
    # the payload: {stations: [{bus, station_profile}, ...]} without load levels (as modelled only)
    assert "return { stations: [...stationList.children].map(stationFrom) };" in script
    assert 'return { bus: value("s_bus"), station_profile: profile };' in script
    assert 'if (many) loadLevels.value = "as_modelled";' in script and "loadLevels.disabled = many;" in script
    assert "const MIN_STATIONS = 2;" in script and 'fetch("/api/form-settings")' in script


def test_form_settings_give_the_most_stations(settings):
    settings.max_stations = 4
    assert TestClient(api.app).get("/api/form-settings").json() == {"max_stations": 4}


def test_the_script_renders_the_step_table_as_text():
    script = TestClient(api.app).get("/script.js").text
    for header in ('"Step", "Bus", "Station", "Result checker", "New", "Worse", "Resolved", "Cost"',
                   "Original feeder vs all stations: ", "Stations, step by step", "The sequence stopped at ",
                   "Summary: ${seq.summary}", 'fo.connection_summary.split("\\n")',
                   "runBlock(run, response.steps)"):
        assert header in script, header
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script


STATIONS_FORM = {"stations": [{"bus": "60", "station_profile": FORM["station_profile"]},
                              {"bus": "67", "station_profile": FORM["station_profile"]}]}


@pytest.mark.parametrize("form, where", [
    ({**STATIONS_FORM, "load_levels": "standard"}, "stations can't be combined with load_levels 'standard'"),
    ({"stations": [{"bus": "60", "station_profile": {**FORM["station_profile"], "ports": 0}}] * 2}, "ports"),
])
def test_sequence_forms_the_page_must_not_send_are_rejected(form, where, settings, monkeypatch):
    async def unexpected(*a, **kw):
        raise AssertionError("an invalid form must not start an evaluation")

    monkeypatch.setattr(api, "run_evaluation", unexpected)
    response = post(form)
    assert response.status_code == 422 and where in response.text


def test_a_stopped_sequence_returns_the_completed_steps(settings, monkeypatch):
    """Step 2's Agent 4 blocks twice: the response names the failed step and keeps step 1's row."""
    import agent1.testing.standins as standins

    chain = standins.gr_chain(2)
    broken2 = chain[1].model_copy(update={"with_charger": chain[1].with_charger.model_copy(
        update={"v_max_pu": 1.06})})
    agents = standins.make_agents(standins.ScriptedGrid(chain[0], broken2, broken2))
    monkeypatch.setattr(standins, "standin_agents", lambda s: agents)
    body = post(STATIONS_FORM, standin=True).json()
    fo = body["runs"][0]["final_output"]
    assert (fo["run_status"], fo["stop_reason"], fo["failed_step"]) == ("stopped", "blocked_by_checker",
                                                                       {"step": 2, "bus": "67"})
    assert fo["user_message"].startswith("Step 2 of 2 (bus 67) stopped the sequence.")
    assert [r["step"] for r in body["steps"]["steps"]] == [1] and body["steps"]["combined"] is None
    assert body["steps"]["failed_step"]["step"] == 2


# --------------------------------------------------------------------------
# The uploaded feeder folder (POST /api/evaluations/upload)
# --------------------------------------------------------------------------

FEEDER = {"123Bus/IEEE123Master.dss": b"Redirect sub/lines.dss\n", "123Bus/sub/lines.dss": b"! lines\n"}


def upload(form=FORM, master="123Bus/IEEE123Master.dss", feeder=FEEDER, standin=False):
    import json
    files = [("files", (path.rsplit("/", 1)[-1], content)) for path, content in feeder.items()]
    data = {"form": json.dumps(form), "master": master, "paths": list(feeder)}
    return TestClient(api.app).post("/api/evaluations/upload" + ("?standin=true" if standin else ""),
                                    data=data, files=files)


@pytest.fixture
def upload_settings(settings):
    settings.allowed_roots = [str(settings.runs_dir)]
    return settings


def test_an_uploaded_feeder_is_saved_with_its_run_and_studied(upload_settings, monkeypatch):
    seen = {}

    async def fake_run_evaluation(form, *, settings, agents, run_id):
        seen.update(form=form, run_id=run_id)
        return SimpleNamespace(final_output=stopped(run_id), history=history())

    monkeypatch.setattr(api, "run_evaluation", fake_run_evaluation)
    response = upload()
    assert response.status_code == 200
    feeder = upload_settings.runs_dir / seen["run_id"] / "feeder"          # the folder's own name is dropped
    assert (feeder / "IEEE123Master.dss").read_bytes() == FEEDER["123Bus/IEEE123Master.dss"]
    assert (feeder / "sub" / "lines.dss").read_bytes() == FEEDER["123Bus/sub/lines.dss"]
    assert seen["form"].model_file == (feeder / "IEEE123Master.dss").as_posix()
    assert response.json()["run_id"] == seen["run_id"]


def test_a_form_model_file_is_replaced_by_the_upload(upload_settings, monkeypatch):
    seen = {}

    async def fake_run_evaluation(form, *, settings, agents, run_id):
        seen["model_file"] = form.model_file
        return SimpleNamespace(final_output=stopped(run_id), history=history())

    monkeypatch.setattr(api, "run_evaluation", fake_run_evaluation)
    assert upload({**FORM, "model_file": "C:/elsewhere/Other.dss"}).status_code == 200
    assert seen["model_file"].endswith("/feeder/IEEE123Master.dss")


@pytest.mark.parametrize("kwargs", [
    {"master": "123Bus/missing.dss"},                                         # not in the folder
    {"master": "123Bus/notes.txt", "feeder": {**FEEDER, "123Bus/notes.txt": b""}},   # not a .dss
    {"feeder": {**FEEDER, "123Bus/../escape.dss": b""}},                      # path escape
    {"feeder": {**FEEDER, "C:/abs.dss": b""}},                                # drive path
])
def test_unusable_uploads_answer_400_and_save_nothing(kwargs, upload_settings, monkeypatch):
    async def unexpected(*a, **kw):
        raise AssertionError("an unusable upload must not start an evaluation")

    monkeypatch.setattr(api, "run_evaluation", unexpected)
    assert upload(**kwargs).status_code == 400
    assert not upload_settings.runs_dir.exists()


def test_an_upload_outside_the_allowed_roots_is_refused_before_saving(settings, monkeypatch):
    async def unexpected(*a, **kw):
        raise AssertionError("must not run")

    monkeypatch.setattr(api, "run_evaluation", unexpected)
    settings.allowed_roots = ["C:/somewhere/else"]
    response = upload()
    assert response.status_code == 400 and "FLOW_ALLOWED_ROOTS" in response.json()["detail"]
    assert not settings.runs_dir.exists()


def test_an_invalid_form_with_an_upload_gets_422(upload_settings, monkeypatch):
    async def unexpected(*a, **kw):
        raise AssertionError("must not run")

    monkeypatch.setattr(api, "run_evaluation", unexpected)
    response = upload({"station_profile": FORM["station_profile"]})            # no bus
    assert response.status_code == 422 and response.json()["detail"][0]["loc"][:2] == ["body", "bus"]
    assert not upload_settings.runs_dir.exists()


def test_the_form_requires_a_feeder_folder_and_a_master_file():
    page = TestClient(api.app).get("/").text
    assert 'id="feeder_folder"' in page and "webkitdirectory" in page and 'id="master_file"' in page
    assert 'id="model_file"' not in page
    assert "/api/evaluations/upload" in TestClient(api.app).get("/script.js").text
