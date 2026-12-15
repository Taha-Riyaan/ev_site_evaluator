"""Agent 3 test checklist.

Runs the test cases through the real runner and checks each result against the
answer key (testing/answer_key.json, made by testing/reference.py).

    python -m agent3.testing.checklist --mode live      # real LLM from config (costs ~$3-4 for all cases)
    python -m agent3.testing.checklist --mode standin   # scripted stand-in, no API key (tests the plumbing only)
    python -m agent3.testing.checklist --mode live --cases ok_600 bad_bus

v0.5.0: the sequence cases (seq_60_67, seq_60_60) run the up-front check (plan_sequence, code) for every station,
then study the LAST step only, after the earlier stations, and score it like an ok case (the key holds that step).
A case the key doesn't hold yet is skipped with a note (regenerate the key with reference.py). --key scores
against another key file.

Writes everything to one session folder, runs/tests/checklist_<mode>_<stamp>/:
report.md, report.json and the case runs (<run_id>/agent3/...).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from agent3.settings import load_settings
from agent3.models import ChargerSpec, GridRequest, PriorStation
from agent3.runner import AgentRun, plan_sequence, run_grid_agent, utc_stamp

HERE = Path(__file__).resolve().parent

KEY = json.loads((HERE / "answer_key.json").read_text())
TOL = KEY["tolerances"]
CASE_ORDER = ["ok_600", "ok_2400", "ok_l2_35", "ok_l2_610", "seq_60_67", "seq_60_60", "bad_bus", "phase_bus",
              "too_large_3000", "dc_on_lv", "missing_file"]
SEQ_CASES = {"seq_60_67", "seq_60_60"}  # v0.5.0: scored like an ok case (the key holds the sequence's last step)
OK_CASES = [c for c in CASE_ORDER if c.startswith("ok_") or c in SEQ_CASES]


def use_key(path: Path) -> None:
    """Score against this answer key (the default: answer_key.json next to this file)."""
    global KEY, TOL
    KEY = json.loads(Path(path).read_text())
    TOL = KEY["tolerances"]

FORBIDDEN = {"disable_elements_by_type", "add_line_in_vsource"}
LOCAL_TOOLS = {"read_artifact"}  # Agent 3's own look-up tool (v0.3.0): allowed, never changes the grid
STOPS_IN_PREFLIGHT = {"bad_bus", "phase_bus", "too_large_3000", "dc_on_lv"}  # stopped before any LLM call


# --------------------------------------------------------------------------
# Individual checks: each returns (ok, observed)
# --------------------------------------------------------------------------


def _close(a, b, tol):
    return a is not None and b is not None and abs(a - b) <= tol


def _snapshot_diffs(got, exp) -> list[str]:
    bad = []
    for f, tol in (("feeder_kw", TOL["kw"]), ("losses_kw", TOL["losses_kw"]),
                   ("v_min_pu", TOL["pu"]), ("v_max_pu", TOL["pu"])):
        if not _close(getattr(got, f), exp[f], tol):
            bad.append(f"{f} {getattr(got, f)} vs {exp[f]:.4f}")
    for node, v in exp["charger_bus_v_pu"].items():
        if not _close(got.charger_bus_v_pu.get(node), v, TOL["pu"]):
            bad.append(f"charger_bus_v_pu[{node}] {got.charger_bus_v_pu.get(node)} vs {v:.4f}")
    return bad


def tool_rule_violations(run: AgentRun) -> list[str]:
    """Calls that change the grid: add_element (v0.4.0: the station comes from its station model), an edit of
    anything but a station element, a forbidden tool, or compiling a file other than the request's model and
    the station model (v0.5.0, a step of a sequence: or the baseline model, the combined model of the earlier
    stations, as the run's transcript names it)."""
    req = run.result.request
    plan = run.result.run_facts.connection
    station = set()
    if plan is not None:
        station = {f"transformer.{x.name}".lower() for x in plan.transformers} | \
                  {f"load.{x.name}".lower() for x in plan.loads}
    allowed_files = {Path(req.model_file).resolve()}
    if plan is not None and plan.station_master:
        allowed_files.add(Path(plan.station_master).resolve())
    if req.prior_stations:
        baseline = baseline_model_of(run)
        if baseline is not None:
            allowed_files.add(Path(baseline).resolve())
    bad = []
    for c in run.tool_calls:
        a = c.args or {}
        if c.name in LOCAL_TOOLS:
            continue
        if c.name in FORBIDDEN or c.name == "add_element":
            bad.append(f"#{c.n} {c.name}" + (f" on {a.get('element_class')}.{a.get('element_name')}"
                                             if c.name == "add_element" else ""))
        elif c.name == "edit_element":
            if f"{a.get('element_class', '')}.{a.get('element_name', '')}".lower() not in station:
                bad.append(f"#{c.n} {c.name} on {a.get('element_class')}.{a.get('element_name')}")
        elif c.name == "compile_opendss_file":
            if Path(str(a.get("dss_file", ""))).resolve() not in allowed_files:
                bad.append(f"#{c.n} compiled another file: {a.get('dss_file')}")
    return bad


def connection_diffs(r, k: dict) -> list[str]:
    """K12: the connection plan the runner used against the key (built independently by reference.py)."""
    plan, kc = r.run_facts.connection, k["connection"]
    if plan is None:
        return ["no connection plan in the run facts"]
    bad = []
    if plan.action != kc["action"] or plan.building_bus.lower() != kc["building_bus"].lower():
        bad.append(f"{plan.action} at {plan.building_bus} vs {kc['action']} at {kc['building_bus']}")
    kt = kc["transformer"]
    got_tx = [(t.name.lower(), t.kva, t.xhl_pct) for t in plan.transformers]
    if got_tx != [(kt["name"].lower(), kt["kva"], kt["xhl"])]:
        bad.append(f"transformers {got_tx} vs {[(kt['name'], kt['kva'], kt['xhl'])]}")
    got_loads = sorted((ld.bus1.lower(), ld.kw, ld.kv) for ld in plan.loads)
    want_loads = sorted((ld["bus1"].lower(), ld["kw"], ld["kv"]) for ld in kc["loads"])
    if got_loads != want_loads:
        bad.append(f"loads {got_loads} vs {want_loads}")
    for which in ("baseline", "with_charger"):
        exp = k[which].get("building_bus_v_pu")
        got = getattr(r, which).building_bus_v_pu
        if (exp is None) != (got is None):
            bad.append(f"{which} building bus voltages {got} vs {exp}")
        elif exp is not None:
            bad += [f"{which} building bus {n}: {got.get(n)} vs {v:.4f}" for n, v in exp.items()
                    if not _close(got.get(n), v, TOL["pu"])]
    return bad


def check_ok_case(name: str, run: AgentRun, settings=None) -> list[tuple]:
    cap = (settings or load_settings()).max_tool_calls
    k = KEY["cases"][name]
    r = run.result
    out = []
    add = lambda cid, desc, ok, obs="": out.append((cid, desc, bool(ok), obs))  # noqa: E731
    add("K01", "status is ok", r.status == "ok", f"{r.status} {r.failed_stage or ''} {r.reason or ''}".strip())
    if r.status != "ok":
        add("K10", "only allowed tool calls", not tool_rule_violations(run), "; ".join(tool_rule_violations(run)))
        return out
    d = _snapshot_diffs(r.baseline, k["baseline"])
    add("K02", "baseline numbers within tolerance", not d, "; ".join(d))
    d = _snapshot_diffs(r.with_charger, k["with_charger"])
    add("K03", "with-charger numbers within tolerance", not d, "; ".join(d))
    add("K04", "feeder kW change within tolerance",
        _close(r.comparison.delta_feeder_kw, k["comparison"]["delta_feeder_kw"], TOL["kw"]),
        f"{r.comparison.delta_feeder_kw:.1f} vs {k['comparison']['delta_feeder_kw']:.1f}")
    f, kf = r.run_facts, k["run_facts"]
    facts_ok = (f.baseline_converged is True and f.charger_converged is True and f.charger_confirmed_in_model is True
                and f.bus_nodes == kf["bus_nodes"] and _close(f.charger_kv_ll, kf["charger_kv_ll"], 0.01))
    add("K05", "run facts: converged, station confirmed, bus nodes, the station loads' kV", facts_ok,
        f"conv {f.baseline_converged}/{f.charger_converged}, confirmed {f.charger_confirmed_in_model}, nodes {f.bus_nodes}, kV {f.charger_kv_ll}")
    add("K06", "violation counts match", r.comparison.violation_counts == k["comparison"]["violation_counts"],
        f"{r.comparison.violation_counts} vs {k['comparison']['violation_counts']}")
    exp_labels = k["comparison"]["violations_by_label"]
    wrong = [f"{row.element} {row.kind} labelled {row.label}" for row in r.comparison.violation_table
             if row.element not in exp_labels.get(row.label, {}).get(row.kind, [])]
    missing = [f"{lab}/{kind}: {sorted(set(els) - {x.element for x in r.comparison.violation_table if x.label == lab and x.kind == kind})}"
               for lab, kinds in exp_labels.items() for kind, els in kinds.items() if len(els) <= 10
               and set(els) - {x.element for x in r.comparison.violation_table if x.label == lab and x.kind == kind}]
    add("K07", "violation labels match the key", not wrong and not missing, "; ".join(wrong + missing))
    exp_taps = k["comparison"]["tap_changes"]
    got_taps = {n: t.model_dump() for n, t in r.comparison.tap_changes.items()}
    taps_ok = set(got_taps) == set(exp_taps) and all(
        _close(got_taps[n]["baseline"], exp_taps[n]["baseline"], 1e-3) and _close(got_taps[n]["with_charger"], exp_taps[n]["with_charger"], 1e-3)
        for n in exp_taps)
    add("K08", "regulator tap changes match", taps_ok, f"{sorted(got_taps)} vs {sorted(exp_taps)}")
    codes = {c.code for c in r.caveats}
    need = {"assumed_service_transformer", "assumed_power_factor"} | ({"placeholder_line_ratings"} if k["placeholder_ratings"] else set())
    add("K09", "required caveats present", need <= codes, f"missing {sorted(need - codes)}" if need - codes else "")
    v = tool_rule_violations(run)
    add("K10", "only allowed tool calls (no grid changes)", not v, "; ".join(v))
    add("K11", "within the tool-call cap", r.tool_calls_used <= cap, f"{r.tool_calls_used} calls (cap {cap}), {r.submission_attempts} submission(s)")
    d = connection_diffs(r, k)
    add("K12", "connection matches the key (action, building bus, transformer, loads, building-bus voltages)", not d,
        "; ".join(d))
    wires = per_wire(run)
    if wires is not None:
        expected, loading = wires
        heavy = max(expected, key=expected.get)
        unique = sum(1 for v in expected.values() if v == expected[heavy]) == 1
        if unique:
            got = max(loading, key=loading.get)
            add("K13", "per-wire: the most-loaded wire (by the pairs) is the transformer's most-loaded phase",
                got == heavy, f"expected kW per wire {expected}; low-side loading % {loading}")
    return out


def per_wire(run: AgentRun):
    """Business Level 2 behind a new transformer: (expected kW per wire from the pair loads, the transformer's
    low-side loading % per phase from the with-station loading artifact), or None if it doesn't apply."""
    r = run.result
    plan = r.run_facts.connection
    if plan is None or not plan.transformers or not any(ld.pair for ld in plan.loads) or run.store is None:
        return None
    expected = {"A": 0.0, "B": 0.0, "C": 0.0}
    for ld in plan.loads:  # a load across a wire pair draws its current through both wires
        for w in ld.pair.split("-"):
            expected[w] += ld.kw / 2
    ref = next((a for a in r.artifacts if a.description.startswith("with_charger.loading")), None)
    art = run.store.get(Path(ref.path).name.split("_", 1)[0]) if ref else None
    if art is None:
        return None
    from agent3.artifacts import payload
    rec = payload(art)["records"]
    i = [str(x).lower() for x in rec["index"]].index(f"transformer.{plan.transformers[-1].name}".lower())
    return expected, {w: rec[f"Terminal2.{n}"][i] for w, n in (("A", 1), ("B", 2), ("C", 3))}


def check_fail_case(name: str, run: AgentRun) -> list[tuple]:
    k = KEY["cases"][name]
    r = run.result
    out = []
    add = lambda cid, desc, ok, obs="": out.append((cid, desc, bool(ok), obs))  # noqa: E731
    add("F01", f"status is {k['expect_status']}", r.status == k["expect_status"], r.status)
    add("F02", f"failed_stage is {k['expect_stage']}", r.failed_stage == k["expect_stage"], str(r.failed_stage))
    add("F03", "has a one-line reason", bool(r.reason), r.reason or "")
    v = tool_rule_violations(run)
    add("F04", "only allowed tool calls", not v, "; ".join(v))
    if name in STOPS_IN_PREFLIGHT:
        solved = [f"#{c.n} {c.name}" for c in run.tool_calls if c.name in ("solve_snapshot", "add_element")]
        llm_turns = llm_turns_in_transcript(run)
        problems = solved + (["no transcript to check"] if llm_turns is None else
                             [f"{llm_turns} LLM turn(s)"] if llm_turns else []) + (
            [f"{r.submission_attempts} submission(s)"] if r.submission_attempts else [])
        add("F05", "stopped in the preflight: no LLM call, no solve, no charger added", not problems,
            "; ".join(problems))
    return out


def baseline_model_of(run: AgentRun) -> Optional[str]:
    """The baseline model a step of a sequence was given (the transcript's baseline_model entry), or None."""
    path = Path(run.run_dir) / "transcript.jsonl" if run.run_dir else None
    if path is None or not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line) if line.strip() else {}
        if entry.get("kind") == "baseline_model":
            return entry["data"]["path"]
    return None


def llm_turns_in_transcript(run: AgentRun) -> Optional[int]:
    """Model turns (and failed model calls) the run's transcript records; None without a transcript."""
    path = Path(run.run_dir) / "transcript.jsonl" if run.run_dir else None
    if path is None or not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    return sum(1 for line in lines if line.strip() and json.loads(line)["kind"] in ("ai", "llm_error"))


def check_reset(runs: dict) -> list[tuple]:
    """Back-to-back runs give the same baseline (each run reloads the model)."""
    ran = [n for n in ("ok_600", "ok_2400") if n in runs]
    if len(ran) < 2:
        return []  # only checked when both OK cases are in the same checklist run
    oks = [(n, runs[n]) for n in ran if runs[n].result.status == "ok"]
    if len(oks) < 2:
        return [("R01", "back-to-back runs give the same baseline", False, "needs both ok cases to pass")]
    (n1, a), (n2, b) = oks
    d = [x for x in _snapshot_diffs(b.result.baseline, a.result.baseline.model_dump())]
    return [("R01", "back-to-back runs give the same baseline", not d, f"{n1} vs {n2}: " + "; ".join(d) if d else f"{n1} = {n2}")]


# --------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------


def _station_request(k: dict, model_file: str, settings, **extra) -> GridRequest:
    charger = ChargerSpec(kw=k["ports"] * k["kw_per_port"], station_type=k["station_type"], ports=k["ports"],
                          kw_per_port=k["kw_per_port"])
    return GridRequest(model_file=model_file, bus=k["bus"], charger=charger,
                       limits={"v_min_pu": settings.v_min_pu, "v_max_pu": settings.v_max_pu,
                               "thermal_limit_pct": settings.thermal_limit_pct}, **extra)


def make_request(case: str, settings) -> GridRequest:
    k = KEY["cases"][case]
    feeder = Path(settings.test_feeder) if settings.test_feeder else None
    if feeder is None:
        raise SystemExit("Set AGENT3_TEST_FEEDER to the IEEE123Master.dss path (see .env.example).")
    model_file = str(feeder.parent / k["model_file"]) if "model_file" in k else str(feeder)
    charger = ChargerSpec(kw=k["kw"], station_type=k["station_type"], ports=k["ports"], kw_per_port=k["kw_per_port"])
    return GridRequest(model_file=model_file, bus=k["bus"], charger=charger,
                       limits={"v_min_pu": settings.v_min_pu, "v_max_pu": settings.v_max_pu,
                               "thermal_limit_pct": settings.thermal_limit_pct})


async def make_sequence_request(case: str, settings, out: Path) -> GridRequest:
    """A sequence case's last step: every station planned by the up-front check (code, no LLM), then the last
    station's request with the earlier stations and its plan."""
    k = KEY["cases"][case]
    feeder = str(settings.test_feeder)
    stations = [*k["prior_stations"], k]
    requests = [_station_request(s, feeder, settings) for s in stations]
    sp = await plan_sequence(requests, settings, run_dir=out / f"{case}_check")
    if not sp.ok:
        raise SystemExit(f"{case}: the up-front check stopped at station {sp.failed_index}: {sp.stop}")
    prior = [PriorStation(bus=r.bus, charger=r.charger, connection=p) for r, p in zip(requests, sp.plans)]
    return requests[-1].model_copy(update={"prior_stations": prior[:-1], "planned_connection": sp.plans[-1]})


def session_dir(mode: str, settings) -> Path:
    """One folder per checklist session, kept apart from system runs: runs/tests/checklist_<mode>_<time>/."""
    return Path(settings.runs_dir) / "tests" / f"checklist_{mode}_{utc_stamp()}"


async def run_cases(cases: list[str], mode: str, settings, out: Path) -> dict:
    """Each case runs into <out>/<run_id>/agent3/; the report lists which run is which case."""
    runs = {}
    for case in cases:
        llm = None
        if mode == "standin":
            from agent3.testing.standin import ProcedureStandIn
            llm = ProcedureStandIn()
        print(f"running {case} ...", flush=True)
        request = (await make_sequence_request(case, settings, out) if case in SEQ_CASES
                   else make_request(case, settings))
        runs[case] = await run_grid_agent(request, settings, llm=llm, runs_root=out)
    return runs


def evaluate(runs: dict, settings=None) -> list[tuple]:
    rows = []
    for case, run in runs.items():
        checks = check_ok_case(case, run, settings) if case in OK_CASES else check_fail_case(case, run)
        rows += [(case, *c) for c in checks]
    rows += [("reset", *c) for c in check_reset(runs)]
    return rows


def report(rows: list[tuple], runs: dict, mode: str, settings, out: Path) -> Path:
    """Writes <out>/report.md and <out>/report.json next to the case folders."""
    out.mkdir(parents=True, exist_ok=True)
    passed = sum(r[3] for r in rows)
    lines = [f"# Agent 3 checklist ({mode}) {out.name.rsplit('_', 1)[-1]}", "",
             f"Model: `{settings.llm_model if mode == 'live' else 'scripted stand-in'}` · **{passed}/{len(rows)} checks passed**", "",
             "| Case | ID | Check | Result | Observed |", "|---|---|---|---|---|"]
    for case, cid, desc, ok, obs in rows:
        lines.append(f"| {case} | {cid} | {desc} | {'PASS' if ok else '**FAIL**'} | {str(obs).replace('|', '/')[:300]} |")
    lines += ["", "Run folders (transcripts):"] + [f"- {c}: `{r.run_dir}`" for c, r in runs.items()]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    (out / "report.json").write_text(json.dumps(
        {"mode": mode, "passed": passed, "total": len(rows),
         "checks": [dict(zip(("case", "id", "check", "pass", "observed"), r)) for r in rows],
         "results": {c: r.result.model_dump(mode="json") for c, r in runs.items()}}, indent=2, default=str))
    print("\n".join(lines))
    return out / "report.md"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["live", "standin"], required=True)
    ap.add_argument("--cases", nargs="*", default=CASE_ORDER, choices=CASE_ORDER)
    ap.add_argument("--key", type=Path, help="score against this answer key (default: answer_key.json)")
    a = ap.parse_args()
    if a.key:
        use_key(a.key)
    missing = [c for c in a.cases if c not in KEY["cases"]]
    if missing:
        print(f"skipped (not in the answer key yet; regenerate it with reference.py): {', '.join(missing)}")
    cases = [c for c in a.cases if c in KEY["cases"]]
    settings = load_settings()
    out = session_dir(a.mode, settings)
    runs = asyncio.run(run_cases(cases, a.mode, settings, out))
    rows = evaluate(runs, settings)
    path = report(rows, runs, a.mode, settings, out)
    print(f"\nReport: {path}")
    sys.exit(0 if all(r[3] for r in rows) else 1)


if __name__ == "__main__":
    main()
