"""Offline tests for the v0.3.0 wrapper: artifacts and states, headers and views, read_artifact,
the pointer checks, extraction and code caveats. All on REAL PowerMCP outputs recorded in
testing/fixtures/tool_outputs/ (replayed: no server, no LLM, no API key).

    python -m pytest agent3/testing/test_wrapper.py -q
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
import re
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from agent3.artifacts import (
    BASELINE_SOLVED, CHARGER_ADDED, LOADED, NOT_LOADED, WITH_CHARGER_FAILED, WITH_CHARGER_SOLVED,
    ArtifactError, ArtifactStore, parse_filter, read_artifact,
)
from agent3.extract import (
    element_loadings, regulator_windings, tap_at_winding, thermal_violation_values, untrusted_transformers,
    voltage_violation_values,
)
from agent3.models import ChargerSpec, GridRequest, GridResult, Limits
from agent3.runner import ToolCallRecord, run_loop, skill_version
from agent3.settings import load_settings
from agent3.testing import checklist as CL
from agent3.testing.replay import ReplayServer, dump_folder, station_model
from agent3.testing.standin import ProcedureStandIn, _call
from agent3.views import ViewContext, body, message

HERE = Path(__file__).resolve().parent
S = load_settings()
LIM = Limits()
HEADER = re.compile(r"^\[A\d{3} · [a-z_]+ · state: [^\]]+\]$")

# The recordings (dump_tool_outputs.py, v0.4.1): case -> (bus, station type, ports, kW per port).
CASES = {"dc600": ("60", "dc_fast", 4, 150.0), "dc2400": ("60", "dc_fast", 16, 150.0),
         "l2_35": ("60", "level2_commercial", 5, 7.0), "l2_610": ("610", "level2_commercial", 5, 7.0)}

# Call numbers in a recorded dump: the same sequence for every case, shifted by the number of station loads
# (1 for DC fast, 3 for these Level 2 cases) after the station's load read-backs.
BASE = dict(summary=11, vv=12, currents=13, loading=14, voltages=15, transformers=16, caps=(17, 18, 19, 20))
PRE_SOLVE = dict(summary=8, voltages=9)
SOLVE = 10
STATION = dict(compile=21, summary=22, buses=23, load=26)


def with_calls(case: str) -> dict:
    """The with-station readings' call numbers in this case's dump."""
    n = 2 if CASES[case][1] == "level2_commercial" else 0
    return dict(solve=27 + n, summary=28 + n, vv=29 + n, currents=30 + n, loading=31 + n, voltages=32 + n,
                transformers=33 + n, caps=tuple(c + n for c in (34, 35, 36, 37)))


WITH = with_calls("dc600")  # the DC fast cases


REGENERATE = ("python -m agent3.testing.dump_tool_outputs --case {case} "
              "--out agent3/testing/fixtures/tool_outputs/{case} --scrub")


def need_recording(case: str) -> None:
    """The recorded outputs are local test data, kept out of git (.gitignore). Skip, with the
    command that makes them (free: real PowerMCP, no LLM), when they aren't there."""
    if not (dump_folder(case) / "index.json").is_file() or not (dump_folder(case) / "plan.json").is_file():
        pytest.skip(f"no v0.4.1 recorded tool outputs for {case}; make them with: {REGENERATE.format(case=case)}")


def raw(case: str, call: int) -> str:
    need_recording(case)
    return ReplayServer(dump_folder(case)).raw(call)


def P(case: str, call: int):
    return json.loads(raw(case, call))["payload"]


MODEL = "<FEEDER_DIR>\\IEEE123Master.dss"  # the model file as the scrubbed recordings name it


def request(case: str, name=None) -> GridRequest:
    bus, station, ports, kpp = CASES[case]
    return GridRequest(model_file=MODEL, bus=bus, charger=ChargerSpec(
        kw=ports * kpp, name=name, station_type=station, ports=ports, kw_per_port=kpp))


class Recording(ProcedureStandIn):
    """The procedure stand-in, keeping every message it was sent."""
    def __init__(self):
        super().__init__()
        self.seen: list = []

    async def ainvoke(self, messages):
        self.seen = list(messages)
        return await super().ainvoke(messages)


def replay_run(case="dc600", llm=None, run_dir=None, ref_base=None, settings=None, station=None, **server_kw):
    need_recording(case)
    srv = ReplayServer(dump_folder(case), **server_kw)
    log: list = []
    run = asyncio.run(run_loop(request(case), llm or ProcedureStandIn(), srv.tools(), settings or S,
                               lambda k, d: log.append((k, d)), run_dir=run_dir, ref_base=ref_base,
                               station=station or station_model(dump_folder(case))))
    return run, log


def tool_messages(llm: Recording) -> dict[str, str]:
    """Artifact ID -> the text the LLM received."""
    out = {}
    for m in llm.seen:
        if isinstance(m, ToolMessage) and m.content.startswith("[A"):
            out[m.content[1:5]] = m.content
    return out


@pytest.fixture(scope="module")
def ok_runs():
    return {case: replay_run(case)[0] for case in CASES}


# ================================================================ extraction on the real outputs


@pytest.mark.parametrize("case", sorted(CASES))
def test_snapshot_values_are_the_tools_values_unrounded(ok_runs, case):
    r = ok_runs[case].result
    assert r.status == "ok", r.reason
    bus = CASES[case][0]
    plan = r.run_facts.connection
    for snap, calls in ((r.baseline, BASE), (r.with_charger, with_calls(case))):
        s = P(case, calls["summary"])
        assert (snap.feeder_kw, snap.feeder_kvar, snap.losses_kw, snap.losses_kvar, snap.v_max_pu, snap.v_min_pu) == (
            s["P feeder (kW)"][0], s["Q feeder (kvar)"][0], s["P losses (kW)"][0], s["Q losses (kvar)"][0],
            s["max voltage (pu)"][0], s["min voltage (pu)"][0])
        ln = P(case, calls["voltages"])
        assert snap.charger_bus_v_pu == {"1": ln[bus]["node1"], "2": ln[bus]["node2"], "3": ln[bus]["node3"]}
        tr = P(case, calls["transformers"])
        regs = P(case, 4)["transformer"]
        assert snap.regulator_taps == {n: float(t) for n, t in zip(tr["name"], tr["tap"]) if n in regs}
        assert snap.capacitor_states == {"c83": [1], "c88a": [1], "c90b": [1], "c92c": [1]}
    # the building bus is new: no baseline value; with the station, its voltages as the tool gave them
    assert r.baseline.building_bus_v_pu is None
    ln = P(case, with_calls(case)["voltages"])[plan.building_bus]
    assert r.with_charger.building_bus_v_pu == {"1": ln["node1"], "2": ln["node2"], "3": ln["node3"]}
    f = r.run_facts
    row = P(case, 3)
    kv_base = row["kv_base"][row["name"].index(bus)]
    assert f.bus_nodes == [1, 2, 3] and f.bus_kv_base_ln == kv_base
    assert f.charger_kv_ll == plan.loads[0].kv and f.charger_name == plan.loads[0].name
    assert plan.chosen_bus_kv_ll == kv_base * math.sqrt(3) and plan.action == "new_transformer"
    assert (f.baseline_converged, f.charger_converged, f.charger_confirmed_in_model) == (True, True, True)
    assert (f.baseline_max_iterations, f.charger_max_iterations, f.control_mode) == (15, 15, "Static")
    assert f.procedure_version == skill_version(S.skill_path.read_text(encoding="utf-8")) == "0.4.1"


@pytest.mark.parametrize("dump,case", [("dc600", "ok_600"), ("dc2400", "ok_2400"), ("l2_35", "ok_l2_35"),
                                       ("l2_610", "ok_l2_610")])
def test_snapshots_match_the_answer_key(ok_runs, dump, case):
    r, k, tol = ok_runs[dump].result, CL.KEY["cases"][case], CL.TOL
    assert not CL._snapshot_diffs(r.baseline, k["baseline"]) and not CL._snapshot_diffs(r.with_charger, k["with_charger"])
    assert r.baseline.regulator_taps == k["baseline"]["regulator_taps"]
    assert r.with_charger.regulator_taps == k["with_charger"]["regulator_taps"]
    assert len(r.baseline.thermal_violations) == k["baseline"]["thermal_violation_count"]
    assert len(r.with_charger.thermal_violations) == k["with_charger"]["thermal_violation_count"]
    assert len(r.with_charger.voltage_violations) == k["with_charger"]["voltage_violation_count"]
    assert r.comparison.violation_counts == k["comparison"]["violation_counts"]
    by_label: dict = {}
    for row in r.comparison.violation_table:
        by_label.setdefault(row.label, {}).setdefault(row.kind, []).append(row.element)
    assert {lab: {kd: sorted(els) for kd, els in d.items()} for lab, d in by_label.items()} == \
        k["comparison"]["violations_by_label"]
    assert abs(r.comparison.delta_feeder_kw - k["comparison"]["delta_feeder_kw"]) <= tol["kw"]


def test_2400_kw_voltage_violation_is_the_building_bus_node_value(ok_runs):
    """2,400 kW DC fast behind a 2,500 kVA unit: one node value of the new 480 V building bus below 0.95, at the
    service level (its kV base was set by the station model, so the value is a true per-unit value)."""
    r = ok_runs["dc2400"].result
    assert r.baseline.voltage_violations == []
    got = {(v.node, v.kind): (v.value_pu, v.level) for v in r.with_charger.voltage_violations}
    rec = P("dc2400", WITH["vv"])["records"]["undervoltage"]
    i = rec["index"].index("ev_bldg_60")
    want = {(f"ev_bldg_60.{k[4:]}", "undervoltage"): (rec[k][i], "service")
            for k in rec if k.startswith("node") and rec[k][i] is not None and rec[k][i] < 0.95}
    assert got == want and len(got) == 1
    assert 0.9 < next(iter(got.values()))[0] < 0.95


def test_thermal_phase_rule_matches_the_violation_tool(ok_runs):
    """Phase columns only, every terminal, strictly over 100 %: the same elements as the
    thermal violation tool (dump calls 13 and 30): baseline 5, with 2,400 kW 12."""
    r = ok_runs["dc2400"].result
    for snap, calls, n in ((r.baseline, BASE, 5), (r.with_charger, WITH, 12)):
        assert len(snap.thermal_violations) == n
        assert {t.element for t in snap.thermal_violations} == set(P("dc2400", calls["currents"])["records"]["index"])
        rec = P("dc2400", calls["loading"])["records"]
        for t in snap.thermal_violations:
            i = rec["index"].index(t.element)
            phases = [rec[c][i] for c in rec if re.match(r"^Terminal\d+\.[123]$", c) and rec[c][i] is not None]
            assert t.loading_pct == max(phases)


@pytest.mark.parametrize("case", sorted(CASES))
def test_excluding_the_neutral_column_changes_nothing_on_these_feeders(case):
    """Finding for the report: on the 123-bus dumps, leaving out Terminal<t>.0 changes no element and no value."""
    for calls in (BASE, with_calls(case)):
        rec = P(case, calls["loading"])["records"]
        phase_only = element_loadings(rec)
        all_cols = {}
        for i, el in enumerate(rec["index"]):
            vals = [rec[c][i] for c in rec if c != "index" and rec[c][i] is not None]
            if vals:
                all_cols[el] = max(vals)
        over = lambda d: {e: v for e, v in d.items() if v > 100.0}  # noqa: E731
        assert over(phase_only) == over(all_cols)


@pytest.mark.parametrize("case,node,delta", [("dc600", "83.1", -0.0102), ("dc2400", "63.1", -0.0268),
                                             ("l2_35", "83.2", -0.0005), ("l2_610", "610.2", -0.0046)])
def test_largest_voltage_drop(ok_runs, case, node, delta):
    """Over the nodes in both tables (the new building bus is only in the with-station table, so it isn't one)."""
    drop = ok_runs[case].result.comparison.largest_voltage_drop
    b, c = P(case, BASE["voltages"]), P(case, with_calls(case)["voltages"])
    bus, k = node.split(".")
    assert drop.node == node
    assert (drop.baseline_pu, drop.with_charger_pu) == (b[bus][f"node{k}"], c[bus][f"node{k}"])
    assert drop.delta_pu == drop.with_charger_pu - drop.baseline_pu
    assert round(drop.delta_pu, 4) == delta  # observed in the v0.4.1 recordings
    # it really is the largest drop over the nodes in both tables
    deltas = [c[x][n] - b[x][n] for x in b for n in b[x] if x in c and n in c[x] and None not in (b[x][n], c[x][n])]
    assert drop.delta_pu == min(deltas)


def test_kvs_condition_on_real_and_synthetic_transformers():
    rec = copy.deepcopy(P("dc2400", WITH["loading"])["records"])
    tr = P("dc2400", WITH["transformers"])
    assert untrusted_transformers(rec, tr) == []  # every 123-bus transformer (and the new one) has kvs
    # a synthetic transformer with no kvs: Terminal1 at 50 %, Terminal2 at 150 %
    rec["index"].append("transformer.tx_new")
    for col in rec:
        if col != "index":
            rec[col].append(50.0 if col.startswith("Terminal1.") and not col.endswith(".0")
                            else 150.0 if col.startswith("Terminal2.") and not col.endswith(".0") else None)
    tr2 = copy.deepcopy(tr)
    tr2["kvs"][tr2["name"].index("reg1a")] = ""   # an existing transformer whose kvs doesn't parse
    bad = untrusted_transformers(rec, tr2)
    assert bad == ["transformer.reg1a", "transformer.tx_new"]
    all_terms = thermal_violation_values(rec, LIM)
    t1_only = thermal_violation_values(rec, LIM, frozenset(bad))
    assert all_terms["transformer.tx_new"] == 150.0 and "transformer.tx_new" not in t1_only
    i = rec["index"].index("transformer.reg1a")
    t1 = max(rec[c][i] for c in rec if re.match(r"^Terminal1\.[123]$", c) and rec[c][i] is not None)
    assert t1_only["transformer.reg1a"] == t1


def test_kvs_condition_raises_a_code_caveat_through_the_runner():
    tr = json.loads(raw("dc600", WITH["transformers"]))
    tr["payload"]["kvs"][tr["payload"]["name"].index("xfm1")] = ""
    run, _ = replay_run("dc600", override={("get_transformers_records", "with"): json.dumps(tr)})
    r = run.result
    assert r.status == "ok"
    other = [c for c in r.caveats if c.code == "other"]
    assert len(other) == 1 and other[0].source == "code" and "transformer.xfm1" in other[0].detail
    assert "with charger" in other[0].detail and "baseline" not in other[0].detail


def test_a_transformer_missing_from_the_table_is_flagged_not_skipped():
    """xfm1 is in the loading table but has no row at all in the with-charger transformers table:
    a code caveat in the result, and its loading is still used (Terminal1 only)."""
    tr = json.loads(raw("dc600", WITH["transformers"]))
    i = tr["payload"]["name"].index("xfm1")
    tr["payload"] = {k: [x for j, x in enumerate(v) if j != i] for k, v in tr["payload"].items()}
    run, _ = replay_run("dc600", override={("get_transformers_records", "with"): json.dumps(tr)})
    r = run.result
    assert r.status == "ok", r.reason
    other = [c for c in r.caveats if c.code == "other" and c.source == "code"]
    assert len(other) == 1 and "transformer.xfm1" in other[0].detail and "Terminal1" in other[0].detail
    rec = P("dc600", WITH["loading"])["records"]
    assert "transformer.xfm1" in element_loadings(rec, frozenset({"transformer.xfm1"}))


def _imports(path: Path) -> set[str]:
    import ast
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return out


def test_agent3_code_and_the_reference_stay_independent():
    """Agent 3's own code never uses the answer-key reference (testing/reference.py, testing/compare.py),
    and the reference never uses Agent 3's extraction or comparison: the checklist checks one with the other."""
    agent3 = HERE.parent
    for f in ("artifacts.py", "extract.py", "views.py", "runner.py", "compare.py", "models.py", "connection.py"):
        bad = {m for m in _imports(agent3 / f) if m.startswith("agent3.testing")}
        assert not bad, (f, bad)
    for f in ("reference.py", "compare.py"):
        bad = {m for m in _imports(HERE / f)
               if m.split(".")[:2] in (["agent3", "extract"], ["agent3", "views"], ["agent3", "artifacts"],
                                       ["agent3", "compare"], ["agent3", "runner"], ["agent3", "connection"])}
        assert not bad, (f, bad)


# ================================================================ code caveats


def test_code_caveats_on_a_normal_run(ok_runs):
    r = ok_runs["dc600"].result
    assert [(c.code, c.source) for c in r.caveats] == [
        ("placeholder_line_ratings", "code"), ("assumed_service_transformer", "code"), ("assumed_power_factor", "code")]
    assert "400.0" in r.caveats[0].detail
    tx = r.caveats[1].detail
    assert "ev_tx_60" in tx and "750.0 kVA" in tx and "5.75%" in tx and "[wye, wye, ]" in tx
    assert "EO-6229" in tx and "EO-5015" in tx and not any(c.code == "no_service_transformer" for c in r.caveats)


# ---------------------------------------------------------------- regulator taps: at the RegControl's tap winding


def test_tap_at_winding_reads_the_taps_list():
    row = {"name": "reg1", "tap": "1", "taps": "[1, 1.0375, ]"}
    assert (tap_at_winding(row, 1), tap_at_winding(row, 2)) == ("1", "1.0375")
    for bad_row, w in ((row, 3), (row, 0), ({"name": "reg1", "taps": None}, 1), ({"name": "reg1"}, 1)):
        with pytest.raises(ValueError, match="reg1: no tap for winding"):
            tap_at_winding(bad_row, w)


def test_regulator_windings():
    rc = {"name": ["a", "b", "c"], "transformer": ["Reg1", "reg2", "reg1"], "tapwinding": ["2", "1.0", "2"]}
    assert regulator_windings(rc) == {"Reg1": 2, "reg2": 1}            # one entry per transformer, any case
    assert regulator_windings(None) == {} == regulator_windings({"success": True})
    with pytest.raises(ValueError, match="REG1 is controlled on windings 2 and 1"):
        regulator_windings({"transformer": ["reg1", "REG1"], "tapwinding": ["2", "1"]})


def test_regulator_taps_come_from_the_tap_winding_not_the_tap_column():
    """The `tap` column is the transformer's active winding (1 by default); the 123-bus regulators move winding 2,
    so the column and the tap winding agree in the recordings. Here the column says 1.1 (maxtap) while winding 2
    stays where it was: the snapshot, the view, the station model and the tap-limit caveat all use winding 2."""
    tr = json.loads(raw("dc600", BASE["transformers"]))
    i = tr["payload"]["name"].index("reg1a")
    tap2 = tr["payload"]["taps"][i].strip("[] ").split(",")[1].strip()
    assert float(tap2) != 1.1
    tr["payload"]["tap"][i] = "1.1"
    llm = Recording()
    run, _ = replay_run("dc600", llm=llm, override={("get_transformers_records", "base"): json.dumps(tr)})
    r = run.result
    assert r.status == "ok", r.reason
    assert r.baseline.regulator_taps["reg1a"] == float(tap2)
    assert not [c for c in r.caveats if c.code == "regulator_at_tap_limit"]
    assert f"reg1a: tap={tap2}, mintap=0.9, maxtap=1.1" in tool_messages(llm)["A011"]
    text = Path(r.run_facts.connection.station_master).read_text(encoding="utf-8")
    assert f"Transformer.reg1a.wdg=2 Tap={float(tap2)!r}" in text.splitlines()


def test_regulator_at_tap_limit_is_raised_in_the_header_and_the_result():
    tr = json.loads(raw("dc2400", WITH["transformers"]))
    tr["payload"]["taps"][tr["payload"]["name"].index("reg4a")] = "[1, 1.1, ]"   # winding 2: reg4a's tap winding
    llm = Recording()
    run, _ = replay_run("dc2400", llm=llm, override={("get_transformers_records", "with"): json.dumps(tr)})
    cav = [c for c in run.result.caveats if c.code == "regulator_at_tap_limit"]
    assert len(cav) == 1 and "reg4a" in cav[0].detail and "maxtap" in cav[0].detail
    msgs = tool_messages(llm)
    assert "code caveat: regulator_at_tap_limit:" in msgs["A026"]      # the with-charger transformers
    assert "code caveat:" not in msgs["A011"]                           # the baseline ones: no limit


def test_controls_not_settled_is_raised_for_the_kept_solve():
    solve = json.loads(raw("dc600", SOLVE))
    solve["payload"]["control_iteration_limit_hit"] = True
    llm = Recording()
    run, _ = replay_run("dc600", llm=llm, override={("solve_snapshot", "unsolved"): json.dumps(solve)})
    cav = [c for c in run.result.caveats if c.code == "controls_not_settled"]
    assert len(cav) == 1 and "baseline" in cav[0].detail and run.result.status == "ok"
    assert "code caveat: controls_not_settled:" in tool_messages(llm)["A006"]


def test_losses_decreased_when_losses_fell_and_taps_changed():
    s = json.loads(raw("dc2400", WITH["summary"]))
    base_losses = P("dc2400", BASE["summary"])["P losses (kW)"][0]
    s["payload"]["P losses (kW)"] = [base_losses - 1.0]
    run, _ = replay_run("dc2400", override={("get_results_summary_records", "with"): json.dumps(s)})
    r = run.result
    assert r.status == "ok", r.reason
    cav = [c for c in r.caveats if c.code == "losses_decreased"]
    b, w = r.baseline.regulator_taps["reg1a"], r.with_charger.regulator_taps["reg1a"]
    assert b != w and len(cav) == 1 and cav[0].source == "code" and f"reg1a tap {b} -> {w}" in cav[0].detail


# ================================================================ the wrapper: states, artifacts, headers, views


def _ok(payload=None):
    return json.dumps({"success": True, "payload": payload or {}})


def test_state_transitions():
    st = ArtifactStore(station_master="C:/derived/m__station_x.dss")
    seq = [
        ("get_model_summary_records", {}, _ok({"buses": 0}), NOT_LOADED),
        ("compile_opendss_file", {}, json.dumps({"success": False, "error": "outside roots"}), NOT_LOADED),
        ("compile_opendss_file", {}, _ok(), LOADED),
        ("solve_snapshot", {}, _ok({"converged": True}), BASELINE_SOLVED),
        ("get_results_summary_records", {}, _ok(), BASELINE_SOLVED),
        ("add_element", {"element_class": "capacitor"}, _ok(), BASELINE_SOLVED),   # not a load: no change
        ("add_element", {"element_class": "load"}, json.dumps({"success": False}), BASELINE_SOLVED),  # failed
        ("add_element", {"element_class": "load"}, _ok(), CHARGER_ADDED),
        ("solve_snapshot", {}, _ok({"converged": False}), WITH_CHARGER_FAILED),
        ("solve_snapshot", {}, json.dumps({"success": False, "error": "x"}), WITH_CHARGER_FAILED),
        ("solve_snapshot", {"max_iterations": 50}, _ok({"converged": True}), WITH_CHARGER_SOLVED),
        ("edit_element", {"element_class": "load"}, _ok(), CHARGER_ADDED),
        ("compile_opendss_file", {}, _ok(), LOADED),                               # charger flag cleared
        ("solve_snapshot", {}, _ok({"converged": True}), BASELINE_SOLVED),
        ("compile_opendss_file", {"dss_file": "c:/DERIVED/m__station_x.dss"}, _ok(), CHARGER_ADDED),  # the station
        ("solve_snapshot", {}, _ok({"converged": True}), WITH_CHARGER_SOLVED),
        ("compile_opendss_file", {"dss_file": "C:/model/m.dss"}, _ok(), LOADED),   # any other file: a reset
        ("add_element", {"element_class": "transformer"}, _ok(), CHARGER_ADDED),  # a transformer counts too
    ]
    for n, (tool, args, text, want) in enumerate(seq, start=1):
        a = st.record(n, tool, args, text)
        assert a["state"] == want, (n, tool)
    assert st.labels["A004"] == "baseline, solved (solve #1, converged)"
    assert st.labels["A009"] == "with charger, solve failed (solve #2, not converged)"
    assert st.labels["A010"] == "with charger, solve failed (solve #3, call failed)"
    assert st.labels["A011"] == "with charger, solved (solve #4, converged)"
    assert st.labels["A014"] == "baseline, solved (solve #5, converged)"
    assert st.artifacts["A005"]["solve_no"] == 1 and st.artifacts["A008"]["solve_no"] is None
    assert st.artifacts["A015"]["model_file"] == st.artifacts["A016"]["model_file"] == "c:/DERIVED/m__station_x.dss"
    assert st.artifacts["A017"]["model_file"] == st.artifacts["A018"]["model_file"] == "C:/model/m.dss"


def test_a_transport_error_is_a_failed_call_whatever_the_text():
    st = ArtifactStore()
    st.record(1, "compile_opendss_file", {}, _ok())
    a = st.record(2, "solve_snapshot", {}, "Tool error: pipe closed", force_failed=True)
    assert a["ok"] is False and a["state"] == "baseline, solve failed"


def test_artifact_files_and_refs(tmp_path):
    run_dir = tmp_path / "run1" / "agent3"
    run, _ = replay_run("dc600", run_dir=run_dir, ref_base=tmp_path / "run1")
    files = sorted((run_dir / "artifacts").glob("*.json"))
    assert len(files) == 29  # 31 calls minus submit_result and prepare_station_model (not saved)
    a = json.loads((run_dir / "artifacts" / "A003_get_buses_records.json").read_text(encoding="utf-8"))
    assert set(a) == {"id", "call_no", "tool", "args", "ok", "state", "solve_no", "model_file", "result_chars",
                      "result_text"}
    assert a["result_text"] == raw("dc600", 3) and a["result_chars"] == len(raw("dc600", 3))
    assert (a["id"], a["call_no"], a["ok"], a["state"], a["solve_no"]) == ("A003", 3, True, "loaded, not solved", None)
    refs = run.result.artifacts
    assert len(refs) == 4 + 2 * 10 + 3   # feeder 4, each snapshot 6 + 4 capacitors, the station: summary, buses, 1 load
    for ref in refs:
        assert ref.path.startswith("agent3/artifacts/A") and (tmp_path / "run1" / ref.path).is_file()
    loading = next(r for r in refs if r.description.startswith("baseline.loading"))
    assert loading.rows == 138 and loading.kind == "json"


def test_no_files_without_a_run_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run, _ = replay_run("dc600")
    assert run.result.status == "ok" and not list(tmp_path.rglob("*.json"))
    assert run.result.artifacts[0].path == "artifacts/A002_get_model_summary_records.json"


def test_headers_and_states_in_the_messages():
    llm = Recording()
    run, _ = replay_run("dc600", llm=llm)
    msgs = tool_messages(llm)
    assert len(msgs) == 29
    for text in msgs.values():
        assert HEADER.match(text.split("\n")[0]), text.split("\n")[0]
    first = lambda i: msgs[i].split("\n")[0]  # noqa: E731
    assert first("A001") == "[A001 · compile_opendss_file · state: loaded, not solved]"
    assert first("A006") == "[A006 · solve_snapshot · state: baseline, solved (solve #1, converged)]"
    assert first("A017") == "[A017 · compile_opendss_file · state: charger added, not solved]"  # the station model
    assert first("A018") == "[A018 · get_model_summary_records · state: charger added, not solved]"
    assert first("A021") == "[A021 · solve_snapshot · state: with charger, solved (solve #2, converged)]"
    assert msgs["A002"].split("\n")[1].startswith("code caveat: placeholder_line_ratings: ")


def test_views_are_short_and_say_what_matters():
    llm = Recording()
    run, _ = replay_run("dc2400", llm=llm)
    msgs = tool_messages(llm)
    rec = {c.artifact: c for c in run.tool_calls if c.artifact}
    named = {"get_buses_records", "get_pd_elements_records", "get_transformers_records",
             "get_violation_voltage_ln_nodes_records", "get_current_loading_percent_records",
             "get_voltage_mag_ln_nodes_records"}
    for aid, c in rec.items():
        assert c.sent_chars == len(msgs[aid])
        if c.name in named:
            assert c.sent_chars < 1500, (aid, c.name, c.sent_chars)
    assert "132 buses. Bus 60: name=60, nodes=[1, 2, 3], kv_base=2.4017771198288433" in msgs["A003"]
    assert "Capacitors (4): c83, c88a, c90b, c92c" in msgs["A005"]
    # the station model's buses: the new building bus with its kV base (0.48 kV line-to-line)
    stb = P("dc2400", STATION["buses"])
    i = stb["name"].index("ev_bldg_60")
    assert "133 buses. Bus 60:" in msgs["A019"]
    assert f"Building bus ev_bldg_60: name=ev_bldg_60, nodes=[1, 2, 3], kv_base={stb['kv_base'][i]!r}" in msgs["A019"]
    assert "Undervoltage: 1 node values below 0.95 (service 1)." in msgs["A023"]
    loading = element_loadings(P("dc2400", WITH["loading"])["records"])
    worst = max((v, e) for e, v in loading.items() if v > 100)
    assert "12 over 100.0%" in msgs["A024"] and f"{worst[1]}={worst[0]!r}" in msgs["A024"]
    ln = P("dc2400", WITH["voltages"])
    assert f"Bus 60: 60.1={ln['60']['node1']!r}" in msgs["A025"]
    assert f"Building bus ev_bldg_60: ev_bldg_60.1={ln['ev_bldg_60']['node1']!r}" in msgs["A025"]
    tr = P("dc2400", WITH["transformers"])
    j = tr["name"].index("reg1a")
    assert f"reg1a: tap={tr['tap'][j]}, mintap=0.9, maxtap=1.1, kvs=[4.16, 4.16, ]" in msgs["A026"]
    assert ("Station transformer ev_tx_60: phases=3, windings=2, buses=[60.1.2.3, ev_bldg_60.1.2.3, ], "
            "kvs=[4.16, 0.48, ], kvas=[2500, 2500, ], xhl=5.75, conns=[wye, wye, ], %rs=[0.2, 0.2, ]") in msgs["A026"]
    assert sum(c.sent_chars for c in run.tool_calls) < 0.15 * sum(c.result_chars for c in run.tool_calls)


def test_small_tools_come_in_full():
    llm = Recording()
    replay_run("dc600", llm=llm)
    msgs = tool_messages(llm)
    for aid, call in (("A002", 2), ("A006", SOLVE), ("A007", BASE["summary"]), ("A017", STATION["compile"]),
                      ("A020", STATION["load"])):
        assert msgs[aid].endswith("\n" + raw("dc600", call))


def test_generic_view_over_the_threshold_and_full_text_under_it():
    llm = Recording()
    replay_run("dc600", llm=llm, settings=S.model_copy(update={"view_threshold_chars": 1000}))
    msg = tool_messages(llm)["A004"]   # get_regcontrols_records, 4269 chars
    assert "7 rows. Columns: name, transformer, winding" in msg and msg.endswith("use read_artifact(id, filter) for specific rows")
    assert len(msg) < 4269
    llm = Recording()
    replay_run("dc600", llm=llm)
    assert tool_messages(llm)["A004"].endswith("\n" + raw("dc600", 4))   # under the default 8000


def test_errors_are_passed_in_full_even_for_named_tools():
    st = ArtifactStore()
    st.record(1, "compile_opendss_file", {}, raw("dc600", 1))
    ctx = ViewContext(bus="60", limits=LIM)
    for n, call in ((2, PRE_SOLVE["summary"]), (3, PRE_SOLVE["voltages"])):   # before any solve: success false
        a = st.record(n, "get_results_summary_records" if call == PRE_SOLVE["summary"]
                      else "get_voltage_mag_ln_nodes_records", {}, raw("dc600", call))
        assert a["ok"] is False and body(a, ctx) == raw("dc600", call)
        assert "No snapshot solution" in message(a, st.labels[a["id"]], [], ctx)


def test_transformers_view_needs_the_regcontrols():
    st = ArtifactStore()
    a = st.record(1, "get_transformers_records", {}, raw("dc600", BASE["transformers"]))
    assert body(a, ViewContext(bus="60", limits=LIM)).endswith("use read_artifact(id, filter) for specific rows")
    rc = st.record(2, "get_regcontrols_records", {}, raw("dc600", 4))
    assert body(a, ViewContext(bus="60", limits=LIM, regcontrols=rc)).startswith("8 transformers. Regulator transformers (7")


# ================================================================ read_artifact


@pytest.fixture(scope="module")
def store3000():
    """The dc2400 dump as a store (IDs = the dump's call numbers). The name is kept from the 3 MW dump it replaced."""
    need_recording("dc2400")
    st = ArtifactStore()
    for e in ReplayServer(dump_folder("dc2400")).index:
        st.record(e["call"], e["tool"], e["args"], raw("dc2400", e["call"]))
    return st


A_LOAD_W, A_VV_W, A_VV_B, A_LN_W, A_TR_W = (f"A{n:03d}" for n in (WITH["loading"], WITH["vv"], BASE["vv"],
                                                                     WITH["voltages"], WITH["transformers"]))
A_STATION_LOAD, A_SOLVE = f"A{STATION['load']:03d}", f"A{SOLVE:03d}"


def ra(store, aid, flt="", **kw):
    text, n = read_artifact(store, aid, flt, kw.get("offset", 0), kw.get("limit"),
                            S.read_default_rows, S.read_max_rows)
    out = json.loads(text)
    assert out["id"] == aid and len(out["rows"]) == n
    return out


def test_read_column_table(store3000):
    out = ra(store3000, "A003", "name = 60")
    assert out["total_matches"] == 1 and out["rows"][0]["nodes"] == [1, 2, 3]
    assert out["rows"][0]["kv_base"] == 2.4017771198288433


def test_read_records_table(store3000):
    rec = P("dc2400", WITH["loading"])["records"]
    want = {e for i, e in enumerate(rec["index"]) if rec["Terminal1.1"][i] is not None and rec["Terminal1.1"][i] > 240}
    out = ra(store3000, A_LOAD_W, "Terminal1.1 > 240")
    assert want and {r["index"] for r in out["rows"]} == want
    assert set(out["rows"][0]) == {"index", "Terminal1.1", "Terminal1.2", "Terminal1.3", "Terminal1.0",
                                   "Terminal2.1", "Terminal2.2", "Terminal2.3", "Terminal2.0"}


def test_read_voltage_violation_table(store3000):
    out = ra(store3000, A_VV_W)
    assert out["total_matches"] == 1 and {r["kind"] for r in out["rows"]} == {"undervoltage"}
    rec = P("dc2400", WITH["vv"])["records"]["undervoltage"]
    assert ra(store3000, A_VV_W, "index = ev_bldg_60")["rows"][0]["node1"] == rec["node1"][0]
    assert ra(store3000, A_VV_B)["total_matches"] == 0   # the empty baseline table


def test_read_voltage_table(store3000):
    ln = P("dc2400", WITH["voltages"])
    out = ra(store3000, A_LN_W, "bus = 60")
    assert out["rows"] == [{"bus": "60", "node": n, "value": ln["60"][f"node{n}"]} for n in (1, 2, 3)]
    assert ra(store3000, A_LN_W, "bus = 60 AND node = 2")["rows"][0]["value"] == ln["60"]["node2"]
    assert ra(store3000, A_LN_W, limit=100)["total_matches"] == 281   # 278 + the building bus's 3 nodes


def test_read_plain_dicts(store3000):
    out = ra(store3000, A_STATION_LOAD)
    assert out["total_matches"] == 1 and out["rows"][0]["kw"] == "2400" and out["rows"][0]["name"] == "ev_charger_60"
    assert ra(store3000, "A002", "buses = 132")["total_matches"] == 1
    assert ra(store3000, A_SOLVE)["rows"][0]["converged"] is True


def test_read_every_operator(store3000):
    vals = [(b, int(k[4:]), v) for b, d in P("dc2400", WITH["voltages"]).items() for k, v in d.items() if v is not None]
    x = vals[10][2]
    cases = {
        f"value = {x}": [v for v in vals if v[2] == x],
        f"value != {x}": [v for v in vals if v[2] != x],
        "value < 0.96": [v for v in vals if v[2] < 0.96],
        f"value <= {x}": [v for v in vals if v[2] <= x],
        "value > 1.05": [v for v in vals if v[2] > 1.05],
        f"value >= {x}": [v for v in vals if v[2] >= x],
        "bus contains 15": [v for v in vals if "15" in v[0]],
    }
    for flt, want in cases.items():
        assert ra(store3000, A_LN_W, flt, limit=100)["total_matches"] == len(want), flt
    # numbers in strings compare numerically
    tr = P("dc2400", WITH["transformers"])
    over = {n for n, tap in zip(tr["name"], tr["tap"]) if float(tap) > 1.05}
    taps = ra(store3000, A_TR_W, "tap > 1.05")
    assert over and {r["name"] for r in taps["rows"]} == over
    assert ra(store3000, A_TR_W, "name = REG1A")["total_matches"] == 1   # names case-insensitive
    rec = P("dc2400", WITH["loading"])["records"]
    n = sum(1 for i, e in enumerate(rec["index"]) if "l11" in e.lower() and (rec["Terminal1.1"][i] or 0) >= 200)
    assert ra(store3000, A_LOAD_W, "index contains l11 AND Terminal1.1 >= 200")["total_matches"] == n


def test_read_paging_and_limits(store3000):
    all_rows = ra(store3000, A_LN_W, limit=100)["rows"]
    assert len(ra(store3000, A_LN_W)["rows"]) == S.read_default_rows == 20
    page = ra(store3000, A_LN_W, offset=20, limit=5)
    assert page["offset"] == 20 and page["rows"] == all_rows[20:25] and page["total_matches"] == 281
    assert len(ra(store3000, A_LN_W, limit=500)["rows"]) == S.read_max_rows == 100   # capped
    assert ra(store3000, A_LN_W, offset=1000)["rows"] == []


@pytest.mark.parametrize("aid,flt,kw,msg", [
    ("A999", "", {}, "no artifact 'A999' in this run"),
    ("A032", "value ~ 3", {}, "bad filter clause"),
    ("A032", "volts < 1", {}, "unknown field 'volts'"),
    ("A032", "", {"offset": -1}, "offset must be >= 0"),
    ("A032", "", {"limit": 0}, "limit >= 1"),
])
def test_read_errors(store3000, aid, flt, kw, msg):
    with pytest.raises(ArtifactError, match=re.escape(msg)):
        read_artifact(store3000, aid, flt, kw.get("offset", 0), kw.get("limit"), 20, 100)


def test_parse_filter():
    assert parse_filter("") == []
    assert parse_filter("P feeder (kW) > 3000 AND name contains 'reg'") == [
        ("P feeder (kW)", ">", "3000"), ("name", "contains", "reg")]
    assert parse_filter("a == 1") == [("a", "=", "1")]


class ReadsThenRuns(ProcedureStandIn):
    """Makes read_artifact calls (one good, one bad) after the pd_elements call, then carries on."""
    def __init__(self):
        super().__init__()
        self.replies: list = []

    def script(self, req):
        inner = super().script(req)
        call = next(inner)
        while True:
            res = yield call
            if call["name"] == "get_pd_elements_records":
                self.replies.append((yield _call("read_artifact", id="A003", filter="name = 60")))
                self.replies.append((yield _call("read_artifact", id="A777")))
            try:
                call = inner.send(res)
            except StopIteration:
                return


def test_read_artifact_through_the_runner(tmp_path):
    run, log = replay_run("dc600", llm=ReadsThenRuns(), run_dir=tmp_path)
    r = run.result
    assert r.status == "ok" and r.tool_calls_used == 33
    reads = [c for c in run.tool_calls if c.name == "read_artifact"]
    assert [c.ok for c in reads] == [True, False] and all(c.artifact is None for c in reads)
    assert not list((tmp_path / "artifacts").glob("*read_artifact*"))
    entries = [d for k, d in log if k == "tool" and d["name"] == "read_artifact"]
    assert entries[0]["filter"] == "name = 60" and entries[0]["rows"] == 1 and entries[1]["rows"] == 0
    assert "A006_solve_snapshot.json" not in {f.name for f in (tmp_path / "artifacts").iterdir()}  # IDs shift by 2
    assert (tmp_path / "artifacts" / "A008_solve_snapshot.json").is_file()
    assert not CL.tool_rule_violations(run)   # K10 allows read_artifact


def test_checklist_k10_allows_read_artifact(ok_runs):
    run = copy.deepcopy(ok_runs["dc600"])
    run.tool_calls.append(ToolCallRecord(99, "read_artifact", {"id": "A013", "filter": "bus = 60"}, True, 100))
    assert not CL.tool_rule_violations(run)


# ================================================================ pointer checks (back to the LLM, counted)


class Tamper(ProcedureStandIn):
    """Runs the procedure, makes any `inject` calls, submits `mutate(args)` `bad_times` times, then `fix(args)`."""
    def __init__(self, mutate, inject=(), bad_times=1, fix=None):
        super().__init__()
        self.mutate, self.inject, self.bad_times, self.fix = mutate, list(inject), bad_times, fix
        self.extra: list = []
        self.replies: list = []

    def script(self, req):
        inner = super().script(req)
        call = next(inner)
        while call["name"] != "submit_result":
            res = yield call
            call = inner.send(res)
        good = call["args"]
        for name, args in self.inject:
            self.extra.append((yield _call(name, **args)))
        for _ in range(self.bad_times):
            reply = yield _call("submit_result", **self.mutate(copy.deepcopy(good), self.extra))
            self.replies.append(reply["body"])
        yield _call("submit_result", **(self.fix(copy.deepcopy(good), self.extra) if self.fix else good))


def _set(path, value):
    def mutate(d, extra):
        target = d
        for k in path[:-1]:
            target = target[k]
        target[path[-1]] = value(d, extra) if callable(value) else value
        return d
    return mutate


def _headline_message() -> str:
    """Read at test time (not import time), so a missing recording skips instead of erroring."""
    x = P("dc600", BASE["summary"])["P feeder (kW)"][0]
    return f"baseline.headline.feeder_kw is {round(x, 1)!r} but A007 says {x!r}"


POINTER_CASES = {
    "wrong_tool": (_set(["baseline", "summary"], lambda d, e: d["baseline"]["voltages"]), {},
                   "baseline.summary: A010 is get_voltage_mag_ln_nodes_records, not get_results_summary_records"),
    "baseline_id_in_with_charger_slot": (
        _set(["with_charger", "loading"], lambda d, e: d["baseline"]["loading"]), {},
        "with_charger.loading: A009 was read in the state 'baseline, solved (solve #1, converged)', "
        "but with_charger.solve A021 is solve #2"),
    "reading_from_a_failed_solve": (
        _set(["with_charger", "summary"], lambda d, e: e[1]["id"]),
        {"inject": [("solve_snapshot", {"max_control_iter": S.max_control_iter}), ("get_results_summary_records", {})],
         "fail_solves": {3}},
        "with_charger.summary: A032 was read in the state 'with charger, solve failed (solve #3, not converged)'"),
    "solve_pointer_to_a_failed_solve": (
        _set(["with_charger", "solve"], lambda d, e: e[0]["id"]),
        {"inject": [("solve_snapshot", {"max_control_iter": S.max_control_iter})], "fail_solves": {3}},
        "with_charger.solve: A031 gave the state 'with charger, solve failed (solve #3, not converged)'"),
    "unknown_id": (_set(["baseline", "summary"], "A1000"), {}, "baseline.summary: 'A1000' is not an artifact ID of this run"),
    "missing_capacitor": (_set(["baseline", "capacitors"], lambda d, e: d["baseline"]["capacitors"][:-1]), {},
                          "baseline.capacitors: no pointer for ['c92c']"),
    "duplicate_capacitor": (_set(["with_charger", "capacitors"],
                                 lambda d, e: d["with_charger"]["capacitors"][:3] + d["with_charger"]["capacitors"][:1]),
                            {}, "with_charger.capacitors: more than one pointer for ['c83']"),
    "capacitor_from_the_other_snapshot": (
        _set(["with_charger", "capacitors"], lambda d, e: d["baseline"]["capacitors"]), {},
        "with_charger.capacitors[0]: A012 was read in the state 'baseline, solved (solve #1, converged)'"),
    "headline_mismatch": (_set(["baseline", "headline", "feeder_kw"],
                               lambda d, e: round(d["baseline"]["headline"]["feeder_kw"], 1)), {},
                          _headline_message),
    "code_only_caveat_from_the_llm": (_set(["caveats"], [{"code": "assumed_service_transformer", "detail": "x"}]), {},
                                      "'assumed_service_transformer' is added by code, not by you"),
    "charger_name_changed_is_code_only_now": (_set(["caveats"], [{"code": "charger_name_changed", "detail": "x"}]), {},
                                              "'charger_name_changed' is added by code, not by you"),
    "note_on_an_absent_code_caveat": (_set(["caveat_notes"], [{"code": "losses_decreased", "llm_note": "x"}]), {},
                                      "caveat_notes: there is no code caveat 'losses_decreased'"),
    "station_load_pointer_to_a_capacitor": (_set(["station", "loads"], lambda d, e: [d["baseline"]["capacitors"][0]]), {},
                                            "station.loads[0]: A012 is get_element_data for class 'capacitor', not 'load'"),
    "station_load_missing": (_set(["station", "loads"], []), {},
                             "station.loads: no pointer for ['ev_charger_60']"),
    "station_summary_before_the_station_compile": (
        _set(["station", "model_summary"], lambda d, e: d["feeder"]["model_summary"]), {},
        "station.model_summary: A002 was read before the last compile of the station model (A017)"),
    "station_buses_wrong_tool": (_set(["station", "buses"], lambda d, e: d["station"]["model_summary"]), {},
                                 "station.buses: A018 is get_model_summary_records, not get_buses_records"),
    "voltage_limits_differ": (
        _set(["with_charger", "voltage_violations"], lambda d, e: e[0]["id"]),
        {"inject": [("get_violation_voltage_ln_nodes_records", {"v_min_pu": 0.9, "v_max_pu": 1.1})]},
        "with_charger.voltage_violations: A031 used v_min_pu=0.9, but the study's limit is 0.95"),
    "voltage_limits_not_passed": (
        _set(["with_charger", "voltage_violations"], lambda d, e: e[0]["id"]),
        {"inject": [("get_violation_voltage_ln_nodes_records", {})]},
        "with_charger.voltage_violations: A031 was called without v_min_pu; pass v_min_pu=0.95 explicitly"),
    "loading_limit_type_differs": (
        _set(["with_charger", "loading"], lambda d, e: e[0]["id"]),
        {"inject": [("get_current_loading_percent_records", {"current_limit_type": "emerg_amps"})]},
        "with_charger.loading: A031 used current_limit_type='emerg_amps', but the study uses 'norm_amps'"),
    "loading_limit_type_not_passed": (
        _set(["with_charger", "loading"], lambda d, e: e[0]["id"]),
        {"inject": [("get_current_loading_percent_records", {})]},
        "with_charger.loading: A031 was called without current_limit_type; pass current_limit_type='norm_amps'"),
    "with_charger_solve_without_max_control_iter": (
        _set(["with_charger", "solve"], lambda d, e: e[0]["id"]),
        {"inject": [("solve_snapshot", {})]},
        lambda: f"with_charger.solve: A031 was called without max_control_iter; every solve_snapshot must pass "
                f"max_control_iter={S.max_control_iter}"),
    "with_charger_solve_with_other_max_control_iter": (
        _set(["with_charger", "solve"], lambda d, e: e[0]["id"]),
        {"inject": [("solve_snapshot", {"max_control_iter": S.max_control_iter + 1})]},
        lambda: f"with_charger.solve: A031 used max_control_iter={S.max_control_iter + 1}, but the setting is "
                f"{S.max_control_iter}"),
    "baseline_solve_without_max_control_iter": (
        _set(["baseline", "solve"], lambda d, e: e[0]["id"]),
        {"inject": [("solve_snapshot", {})]},
        lambda: f"baseline.solve: A031 was called without max_control_iter; every solve_snapshot must pass "
                f"max_control_iter={S.max_control_iter}"),
}


def test_limits_reported_by_the_tool_are_checked_too():
    """Right arguments, but the tool reports other limits (a session-wide setting it kept): rejected."""
    from agent3.extract import limit_mismatches
    st = ArtifactStore()
    vv = json.loads(raw("dc600", BASE["vv"]))
    vv["payload"]["v_max_pu"] = 1.1
    a = st.record(1, "get_violation_voltage_ln_nodes_records", {"v_min_pu": 0.95, "v_max_pu": 1.05}, json.dumps(vv))
    assert limit_mismatches(a, LIM) == ["A001 reports v_max_pu=1.1, but the study's limit is 1.05"]
    good = st.record(2, "get_violation_voltage_ln_nodes_records", {"v_min_pu": 0.95, "v_max_pu": 1.05},
                     raw("dc600", BASE["vv"]))
    assert limit_mismatches(good, LIM) == []
    lp = st.record(3, "get_current_loading_percent_records", {"current_limit_type": "norm_amps"}, raw("dc600", BASE["loading"]))
    assert limit_mismatches(lp, LIM) == []
    assert limit_mismatches(lp, Limits(v_min_pu=0.9)) == []   # voltage limits don't apply to the loading tool


@pytest.mark.parametrize("case", sorted(POINTER_CASES))
def test_pointer_errors_go_back_and_count_an_attempt(case):
    mutate, opts, expected = POINTER_CASES[case]
    opts = dict(opts)
    llm = Tamper(mutate, inject=opts.pop("inject", ()))
    run, log = replay_run("dc600", llm=llm, **opts)
    expected = expected() if callable(expected) else expected
    assert run.result.status == "ok", run.result.reason
    assert run.result.submission_attempts == 2
    assert len(llm.replies) == 1 and llm.replies[0].startswith("Submission rejected (1/3).")
    assert expected in llm.replies[0], llm.replies[0]
    assert sum(1 for k, _ in log if k == "submit_invalid") == 1


def test_all_pointer_errors_come_in_one_message():
    def mutate(d, e):
        d["baseline"]["summary"] = "A999"
        d["with_charger"]["capacitors"] = []
        d["with_charger"]["headline"]["v_min_pu"] = 0.5
        return d
    llm = Tamper(mutate)
    replay_run("dc600", llm=llm)
    msg = llm.replies[0]
    assert "'A999' is not an artifact ID" in msg and "with_charger.capacitors: no pointer for" in msg
    assert "with_charger.headline.v_min_pu is 0.5 but A022 says" in msg


def test_a_pointer_to_a_failed_call():
    """The pre-solve summary failed (success false): it can't be a pointer."""
    st = ArtifactStore()
    st.record(1, "compile_opendss_file", {}, raw("dc600", 1))
    st.record(2, "get_results_summary_records", {}, raw("dc600", PRE_SOLVE["summary"]))
    from agent3.extract import check_pointers
    from agent3.models import AgentSubmission
    sub = AgentSubmission.model_validate({
        "status": "charger_not_converged", "failed_stage": "charger_run", "reason": "x",
        "feeder": {"regcontrols": "A002", "pd_elements": "A002"},
        "baseline": {"solve": "A002", "summary": "A002", "voltage_violations": "A002", "loading": "A002",
                     "voltages": "A002", "transformers": "A002", "capacitors": [],
                     "headline": {"feeder_kw": 1, "losses_kw": 1, "v_min_pu": 1, "v_max_pu": 1}}})
    errs = check_pointers(sub, st, request("dc600"), S.max_control_iter)
    assert "baseline.summary: A002 failed (success false); point to a successful call" in errs
    assert "feeder.regcontrols: A002 is get_results_summary_records, not get_regcontrols_records" in errs


def test_station_load_mismatch_is_reported_and_counted():
    """The station model holds a 601 kW load (an edited read-back) but the plan says 600 kW: every submission
    is rejected with the kw mismatch, and after 3 the run ends as unexpected_error."""
    data = json.loads(raw("dc600", STATION["load"]))
    data["payload"]["kw"] = ["601"]
    llm = Tamper(lambda d, e: d, bad_times=3)
    run, log = replay_run("dc600", llm=llm, override={("get_element_data", "added"): json.dumps(data)})
    assert ("station load ev_charger_60: A020 says kw '601', but the plan is 600.0; fix the load with edit_element"
            in llm.replies[0])
    assert run.result.status == "unexpected_error" and run.result.failed_stage == "submission"
    assert run.result.submission_attempts == 3 and "failed validation 3 times" in run.result.reason
    assert run.result.run_facts.connection is not None   # a failure still says how the station was to connect


@pytest.mark.parametrize("field,value,msg", [
    ("bus1", "61.1.2.3", "bus1 '61.1.2.3', but the plan is 'ev_bldg_60.1.2.3'"),
    ("kv", "2.4", "kv '2.4', but the plan is 0.48"),
    ("pf", "0.9", "pf '0.9', but the plan is 1.0"),
    ("phases", "1", "phases '1', but the plan is 3"),
    ("model", "2", "model '2', but it must be 1"),
    ("conn", "delta", "conn 'delta', but it must be 'wye'"),
    ("status", "variable", "status 'variable', but it must be 'fixed'"),
])
def test_station_load_read_back_checks(field, value, msg):
    data = json.loads(raw("dc600", STATION["load"]))
    data["payload"][field] = [value]
    llm = Tamper(lambda d, e: d, bad_times=3)
    replay_run("dc600", llm=llm, override={("get_element_data", "added"): json.dumps(data)})
    assert f"station load ev_charger_60: A020 says {msg}" in llm.replies[0], llm.replies[0]


def test_level2_pair_loads_are_read_back_one_by_one():
    """Business Level 2: one single-phase load per wire pair, across the pair's two nodes, at 208 V."""
    run, _ = replay_run("l2_35")
    r = run.result
    assert r.status == "ok", r.reason
    loads = {ld.pair: (ld.bus1, ld.phases, ld.kv, ld.kw, ld.ports) for ld in r.run_facts.connection.loads}
    assert loads == {"A-B": ("ev_bldg_60.1.2", 1, 0.208, 14.0, 2), "B-C": ("ev_bldg_60.2.3", 1, 0.208, 14.0, 2),
                     "C-A": ("ev_bldg_60.3.1", 1, 0.208, 7.0, 1)}
    for call, (name, bus1) in zip((26, 27, 28), (("ev_charger_60_ab", "ev_bldg_60.1.2"),
                                                 ("ev_charger_60_bc", "ev_bldg_60.2.3"),
                                                 ("ev_charger_60_ca", "ev_bldg_60.3.1"))):
        p = P("l2_35", call)
        assert (p["bus1"], p["phases"], p["kv"], p["conn"]) == ([bus1], ["1"], ["0.208"], ["wye"]), name
    data = json.loads(raw("l2_35", 27))
    data["payload"]["bus1"] = ["ev_bldg_60.1.2"]
    llm = Tamper(lambda d, e: d, bad_times=3)
    replay_run("l2_35", llm=llm, override={("get_element_data", "added"): json.dumps(data)})
    assert "station load ev_charger_60_bc: A021 says bus1 'ev_bldg_60.1.2', but the plan is 'ev_bldg_60.2.3'" in \
        llm.replies[0]


@pytest.mark.parametrize("field,value,msg", [
    ("kvas", "[500, 500, ]", "kvas '[500, 500, ]', but the plan is [750.0, 750.0]"),
    ("xhl", "4", "xhl '4', but the plan is 5.75"),
    ("buses", "[61.1.2.3, ev_bldg_60.1.2.3, ]", "buses '[61.1.2.3, ev_bldg_60.1.2.3, ]', but the plan is"),
    ("kvs", "[4.16, 0.208, ]", "kvs '[4.16, 0.208, ]', but the plan is [4.16, 0.48]"),
])
def test_station_transformer_read_back_from_the_with_station_table(field, value, msg):
    tr = json.loads(raw("dc600", WITH["transformers"]))
    tr["payload"][field][tr["payload"]["name"].index("ev_tx_60")] = value
    llm = Tamper(lambda d, e: d, bad_times=3)
    replay_run("dc600", llm=llm, override={("get_transformers_records", "with"): json.dumps(tr)})
    assert f"station transformer ev_tx_60: A026 says {msg}" in llm.replies[0], llm.replies[0]


def test_station_load_status_fixed_is_accepted_whatever_the_case():
    """The read-back is ['fixed']; the comparison ignores case."""
    for shown in ("fixed", "Fixed", "FIXED"):
        data = json.loads(raw("dc600", STATION["load"]))
        data["payload"]["status"] = [shown]
        run, _ = replay_run("dc600", override={("get_element_data", "added"): json.dumps(data)})
        assert run.result.status == "ok" and run.result.submission_attempts == 1, shown


def test_station_load_status_missing_from_the_read_back_is_rejected():
    data = json.loads(raw("dc600", STATION["load"]))
    data["payload"].pop("status")
    llm = Tamper(lambda d, e: d, bad_times=3)
    replay_run("dc600", llm=llm, override={("get_element_data", "added"): json.dumps(data)})
    assert "station load ev_charger_60: A020 says status None, but it must be 'fixed'" in llm.replies[0]


def test_the_station_loads_are_fixed_and_come_from_the_station_model():
    """The stand-in adds nothing (SKILL.md v0.4.1): it compiles the station model prepare_station_model wrote,
    whose loads are status=fixed."""
    run, _ = replay_run("dc600")
    assert not [c for c in run.tool_calls if c.name == "add_element"]
    compiles = [c.args["dss_file"] for c in run.tool_calls if c.name == "compile_opendss_file"]
    station_master = run.result.run_facts.connection.station_master
    assert compiles == [MODEL, station_master]
    text = Path(station_master).read_text(encoding="utf-8")
    assert "New Load.ev_charger_60 phases=3 bus1=ev_bldg_60.1.2.3 kV=0.48 kW=600.0 pf=1.0 model=1 status=fixed" in text
    assert json.loads(raw("dc600", STATION["load"]))["payload"]["status"] == ["fixed"]
    step6 = S.skill_path.read_text(encoding="utf-8").split("### 6. Confirm the station's loads")[1].split("### 7.")[0]
    assert "status" in step6 and "fixed" in step6


def test_station_reads_must_follow_the_last_edit():
    """An edit after the load read-back and the solve: the old read-back and the old solve are both rejected;
    pointing to a new read-back but keeping the old solve is still rejected."""
    edited = json.dumps({"success": True, "payload": {"edited": True}})
    inject = [("edit_element", {"element_class": "load", "element_name": "ev_charger_60", "properties": {"kW": 600}}),
              ("get_element_data", {"element_class": "load", "element_name": "ev_charger_60"})]
    llm = Tamper(lambda d, e: d, inject=inject,
                 fix=lambda d, e: {**d, "station": {**d["station"], "loads": [e[1]["id"]]}}, bad_times=1)
    run, log = replay_run("dc600", llm=llm, override={("edit_element", "with"): edited})
    msg = llm.replies[0]
    assert "station.loads[0]: A020 was read before the last change to the station (A031)" in msg
    assert "with_charger.solve: A021 came before the last change to the charger (A031)" in msg
    # the second submission points to the new read-back (A032) but keeps the old solve: still rejected
    second = [d for k, d in log if k == "submit_invalid"][1]["errors"]
    assert "with_charger.solve: A021 came before" in second and "station.loads" not in second
    assert run.result.status == "unexpected_error" and run.result.submission_attempts == 2


def test_a_with_station_solve_on_another_model_is_rejected():
    """Check (d): compiling the request's model again, editing a load and solving gives a 'with charger' state, but
    not on the station model: pointing to that solve is rejected."""
    edited = json.dumps({"success": True, "payload": {"edited": True}})
    inject = [("compile_opendss_file", {"dss_file": MODEL, "force_recompile": True}),
              ("edit_element", {"element_class": "load", "element_name": "s1a", "properties": {"kW": 40}}),
              ("solve_snapshot", {"max_control_iter": S.max_control_iter})]
    llm = Tamper(_set(["with_charger", "solve"], lambda d, e: e[2]["id"]), inject=inject, bad_times=1)
    replay_run("dc600", llm=llm, override={("edit_element", "unsolved"): edited})
    assert ("with_charger.solve: A033 was solved on the model " in llm.replies[0]
            and "not the station model" in llm.replies[0]), llm.replies[0]


class SkipsPrepare(ProcedureStandIn):
    """Never calls prepare_station_model: it compiles the request's model where the station model should be, and
    with `edit`, edits a load after that compile (so the solve is a 'with charger' one, on the wrong model)."""
    def __init__(self, edit: bool):
        super().__init__()
        self.edit, self.replies = edit, []

    def script(self, req):
        inner = super().script(req)
        call, skipped = next(inner), False
        while True:
            if call["name"] == "prepare_station_model":
                res, skipped = {"body": f"Station model written by code: {MODEL}"}, True
            else:
                res = yield call
                if call["name"] == "submit_result":
                    self.replies.append(res["body"])
                if skipped and self.edit and call["name"] == "compile_opendss_file":
                    yield _call("edit_element", element_class="load", element_name="s1a", properties={"kW": 40})
            try:
                call = inner.send(res)
            except StopIteration:
                return


@pytest.mark.parametrize("edit", [False, True])
def test_a_run_that_never_prepared_the_station_model_is_rejected(edit):
    """Checks (d) and the station pointers (v0.4.1): without prepare_station_model there is no station model; the
    'with charger' solve (edit) or the second baseline solve (no edit) is rejected and the LLM is told to call it."""
    llm = SkipsPrepare(edit)
    run, _ = replay_run("dc600", llm=llm,
                        override={("edit_element", "unsolved"): json.dumps({"success": True, "payload": {"edited": True}})})
    assert run.result.status != "ok" and not [c for c in run.tool_calls if c.name == "prepare_station_model"]
    msg = llm.replies[0]
    assert ("station: the station model was never prepared; after the baseline solve, call prepare_station_model and "
            "compile the path it returns") in msg
    assert ("with_charger.solve: the station model was never prepared; after the baseline solve, call "
            "prepare_station_model, compile the path it returns") in msg if edit else \
        "gave the state 'baseline, solved (solve #2, converged)', not 'with charger, solved'" in msg


def test_prepare_station_model_through_the_runner(tmp_path):
    """The tool is the LLM's call (counted, n = its place in the budget); its reads are code's (n=0, like the
    preflight's), logged as prepare_tool; the first message carries the plan but not the path."""
    llm = Recording()
    run, log = replay_run("dc600", llm=llm, run_dir=tmp_path)
    prep = [c for c in run.tool_calls if c.name == "prepare_station_model"]
    assert [(c.n, c.ok, c.artifact) for c in prep] == [(16, True, None)]
    reads = [c for c in run.tool_calls if c.note.startswith("prepare_station_model (call #16)")]
    assert all(c.n == 0 and c.ok for c in reads) and [c.name for c in reads[:3]] == [
        "get_regcontrols_records", "get_pd_elements_records", "get_transformers_records"]
    assert [c.args["element_name"] for c in reads[3:]] == ["c83", "c88a", "c90b", "c92c"]
    assert sum(1 for k, _ in log if k == "prepare_tool") == len(reads) == 7
    assert [d["path"] for k, d in log if k == "station_model"] == [run.result.run_facts.connection.station_master]
    assert not list((tmp_path / "artifacts").glob("*prepare_station_model*"))
    first = next(m.content for m in llm.seen if isinstance(m, HumanMessage))
    assert "__station_" not in first and "station_master" not in first and "prepare_station_model" in first


def test_a_baseline_solved_on_another_model_is_rejected():
    """Check (d): the baseline solve must be a solve of the request's model file."""
    from agent3.extract import check_pointers
    run, _ = replay_run("dc600")
    st = ArtifactStore(station_master=run.result.run_facts.connection.station_master)
    st.record(1, "compile_opendss_file", {"dss_file": "C:/elsewhere/other.dss"}, raw("dc600", 1))
    st.record(2, "solve_snapshot", {"max_control_iter": S.max_control_iter}, raw("dc600", SOLVE))
    from agent3.models import AgentSubmission
    sub = AgentSubmission.model_validate({
        "status": "charger_not_converged", "failed_stage": "charger_run", "reason": "x",
        "feeder": {"regcontrols": "A001", "pd_elements": "A001"},
        "baseline": {"solve": "A002", "summary": "A002", "voltage_violations": "A002", "loading": "A002",
                     "voltages": "A002", "transformers": "A002", "capacitors": [],
                     "headline": {"feeder_kw": 1, "losses_kw": 1, "v_min_pu": 1, "v_max_pu": 1}}})
    errs = check_pointers(sub, st, request("dc600"), S.max_control_iter)
    assert any(e.startswith("baseline.solve: A002 was solved on the model 'C:/elsewhere/other.dss', not the "
                            "request's model file") for e in errs), errs


def test_notes_on_code_caveats_are_kept_as_notes():
    llm = Tamper(lambda d, e: d, bad_times=0,
                 fix=lambda d, e: {**d, "caveat_notes": [{"code": "placeholder_line_ratings",
                                                          "llm_note": "400 A is the OpenDSS default"}],
                                   "caveats": [{"code": "other", "detail": "my own observation"}]})
    run, _ = replay_run("dc600", llm=llm)
    r = run.result
    assert r.status == "ok" and r.submission_attempts == 1
    ph = next(c for c in r.caveats if c.code == "placeholder_line_ratings")
    assert ph.source == "code" and ph.llm_note == "400 A is the OpenDSS default"
    assert (r.caveats[-1].code, r.caveats[-1].source, r.caveats[-1].llm_note) == ("other", "llm", None)


# ================================================================ extraction failures: unexpected_error, partial results


def test_a_v_rule_failure_after_extraction_is_unexpected_error_with_partial_results():
    """With-station losses below the baseline and no control changed (Level 2, 35 kW: no tap moves): V4."""
    s = json.loads(raw("l2_35", with_calls("l2_35")["summary"]))
    s["payload"]["P losses (kW)"] = [P("l2_35", BASE["summary"])["P losses (kW)"][0] - 1.0]
    run, log = replay_run("l2_35", override={("get_results_summary_records", "with"): json.dumps(s)})
    r = run.result
    assert r.status == "unexpected_error" and r.failed_stage == "submission" and "V4" in r.reason
    assert r.baseline is not None and r.with_charger is None and r.comparison is None
    assert r.submission_attempts == 1 and r.artifacts and r.run_facts.charger_name == "ev_charger_60_ab"
    assert any(k == "extraction_error" for k, _ in log)
    assert not r.llm_call_failed


def test_a_parse_error_in_extraction_is_unexpected_error_with_partial_results():
    """A with-charger capacitor reading that can't be parsed. (A bad baseline reading now stops earlier:
    prepare_station_model reads the same states and returns a tool error.)"""
    cap = json.loads(raw("dc600", WITH["caps"][0]))
    cap["payload"]["states"] = ["on"]
    run, _ = replay_run("dc600", override={("get_element_data", "with"): json.dumps(cap)})
    r = run.result
    assert r.status == "unexpected_error" and r.failed_stage == "submission"
    assert "with_charger" in r.reason and "states" in r.reason
    assert r.with_charger is None and r.baseline is not None   # what could be built is kept
    assert GridResult.model_validate_json(r.model_dump_json()) == r


# ================================================================ backward compatibility


@pytest.mark.parametrize("case", ["ok_600", "ok_3000"])
def test_v020_grid_results_still_load(case):
    path = HERE / "fixtures" / "grid_results_v020" / f"{case}.json"
    if not path.is_file():  # local test data, kept out of git (.gitignore)
        pytest.skip(f"no v0.2.0 result at {path}; make it with: "
                    f"git show 66afc90:fixtures/grid_results/{case}.json > {path.relative_to(HERE.parent.parent)}")
    gr = GridResult.model_validate_json(path.read_text(encoding="utf-8"))
    assert gr.status == "ok" and gr.run_facts.procedure_version == "0.2.0"
    assert gr.artifacts == [] and gr.caveats and all(c.source == "llm" and c.llm_note is None for c in gr.caveats)
    assert GridResult.model_validate_json(gr.model_dump_json()) == gr


def test_fixtures_hold_no_machine_paths():
    """Committed fixtures use <FEEDER_DIR> (dump_tool_outputs.py --scrub), never a real drive path."""
    drive = re.compile(r"\b[A-Za-z]:\\")
    for f in (HERE / "fixtures").rglob("*"):
        if f.is_file():
            text = f.read_text(encoding="utf-8")
            assert not drive.search(text) and "Users" not in text, f


def test_the_submit_schema_has_pointers_not_facts():
    from agent3.runner import submit_tool_spec
    props = submit_tool_spec()["function"]["parameters"]["properties"]
    assert set(props) == {"status", "failed_stage", "reason", "feeder", "baseline", "with_charger", "station",
                          "recovery_actions", "caveats", "caveat_notes"}
    assert "run_facts" not in json.dumps(props) and "voltage_violations" in json.dumps(props["baseline"])
