"""Generate the answer key for the checklist, independently of the agent.

Calls the PowerMCP OpenDSS tool functions directly (in-process, no MCP, no LLM), using exactly Agent 3's
settings (every solve passes max_control_iter = AGENT3_MAX_CONTROL_ITER). Rerun it whenever the settings or
the feeder change. It must run with the Python that has PowerMCP's dependencies (mcp>=2), e.g.

    <powermcp-python> -m agent3.testing.reference --powermcp <path-to-PowerMCP> --feeder <IEEE123Master.dss> \
        --max-control-iter 100

v0.4.0: each station connects through a transformer, as Agent 3's connection plan does. This file builds the
SAME connection with its OWN copy of the rules (build plan §3-§5): its own sizes, its own wire-pair rotation,
its own station model (a derived master with a relative Redirect, the station's elements, MakeBusList and
SetkVBase), written to the `_derived` folder next to the feeder as <model stem>__reference_<case>.dss. It never imports agent3.connection, so the two
check each other. The baseline is solved on the feeder file itself; the with-station run on the derived master.

v0.4.1: the derived master also copies the solved baseline's control states (after the Redirect, before the
elements): one `Transformer.<name>.wdg=<w> Tap=<pu>` line per regulator, its tap read at the RegControl's
`tapwinding` (taps[tapwinding], not the active winding's `tap` column), and one `Capacitor.<name>.states=[...]`
line per capacitor, so the with-station solve starts from the baseline's settled controls. Its own code again.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent.parent)]  # repo root. Runs with the PowerMCP Python: no config / agent3.settings here

from agent3.models import PROCEDURE_VERSION, ChargerSpec, GridRequest  # noqa: E402
from agent3.testing import compare as C  # noqa: E402

# case -> (bus, station type, ports, kW per port). Every station: simultaneity 1.0, pf 1.0.
CASES = {
    "ok_600": ("60", "dc_fast", 4, 150.0),
    "ok_2400": ("60", "dc_fast", 16, 150.0),
    "ok_l2_35": ("60", "level2_commercial", 5, 7.0),
    "ok_l2_610": ("610", "level2_commercial", 5, 7.0),
}

# The reference's own copy of the connection values (build plan §4; sources there).
SQRT3 = math.sqrt(3)
PAD_208 = (150, 300, 500, 750, 1000)               # Con Edison EO-6229 §4.8.6.1, 208/120 V
PAD_480 = (500, 750, 1000, 1500, 2000, 2500)        # Con Edison EO-6229 §4.8.6.1, 480/277 V
DRY = (15, 30, 45, 75, 112.5, 150, 225, 300, 500, 750, 1000)  # US DOE 10 CFR 431.196
XHL = 5.75                                          # EO-5015 App. D top of range; DOE normal range (dry-type)
PAIR_NODES = [("ab", "1.2"), ("bc", "2.3"), ("ca", "3.1")]  # port 1 A-B, port 2 B-C, port 3 C-A, repeat


def key_snapshot(snap) -> dict:
    """A Snapshot in the answer key's (unchanged, v0.1.0) format: the violation lists are
    written as counts, in the place the count fields used to have."""
    out = {}
    for k, v in snap.model_dump().items():
        if k == "voltage_violations":
            out["voltage_violation_count"] = len(v)
        elif k == "thermal_violations":
            out["thermal_violation_count"] = len(v)
        else:
            out[k] = v
    return out


def reference_connection(bus: str, kv_ll: float, station: str, ports: int, kw_per_port: float) -> dict:
    """The connection for the reference's cases: feeder buses (> 1 kV) and the 123-bus's three-phase 480 V bus.
    No existing transformer on these buses qualifies (none has a 208 V winding), so each gets a new one."""
    full = ports * kw_per_port
    if station == "dc_fast":
        assert kv_ll > 1.0, "the reference's DC fast cases are on feeder buses"
        sizes, lv, tx, bldg = PAD_480, 0.48, f"ev_tx_{bus}", f"ev_bldg_{bus}"
    elif kv_ll > 1.0:
        sizes, lv, tx, bldg = PAD_208, 0.208, f"ev_tx_{bus}", f"ev_bldg_{bus}"
    else:
        assert 0.24 < kv_ll <= 0.6, "the reference's low-voltage Level 2 case is a 480 V bus"
        sizes, lv, tx, bldg = DRY, 0.208, f"ev_tx208_{bus}", f"ev_bldg208_{bus}"
    kva = min(s for s in sizes if s >= full)
    if station == "dc_fast":
        loads = [{"name": f"ev_charger_{bus}", "phases": 3, "bus1": f"{bldg}.1.2.3", "kv": lv, "kw": full}]
    else:
        counts = [0, 0, 0]
        for i in range(ports):
            counts[i % 3] += 1
        loads = [{"name": f"ev_charger_{bus}_{sfx}", "phases": 1, "bus1": f"{bldg}.{nodes}", "kv": lv,
                  "kw": n * kw_per_port, "ports": n} for (sfx, nodes), n in zip(PAIR_NODES, counts) if n]
    return {"action": "new_transformer", "building_bus": bldg, "building_bus_kv_ll": lv,
            "transformer": {"name": tx, "kva": kva, "kvs": [kv_ll, lv], "xhl": XHL}, "loads": loads}


def winding_tap(taps_text: str, winding: int) -> float:
    """The tap of `winding` (1-based) from the transformers table's `taps` text, e.g. '[1, 1.0375, ]'."""
    return float(taps_text.strip()[1:-1].replace(",", " ").split()[winding - 1])


def master_lines(model: Path, bus: str, conn: dict, base, regs: dict) -> list[str]:
    """`base`: the solved baseline Snapshot (its regulator taps and capacitor states are copied); `regs`:
    regulator transformer (lower case) -> its RegControl's tap winding."""
    t = conn["transformer"]
    lines = [f'Redirect "../{model.name}"']   # the file is in <feeder folder>/_derived/
    lines += [f"Transformer.{r}.wdg={regs[r.lower()]} Tap={tap!r}" for r, tap in base.regulator_taps.items()]
    lines += [f"Capacitor.{c}.states=[{' '.join(repr(x) for x in st)}]" for c, st in base.capacitor_states.items()]
    lines += [f"New Transformer.{t['name']} phases=3 windings=2 buses=[{bus}.1.2.3 {conn['building_bus']}.1.2.3] "
             f"kVs=[{t['kvs'][0]!r} {t['kvs'][1]!r}] kVAs=[{t['kva']!r} {t['kva']!r}] XHL={t['xhl']!r}"]
    for ld in conn["loads"]:
        lines.append(f"New Load.{ld['name']} phases={ld['phases']} bus1={ld['bus1']} kV={ld['kv']!r} "
                     f"kW={ld['kw']!r} pf=1.0 model=1 status=fixed")
    lines += ["MakeBusList", f"SetkVBase bus={conn['building_bus']} kVLL={conn['building_bus_kv_ll']!r}"]
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--powermcp", required=True, help="Path to the PowerMCP repo root (or its OpenDSS server's parent)")
    ap.add_argument("--feeder", required=True, help="Path to IEEE123Master.dss")
    ap.add_argument("--out", default=str(HERE / "answer_key.json"))
    ap.add_argument("--max-control-iter", type=int, help="max_control_iter for every solve. Default: Agent 3's setting "
                    "AGENT3_MAX_CONTROL_ITER, when agent3.settings can be imported (the PowerMCP Python usually lacks "
                    "pydantic-settings: then pass the value)")
    a = ap.parse_args()
    if a.max_control_iter is None:
        try:
            from agent3.settings import load_settings
            a.max_control_iter = load_settings().max_control_iter
        except ImportError:
            ap.error("--max-control-iter is needed here (agent3.settings can't be imported in this Python): "
                     "give the value of AGENT3_MAX_CONTROL_ITER")
    a.out = str(Path(a.out).resolve())  # OpenDSS changes the working directory when it compiles, so fix --out now
    feeder = Path(a.feeder).resolve()
    derived = feeder.parent / "_derived"   # the reference's own choice, by the same rule as Agent 3's
    derived.mkdir(exist_ok=True)

    os.environ.setdefault("POWERIO_MCP_ALLOWED_ROOTS", str(feeder.parent))
    sys.path[:0] = [str(Path(a.powermcp) / "OpenDSS"), a.powermcp]
    from opendss_tools import configuration as CF, model as M, results as R, simulation as S

    P = lambda r: r["payload"]  # noqa: E731
    mci = a.max_control_iter

    def solve():
        """SKILL.md's rule: defaults first; if that does not converge, the retries (50, then 100 iterations).
        Every call, retries included, passes max_control_iter (AGENT3_MAX_CONTROL_ITER)."""
        s = P(S.solve_snapshot(max_control_iter=mci))
        for n in (50, 100):
            if s["converged"]:
                break
            s = P(S.solve_snapshot(max_iterations=n, max_control_iter=mci))
        return s

    def record(bus, regs, caps, lim, building=None):
        summary = P(R.get_results_summary_records())
        vv = P(R.get_violation_voltage_ln_nodes_records(v_min_pu=lim.v_min_pu, v_max_pu=lim.v_max_pu))
        iv = P(R.get_violation_currents_elements_records(current_limit_type="norm_amps"))
        lp = P(R.get_current_loading_percent_records(current_limit_type="norm_amps"))
        ln = P(R.get_voltage_mag_ln_nodes_records())
        tr = P(M.get_transformers_records())
        caps_s = {c: C.parse_states(P(M.get_element_data("capacitor", c))["states"][0]) for c in caps}
        volt = C.voltage_violations(vv["records"], lim)
        therm = C.thermal_violations(iv["records"].get("index", []), lp["records"], lim)
        taps = {r: winding_tap(t, regs[r.lower()]) for r, t in zip(tr["name"], tr["taps"]) if r.lower() in regs}
        return C.snapshot(summary, volt, therm, ln, bus, taps, caps_s, building), {**volt, **therm}, ln, tr, lp

    key = {"generated": datetime.now(timezone.utc).isoformat(), "procedure_version": PROCEDURE_VERSION,
           "feeder": feeder.name,
           "settings": "station through a new transformer (5.75% XHL, OpenDSS default resistance and connection), "
                       "loads constant power (model=1), pf=1.0, status=fixed; baseline on the feeder file, "
                       "with-station run on a derived master (Redirect + the baseline's control states + elements + "
                       "MakeBusList + SetkVBase); "
                       "Static control, solver defaults, LN 0.95-1.05, norm_amps 100%",
           "tolerances": {"kw": 3.0, "losses_kw": 2.0, "pu": 0.002, "pct": 1.0},
           "cases": {}}
    for case, (bus, station, ports, kpp) in CASES.items():
        req = GridRequest(model_file=str(feeder), bus=bus, charger=ChargerSpec(
            kw=ports * kpp, station_type=station, ports=ports, kw_per_port=kpp))
        lim = req.limits
        CF.compile_opendss_file(str(feeder), force_recompile=True)
        summ = P(M.get_model_summary_records())
        b = P(M.get_buses_records())
        i = b["name"].index(bus)
        kv_ll = b["kv_base"][i] * SQRT3
        conn = reference_connection(bus, kv_ll, station, ports, kpp)
        rc = P(M.get_regcontrols_records())
        regs = {str(r).lower(): int(float(w)) for r, w in zip(rc["transformer"], rc["tapwinding"])}  # names differ
        # in case between tables (8500); value: the RegControl's tap winding
        caps = [n.split(".", 1)[1] for n in P(M.get_pd_elements_records())["name"] if n.startswith("capacitor.")]
        s0 = solve()
        b0, v0, ln0, _, _ = record(bus, regs, caps, lim)

        master = derived / f"{feeder.stem}__reference_{case}.dss"
        master.write_text("\n".join(master_lines(feeder, bus, conn, b0, regs)) + "\n", encoding="utf-8")
        CF.compile_opendss_file(str(master), force_recompile=True)
        summ1 = P(M.get_model_summary_records())
        b1_tab = P(M.get_buses_records())
        j = [n.lower() for n in b1_tab["name"]].index(conn["building_bus"])
        s1 = solve()
        b1, v1, ln1, tr1, lp1 = record(bus, regs, caps, lim, conn["building_bus"])
        comp = C.compare(b0, b1, v0, v1, ln0, ln1, lim)
        labels = {}
        for (el, kind) in set(v0) | set(v1):
            row = next(r for r in C.compare(b0, b1, {(el, kind): v0[(el, kind)]} if (el, kind) in v0 else {},
                                            {(el, kind): v1[(el, kind)]} if (el, kind) in v1 else {},
                                            ln0, ln1, lim).violation_table)
            labels.setdefault(row.label, {}).setdefault(kind, []).append(el)
        tname = conn["transformer"]["name"]
        trow = {k: tr1[k][[n.lower() for n in tr1["name"]].index(tname)] for k in ("buses", "conns", "kvs", "kvas",
                                                                                  "xhl", "%rs")}
        k_tx = [x.lower() for x in lp1["records"]["index"]].index(f"transformer.{tname}")
        tx_loading = {c: lp1["records"][c][k_tx] for c in lp1["records"] if c != "index"}
        key["cases"][case] = {
            "bus": bus, "kw": ports * kpp, "station_type": station, "ports": ports, "kw_per_port": kpp,
            "run_facts": {"bus_nodes": b["nodes"][i], "bus_kv_base_ln": b["kv_base"][i],
                          "charger_kv_ll": conn["loads"][0]["kv"],
                          "baseline_converged": s0["converged"], "charger_converged": s1["converged"]},
            "connection": {**conn, "building_bus_kv_base_ln": b1_tab["kv_base"][j],
                           "transformer_read_back": trow, "transformer_loading_pct": tx_loading,
                           "summary_changes": {k: [summ[k], summ1[k]] for k in summ if summ[k] != summ1.get(k)}},
            "placeholder_ratings": summ.get("line min norm amps") == summ.get("line max norm amps"),
            "baseline": key_snapshot(b0), "with_charger": key_snapshot(b1),
            "comparison": {"delta_feeder_kw": comp.delta_feeder_kw, "delta_losses_kw": comp.delta_losses_kw,
                           "charger_bus_delta_v_pu": comp.charger_bus_delta_v_pu,
                           "tap_changes": {k: v.model_dump() for k, v in comp.tap_changes.items()},
                           "violation_counts": comp.violation_counts,
                           "violations_by_label": {l: {k: sorted(v) for k, v in d.items()} for l, d in labels.items()}},
        }
    # the failure cases (each stops in Agent 3's preflight, before any LLM call)
    key["cases"]["bad_bus"] = {"bus": "999", "kw": 600.0, "station_type": "dc_fast", "ports": 4, "kw_per_port": 150.0,
                               "expect_status": "bus_not_found", "expect_stage": "bus_check"}
    key["cases"]["phase_bus"] = {"bus": "26", "kw": 600.0, "station_type": "dc_fast", "ports": 4, "kw_per_port": 150.0,
                                 "expect_status": "phase_mismatch", "expect_stage": "bus_check",
                                 "note": "bus 26 has nodes [1, 3]"}
    key["cases"]["too_large_3000"] = {"bus": "60", "kw": 3000.0, "station_type": "dc_fast", "ports": 20,
                                      "kw_per_port": 150.0, "expect_status": "station_too_large",
                                      "expect_stage": "bus_check",
                                      "note": "3,000 kW is above the largest 480 V pad-mount (2,500 kVA)"}
    key["cases"]["dc_on_lv"] = {"bus": "610", "kw": 600.0, "station_type": "dc_fast", "ports": 4, "kw_per_port": 150.0,
                                "expect_status": "bus_level_not_supported", "expect_stage": "bus_check",
                                "note": "bus 610 is the 123-bus's 480 V bus: DC fast needs a feeder bus"}
    key["cases"]["missing_file"] = {"bus": "60", "kw": 600.0, "station_type": "dc_fast", "ports": 4,
                                    "kw_per_port": 150.0, "model_file": "does_not_exist.dss",
                                    "expect_status": "model_not_found", "expect_stage": "compile"}
    out_path = Path(a.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(key, indent=2))
    print("wrote", a.out)
    for c in CASES:
        k = key["cases"][c]
        print(c, k["connection"]["transformer"]["kva"], "kVA, dP", round(k["comparison"]["delta_feeder_kw"], 1),
              "counts", k["comparison"]["violation_counts"])


if __name__ == "__main__":
    main()
