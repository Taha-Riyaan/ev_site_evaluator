"""Agent 3 v0.5.0: several stations in sequence. The up-front check (plan_sequence) and the step studies, with
the procedure stand-in through the real PowerMCP server (free: no LLM). Needs AGENT3_TEST_FEEDER (the 123-bus).

    python -m pytest agent3/testing/test_sequence.py -q
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage

from agent1.sequence import snapshot_differences
from agent3.models import ChargerSpec, ConnectionPlan, GridRequest, PriorStation
from agent3.runner import plan_sequence, run_grid_agent
from agent3.settings import load_settings
from agent3.testing.standin import ProcedureStandIn

REAL = load_settings()
FEEDER = str(REAL.test_feeder) if REAL.test_feeder else None
pytestmark = pytest.mark.skipif(not FEEDER or not Path(FEEDER).is_file(), reason="AGENT3_TEST_FEEDER not set")


@pytest.fixture(scope="module")
def S(tmp_path_factory):
    return REAL.model_copy(update={"runs_dir": tmp_path_factory.mktemp("runs")})


def charger(kw: float = 600.0) -> ChargerSpec:
    return ChargerSpec(kw=kw, station_type="dc_fast", ports=1, kw_per_port=kw)


def req(bus: str, **kw) -> GridRequest:
    return GridRequest(model_file=FEEDER, bus=bus, charger=charger(), **kw)


def plans_for(buses, S, run_dir: Path):
    sp = asyncio.run(plan_sequence([req(b) for b in buses], S, run_dir=run_dir))
    assert sp.ok, sp.stop
    return sp.plans


def step_request(k: int, buses, plans: list[ConnectionPlan], planned: ConnectionPlan = None) -> GridRequest:
    prior = [PriorStation(bus=buses[i], charger=charger(), connection=plans[i]) for i in range(k - 1)]
    return req(buses[k - 1], prior_stations=prior, planned_connection=planned or plans[k - 1])


class Recording(ProcedureStandIn):
    """The procedure stand-in, keeping every message it was sent."""

    def __init__(self):
        super().__init__()
        self.seen: list = []

    async def ainvoke(self, messages):
        self.seen = list(messages)
        return await super().ainvoke(messages)

    def rejections(self) -> list[str]:
        return [m.content for m in self.seen if isinstance(m, ToolMessage) and "Submission rejected" in m.content]


def study(request: GridRequest, S, tmp_path: Path, name: str, llm=None):
    return asyncio.run(run_grid_agent(request, S, llm=llm or Recording(), run_dir=tmp_path / name))


# ---------------------------------------------------------------- the up-front check


def test_two_stations_are_planned_in_one_session(S, tmp_path):
    sp = asyncio.run(plan_sequence([req("60"), req("67")], S, run_dir=tmp_path))
    assert sp.ok and [p.chosen_bus for p in sp.plans] == ["60", "67"]
    assert [p.transformers[0].name for p in sp.plans] == ["ev_tx_60", "ev_tx_67"]
    assert sum(1 for c in sp.tool_calls if c.name == "compile_opendss_file") == 1     # one compile, one session
    assert (tmp_path / "plans.json").is_file() and (tmp_path / "transcript.jsonl").is_file()


def test_the_same_bus_twice_gets_new_names(S, tmp_path):
    p1, p2 = plans_for(["60", "60"], S, tmp_path)
    assert (p1.transformers[0].name, p1.building_bus, p1.loads[0].name) == ("ev_tx_60", "ev_bldg_60", "ev_charger_60")
    assert (p2.transformers[0].name, p2.building_bus, p2.loads[0].name) == (
        "ev_tx_60_2", "ev_bldg_60_2", "ev_charger_60_2")
    assert p2.names_changed and p2.action == "new_transformer"   # not station 1's transformer (excluded by name)


def test_a_bad_bus_as_station_3_stops_the_check(S, tmp_path):
    sp = asyncio.run(plan_sequence([req("60"), req("67"), req("zz9")], S, run_dir=tmp_path))
    assert not sp.ok and sp.failed_index == 3 and sp.stop[0] == "bus_not_found" and len(sp.plans) == 2
    assert "zz9" in sp.stop[2]


# ---------------------------------------------------------------- the step studies


@pytest.mark.parametrize("buses", [("60", "67"), ("60", "60")])
def test_two_steps_chain_exactly(buses, S, tmp_path):
    plans = plans_for(buses, S, tmp_path / "check")
    llm1, llm2 = Recording(), Recording()
    r1 = study(step_request(1, buses, plans), S, tmp_path, "s1", llm1).result
    r2 = study(step_request(2, buses, plans), S, tmp_path, "s2", llm2).result
    assert r1.status == "ok", r1.reason
    assert r2.status == "ok", r2.reason
    assert r1.submission_attempts == r2.submission_attempts == 1
    assert snapshot_differences(r1.with_charger, r2.baseline) == []          # the consistency check, exact
    # the up-front plan has no station model yet (Agent 3 writes it): everything else is the plan studied
    assert r2.run_facts.connection.model_copy(update={"station_master": None}) == plans[1]
    assert r2.run_facts.procedure_version == "0.5.0"
    # step 2's first message: the baseline model, the earlier station, the station model
    first = llm2.seen[1].content
    assert "Baseline model for this run (compile it in step 1): " in first and "__station_" in first
    assert f"bus {buses[0]}" in first and r2.run_facts.connection.station_master in first
    assert "prior_stations" not in first.split("GridRequest:\n", 1)[1]
    # step 1 of a sequence is the single-station study: its baseline is the feeder itself
    assert f"Baseline model for this run (compile it in step 1): {FEEDER}" in llm1.seen[1].content


def test_a_replan_that_differs_is_a_code_bug(S, tmp_path):
    plans = plans_for(["60", "67"], S, tmp_path / "check")
    t = plans[1].transformers[0]
    wrong = plans[1].model_copy(update={"transformers": [t.model_copy(update={"kva": t.kva * 2})]})
    llm = Recording()
    r = study(step_request(2, ["60", "67"], plans, planned=wrong), S, tmp_path, "s2", llm).result
    assert (r.status, r.failed_stage) == ("unexpected_error", "bus_check")
    assert "differs from the up-front check's plan" in r.reason
    assert llm.seen == []                                                   # stopped before the LLM


class TamperedBaselineFile(Recording):
    """Changes the baseline model on disk after code wrote it (a comment line: the model itself is the same)."""

    async def ainvoke(self, messages):
        out = await super().ainvoke(messages)
        if len(self.seen) == 2:                          # the first turn: code has written the baseline model
            p = Path(self.baseline_model)
            self.original_text = p.read_text(encoding="utf-8")
            p.write_text(self.original_text + "! tampered\n", encoding="utf-8")
        return out


class OriginalAsBaseline(Recording):
    """Compiles the original feeder for the baseline instead of the baseline model."""

    def script(self, req):
        self.baseline_model = None
        return super().script(req)


def test_integrity_a_covers_the_baseline_model(S, tmp_path):
    """Check (a) on the baseline model: code ends the run (integrity problems aren't the LLM's to fix)."""
    plans = plans_for(["60", "67"], S, tmp_path / "check")
    llm = TamperedBaselineFile()
    try:
        r = study(step_request(2, ["60", "67"], plans), S, tmp_path, "s2", llm).result
    finally:
        Path(llm.baseline_model).write_text(llm.original_text, encoding="utf-8")   # leave the feeder folder as found
    assert (r.status, r.failed_stage) == ("unexpected_error", "submission")
    assert "(a) the baseline model " in r.reason and "changed since code wrote it" in r.reason, r.reason


def test_integrity_d_baseline_solved_on_the_original_feeder_is_rejected(S, tmp_path):
    plans = plans_for(["60", "67"], S, tmp_path / "check")
    llm = OriginalAsBaseline()
    r = study(step_request(2, ["60", "67"], plans), S, tmp_path, "s2", llm).result
    assert r.status == "unexpected_error"
    msg = llm.rejections()[0]
    assert "baseline.solve: " in msg and "not the baseline model " in msg and "__station_" in msg, msg
