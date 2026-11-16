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
from langchain_core.messages import ToolMessage

from agent3.artifacts import (
    BASELINE_SOLVED, CHARGER_ADDED, LOADED, NOT_LOADED, WITH_CHARGER_FAILED, WITH_CHARGER_SOLVED,
    ArtifactError, ArtifactStore, parse_filter, read_artifact,
)
from agent3.extract import (
    element_loadings, thermal_violation_values, untrusted_transformers, voltage_violation_values,
)
from agent3.models import ChargerSpec, GridRequest, GridResult, Limits
from agent3.runner import ToolCallRecord, run_loop, skill_version
from agent3.settings import load_settings
from agent3.testing import checklist as CL
from agent3.testing.replay import ReplayServer, dump_folder
from agent3.testing.standin import ProcedureStandIn, _call
from agent3.views import ViewContext, body, message

HERE = Path(__file__).resolve().parent
S = load_settings()
LIM = Limits()
HEADER = re.compile(r"^\[A\d{3} · [a-z_]+ · state: [^\]]+\]$")

# Call numbers in every recorded dump (dump_tool_outputs.py): the same sequence for each kW.
BASE = dict(summary=9, vv=10, currents=11, loading=12, voltages=13, transformers=14, caps=(15, 16, 17, 18))
WITH = dict(summary=26, vv=27, currents=28, loading=29, voltages=30, transformers=31, caps=(32, 33, 34, 35))


REGENERATE = ("python -m agent3.testing.dump_tool_outputs --kw {kw} "
              "--out agent3/testing/fixtures/tool_outputs/kw{kw} --scrub")


def need_recording(kw: int) -> None:
    """The recorded outputs are local test data, kept out of git (.gitignore). Skip, with the
    command that makes them (free: real PowerMCP, no LLM), when they aren't there."""
    if not (dump_folder(kw) / "index.json").is_file():
        pytest.skip(f"no recorded tool outputs for {kw} kW; make them with: {REGENERATE.format(kw=kw)}")


def raw(kw: int, call: int) -> str:
    need_recording(kw)
    return ReplayServer(dump_folder(kw)).raw(call)


def P(kw: int, call: int):
    return json.loads(raw(kw, call))["payload"]


def request(kw: float, name=None) -> GridRequest:
    return GridRequest(model_file="IEEE123Master.dss", bus="60", charger=ChargerSpec(kw=kw, name=name))


class Recording(ProcedureStandIn):
    """The procedure stand-in, keeping every message it was sent."""
    def __init__(self):
        super().__init__()
        self.seen: list = []

    async def ainvoke(self, messages):
        self.seen = list(messages)
        return await super().ainvoke(messages)


def replay_run(kw=600, llm=None, req_kw=None, run_dir=None, ref_base=None, settings=None, **server_kw):
    need_recording(kw)
    srv = ReplayServer(dump_folder(kw), **server_kw)
    log: list = []
    run = asyncio.run(run_loop(request(req_kw or kw), llm or ProcedureStandIn(), srv.tools(), settings or S,
                               lambda k, d: log.append((k, d)), run_dir=run_dir, ref_base=ref_base))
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
    return {kw: replay_run(kw)[0] for kw in (600, 3000, 480)}


# ================================================================ extraction on the real outputs


@pytest.mark.parametrize("kw", [600, 3000, 480])
def test_snapshot_values_are_the_tools_values_unrounded(ok_runs, kw):
    r = ok_runs[kw].result
    assert r.status == "ok", r.reason
    for snap, calls in ((r.baseline, BASE), (r.with_charger, WITH)):
        s = P(kw, calls["summary"])
        assert (snap.feeder_kw, snap.feeder_kvar, snap.losses_kw, snap.losses_kvar, snap.v_max_pu, snap.v_min_pu) == (
            s["P feeder (kW)"][0], s["Q feeder (kvar)"][0], s["P losses (kW)"][0], s["Q losses (kvar)"][0],
            s["max voltage (pu)"][0], s["min voltage (pu)"][0])
        ln = P(kw, calls["voltages"])["60"]
        assert snap.charger_bus_v_pu == {"1": ln["node1"], "2": ln["node2"], "3": ln["node3"]}
        tr = P(kw, calls["transformers"])
        regs = P(kw, 4)["transformer"]
        assert snap.regulator_taps == {n: float(t) for n, t in zip(tr["name"], tr["tap"]) if n in regs}
        assert snap.capacitor_states == {"c83": [1], "c88a": [1], "c90b": [1], "c92c": [1]}
    f = r.run_facts
    assert f.bus_nodes == [1, 2, 3] and f.bus_kv_base_ln == 2.4017771198288433
    assert f.charger_kv_ll == 2.4017771198288433 * math.sqrt(3) and f.charger_name == "ev_charger_60"
    assert (f.baseline_converged, f.charger_converged, f.charger_confirmed_in_model) == (True, True, True)
    assert (f.baseline_max_iterations, f.charger_max_iterations, f.control_mode) == (15, 15, "Static")
    assert f.procedure_version == skill_version(S.skill_path.read_text(encoding="utf-8")) == "0.3.3"


@pytest.mark.parametrize("kw,case", [(600, "ok_600"), (3000, "ok_3000")])
def test_snapshots_match_the_answer_key(ok_runs, kw, case):
    r, k, tol = ok_runs[kw].result, CL.KEY["cases"][case], CL.TOL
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


def test_3mw_voltage_violations_are_exactly_the_9_node_values(ok_runs):
    """Record §5: 150r.1-3, 149.1-3, 83.2, 1.2, 2.2 over 1.05; the other listed node values don't count."""
    r = ok_runs[3000].result
    assert r.baseline.voltage_violations == []
    got = {(v.node, v.kind): v.value_pu for v in r.with_charger.voltage_violations}
    assert set(got) == {(n, "overvoltage") for n in
                        ("150r.1", "150r.2", "150r.3", "149.1", "149.2", "149.3", "83.2", "1.2", "2.2")}
    rec = P(3000, WITH["vv"])["records"]["overvoltage"]
    assert got[("83.2", "overvoltage")] == rec["node2"][rec["index"].index("83")]
    assert all(v > 1.05 for v in got.values())


def test_thermal_phase_rule_matches_the_violation_tool(ok_runs):
    """Phase columns only, every terminal, strictly over 100 %: the same elements as the
    thermal violation tool (dump calls 11 and 28): baseline 5, with 3 MW 12."""
    r = ok_runs[3000].result
    for snap, calls, n in ((r.baseline, BASE, 5), (r.with_charger, WITH, 12)):
        assert len(snap.thermal_violations) == n
        assert {t.element for t in snap.thermal_violations} == set(P(3000, calls["currents"])["records"]["index"])
        rec = P(3000, calls["loading"])["records"]
        for t in snap.thermal_violations:
            i = rec["index"].index(t.element)
            phases = [rec[c][i] for c in rec if re.match(r"^Terminal\d+\.[123]$", c) and rec[c][i] is not None]
            assert t.loading_pct == max(phases)


@pytest.mark.parametrize("kw", [600, 3000, 480])
def test_excluding_the_neutral_column_changes_nothing_on_these_feeders(kw):
    """Finding for the report: on the 123-bus dumps, leaving out Terminal<t>.0 changes no element and no value."""
    for calls in (BASE, WITH):
        rec = P(kw, calls["loading"])["records"]
        phase_only = element_loadings(rec)
        all_cols = {}
        for i, el in enumerate(rec["index"]):
            vals = [rec[c][i] for c in rec if c != "index" and rec[c][i] is not None]
            if vals:
                all_cols[el] = max(vals)
        over = lambda d: {e: v for e, v in d.items() if v > 100.0}  # noqa: E731
        assert over(phase_only) == over(all_cols)


@pytest.mark.parametrize("kw,node,delta", [(600, "83.1", -0.0094), (3000, "63.1", -0.0265), (480, "83.1", None)])
def test_largest_voltage_drop(ok_runs, kw, node, delta):
    drop = ok_runs[kw].result.comparison.largest_voltage_drop
    b, c = P(kw, BASE["voltages"]), P(kw, WITH["voltages"])
    bus, k = node.split(".")
    assert drop.node == node
    assert (drop.baseline_pu, drop.with_charger_pu) == (b[bus][f"node{k}"], c[bus][f"node{k}"])
    assert drop.delta_pu == drop.with_charger_pu - drop.baseline_pu
    if delta is not None:
        assert round(drop.delta_pu, 4) == delta  # record §5
    # it really is the largest drop over the nodes in both tables
    deltas = [c[x][n] - b[x][n] for x in b for n in b[x] if x in c and n in c[x] and None not in (b[x][n], c[x][n])]
    assert drop.delta_pu == min(deltas)


def test_largest_drop_480_kw_values(ok_runs):
    """Reported: 480 kW -> 83.1, 1.047817713076082 -> 1.0403494062772127 pu."""
    d = ok_runs[480].result.comparison.largest_voltage_drop
    assert (d.node, d.baseline_pu, d.with_charger_pu) == ("83.1", 1.047817713076082, 1.0403494062772127)


def test_kvs_condition_on_real_and_synthetic_transformers():
    rec = copy.deepcopy(P(3000, WITH["loading"])["records"])
    tr = P(3000, WITH["transformers"])
    assert untrusted_transformers(rec, tr) == []  # every 123-bus transformer has kvs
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
    tr = json.loads(raw(600, WITH["transformers"]))
    tr["payload"]["kvs"][tr["payload"]["name"].index("xfm1")] = ""
    run, _ = replay_run(600, override={("get_transformers_records", "with"): json.dumps(tr)})
    r = run.result
    assert r.status == "ok"
    other = [c for c in r.caveats if c.code == "other"]
    assert len(other) == 1 and other[0].source == "code" and "transformer.xfm1" in other[0].detail
    assert "with charger" in other[0].detail and "baseline" not in other[0].detail


def test_a_transformer_missing_from_the_table_is_flagged_not_skipped():
    """xfm1 is in the loading table but has no row at all in the with-charger transformers table:
    a code caveat in the result, and its loading is still used (Terminal1 only)."""
    tr = json.loads(raw(600, WITH["transformers"]))
    i = tr["payload"]["name"].index("xfm1")
    tr["payload"] = {k: [x for j, x in enumerate(v) if j != i] for k, v in tr["payload"].items()}
    run, _ = replay_run(600, override={("get_transformers_records", "with"): json.dumps(tr)})
    r = run.result
    assert r.status == "ok", r.reason
    other = [c for c in r.caveats if c.code == "other" and c.source == "code"]
    assert len(other) == 1 and "transformer.xfm1" in other[0].detail and "Terminal1" in other[0].detail
    rec = P(600, WITH["loading"])["records"]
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
    for f in ("artifacts.py", "extract.py", "views.py", "runner.py", "compare.py", "models.py"):
        bad = {m for m in _imports(agent3 / f) if m.startswith("agent3.testing")}
        assert not bad, (f, bad)
    for f in ("reference.py", "compare.py"):
        bad = {m for m in _imports(HERE / f)
               if m.split(".")[:2] in (["agent3", "extract"], ["agent3", "views"], ["agent3", "artifacts"],
                                       ["agent3", "compare"], ["agent3", "runner"])}
        assert not bad, (f, bad)


# ================================================================ code caveats


def test_code_caveats_on_a_normal_run(ok_runs):
    r = ok_runs[600].result
    assert [(c.code, c.source) for c in r.caveats] == [
        ("placeholder_line_ratings", "code"), ("no_service_transformer", "code"), ("assumed_power_factor", "code")]
    assert "400.0" in r.caveats[0].detail


def test_regulator_at_tap_limit_is_raised_in_the_header_and_the_result():
    tr = json.loads(raw(3000, WITH["transformers"]))
    tr["payload"]["tap"][tr["payload"]["name"].index("reg4a")] = "1.1"
    llm = Recording()
    run, _ = replay_run(3000, llm=llm, override={("get_transformers_records", "with"): json.dumps(tr)})
    cav = [c for c in run.result.caveats if c.code == "regulator_at_tap_limit"]
    assert len(cav) == 1 and "reg4a" in cav[0].detail and "maxtap" in cav[0].detail
    msgs = tool_messages(llm)
    assert "code caveat: regulator_at_tap_limit:" in msgs["A025"]      # the with-charger transformers
    assert "code caveat:" not in msgs["A011"]                           # the baseline ones: no limit


def test_controls_not_settled_is_raised_for_the_kept_solve():
    solve = json.loads(raw(600, 8))
    solve["payload"]["control_iteration_limit_hit"] = True
    llm = Recording()
    run, _ = replay_run(600, llm=llm, override={("solve_snapshot", "unsolved"): json.dumps(solve)})
    cav = [c for c in run.result.caveats if c.code == "controls_not_settled"]
    assert len(cav) == 1 and "baseline" in cav[0].detail and run.result.status == "ok"
    assert "code caveat: controls_not_settled:" in tool_messages(llm)["A006"]


def test_losses_decreased_when_losses_fell_and_taps_changed():
    s = json.loads(raw(3000, WITH["summary"]))
    base_losses = P(3000, BASE["summary"])["P losses (kW)"][0]
    s["payload"]["P losses (kW)"] = [base_losses - 1.0]
    run, _ = replay_run(3000, override={("get_results_summary_records", "with"): json.dumps(s)})
    r = run.result
    assert r.status == "ok", r.reason
    cav = [c for c in r.caveats if c.code == "losses_decreased"]
    assert len(cav) == 1 and cav[0].source == "code" and "reg1a tap 1.0375 -> 1.05625" in cav[0].detail


# ================================================================ the wrapper: states, artifacts, headers, views


def _ok(payload=None):
    return json.dumps({"success": True, "payload": payload or {}})


def test_state_transitions():
    st = ArtifactStore()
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


def test_a_transport_error_is_a_failed_call_whatever_the_text():
    st = ArtifactStore()
    st.record(1, "compile_opendss_file", {}, _ok())
    a = st.record(2, "solve_snapshot", {}, "Tool error: pipe closed", force_failed=True)
    assert a["ok"] is False and a["state"] == "baseline, solve failed"


def test_artifact_files_and_refs(tmp_path):
    run_dir = tmp_path / "run1" / "agent3"
    run, _ = replay_run(600, run_dir=run_dir, ref_base=tmp_path / "run1")
    files = sorted((run_dir / "artifacts").glob("*.json"))
    assert len(files) == 29  # 30 calls minus submit_result
    a = json.loads((run_dir / "artifacts" / "A003_get_buses_records.json").read_text(encoding="utf-8"))
    assert set(a) == {"id", "call_no", "tool", "args", "ok", "state", "solve_no", "result_chars", "result_text"}
    assert a["result_text"] == raw(600, 3) and a["result_chars"] == len(raw(600, 3))
    assert (a["id"], a["call_no"], a["ok"], a["state"], a["solve_no"]) == ("A003", 3, True, "loaded, not solved", None)
    refs = run.result.artifacts
    assert len(refs) == 4 + 2 * 10 + 1   # feeder 4, each snapshot 6 + 4 capacitors, the charger check
    for ref in refs:
        assert ref.path.startswith("agent3/artifacts/A") and (tmp_path / "run1" / ref.path).is_file()
    loading = next(r for r in refs if r.description.startswith("baseline.loading"))
    assert loading.rows == 138 and loading.kind == "json"


def test_no_files_without_a_run_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run, _ = replay_run(600)
    assert run.result.status == "ok" and not list(tmp_path.rglob("*.json"))
    assert run.result.artifacts[0].path == "artifacts/A002_get_model_summary_records.json"


def test_headers_and_states_in_the_messages():
    llm = Recording()
    run, _ = replay_run(600, llm=llm)
    msgs = tool_messages(llm)
    assert len(msgs) == 29
    for text in msgs.values():
        assert HEADER.match(text.split("\n")[0]), text.split("\n")[0]
    first = lambda i: msgs[i].split("\n")[0]  # noqa: E731
    assert first("A001") == "[A001 · compile_opendss_file · state: loaded, not solved]"
    assert first("A006") == "[A006 · solve_snapshot · state: baseline, solved (solve #1, converged)]"
    assert first("A017") == "[A017 · add_element · state: charger added, not solved]"
    assert first("A020") == "[A020 · solve_snapshot · state: with charger, solved (solve #2, converged)]"
    assert msgs["A002"].split("\n")[1].startswith("code caveat: placeholder_line_ratings: ")


def test_views_are_short_and_say_what_matters():
    llm = Recording()
    run, _ = replay_run(3000, llm=llm)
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
    assert "Overvoltage: 9 node values above 1.05" in msgs["A022"]
    assert "12 over 100.0%" in msgs["A023"] and "line.l115=266.2150796390475" in msgs["A023"]
    assert "Bus 60: 60.1=0.9550729950035893" in msgs["A024"]
    assert "reg1a: tap=1.05625, mintap=0.9, maxtap=1.1, kvs=[4.16, 4.16, ]" in msgs["A025"]
    assert sum(c.sent_chars for c in run.tool_calls) < 0.15 * sum(c.result_chars for c in run.tool_calls)


def test_small_tools_come_in_full():
    llm = Recording()
    replay_run(600, llm=llm)
    msgs = tool_messages(llm)
    for aid, call in (("A002", 2), ("A006", 8), ("A007", 9), ("A019", 24)):
        assert msgs[aid].endswith("\n" + raw(600, call))


def test_generic_view_over_the_threshold_and_full_text_under_it():
    llm = Recording()
    replay_run(600, llm=llm, settings=S.model_copy(update={"view_threshold_chars": 1000}))
    msg = tool_messages(llm)["A004"]   # get_regcontrols_records, 4269 chars
    assert "7 rows. Columns: name, transformer, winding" in msg and msg.endswith("use read_artifact(id, filter) for specific rows")
    assert len(msg) < 4269
    llm = Recording()
    replay_run(600, llm=llm)
    assert tool_messages(llm)["A004"].endswith("\n" + raw(600, 4))   # under the default 8000


def test_errors_are_passed_in_full_even_for_named_tools():
    st = ArtifactStore()
    st.record(1, "compile_opendss_file", {}, raw(600, 1))
    ctx = ViewContext(bus="60", limits=LIM)
    for n, call in ((2, 6), (3, 7)):   # summary and LN voltages before any solve: success false
        a = st.record(n, "get_results_summary_records" if call == 6 else "get_voltage_mag_ln_nodes_records", {},
                      raw(600, call))
        assert a["ok"] is False and body(a, ctx) == raw(600, call)
        assert "No snapshot solution" in message(a, st.labels[a["id"]], [], ctx)


def test_transformers_view_needs_the_regcontrols():
    st = ArtifactStore()
    a = st.record(1, "get_transformers_records", {}, raw(600, 14))
    assert body(a, ViewContext(bus="60", limits=LIM)).endswith("use read_artifact(id, filter) for specific rows")
    rc = st.record(2, "get_regcontrols_records", {}, raw(600, 4))
    assert body(a, ViewContext(bus="60", limits=LIM, regcontrols=rc)).startswith("8 transformers. Regulator transformers (7")


def test_bus_not_found_view():
    st = ArtifactStore()
    a = st.record(1, "get_buses_records", {}, raw(600, 3))
    assert body(a, ViewContext(bus="999", limits=LIM)) == "bus 999 not found among 132 buses"


# ================================================================ read_artifact


@pytest.fixture(scope="module")
def store3000():
    need_recording(3000)
    st = ArtifactStore()
    for e in ReplayServer(dump_folder(3000)).index:
        st.record(e["call"], e["tool"], e["args"], raw(3000, e["call"]))
    return st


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
    out = ra(store3000, "A029", "Terminal1.1 > 260")
    assert {r["index"] for r in out["rows"]} == {"line.l115", "line.sw1", "line.l3"}
    assert set(out["rows"][0]) == {"index", "Terminal1.1", "Terminal1.2", "Terminal1.3", "Terminal1.0",
                                   "Terminal2.1", "Terminal2.2", "Terminal2.3", "Terminal2.0"}


def test_read_voltage_violation_table(store3000):
    out = ra(store3000, "A027")
    assert out["total_matches"] == 5 and {r["kind"] for r in out["rows"]} == {"overvoltage"}
    assert ra(store3000, "A027", "index = 83")["rows"][0]["node2"] == 1.0510303316798486
    assert ra(store3000, "A010")["total_matches"] == 0   # the empty baseline table


def test_read_voltage_table(store3000):
    out = ra(store3000, "A030", "bus = 60")
    assert out["rows"] == [{"bus": "60", "node": n, "value": P(3000, 30)["60"][f"node{n}"]} for n in (1, 2, 3)]
    assert ra(store3000, "A030", "bus = 60 AND node = 2")["rows"][0]["value"] == P(3000, 30)["60"]["node2"]
    assert ra(store3000, "A030", limit=100)["total_matches"] == 278


def test_read_plain_dicts(store3000):
    out = ra(store3000, "A024")
    assert out["total_matches"] == 1 and out["rows"][0]["kw"] == "3000" and out["rows"][0]["name"] == "ev_charger_60"
    assert ra(store3000, "A002", "buses = 132")["total_matches"] == 1
    assert ra(store3000, "A008")["rows"][0]["converged"] is True


def test_read_every_operator(store3000):
    vals = [(b, int(k[4:]), v) for b, d in P(3000, 30).items() for k, v in d.items() if v is not None]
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
        assert ra(store3000, "A030", flt, limit=100)["total_matches"] == len(want), flt
    # numbers in strings compare numerically
    taps = ra(store3000, "A031", "tap > 1.05")
    assert {r["name"] for r in taps["rows"]} == {"reg1a", "reg4a"}
    assert ra(store3000, "A031", "name = REG1A")["total_matches"] == 1   # names case-insensitive
    assert ra(store3000, "A029", "index contains l11 AND Terminal1.1 >= 200")["total_matches"] == 1


def test_read_paging_and_limits(store3000):
    all_rows = ra(store3000, "A030", limit=100)["rows"]
    assert len(ra(store3000, "A030")["rows"]) == S.read_default_rows == 20
    page = ra(store3000, "A030", offset=20, limit=5)
    assert page["offset"] == 20 and page["rows"] == all_rows[20:25] and page["total_matches"] == 278
    assert len(ra(store3000, "A030", limit=500)["rows"]) == S.read_max_rows == 100   # capped
    assert ra(store3000, "A030", offset=1000)["rows"] == []


@pytest.mark.parametrize("aid,flt,kw,msg", [
    ("A999", "", {}, "no artifact 'A999' in this run"),
    ("A030", "value ~ 3", {}, "bad filter clause"),
    ("A030", "volts < 1", {}, "unknown field 'volts'"),
    ("A030", "", {"offset": -1}, "offset must be >= 0"),
    ("A030", "", {"limit": 0}, "limit >= 1"),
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
    run, log = replay_run(600, llm=ReadsThenRuns(), run_dir=tmp_path)
    r = run.result
    assert r.status == "ok" and r.tool_calls_used == 32
    reads = [c for c in run.tool_calls if c.name == "read_artifact"]
    assert [c.ok for c in reads] == [True, False] and all(c.artifact is None for c in reads)
    assert not list((tmp_path / "artifacts").glob("*read_artifact*"))
    entries = [d for k, d in log if k == "tool" and d["name"] == "read_artifact"]
    assert entries[0]["filter"] == "name = 60" and entries[0]["rows"] == 1 and entries[1]["rows"] == 0
    assert "A006_solve_snapshot.json" not in {f.name for f in (tmp_path / "artifacts").iterdir()}  # IDs shift by 2
    assert (tmp_path / "artifacts" / "A008_solve_snapshot.json").is_file()
    assert not CL.tool_rule_violations(run)   # K10 allows read_artifact


def test_checklist_k10_allows_read_artifact(ok_runs):
    run = copy.deepcopy(ok_runs[600])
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
    x = P(600, BASE["summary"])["P feeder (kW)"][0]
    return f"baseline.headline.feeder_kw is {round(x, 1)!r} but A007 says {x!r}"


POINTER_CASES = {
    "wrong_tool": (_set(["baseline", "summary"], lambda d, e: d["baseline"]["voltages"]), {},
                   "baseline.summary: A010 is get_voltage_mag_ln_nodes_records, not get_results_summary_records"),
    "baseline_id_in_with_charger_slot": (
        _set(["with_charger", "loading"], lambda d, e: d["baseline"]["loading"]), {},
        "with_charger.loading: A009 was read in the state 'baseline, solved (solve #1, converged)', "
        "but with_charger.solve A020 is solve #2"),
    "reading_from_a_failed_solve": (
        _set(["with_charger", "summary"], lambda d, e: e[1]["id"]),
        {"inject": [("solve_snapshot", {"max_control_iter": S.max_control_iter}), ("get_results_summary_records", {})],
         "fail_solves": {3}},
        "with_charger.summary: A031 was read in the state 'with charger, solve failed (solve #3, not converged)'"),
    "solve_pointer_to_a_failed_solve": (
        _set(["with_charger", "solve"], lambda d, e: e[0]["id"]),
        {"inject": [("solve_snapshot", {"max_control_iter": S.max_control_iter})], "fail_solves": {3}},
        "with_charger.solve: A030 gave the state 'with charger, solve failed (solve #3, not converged)'"),
    "unknown_id": (_set(["baseline", "summary"], "A999"), {}, "baseline.summary: 'A999' is not an artifact ID of this run"),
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
    "code_only_caveat_from_the_llm": (_set(["caveats"], [{"code": "no_service_transformer", "detail": "x"}]), {},
                                      "'no_service_transformer' is added by code, not by you"),
    "note_on_an_absent_code_caveat": (_set(["caveat_notes"], [{"code": "losses_decreased", "llm_note": "x"}]), {},
                                      "caveat_notes: there is no code caveat 'losses_decreased'"),
    "check_of_another_load": (_set(["charger", "name"], "ev_charger_61"), {},
                              "charger.check: A019 reads load 'ev_charger_60', not the charger 'ev_charger_61'"),
    "voltage_limits_differ": (
        _set(["with_charger", "voltage_violations"], lambda d, e: e[0]["id"]),
        {"inject": [("get_violation_voltage_ln_nodes_records", {"v_min_pu": 0.9, "v_max_pu": 1.1})]},
        "with_charger.voltage_violations: A030 used v_min_pu=0.9, but the study's limit is 0.95"),
    "voltage_limits_not_passed": (
        _set(["with_charger", "voltage_violations"], lambda d, e: e[0]["id"]),
        {"inject": [("get_violation_voltage_ln_nodes_records", {})]},
        "with_charger.voltage_violations: A030 was called without v_min_pu; pass v_min_pu=0.95 explicitly"),
    "loading_limit_type_differs": (
        _set(["with_charger", "loading"], lambda d, e: e[0]["id"]),
        {"inject": [("get_current_loading_percent_records", {"current_limit_type": "emerg_amps"})]},
        "with_charger.loading: A030 used current_limit_type='emerg_amps', but the study uses 'norm_amps'"),
    "loading_limit_type_not_passed": (
        _set(["with_charger", "loading"], lambda d, e: e[0]["id"]),
        {"inject": [("get_current_loading_percent_records", {})]},
        "with_charger.loading: A030 was called without current_limit_type; pass current_limit_type='norm_amps'"),
    "with_charger_solve_without_max_control_iter": (
        _set(["with_charger", "solve"], lambda d, e: e[0]["id"]),
        {"inject": [("solve_snapshot", {})]},
        lambda: f"with_charger.solve: A030 was called without max_control_iter; every solve_snapshot must pass "
                f"max_control_iter={S.max_control_iter}"),
    "with_charger_solve_with_other_max_control_iter": (
        _set(["with_charger", "solve"], lambda d, e: e[0]["id"]),
        {"inject": [("solve_snapshot", {"max_control_iter": S.max_control_iter + 1})]},
        lambda: f"with_charger.solve: A030 used max_control_iter={S.max_control_iter + 1}, but the setting is "
                f"{S.max_control_iter}"),
    "baseline_solve_without_max_control_iter": (
        _set(["baseline", "solve"], lambda d, e: e[0]["id"]),
        {"inject": [("solve_snapshot", {})]},
        lambda: f"baseline.solve: A030 was called without max_control_iter; every solve_snapshot must pass "
                f"max_control_iter={S.max_control_iter}"),
}


def test_limits_reported_by_the_tool_are_checked_too():
    """Right arguments, but the tool reports other limits (a session-wide setting it kept): rejected."""
    from agent3.extract import limit_mismatches
    st = ArtifactStore()
    vv = json.loads(raw(600, BASE["vv"]))
    vv["payload"]["v_max_pu"] = 1.1
    a = st.record(1, "get_violation_voltage_ln_nodes_records", {"v_min_pu": 0.95, "v_max_pu": 1.05}, json.dumps(vv))
    assert limit_mismatches(a, LIM) == ["A001 reports v_max_pu=1.1, but the study's limit is 1.05"]
    good = st.record(2, "get_violation_voltage_ln_nodes_records", {"v_min_pu": 0.95, "v_max_pu": 1.05},
                     raw(600, BASE["vv"]))
    assert limit_mismatches(good, LIM) == []
    lp = st.record(3, "get_current_loading_percent_records", {"current_limit_type": "norm_amps"}, raw(600, BASE["loading"]))
    assert limit_mismatches(lp, LIM) == []
    assert limit_mismatches(lp, Limits(v_min_pu=0.9)) == []   # voltage limits don't apply to the loading tool


@pytest.mark.parametrize("case", sorted(POINTER_CASES))
def test_pointer_errors_go_back_and_count_an_attempt(case):
    mutate, opts, expected = POINTER_CASES[case]
    opts = dict(opts)
    llm = Tamper(mutate, inject=opts.pop("inject", ()))
    run, log = replay_run(600, llm=llm, **opts)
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
    replay_run(600, llm=llm)
    msg = llm.replies[0]
    assert "'A999' is not an artifact ID" in msg and "with_charger.capacitors: no pointer for" in msg
    assert "with_charger.headline.v_min_pu is 0.5 but A021 says" in msg


def test_a_pointer_to_a_failed_call():
    """The pre-solve summary failed (success false): it can't be a pointer."""
    st = ArtifactStore()
    st.record(1, "compile_opendss_file", {}, raw(600, 1))
    st.record(2, "get_results_summary_records", {}, raw(600, 6))
    from agent3.extract import check_pointers
    from agent3.models import AgentSubmission
    sub = AgentSubmission.model_validate({
        "status": "charger_not_converged", "failed_stage": "charger_run", "reason": "x",
        "feeder": {"regcontrols": "A002", "pd_elements": "A002"},
        "baseline": {"solve": "A002", "summary": "A002", "voltage_violations": "A002", "loading": "A002",
                     "voltages": "A002", "transformers": "A002", "capacitors": [],
                     "headline": {"feeder_kw": 1, "losses_kw": 1, "v_min_pu": 1, "v_max_pu": 1}}})
    errs = check_pointers(sub, st, request(600), S.max_control_iter)
    assert "baseline.summary: A002 failed (success false); point to a successful call" in errs
    assert "feeder.regcontrols: A002 is get_results_summary_records, not get_regcontrols_records" in errs


def test_charger_mismatch_is_reported_and_counted():
    """The model holds a 600 kW charger (the recording) but the request is 601 kW: every submission
    is rejected with the kw mismatch, and after 3 the run ends as unexpected_error."""
    llm = Tamper(lambda d, e: d, bad_times=3)
    run, log = replay_run(600, llm=llm, req_kw=601)
    assert "charger: A019 says kw '600', but the request is 601.0; fix the charger with edit_element" in llm.replies[0]
    assert run.result.status == "unexpected_error" and run.result.failed_stage == "submission"
    assert run.result.submission_attempts == 3 and "failed validation 3 times" in run.result.reason


@pytest.mark.parametrize("field,value,msg", [
    ("bus1", "61.1.2.3", "bus1 '61.1.2.3', but it must be '60.1.2.3'"),
    ("kv", "2.4", "kv '2.4', but kv_base x sqrt(3) = "),
    ("pf", "0.9", "pf '0.9', but the request is 1.0"),
    ("model", "2", "model '2', but it must be 1"),
    ("conn", "delta", "conn 'delta', but it must be 'wye'"),
    ("status", "variable", "status 'variable', but it must be 'fixed'"),
])
def test_charger_read_back_checks(field, value, msg):
    data = json.loads(raw(600, 24))
    data["payload"][field] = [value]
    llm = Tamper(lambda d, e: d, bad_times=3)
    replay_run(600, llm=llm, override={("get_element_data", "added"): json.dumps(data)})
    assert f"charger: A019 says {msg}" in llm.replies[0], llm.replies[0]


def test_charger_status_fixed_is_accepted_whatever_the_case():
    """The read-back is ['fixed']; the comparison ignores case."""
    for shown in ("fixed", "Fixed", "FIXED"):
        data = json.loads(raw(600, 24))
        data["payload"]["status"] = [shown]
        run, _ = replay_run(600, override={("get_element_data", "added"): json.dumps(data)})
        assert run.result.status == "ok" and run.result.submission_attempts == 1, shown


def test_charger_status_missing_from_the_read_back_is_rejected():
    data = json.loads(raw(600, 24))
    data["payload"].pop("status")
    llm = Tamper(lambda d, e: d, bad_times=3)
    replay_run(600, llm=llm, override={("get_element_data", "added"): json.dumps(data)})
    assert "charger: A019 says status None, but it must be 'fixed'" in llm.replies[0]


def test_the_charger_is_added_with_status_fixed():
    """The stand-in follows SKILL.md step 5; the recorded read-back shows it (status ['fixed'])."""
    run, _ = replay_run(600)
    add = next(c for c in run.tool_calls if c.name == "add_element")
    assert add.args["properties"]["status"] == "fixed"
    assert json.loads(raw(600, 24))["payload"]["status"] == ["fixed"]
    assert "status" in S.skill_path.read_text(encoding="utf-8").split("### 5. Add the charger")[1].split("### 6.")[0]


def test_charger_check_must_follow_the_last_edit():
    """An edit after the check and the solve: the old check and the old solve are both rejected;
    after a new solve, new readings and a new check it is accepted."""
    edited = json.dumps({"success": True, "payload": {"edited": True}})
    inject = [("edit_element", {"element_class": "load", "element_name": "ev_charger_60", "properties": {"kW": 600}}),
              ("get_element_data", {"element_class": "load", "element_name": "ev_charger_60"})]
    llm = Tamper(lambda d, e: d, inject=inject, fix=lambda d, e: {**d, "charger": {**d["charger"], "check": e[1]["id"]}},
                 bad_times=1)
    run, log = replay_run(600, llm=llm, override={("edit_element", "with"): edited})
    msg = llm.replies[0]
    assert "charger.check: A019 was read before the last add/edit (A030)" in msg
    assert "with_charger.solve: A020 came before the last change to the charger (A030)" in msg
    # the second submission points to the new check (A031) but keeps the old solve: still rejected
    second = [d for k, d in log if k == "submit_invalid"][1]["errors"]
    assert "with_charger.solve: A020 came before" in second and "charger.check" not in second
    assert run.result.status == "unexpected_error" and run.result.submission_attempts == 2


def test_notes_on_code_caveats_are_kept_as_notes():
    llm = Tamper(lambda d, e: d, bad_times=0,
                 fix=lambda d, e: {**d, "caveat_notes": [{"code": "placeholder_line_ratings",
                                                          "llm_note": "400 A is the OpenDSS default"}],
                                   "caveats": [{"code": "other", "detail": "my own observation"}]})
    run, _ = replay_run(600, llm=llm)
    r = run.result
    assert r.status == "ok" and r.submission_attempts == 1
    ph = next(c for c in r.caveats if c.code == "placeholder_line_ratings")
    assert ph.source == "code" and ph.llm_note == "400 A is the OpenDSS default"
    assert (r.caveats[-1].code, r.caveats[-1].source, r.caveats[-1].llm_note) == ("other", "llm", None)


# ================================================================ extraction failures: unexpected_error, partial results


def test_a_v_rule_failure_after_extraction_is_unexpected_error_with_partial_results():
    """With-charger losses below the baseline and no control changed (600 kW: no tap moves): V4."""
    s = json.loads(raw(600, WITH["summary"]))
    s["payload"]["P losses (kW)"] = [P(600, BASE["summary"])["P losses (kW)"][0] - 1.0]
    run, log = replay_run(600, override={("get_results_summary_records", "with"): json.dumps(s)})
    r = run.result
    assert r.status == "unexpected_error" and r.failed_stage == "submission" and "V4" in r.reason
    assert r.baseline is not None and r.with_charger is None and r.comparison is None
    assert r.submission_attempts == 1 and r.artifacts and r.run_facts.charger_name == "ev_charger_60"
    assert any(k == "extraction_error" for k, _ in log)
    assert not r.llm_call_failed


def test_a_parse_error_in_extraction_is_unexpected_error_with_partial_results():
    cap = json.loads(raw(600, 15))
    cap["payload"]["states"] = ["on"]
    run, _ = replay_run(600, override={("get_element_data", "base"): json.dumps(cap)})
    r = run.result
    assert r.status == "unexpected_error" and r.failed_stage == "submission"
    assert "baseline" in r.reason and "states" in r.reason
    assert r.baseline is None and r.with_charger is not None   # what could be built is kept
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
    assert set(props) == {"status", "failed_stage", "reason", "feeder", "baseline", "with_charger", "charger",
                          "recovery_actions", "caveats", "caveat_notes"}
    assert "run_facts" not in json.dumps(props) and "voltage_violations" in json.dumps(props["baseline"])
