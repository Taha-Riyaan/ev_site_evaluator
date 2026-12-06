"""Run Agent 3 once from the command line.

    python -m agent3.run_case --bus 60 --kw 600                       # DC fast, one 600 kW port
    python -m agent3.run_case --bus 60 --station-type dc_fast --ports 4 --kw-per-port 150
    python -m agent3.run_case --bus 60 --station-type level2_commercial --ports 5 --kw-per-port 7 --standin
    python -m agent3.run_case --bus 60 --kw 600 --model-file C:/path/to/IEEE123Master.dss
    python -m agent3.run_case --bus 60 --kw 600 --standin     # scripted stand-in, no API key

`--kw` alone is shorthand for a DC fast station with one port of that size. Prints a short summary
(with the connection) and the path of the run folder (full result + transcript).
"""

from __future__ import annotations

import argparse
import asyncio
import json

from agent3.settings import load_settings
from agent3.models import ChargerSpec, GridRequest, Limits
from agent3.runner import run_grid_agent


def charger_from_args(a) -> ChargerSpec:
    if a.ports is None and a.kw_per_port is None:
        if a.kw is None:
            raise SystemExit("Give --kw, or --ports and --kw-per-port.")
        return ChargerSpec(kw=a.kw, name=a.name, station_type=a.station_type, ports=1, kw_per_port=a.kw,
                           simultaneity=1.0)
    if a.ports is None or a.kw_per_port is None:
        raise SystemExit("--ports and --kw-per-port go together.")
    total = a.ports * a.kw_per_port * a.simultaneity
    if a.kw is not None and a.kw != total:
        raise SystemExit(f"--kw {a.kw} disagrees with ports x kw-per-port x simultaneity = {total}")
    return ChargerSpec(kw=total, name=a.name, station_type=a.station_type, ports=a.ports, kw_per_port=a.kw_per_port,
                       simultaneity=a.simultaneity)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bus", required=True)
    ap.add_argument("--kw", type=float, help="Total kW (alone: a DC fast station with one port of this size)")
    ap.add_argument("--station-type", choices=["dc_fast", "level2_commercial"], default="dc_fast")
    ap.add_argument("--ports", type=int)
    ap.add_argument("--kw-per-port", type=float)
    ap.add_argument("--simultaneity", type=float, default=1.0)
    ap.add_argument("--model-file", help="Master .dss file (default: AGENT3_TEST_FEEDER)")
    ap.add_argument("--name", help="Name (prefix) for the station's loads (default ev_charger_<bus>)")
    ap.add_argument("--standin", action="store_true", help="Use the scripted stand-in instead of the LLM")
    a = ap.parse_args()

    s = load_settings()
    model_file = a.model_file or (str(s.test_feeder) if s.test_feeder else None)
    if not model_file:
        raise SystemExit("Give --model-file or set AGENT3_TEST_FEEDER.")
    req = GridRequest(model_file=model_file, bus=a.bus, charger=charger_from_args(a),
                      limits=Limits(v_min_pu=s.v_min_pu, v_max_pu=s.v_max_pu, thermal_limit_pct=s.thermal_limit_pct))
    llm = None
    if a.standin:
        from agent3.testing.standin import ProcedureStandIn
        llm = ProcedureStandIn()
    run = asyncio.run(run_grid_agent(req, s, llm=llm))
    r = run.result
    print(f"\nstatus: {r.status}" + (f"  ({r.failed_stage}: {r.reason})" if r.status != "ok" else ""))
    print(f"tool calls: {r.tool_calls_used}, submissions: {r.submission_attempts}, model: {r.llm_model}")
    plan = r.run_facts.connection
    if plan:
        print(f"connection: bus {plan.chosen_bus} ({plan.chosen_bus_level}, {plan.chosen_bus_kv_ll:.4g} kV LL), "
              f"{plan.action}, building bus {plan.building_bus} ({plan.building_bus_kv_ll:.4g} kV LL)")
        for t in plan.transformers:
            print(f"  transformer {t.name}: {t.kva:g} kVA, {t.kv_hv_ll:.4g} -> {t.kv_lv_ll:g} kV, XHL {t.xhl_pct}%")
        for ld in plan.loads:
            print(f"  load {ld.name}: {ld.bus1}, {ld.phases}-phase, {ld.kv:g} kV, {ld.kw:g} kW"
                  + (f", pair {ld.pair}, {ld.ports} port(s)" if ld.pair else ""))
    if r.comparison:
        c = r.comparison
        print(f"feeder kW change: {c.delta_feeder_kw:+.1f}, losses change: {c.delta_losses_kw:+.1f} kW")
        if r.with_charger and r.with_charger.building_bus_v_pu:
            print(f"building bus V (pu): {r.with_charger.building_bus_v_pu}")
        print(f"violations: {json.dumps(c.violation_counts)}")
        print(f"caveats: {[x.code for x in r.caveats]}")
    print(f"run folder: {run.run_dir}")
    (run.run_dir / "result.json").write_text(r.model_dump_json(indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
