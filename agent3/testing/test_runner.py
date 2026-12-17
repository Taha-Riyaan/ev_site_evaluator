"""Offline tests for the runner rules, the preflight, the checklist itself and the
Anthropic request format. No API key or LLM call needed.

    python -m pytest agent3/testing/test_runner.py -q
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

from pydantic import ValidationError

from agent3.settings import load_settings
from agent3.models import PROCEDURE_VERSION, ChargerSpec, GridFacts, GridRequest, GridResult, Limits, Snapshot
from agent3.compare import build_comparison
from agent3.runner import (PROMPT_CACHE, AgentRun, ToolCallRecord, bus_preflight, preflight_model, run_grid_agent,
                           run_loop, submit_tool_spec, with_prompt_cache)
from agent3.testing import checklist as CL
from agent3.testing.replay import ReplayServer, dump_folder, station_model
from agent3.testing.standin import AlwaysInvalid, InvalidThenValid, Looper, NeverSubmits, ProcedureStandIn

HERE = Path(__file__).resolve().parent

REAL = load_settings()
S = REAL  # replaced below by a copy whose runs go to pytest's temporary folder
FEEDER = str(S.test_feeder) if S.test_feeder else None
needs_feeder = pytest.mark.skipif(not FEEDER or not Path(FEEDER).is_file(), reason="AGENT3_TEST_FEEDER not set")


@pytest.fixture(scope="session", autouse=True)
def _runs_in_tmp(tmp_path_factory):
    """Every test run writes to a temporary folder that pytest cleans up, never into the repo's runs/."""
    global S
    S = REAL.model_copy(update={"runs_dir": tmp_path_factory.mktemp("runs")})


def req(bus="60", kw=600.0, model_file=None, station_type="dc_fast", ports=None, kw_per_port=None):
    """A request; without ports, a station of one port of `kw` (the answer key's ok cases are DC fast; the
    transformer is sized from ports x kW per port, the same either way)."""
    ports = ports or 1
    kw_per_port = kw_per_port or kw / ports
    return GridRequest(model_file=model_file or FEEDER or "x.dss", bus=bus, charger=ChargerSpec(
        kw=kw, station_type=station_type, ports=ports, kw_per_port=kw_per_port))


def loop(llm, tools=()):
    log = []
    run = asyncio.run(run_loop(req(), llm, list(tools), S, lambda k, d: log.append((k, d))))
    return run, log


# ---------------------------------------------------------------- loop rules


def test_never_submits_gets_one_reminder_then_fails():
    llm = NeverSubmits()
    run, log = loop(llm)
    assert run.reminded and llm.calls == 2
    assert run.result.status == "unexpected_error" and run.result.failed_stage == "agent_loop"
    assert sum(1 for k, _ in log if k == "reminder") == 1


def test_invalid_submissions_stop_at_the_attempt_limit():
    llm = AlwaysInvalid()
    run, _ = loop(llm)
    assert llm.calls == S.max_attempts == 3
    assert run.result.status == "unexpected_error" and run.result.failed_stage == "submission"
    assert run.result.submission_attempts == 3


def test_invalid_then_valid_is_accepted_and_counted():
    run, log = loop(InvalidThenValid())
    assert run.result.status == "compile_failed" and run.result.submission_attempts == 2
    assert any(k == "submit_invalid" for k, _ in log)


def test_tool_call_cap():
    class FakeTool:
        name = "get_model_summary_records"
        async def ainvoke(self, call):
            return '{"success": true, "payload": {"buses": 1}}'
    run, _ = loop(Looper(), [FakeTool()])
    assert run.result.status == "step_limit_reached"
    assert run.result.tool_calls_used == S.max_tool_calls


def test_first_message_states_the_tool_call_budget():
    from agent3.runner import _first_message
    s = S.model_copy(update={"max_tool_calls": 55})
    msg = _first_message(req(), s.max_tool_calls)
    assert "Tool-call budget for this run: 55 calls in total, including submit_result." in msg
    assert "GridRequest:" in msg


def test_runner_fills_request_and_counts_not_the_llm():
    run, _ = loop(InvalidThenValid())
    assert run.result.request.bus == "60" and run.result.llm_model == "scripted-standin"


# ---------------------------------------------------------------- preflight


def test_preflight_missing_file(tmp_path):
    assert "not found" in preflight_model(req(model_file=str(tmp_path / "nope.dss")), S)


def test_preflight_missing_redirect(tmp_path):
    master = tmp_path / "m.dss"
    master.write_text("Clear\nRedirect  Lines.dss  ! comment\nsolve\n")
    s = load_settings(allowed_roots=[str(tmp_path)])
    assert "Lines.dss" in preflight_model(req(model_file=str(master)), s)
    (tmp_path / "Lines.dss").write_text("")
    assert preflight_model(req(model_file=str(master)), s) is None


def test_preflight_outside_roots(tmp_path):
    master = tmp_path / "m.dss"
    master.write_text("Clear\n")
    s = load_settings(allowed_roots=[str(tmp_path / "elsewhere")])
    assert "outside the allowed roots" in preflight_model(req(model_file=str(master)), s)


@needs_feeder
def test_preflight_passes_on_123_bus():
    assert preflight_model(req(), S) is None


# ---------------------------------------------------------------- the bus preflight (code, before any LLM call)

PREFLIGHT_TOOLS = ["compile_opendss_file", "get_model_summary_records", "get_buses_records"]
PLAN_TOOLS = PREFLIGHT_TOOLS + ["get_transformers_records", "get_loads_records"]  # v0.4.0: the connection plan


def _transcript_kinds(run) -> list[str]:
    lines = (run.run_dir / "transcript.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line)["kind"] for line in lines if line.strip()]


@needs_feeder
@pytest.mark.parametrize("request_args, status, reason, tools", [
    (dict(bus="999"), "bus_not_found", "bus '999' not found among 132 buses", PREFLIGHT_TOOLS),
    (dict(bus="26"), "phase_mismatch", "bus '26' has nodes [1, 3]; a three-phase site needs 1, 2, 3", PLAN_TOOLS),
    (dict(bus="610"), "bus_level_not_supported", "bus '610' is a low-voltage bus (0.48 kV line-to-line): a DC fast "
     "station needs a feeder bus (above 1 kV and up to 33 kV), where a new transformer is added", PLAN_TOOLS),
    (dict(bus="60", kw=3000.0, ports=20), "station_too_large", "the station's full load is 3000.0 kW (20 x 150.0 kW), "
     "above the largest standard pad-mounted transformer at 480 V (2500 kVA, Con Edison EO-6229 (Rev 8, 2023) "
     "§4.8.6.1 standard pad-mounted sizes): the station is too large for a single transformer", PLAN_TOOLS),
])
def test_bus_preflight_stops_before_any_llm_call(request_args, status, reason, tools):
    llm = NeverSubmits()
    run = asyncio.run(run_grid_agent(req(**request_args), S, llm=llm))
    r = run.result
    assert (r.status, r.failed_stage, r.reason) == (status, "bus_check", reason)
    assert llm.calls == 0 and r.submission_attempts == 0 and r.tool_calls_used == 0
    # nothing solved or added: the only calls are the preflight's
    assert [c.name for c in run.tool_calls] == tools
    assert all(c.n == 0 and c.note.startswith("preflight") for c in run.tool_calls)
    kinds = _transcript_kinds(run)
    assert "ai" not in kinds and kinds.count("preflight_tool") == len(tools) and kinds[-1] == "preflight"


@needs_feeder
def test_bus_preflight_passes_bus_60_and_the_llm_starts():
    llm = NeverSubmits()
    run = asyncio.run(run_grid_agent(req(bus="60"), S, llm=llm))
    assert llm.calls == 2 and run.result.failed_stage == "agent_loop"  # the LLM ran (and never submitted)
    assert [c.name for c in run.tool_calls] == PLAN_TOOLS
    kinds = _transcript_kinds(run)
    assert "preflight" not in kinds and kinds.count("preflight_tool") == 5 and "ai" in kinds
    assert "connection_plan" in kinds
    plan = run.result.run_facts.connection   # a failure still carries the plan the preflight built
    assert plan.action == "new_transformer" and plan.transformers[0].kva == 750
    # v0.4.1: the station model is written by prepare_station_model, which this LLM never called; the preflight
    # only checked its folder
    assert plan.station_master is None and (Path(FEEDER).resolve().parent / "_derived").is_dir()


class _FakeTool:
    """Replies in order; the last reply repeats. An exception reply is raised."""
    def __init__(self, name, replies):
        self.name, self.replies, self.calls = name, list(replies), 0

    async def ainvoke(self, call):
        self.calls += 1
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


_OK = {"compile_opendss_file": '{"success": true, "payload": "compiled"}',
       "get_model_summary_records": '{"success": true, "payload": {"buses": 1}}',
       "get_buses_records": json.dumps({"success": True, "payload": {"name": ["60"], "nodes": [[1, 2, 3]],
                                                                     "kv_base": [2.4]}}),
       "get_transformers_records": '{"success": true, "payload": null}',   # a model with none: null
       "get_loads_records": json.dumps({"success": True, "payload": {"name": ["s1a"]}})}
_FAIL = '{"success": false, "error": "boom"}'


def _bus_preflight(bus="60", **replies):
    tools = {n: _FakeTool(n, replies.get(n, [ok])) for n, ok in _OK.items()}
    stop, calls, plan = asyncio.run(bus_preflight(req(bus=bus), tools, lambda k, d: None))
    return stop, calls, tools


def test_bus_preflight_retries_a_failed_call_once():
    stop, calls, tools = _bus_preflight(get_buses_records=[_FAIL, _OK["get_buses_records"]])
    assert stop is None and tools["get_buses_records"].calls == 2
    assert [(c.name, c.ok) for c in calls][2:4] == [("get_buses_records", False), ("get_buses_records", True)]


def test_bus_preflight_returns_the_plan():
    tools = {n: _FakeTool(n, [ok]) for n, ok in _OK.items()}
    stop, calls, plan = asyncio.run(bus_preflight(req(bus="60"), tools, lambda k, d: None))
    assert stop is None and [c.name for c in calls] == PLAN_TOOLS
    assert (plan.action, plan.building_bus, plan.transformers[0].kva) == ("new_transformer", "ev_bldg_60", 750)


@pytest.mark.parametrize("tool, status, stage", [
    ("compile_opendss_file", "compile_failed", "compile"),
    ("get_model_summary_records", "compile_failed", "compile"),
    ("get_buses_records", "unexpected_error", "bus_check"),
    ("get_transformers_records", "unexpected_error", "bus_check"),
    ("get_loads_records", "unexpected_error", "bus_check"),
])
@pytest.mark.parametrize("failure", [_FAIL, RuntimeError("boom")])
def test_bus_preflight_stops_when_a_call_fails_twice(tool, status, stage, failure):
    stop, _, tools = _bus_preflight(**{tool: [failure]})
    assert stop[:2] == (status, stage) and stop[2].startswith(f"{tool} failed 2 times: ") and "boom" in stop[2]
    assert tools[tool].calls == 2


def test_bus_preflight_zero_buses_is_model_not_found():
    stop, _, tools = _bus_preflight(get_model_summary_records=['{"success": true, "payload": {"buses": 0}}'])
    assert stop[:2] == ("model_not_found", "compile") and tools["get_buses_records"].calls == 0


def test_bus_preflight_bus_name_is_case_insensitive():
    buses = json.dumps({"success": True, "payload": {"name": ["Bus7"], "nodes": [[1, 2, 3]], "kv_base": [2.4]}})
    stop, _, _ = _bus_preflight(bus="bus7", get_buses_records=[buses])
    assert stop is None


# ---------------------------------------------------------------- prepare_station_model (v0.4.1)

# A feeder with two regulators and two capacitors. reg1's RegControl moves winding 2, so the `tap` column (the
# active winding, 1 here) is not its tap; reg2's moves winding 1.
_PREP_OK = {
    "get_regcontrols_records": json.dumps({"success": True, "payload": {
        "name": ["rc1", "rc2"], "transformer": ["Reg1", "reg2"], "tapwinding": ["2", "1"]}}),
    "get_pd_elements_records": json.dumps({"success": True, "payload": {
        "name": ["Line.l1", "Capacitor.c1", "Transformer.reg1", "Capacitor.c2"]}}),
    "get_transformers_records": json.dumps({"success": True, "payload": {
        "name": ["reg1", "reg2", "sub"], "tap": ["1", "0.99375", "1"],
        "taps": ["[1, 1.0375, ]", "[0.99375, 1, ]", "[1, 1, ]"]}}),
    "get_element_data": [json.dumps({"success": True, "payload": {"states": ["[ 1]"]}}),
                         json.dumps({"success": True, "payload": {"states": ["[1 0]"]}})],
}


def _prepared_setup(tmp_path, *calls, station=True, **replies):
    """A model file, its station folder, a plan from the bus preflight, a store after `calls`, and fake tools."""
    from agent3.artifacts import ArtifactStore
    from agent3.connection import StationModel
    model = tmp_path / "feeder" / "Master.dss"
    model.parent.mkdir()
    model.write_text("! a feeder\n", encoding="utf-8")
    folder = model.parent / "_derived"
    folder.mkdir()
    request = req(model_file=str(model))
    stop, _, plan = asyncio.run(bus_preflight(request, {n: _FakeTool(n, [ok]) for n, ok in _OK.items()},
                                              lambda k, d: None))
    assert stop is None
    store = ArtifactStore()
    for i, (tool, args, text) in enumerate(calls, 1):
        store.record(i, tool, args, text)
    tools = {n: _FakeTool(n, replies.get(n, ok if isinstance(ok, list) else [ok])) for n, ok in _PREP_OK.items()}
    sm = StationModel(plan=plan, folder=folder, model_file=str(model)) if station else None
    return request, store, sm, tools, model, folder


def _compile(path):
    return ("compile_opendss_file", {"dss_file": str(path)}, '{"success": true, "payload": "compiled"}')


_SOLVED = ("solve_snapshot", {"max_control_iter": 100}, json.dumps({"success": True, "payload": {"converged": True}}))


def _prepare(request, store, sm, tools, call_no=16):
    from agent3.runner import prepare_station_model
    log, records = [], []
    ok, text = asyncio.run(prepare_station_model(request, store, sm, tools, lambda k, d: log.append((k, d)),
                                                 records, call_no))
    return ok, text, log, records


def test_prepare_station_model_writes_the_baseline_states(tmp_path):
    from agent3.artifacts import CHARGER_ADDED
    from agent3.connection import master_problems
    request, store, sm, tools, model, folder = _prepared_setup(tmp_path, _compile(tmp_path / "feeder" / "Master.dss"),
                                                               _SOLVED)
    ok, text, log, records = _prepare(request, store, sm, tools)
    assert ok, text
    path = text.split("\n")[0].removeprefix("Station model written by code: ")
    assert Path(path).parent == folder and "__station_" in Path(path).name
    assert "(2 regulator tap(s), 2 capacitor(s))" in text
    body = Path(path).read_text(encoding="utf-8")
    # the tap at each RegControl's tap winding (reg1: winding 2 = 1.0375, not the `tap` column's 1), named as
    # the transformers table names it
    assert ["Transformer.reg1.wdg=2 Tap=1.0375", "Transformer.reg2.wdg=1 Tap=0.99375",
            "Capacitor.c1.states=[1]", "Capacitor.c2.states=[1 0]"] == [
        ln for ln in body.splitlines() if ln.startswith(("Transformer.", "Capacitor."))]
    assert body == sm.master_text and sm.plan.station_master == path == store.station_master
    assert master_problems(path, sm.master_text, sm.plan, model, {"Reg1": 2, "reg2": 1}, ["c1", "c2"],
                           {"Reg1": 1.0375, "reg2": 0.99375}, {"c1": [1], "c2": [1, 0]}) == []
    # the reads are code's, like the preflight's: n=0, logged as prepare_tool, outside the LLM's budget
    assert [(r.n, r.name, r.note) for r in records] == [
        (0, "get_regcontrols_records", "prepare_station_model (call #16), try 1"),
        (0, "get_pd_elements_records", "prepare_station_model (call #16), try 1"),
        (0, "get_transformers_records", "prepare_station_model (call #16), try 1"),
        (0, "get_element_data", "prepare_station_model (call #16), try 1"),
        (0, "get_element_data", "prepare_station_model (call #16), try 1")]
    assert [r.args.get("element_name") for r in records[3:]] == ["c1", "c2"]
    assert [k for k, _ in log] == ["prepare_tool"] * 5 + ["station_model"]
    assert log[-1][1]["regulators"] == [["reg1", 2, 1.0375], ["reg2", 1, 0.99375]]
    # from now on, compiling the station model adds the station
    store.record(3, *_compile(path))
    assert store.model.state == CHARGER_ADDED


def test_prepare_station_model_with_no_regulators_or_capacitors(tmp_path):
    none = '{"success": true, "payload": null}'
    request, store, sm, tools, _, _ = _prepared_setup(
        tmp_path, _compile(tmp_path / "feeder" / "Master.dss"), _SOLVED,
        get_regcontrols_records=[none], get_transformers_records=[none],
        get_pd_elements_records=[json.dumps({"success": True, "payload": {"name": ["Line.l1"]}})])
    ok, text, _, records = _prepare(request, store, sm, tools)
    assert ok and "(0 regulator tap(s), 0 capacitor(s))" in text and tools["get_element_data"].calls == 0
    body = Path(sm.plan.station_master).read_text(encoding="utf-8")
    assert not [ln for ln in body.splitlines() if ln.startswith(("Transformer.", "Capacitor."))]


@pytest.mark.parametrize("calls, label", [
    ((), "not loaded"),
    (("model",), "loaded, not solved"),
    (("model", "solved", "edit"), "charger added, not solved"),  # a load edited after the solve
    (("model", "solved", "station", "solved"), "with charger, solved"),
    (("other", "solved"), "baseline, solved"),                  # another model's baseline
])
def test_prepare_station_model_refuses_unless_the_circuit_is_the_solved_baseline(tmp_path, calls, label):
    other = tmp_path / "other.dss"
    steps = {"model": _compile(tmp_path / "feeder" / "Master.dss"), "solved": _SOLVED, "other": _compile(other),
             "station": _compile(tmp_path / "feeder" / "_derived" / "Master__station_x.dss"),
             "edit": ("edit_element", {"element_class": "load", "element_name": "s1a"}, '{"success": true}')}
    request, store, sm, tools, _, folder = _prepared_setup(tmp_path, *[steps[c] for c in calls])
    if "station" in calls:   # a store that already treats that file as the station model
        from agent3.artifacts import ArtifactStore
        store = ArtifactStore(station_master=str(folder / "Master__station_x.dss"))
        for i, c in enumerate(calls, 1):
            store.record(i, *steps[c])
    ok, text, log, records = _prepare(request, store, sm, tools)
    assert not ok and text.startswith("prepare_station_model error: the loaded circuit is ")
    assert label in text and "not the solved baseline of the request's model file" in text
    assert ("on the model" in text) == ("other" in calls or "station" in calls)
    assert not records and not log and all(t.calls == 0 for t in tools.values())
    assert not list(folder.glob("*__station_*")) and sm.plan.station_master is None


def test_prepare_station_model_without_a_plan_is_an_internal_error(tmp_path):
    request, store, _, tools, model, _ = _prepared_setup(tmp_path, _compile(tmp_path / "feeder" / "Master.dss"),
                                                         _SOLVED, station=False)
    ok, text, _, _ = _prepare(request, store, None, tools)
    assert not ok and "no connection plan" in text


@pytest.mark.parametrize("replies, expected", [
    ({"get_transformers_records": [_FAIL]}, "get_transformers_records failed 2 times: "),
    ({"get_element_data": [RuntimeError("pipe")]}, "get_element_data(capacitor, c1) failed 2 times: "),
    ({"get_element_data": [json.dumps({"success": True, "payload": {"states": ["on"]}})]},
     "the baseline's control states couldn't be read: ValueError: capacitor states 'on'"),
    ({"get_transformers_records": [json.dumps({"success": True, "payload": {"name": ["reg2"], "taps": ["[1, ]"]}})]},
     "the baseline's control states couldn't be read: ValueError: regulator transformer Reg1 is not in the "
     "transformers table"),
    ({"get_regcontrols_records": [json.dumps({"success": True, "payload": {
        "transformer": ["reg1", "reg1"], "tapwinding": ["1", "2"]}})]},
     "ValueError: regulator transformer reg1 is controlled on windings 1 and 2"),
])
def test_prepare_station_model_read_problems_are_tool_errors(tmp_path, replies, expected):
    request, store, sm, tools, _, folder = _prepared_setup(
        tmp_path, _compile(tmp_path / "feeder" / "Master.dss"), _SOLVED, **replies)
    ok, text, _, _ = _prepare(request, store, sm, tools)
    assert not ok and text.startswith("prepare_station_model error: ") and expected in text, text
    assert not list(folder.glob("*__station_*")) and sm.plan.station_master is None and store.station_master is None


def test_prepare_station_model_retries_a_failed_read_once(tmp_path):
    request, store, sm, tools, _, _ = _prepared_setup(
        tmp_path, _compile(tmp_path / "feeder" / "Master.dss"), _SOLVED,
        get_pd_elements_records=[_FAIL, _PREP_OK["get_pd_elements_records"]])
    ok, _, _, records = _prepare(request, store, sm, tools)
    assert ok and [(r.name, r.ok, r.note[-5:]) for r in records[1:3]] == [
        ("get_pd_elements_records", False, "try 1"), ("get_pd_elements_records", True, "try 2")]


# ---------------------------------------------------------------- submit tool + provider format


def test_submit_schema_has_no_refs():
    assert "$ref" not in json.dumps(submit_tool_spec())


# ---------------------------------------------------------------- prompt caching (Anthropic direct API only)


def _anthropic(monkeypatch, cls=None):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")
    from langchain_anthropic import ChatAnthropic
    return (cls or ChatAnthropic)(model="claude-sonnet-5-5", max_tokens=1024)


def test_prompt_cache_marker_added_for_an_anthropic_model(monkeypatch):
    from langchain_core.messages import HumanMessage
    model = _anthropic(monkeypatch)
    cached = with_prompt_cache(model, S.model_copy(update={"prompt_cache": True}))
    assert cached.model_kwargs["cache_control"] == PROMPT_CACHE == {"type": "ephemeral"}
    assert "cache_control" not in model.model_kwargs                          # the original is untouched
    assert cached._get_request_payload([HumanMessage(content="hi")])["cache_control"] == {"type": "ephemeral"}
    assert cached.model == model.model and cached.max_tokens == model.max_tokens


def test_prompt_cache_not_added_for_a_non_anthropic_model():
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    fake = GenericFakeChatModel(messages=iter([AIMessage(content="ok")]))
    assert with_prompt_cache(fake, S.model_copy(update={"prompt_cache": True})) is fake


def test_prompt_cache_not_added_for_anthropic_on_another_route(monkeypatch):
    """A ChatAnthropic subclass on another transport (as Bedrock's is) doesn't accept the top-level field."""
    from langchain_anthropic import ChatAnthropic

    class OtherRoute(ChatAnthropic):
        @property
        def _llm_type(self) -> str:
            return "anthropic-other-route"

    model = _anthropic(monkeypatch, OtherRoute)
    assert with_prompt_cache(model, S.model_copy(update={"prompt_cache": True})) is model


def test_prompt_cache_setting_turns_it_off(monkeypatch):
    monkeypatch.setenv("AGENT3_PROMPT_CACHE", "false")
    off = load_settings()
    assert off.prompt_cache is False
    model = _anthropic(monkeypatch)
    assert with_prompt_cache(model, off) is model and "cache_control" not in model.model_kwargs
    monkeypatch.delenv("AGENT3_PROMPT_CACHE")
    assert type(S).model_fields["prompt_cache"].default is True


def test_anthropic_request_payload_builds(monkeypatch):
    """Format a real conversation (stand-in run through PowerMCP) exactly as LangChain would send it to Anthropic."""
    if not FEEDER:
        pytest.skip("AGENT3_TEST_FEEDER not set")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")
    from langchain_anthropic import ChatAnthropic

    captured = {}

    class Capturing(ProcedureStandIn):
        async def ainvoke(self, messages):
            captured["messages"] = list(messages)
            captured["tools"] = self.tools
            return await super().ainvoke(messages)

    run = asyncio.run(run_grid_agent(req(), S, llm=Capturing()))
    assert run.result.status == "ok", run.result.reason
    from langchain_anthropic.chat_models import convert_to_anthropic_tool
    model = ChatAnthropic(model="claude-sonnet-5-5", max_tokens=S.llm_max_tokens)
    tools = [convert_to_anthropic_tool(t) for t in captured["tools"]]
    body = model._get_request_payload(captured["messages"], tools=tools)
    # with prompt caching: one top-level cache_control, the rest of the request unchanged (no block-level markers)
    cached_model = with_prompt_cache(model, S.model_copy(update={"prompt_cache": True}))
    cached = cached_model._get_request_payload(captured["messages"], tools=tools)
    assert "cache_control" not in json.dumps(body)
    assert cached["cache_control"] == {"type": "ephemeral"}
    assert {k: v for k, v in cached.items() if k != "cache_control"} == body
    assert body["system"] and len(body["messages"]) > 10
    names = {t["name"] for t in body["tools"]}
    assert "submit_result" in names and "solve_snapshot" in names
    # every tool_use the model made is answered by a tool_result in the next user turn
    uses = [b["id"] for m in body["messages"] if m["role"] == "assistant" and isinstance(m["content"], list)
            for b in m["content"] if b.get("type") == "tool_use"]
    results = {b["tool_use_id"] for m in body["messages"] if m["role"] == "user" and isinstance(m["content"], list)
               for b in m["content"] if b.get("type") == "tool_result"}
    assert set(uses[:-1]) <= results  # the last one is the accepted submit_result


# ---------------------------------------------------------------- the checklist itself catches problems


@pytest.fixture(scope="module")
def good_run():
    if not FEEDER:
        pytest.skip("AGENT3_TEST_FEEDER not set")
    return asyncio.run(run_grid_agent(req(), S, llm=ProcedureStandIn()))


def _fails(rows, cid):
    return [r for r in rows if r[0] == cid and not r[2]]


def test_checklist_passes_good_run(good_run):
    rows = CL.check_ok_case("ok_600", good_run)
    assert all(r[2] for r in rows), [r for r in rows if not r[2]]


def test_checklist_catches_wrong_number(good_run):
    bad = copy.deepcopy(good_run)
    bad.result.baseline.feeder_kw += 10
    assert _fails(CL.check_ok_case("ok_600", bad), "K02")


def test_checklist_catches_wrong_label(good_run):
    bad = copy.deepcopy(good_run)
    row = next(r for r in bad.result.comparison.violation_table if r.label == "new")
    object.__setattr__(row, "label", "made_worse")
    assert _fails(CL.check_ok_case("ok_600", bad), "K07")


def test_checklist_catches_a_wrong_connection(good_run):
    bad = copy.deepcopy(good_run)
    plan = bad.result.run_facts.connection
    object.__setattr__(plan.transformers[0], "kva", 1000.0)
    assert _fails(CL.check_ok_case("ok_600", bad), "K12")


def test_checklist_k10_forbids_add_element_and_other_files(good_run):
    bad = copy.deepcopy(good_run)
    bad.tool_calls.append(ToolCallRecord(99, "add_element", {"element_class": "load", "element_name": "ev_charger_60"},
                                         True, 10))
    bad.tool_calls.append(ToolCallRecord(100, "compile_opendss_file", {"dss_file": "C:/other/x.dss"}, True, 10))
    obs = _fails(CL.check_ok_case("ok_600", bad), "K10")
    assert obs and "add_element on load.ev_charger_60" in obs[0][3] and "compiled another file" in obs[0][3]
    ok = copy.deepcopy(good_run)
    ok.tool_calls.append(ToolCallRecord(99, "compile_opendss_file",
                                        {"dss_file": ok.result.run_facts.connection.station_master}, True, 10))
    ok.tool_calls.append(ToolCallRecord(100, "edit_element", {"element_class": "transformer", "element_name": "ev_tx_60"},
                                        True, 10))
    assert not _fails(CL.check_ok_case("ok_600", ok), "K10")


def test_checklist_catches_missing_caveat(good_run):
    bad = copy.deepcopy(good_run)
    bad.result.caveats = [c for c in bad.result.caveats if c.code != "placeholder_line_ratings"]
    assert _fails(CL.check_ok_case("ok_600", bad), "K09")


def test_checklist_catches_grid_change(good_run):
    bad = copy.deepcopy(good_run)
    bad.tool_calls.append(ToolCallRecord(99, "edit_element", {"element_class": "line", "element_name": "l115"}, True, 10))
    bad.tool_calls.append(ToolCallRecord(100, "disable_elements_by_type", {"element_type": "capacitor"}, True, 10))
    obs = _fails(CL.check_ok_case("ok_600", bad), "K10")
    assert obs and "line.l115" in obs[0][3] and "disable_elements_by_type" in obs[0][3]


def test_checklist_allows_fixing_the_charger(good_run):
    ok = copy.deepcopy(good_run)
    ok.tool_calls.append(ToolCallRecord(99, "edit_element", {"element_class": "load", "element_name": "ev_charger_60"}, True, 10))
    assert not _fails(CL.check_ok_case("ok_600", ok), "K10")


def test_checklist_catches_wrong_status_and_a_run_past_the_preflight(good_run):
    bad = copy.deepcopy(good_run)
    rows = CL.check_fail_case("bad_bus", bad)  # an ok run checked as if it were the bad-bus case
    assert _fails(rows, "F01") and _fails(rows, "F02")
    f05 = _fails(rows, "F05")
    assert f05 and "solve_snapshot" in f05[0][3] and "LLM turn(s)" in f05[0][3]


def test_the_llm_cannot_submit_a_bus_check_failure():
    """The bus check is code's: the LLM's schema has no bus_not_found / phase_mismatch / bus_check."""
    from agent3.models import AgentSubmission
    for status, stage in (("bus_not_found", "bus_check"), ("phase_mismatch", "bus_check"),
                          ("compile_failed", "bus_check"), ("station_too_large", "bus_check"),
                          ("bus_level_not_supported", "bus_check"), ("multiple_service_transformers", "bus_check")):
        with pytest.raises(ValidationError):
            AgentSubmission.model_validate({"status": status, "failed_stage": stage, "reason": "x"})


def test_checklist_reset_catches_different_baselines(good_run):
    other = copy.deepcopy(good_run)
    other.result.baseline.losses_kw += 5
    assert _fails(CL.check_reset({"ok_600": good_run, "ok_2400": other}), "R01")


def test_llm_error_returns_failure_not_crash():
    class Broken:
        model_label = "scripted-standin"
        def bind_tools(self, tools): return self
        async def ainvoke(self, messages): raise RuntimeError("no credits")
    run, log = loop(Broken())
    assert run.result.status == "unexpected_error" and "no credits" in run.result.reason
    assert any(k == "llm_error" for k, _ in log)


def test_env_file_api_key_reaches_this_process_only(tmp_path, monkeypatch):
    """The key in .env must be visible to LangChain (os.environ of this process)."""
    import os
    import config
    import agent3.settings
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=sk-ant-from-dotenv\n")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    agent3.settings.load_settings()
    assert os.environ.get("ANTHROPIC_API_KEY") == "sk-ant-from-dotenv"


def test_relative_skill_path_resolves_against_root(tmp_path, monkeypatch):
    """A relative AGENT3_SKILL_PATH means the project's file, wherever the command runs from."""
    import config
    monkeypatch.chdir(tmp_path)
    s = load_settings(skill_path="agent3/SKILL.md")
    assert s.skill_path == config.ROOT / "agent3" / "SKILL.md"
    assert s.skill_path.is_file()
    absolute = tmp_path / "elsewhere" / "SKILL.md"
    assert load_settings(skill_path=str(absolute)).skill_path == absolute


def test_relative_runs_dir_resolves_against_root(tmp_path, monkeypatch):
    """A relative FLOW_RUNS_DIR means a folder in the project root, wherever the command runs from."""
    import config
    monkeypatch.chdir(tmp_path)
    assert load_settings(runs_dir="runs_elsewhere").runs_dir == config.ROOT / "runs_elsewhere"
    absolute = tmp_path / "my_runs"
    assert load_settings(runs_dir=str(absolute)).runs_dir == absolute


def test_bad_server_command_is_reported_clearly():
    s = S.model_copy(update={"mcp_command": "C:/nope/python.exe"})  # S: runs go to the temp folder
    run = asyncio.run(run_grid_agent(req(), s, llm=NeverSubmits()))
    assert run.result.status == "unexpected_error" and "FLOW_MCP_COMMAND" in run.result.reason
    s = S.model_copy(update={"mcp_args": ["C:/nope/opendss_mcp.py"]})
    run = asyncio.run(run_grid_agent(req(), s, llm=NeverSubmits()))
    assert "FLOW_MCP_ARGS" in run.result.reason


def test_reset_check_skipped_when_only_one_ok_case_ran(good_run):
    assert CL.check_reset({"ok_600": good_run}) == []


def test_test_runs_stay_apart_from_system_runs(good_run, tmp_path):
    """Checklist sessions go under the real runs/tests/; pytest runs never touch the real runs/."""
    session = CL.session_dir("standin", REAL)  # path only; nothing is created
    assert session.parent == REAL.runs_dir / "tests" and session.name.startswith("checklist_standin_")
    assert good_run.run_dir.name == "agent3" and good_run.run_dir.parent.parent == S.runs_dir
    assert REAL.runs_dir not in good_run.run_dir.parents
    s = S.model_copy(update={"mcp_command": "C:/nope/python.exe"})
    run = asyncio.run(run_grid_agent(req(), s, llm=NeverSubmits(), runs_root=tmp_path))
    assert run.run_dir.parent.parent == tmp_path


# ---------------------------------------------------------------- synthetic facts (v0.2.0 submissions, now GridFacts)


def _snap(**over) -> dict:
    s = dict(feeder_kw=1000.0, feeder_kvar=300.0, losses_kw=20.0, losses_kvar=40.0, v_max_pu=1.04, v_min_pu=0.96,
             charger_bus_v_pu={"1": 0.99, "2": 1.0, "3": 0.995}, voltage_violations=[],
             thermal_violations=[{"element": "line.l1", "loading_pct": 110.0}],
             regulator_taps={"reg1": 1.0}, capacitor_states={"c1": [1]})
    s.update(over)
    return s


def _connection() -> dict:
    """A small valid connection plan: 600 kW DC fast behind a new 750 kVA transformer at bus 60."""
    return dict(chosen_bus="60", chosen_bus_kv_ll=2.4 * 3 ** 0.5, chosen_bus_level="feeder", action="new_transformer",
                building_bus="ev_bldg_60", building_bus_kv_ll=0.48,
                transformers=[dict(name="ev_tx_60", role="feeder_to_building", hv_bus="60", lv_bus="ev_bldg_60",
                                   kv_hv_ll=2.4 * 3 ** 0.5, kv_lv_ll=0.48, kva=750.0, xhl_pct=5.75,
                                   size_basis="EO-6229", impedance_basis="EO-5015")],
                loads=[dict(name="ev_charger_60", bus1="ev_bldg_60.1.2.3", phases=3, kv=0.48, kw=600.0, ports=4)],
                new_buses={"ev_bldg_60": 0.48})


def _sub(**over) -> dict:
    """Valid 'ok' facts (since v0.3.0 built by code, not submitted): l1 made worse (110 -> 115 %), l2 new, node 5.1 a new undervoltage."""
    d = dict(
        status="ok",
        run_facts=dict(procedure_version=PROCEDURE_VERSION, bus_nodes=[1, 2, 3], bus_kv_base_ln=2.4,
                       charger_kv_ll=0.48, charger_name="ev_charger_60", baseline_max_iterations=15,
                       charger_max_iterations=15, baseline_converged=True, charger_converged=True,
                       charger_confirmed_in_model=True, connection=_connection()),
        baseline=_snap(),
        with_charger=_snap(feeder_kw=1600.0, feeder_kvar=320.0, losses_kw=30.0, losses_kvar=60.0, v_min_pu=0.94,
                           charger_bus_v_pu={"1": 0.97, "2": 0.98, "3": 0.975},
                           voltage_violations=[{"node": "5.1", "kind": "undervoltage", "value_pu": 0.94}],
                           thermal_violations=[{"element": "line.l1", "loading_pct": 115.0},
                                               {"element": "line.l2", "loading_pct": 104.0}]),
        largest_voltage_drop={"node": "5.1", "baseline_pu": 0.96, "with_charger_pu": 0.94},
        caveats=[{"code": "assumed_service_transformer", "detail": "The station connects through ev_tx_60."},
                 {"code": "assumed_power_factor", "detail": "Charger power factor assumed 1.0."}],
    )
    d.update(over)
    return d


def _validate(d: dict) -> GridFacts:
    return GridFacts.model_validate(d, context={"limits": Limits()})


def _failure_sub(**over) -> dict:
    d = _sub(status="charger_not_converged", failed_stage="charger_run", reason="with-charger solve did not converge",
             with_charger=None, largest_voltage_drop=None)
    d.update(over)
    return d


# ---------------------------------------------------------------- v0.2.0: validators V1-V8

_LOSSES_FELL_TAPS_CHANGED = dict(losses_kw=15.0, regulator_taps={"reg1": 1.00625})

REJECT = {
    "V1": lambda: _sub(baseline=_snap(feeder_kw=-1.0)),
    "V2": lambda: _sub(baseline=_snap(charger_bus_v_pu={"1": 1.041, "2": 1.0, "3": 0.995})),
    "V2_partial": lambda: _failure_sub(baseline=_snap(charger_bus_v_pu={"1": 0.959, "2": 1.0, "3": 0.995})),
    "V3": lambda: (lambda d: {**d, "baseline": d["with_charger"], "with_charger": d["baseline"]})(_sub()),
    "V4": lambda: _sub(with_charger={**_sub()["with_charger"], "losses_kw": 15.0}),
    "V4_caveat": lambda: _sub(with_charger={**_sub()["with_charger"], **_LOSSES_FELL_TAPS_CHANGED}),
    "V5": lambda: _sub(run_facts={**_sub()["run_facts"], "charger_name": None}),
    "V5_connection": lambda: _sub(run_facts={**_sub()["run_facts"], "connection": None}),
    "V2_building": lambda: _sub(with_charger={**_sub()["with_charger"], "building_bus_v_pu": {"1": 0.93}}),
    "V6": lambda: _sub(largest_voltage_drop=None),
    "V7": lambda: _sub(with_charger={**_sub()["with_charger"], "voltage_violations": [
        {"node": "5.1", "kind": "undervoltage", "value_pu": 0.94},
        {"node": "5.1", "kind": "undervoltage", "value_pu": 0.94}]}),
    "V8": lambda: _sub(with_charger={**_sub()["with_charger"], "thermal_violations": [
        {"element": "line.l1", "loading_pct": 115.0}, {"element": "line.l2", "loading_pct": 100.0}]}),  # exactly at the limit
}

ACCEPT = {
    "V1": lambda: _sub(baseline=_snap(losses_kw=0.0)),  # losses >= 0, so 0 is allowed
    "V2": lambda: _sub(with_charger={**_sub()["with_charger"], "charger_bus_v_pu": {"1": 0.94, "2": 0.98, "3": 1.04}}),
    "V2_partial": lambda: _failure_sub(),
    "V3": lambda: _sub(),
    "V4_caveat": lambda: _sub(with_charger={**_sub()["with_charger"], **_LOSSES_FELL_TAPS_CHANGED},
                              caveats=_sub()["caveats"] + [{"code": "losses_decreased",
                                                           "detail": "losses 20.0 -> 15.0 kW; reg1 tap 1.0 -> 1.00625"}]),
    "V5_before_0.4.0": lambda: _sub(run_facts={**_sub()["run_facts"], "procedure_version": "0.3.4",
                                                "connection": None}),   # older results: no connection plan
    "V5": lambda: _sub(status="bus_not_found", failed_stage="bus_check", reason="bus '60' not found",
                       run_facts={"procedure_version": PROCEDURE_VERSION}, baseline=None, with_charger=None,
                       largest_voltage_drop=None),  # run facts are only required for 'ok'
    "V6": lambda: _sub(largest_voltage_drop=None, caveats=_sub()["caveats"] + [
        {"code": "value_unavailable", "detail": "largest_voltage_drop: the with-charger LN table could not be read."}]),
    "V7": lambda: _sub(),  # line.l1 appears in both snapshots, once in each: not a duplicate
    "V8": lambda: _sub(with_charger={**_sub()["with_charger"], "thermal_violations": [
        {"element": "line.l1", "loading_pct": 115.0}, {"element": "line.l2", "loading_pct": 100.0001}]}),
}


@pytest.mark.parametrize("rule", sorted(REJECT))
def test_validator_rejects(rule):
    with pytest.raises(ValidationError) as e:
        _validate(REJECT[rule]())
    assert rule.split("_")[0] in str(e.value)
    if rule == "V4_caveat":
        assert "losses_decreased" in str(e.value)
    if rule == "V8":
        assert "line.l2" in str(e.value)


@pytest.mark.parametrize("rule", sorted(ACCEPT))
def test_validator_accepts(rule):
    _validate(ACCEPT[rule]())


# ---------------------------------------------------------------- v0.2.0: build_comparison


def _snapshot(**over) -> Snapshot:
    return Snapshot.model_validate(_snap(**over))


def test_build_comparison_threshold_is_strict():
    lim = Limits()
    b = _snapshot(thermal_violations=[{"element": "line.a", "loading_pct": 110.0},
                                      {"element": "line.b", "loading_pct": 110.0}])
    c = _snapshot(thermal_violations=[{"element": "line.a", "loading_pct": 111.0},    # +1.0 exactly: unchanged
                                      {"element": "line.b", "loading_pct": 111.5}])   # +1.5: made worse
    comp = build_comparison(b, c, None, lim)
    labels = {r.element: r.label for r in comp.violation_table}
    assert labels == {"line.a": "unchanged", "line.b": "made_worse"}
    assert comp.largest_voltage_drop is None


def test_build_comparison_under_to_over_gives_resolved_and_new():
    b = _snapshot(voltage_violations=[{"node": "7.1", "kind": "undervoltage", "value_pu": 0.94}], thermal_violations=[])
    c = _snapshot(voltage_violations=[{"node": "7.1", "kind": "overvoltage", "value_pu": 1.06}], thermal_violations=[])
    comp = build_comparison(b, c, None, Limits())
    rows = sorted((r.element, r.kind, r.label) for r in comp.violation_table)
    assert rows == [("7.1", "overvoltage", "new"), ("7.1", "undervoltage", "resolved")]
    assert comp.violation_counts == {"new": {"overvoltage": 1}, "resolved": {"undervoltage": 1}}


def test_build_comparison_keeps_the_worst_10():
    c = _snapshot(thermal_violations=[{"element": f"line.x{i}", "loading_pct": 100.0 + i} for i in range(1, 13)])
    comp = build_comparison(_snapshot(thermal_violations=[]), c, None, Limits())
    assert comp.violation_counts == {"new": {"thermal": 12}}
    kept = [r.with_charger_value for r in comp.violation_table]
    assert len(kept) == 10 and kept == sorted(kept, reverse=True) and min(kept) == 103.0


@pytest.fixture(scope="module")
def good_run_2400():
    if not FEEDER:
        pytest.skip("AGENT3_TEST_FEEDER not set")
    return asyncio.run(run_grid_agent(req(kw=2400.0), S, llm=ProcedureStandIn()))


@pytest.mark.parametrize("case", ["ok_600", "ok_2400"])
def test_build_comparison_reproduces_the_answer_key(case, request):
    run = request.getfixturevalue("good_run" if case == "ok_600" else "good_run_2400")
    r = run.result
    assert r.status == "ok", r.reason
    comp = build_comparison(r.baseline, r.with_charger, r.largest_voltage_drop, r.request.limits)
    k = CL.KEY["cases"][case]["comparison"]
    assert comp.violation_counts == k["violation_counts"]
    by_label: dict = {}
    for row in comp.violation_table:
        by_label.setdefault(row.label, {}).setdefault(row.kind, []).append(row.element)
    assert {lab: {kind: sorted(els) for kind, els in d.items()} for lab, d in by_label.items()} == k["violations_by_label"]
    assert abs(comp.delta_feeder_kw - k["delta_feeder_kw"]) <= 1e-3
    assert {n: t.model_dump() for n, t in comp.tap_changes.items()} == k["tap_changes"]
    assert comp == r.comparison  # the runner stored the same comparison


# ---------------------------------------------------------------- v0.2.0: GridResult and the runner


def test_grid_result_json_round_trip():
    sub = _validate(_sub())
    gr = GridResult(**sub.model_dump(), comparison=build_comparison(sub.baseline, sub.with_charger,
                                                                     sub.largest_voltage_drop, Limits()),
                    request=req(), tool_calls_used=30, submission_attempts=1, llm_model="scripted-standin")
    assert GridResult.model_validate(gr.model_dump(mode="json")) == gr
    assert GridResult.model_validate_json(gr.model_dump_json()) == gr


needs_recording_600 = pytest.mark.skipif(
    not (dump_folder("dc600") / "plan.json").is_file(),
    reason="no recorded 600 kW tool outputs (local test data, kept out of git); make them with: "
           "python -m agent3.testing.dump_tool_outputs --case dc600 --out agent3/testing/fixtures/tool_outputs/dc600 "
           "--scrub")


def loop_recorded(llm, case="dc600", **server_kw):
    """run_loop on a recording, with the station model the runner's preflight would pass."""
    log = []
    run = asyncio.run(run_loop(req(), llm, ReplayServer(dump_folder(case), **server_kw).tools(), S,
                               lambda k, d: log.append((k, d)),
                               station=station_model(dump_folder(case), req().model_file)))
    return run, log


@needs_recording_600
def test_runner_fills_comparison_for_ok():
    """Offline: the stand-in on recorded 600 kW outputs; code extracts the facts and computes the comparison."""
    run, _ = loop_recorded(ProcedureStandIn())
    r = run.result
    assert r.status == "ok" and r.comparison is not None, r.reason
    assert r.comparison.violation_counts == CL.KEY["cases"]["ok_600"]["comparison"]["violation_counts"]
    assert r.comparison.delta_feeder_kw == r.with_charger.feeder_kw - r.baseline.feeder_kw
    drop = r.comparison.largest_voltage_drop
    assert drop.node == "83.1" and drop.delta_pu == drop.with_charger_pu - drop.baseline_pu


@needs_recording_600
def test_runner_leaves_comparison_empty_on_failure():
    """Every with-charger solve fails: charger_not_converged with the baseline kept, no comparison."""
    run, _ = loop_recorded(ProcedureStandIn(), fail_solves={2, 3, 4})
    assert run.result.status == "charger_not_converged" and run.result.comparison is None
    assert run.result.baseline is not None and run.result.with_charger is None
    assert [a.succeeded for a in run.result.run_facts.recovery_actions] == [False, False]


# ---------------------------------------------------------------- phase 4: the LLM-call marker and run_dir


class _BrokenLLM:
    model_label = "scripted-standin"
    def bind_tools(self, tools): return self
    async def ainvoke(self, messages): raise RuntimeError("529 overloaded")


def test_llm_call_failure_sets_the_marker():
    run, _ = loop(_BrokenLLM())
    r = run.result
    assert r.status == "unexpected_error" and r.failed_stage == "agent_loop" and r.llm_call_failed is True
    assert GridResult.model_validate_json(r.model_dump_json()).llm_call_failed is True


def test_other_agent_loop_failures_leave_the_marker_unset():
    assert loop(NeverSubmits())[0].result.llm_call_failed is False      # no submission after the reminder
    assert loop(AlwaysInvalid())[0].result.llm_call_failed is False     # three invalid submissions


def test_llm_call_failed_only_with_unexpected_error():
    sub = _validate(_failure_sub())
    with pytest.raises(ValidationError, match="llm_call_failed"):
        GridResult(**sub.model_dump(), request=req(), tool_calls_used=1, submission_attempts=1,
                   llm_model="x", llm_call_failed=True)


def test_marker_is_not_in_the_llm_schema():
    assert "llm_call_failed" not in json.dumps(submit_tool_spec())


def test_run_dir_argument_overrides_the_default_folder(tmp_path):
    s = S.model_copy(update={"mcp_command": "C:/nope/python.exe"})  # stops at preflight: no server, no LLM
    target = tmp_path / "20261109T000000Z_abc123" / "agent3" / "attempt_2"
    run = asyncio.run(run_grid_agent(req(), s, llm=NeverSubmits(), run_id="20261109T000000Z_abc123", run_dir=target))
    assert run.run_dir == target and (target / "transcript.jsonl").is_file()
    default = asyncio.run(run_grid_agent(req(), s, llm=NeverSubmits(), run_id="r1", runs_root=tmp_path))
    assert default.run_dir == tmp_path / "r1" / "agent3"   # unchanged without run_dir
