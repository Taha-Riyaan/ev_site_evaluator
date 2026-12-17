"""Dump the exact text PowerMCP's OpenDSS tools return over MCP, as Agent 3's runner receives it.

No LLM, no API calls. Same server command, stdio filter and ONE stateful session as
`agent3.runner.run_grid_agent`; tools are called with `tool.ainvoke` and the text is taken with
`runner._content_text`, exactly as the runner does. The connection plan is built by Agent 3's own code
(agent3/connection.py), as the runner's preflight does; the station model (v0.4.1) from the solved baseline's
control states, as the runner's prepare_station_model tool does (`runner.baseline_controls` on the same tables:
the regcontrols and pd_elements of step a, which a solve doesn't change, and step c's baseline transformers and
capacitor readings, so the recording needs no extra calls).

Output: runs/tests/tool_dumps/<UTC stamp>/NNN_<tool>.txt (raw text), index.json and plan.json (the
connection plan, with the station model's text), or the folder given with --out.

Run from the project root:
    python -m agent3.testing.dump_tool_outputs --case dc600 --out agent3/testing/fixtures/tool_outputs/dc600 --scrub
    python -m agent3.testing.dump_tool_outputs --station-type level2_commercial --ports 5 --kw-per-port 7 --bus 60
    python -m agent3.testing.dump_tool_outputs --feeder C:/path/to/Master.dss --bus m1047325 --ports 4 --kw-per-port 150

--case picks a named recording (CASES below). --scrub replaces the feeder's folder with <FEEDER_DIR> in the saved
text and index (use it for the test fixtures); the station model is in <FEEDER_DIR>/_derived/.
A solve that doesn't converge is retried with max_iterations 50, then 100 (SKILL.md's rule). Every solve
passes max_control_iter=AGENT3_MAX_CONTROL_ITER (default 100), as SKILL.md does.

The call sequence (v0.4.1; the test fixtures rely on it):
  a. compile the model, model summary, buses, regcontrols, pd_elements, transformers, loads
  b. readings BEFORE any solve (summary, LN voltages: both fail)
  c. baseline solve, then summary, voltage violations, thermal violations, loading, LN voltages, transformers,
     one get_element_data per capacitor
  c2. code writes the station model from the baseline's control states (no tool calls: step a's regcontrols and
     pd_elements, step c's transformers and capacitors)
  d. compile the station model, model summary, buses
  e. readings after that compile, BEFORE solving (summary, LN voltages: stale-state behaviour)
  f. one get_element_data per station load, the with-station solve and the same readings as c
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from config import FILTER_SCRIPT
from agent3.connection import Stop, plan_connection, station_folder, write_station_master
from agent3.models import ChargerSpec, GridRequest
from agent3.runner import _content_text, baseline_controls, server_command_problem, utc_stamp
from agent3.settings import load_settings

V_MIN, V_MAX = 0.95, 1.05

# name -> (bus, station type, ports, kW per port) on AGENT3_TEST_FEEDER (the IEEE 123-bus)
CASES = {
    "dc600": ("60", "dc_fast", 4, 150.0),
    "dc2400": ("60", "dc_fast", 16, 150.0),
    "l2_35": ("60", "level2_commercial", 5, 7.0),
    "l2_610": ("610", "level2_commercial", 5, 7.0),
}


def _scrub(text: str, folders: dict[str, Path]) -> str:
    """Each folder -> its placeholder, as plain text and JSON-escaped (once and twice)."""
    for placeholder, folder in folders.items():
        f = str(folder)
        for form in (json.dumps(json.dumps(f)[1:-1])[1:-1], json.dumps(f)[1:-1], f):
            text = text.replace(form, placeholder)
    return text


async def main(bus: str, station_type: str, ports: int, kw_per_port: float, out: Path | None = None,
               scrub: bool = False, feeder: Path | None = None) -> Path:
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_mcp_adapters.tools import load_mcp_tools

    settings = load_settings()
    if feeder is None:
        if settings.test_feeder is None:
            raise SystemExit("Set AGENT3_TEST_FEEDER to the IEEE123Master.dss path (see .env.example), or give --feeder.")
        feeder = Path(settings.test_feeder)
    feeder = Path(feeder)
    bad = server_command_problem(settings)
    if bad:
        raise SystemExit(bad)
    request = GridRequest(model_file=str(feeder), bus=bus, charger=ChargerSpec(
        kw=ports * kw_per_port, station_type=station_type, ports=ports, kw_per_port=kw_per_port))
    folders = {"<FEEDER_DIR>": feeder.resolve().parent}

    out_dir = Path(out) if out is not None else Path(settings.runs_dir) / "tests" / "tool_dumps" / utc_stamp()
    out_dir.mkdir(parents=True, exist_ok=True)
    index: list[dict] = []

    command, args = settings.mcp_command, list(settings.mcp_args)
    if settings.filter_server_stdout:
        command, args = sys.executable, [str(FILTER_SCRIPT), command, *args]
    client = MultiServerMCPClient({
        "opendss": {"transport": "stdio", "command": command, "args": args, "env": settings.server_env()}
    })

    async with client.session("opendss") as session:  # ONE stateful session
        tools = {t.name: t for t in await load_mcp_tools(session)}

        async def call(name: str, **kwargs) -> str:
            n = len(index) + 1
            tool = tools.get(name)
            if tool is None:
                text = f"[dump script] tool not on server: {name}"
            else:
                try:  # same call shape as runner.run_loop
                    res = await tool.ainvoke({"name": name, "args": kwargs, "id": f"call_{n}", "type": "tool_call"})
                    text = _content_text(getattr(res, "content", res))
                except Exception as e:
                    text = f"Tool error: {e}"
            saved, saved_args = (_scrub(text, folders), json.loads(_scrub(json.dumps(kwargs), folders))) if scrub \
                else (text, kwargs)
            (out_dir / f"{n:03d}_{name}.txt").write_text(saved, encoding="utf-8")
            index.append({"call": n, "tool": name, "args": saved_args, "chars": len(saved), "first_200": saved[:200]})
            (out_dir / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")
            print(f"{n:03d} {name} ({len(text)} chars)", flush=True)
            return text

        def body(text: str):
            return json.loads(text).get("payload")

        async def readings(cap_names: list[str]) -> tuple:
            """The readings; returns the transformers payload and {capacitor: its get_element_data payload}."""
            await call("get_results_summary_records")
            await call("get_violation_voltage_ln_nodes_records", v_min_pu=V_MIN, v_max_pu=V_MAX)
            await call("get_violation_currents_elements_records", current_limit_type="norm_amps")
            await call("get_current_loading_percent_records", current_limit_type="norm_amps")
            await call("get_voltage_mag_ln_nodes_records")
            tr = body(await call("get_transformers_records"))
            return tr, {c: body(await call("get_element_data", element_class="capacitor", element_name=c))
                        for c in cap_names}

        async def solve() -> None:
            """solve_snapshot, then SKILL.md's retries (50, 100) only if it didn't converge; every call with
            max_control_iter=AGENT3_MAX_CONTROL_ITER."""
            mci = settings.max_control_iter
            text = await call("solve_snapshot", max_control_iter=mci)
            for max_it in (50, 100):
                try:
                    if json.loads(text)["payload"].get("converged"):
                        return
                except (ValueError, KeyError, TypeError, AttributeError):
                    return  # not a normal solve result: keep it as is, no retry
                text = await call("solve_snapshot", max_iterations=max_it, max_control_iter=mci)

        # a. load and inspect (and the tables the connection plan needs)
        await call("compile_opendss_file", dss_file=str(feeder), force_recompile=True)
        await call("get_model_summary_records")
        buses = json.loads(await call("get_buses_records"))["payload"]  # tools wrap results in {"success", "payload"}
        regcontrols = body(await call("get_regcontrols_records"))
        pd = json.loads(await call("get_pd_elements_records"))["payload"]
        transformers = json.loads(await call("get_transformers_records"))["payload"]
        loads = json.loads(await call("get_loads_records"))["payload"]
        caps = [n.split(".", 1)[1] for n in pd["name"] if n.lower().startswith("capacitor.")]

        plan = plan_connection(request, buses, transformers, (loads or {}).get("name") or [],
                               settings.service_max_kv_ll)
        if isinstance(plan, Stop):
            raise SystemExit(f"the connection plan stops this case: {plan.status}: {plan.reason}")
        print(f"bus {bus}: {plan.action}, building bus {plan.building_bus}; capacitors={caps}", flush=True)

        # b. readings BEFORE any solve
        await call("get_results_summary_records")
        await call("get_voltage_mag_ln_nodes_records")

        # c. baseline solve and readings
        await solve()
        base_transformers, base_caps = await readings(caps)

        # c2. code writes the station model from the baseline's control states
        controls = baseline_controls(regcontrols, pd, base_transformers, base_caps)
        path, text = write_station_master(feeder, plan, station_folder(feeder, settings.allowed_roots), controls)
        plan = plan.model_copy(update={"station_master": str(path)})
        saved_plan = {"plan": plan.model_dump(mode="json"), "master_text": text}
        (out_dir / "plan.json").write_text(_scrub(json.dumps(saved_plan, indent=2), folders) if scrub
                                           else json.dumps(saved_plan, indent=2), encoding="utf-8")

        # d. compile the station model
        await call("compile_opendss_file", dss_file=str(path), force_recompile=True)
        await call("get_model_summary_records")
        await call("get_buses_records")

        # e. readings after that compile, BEFORE solving (stale-state behaviour)
        await call("get_results_summary_records")
        await call("get_voltage_mag_ln_nodes_records")

        # f. confirm the loads, solve, readings
        for ld in plan.loads:
            await call("get_element_data", element_class="load", element_name=ld.name)
        await solve()
        await readings(caps)

    print(f"\nwrote {len(index)} calls to {out_dir}")
    return out_dir


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", choices=sorted(CASES), help="A named recording (bus, station, ports, kW per port)")
    ap.add_argument("--bus", default="60")
    ap.add_argument("--station-type", choices=["dc_fast", "level2_commercial"], default="dc_fast")
    ap.add_argument("--ports", type=int, default=4)
    ap.add_argument("--kw-per-port", type=float, default=150.0)
    ap.add_argument("--out", type=Path, help="Output folder (default runs/tests/tool_dumps/<stamp>/)")
    ap.add_argument("--scrub", action="store_true", help="Replace machine folders with placeholders")
    ap.add_argument("--feeder", type=Path, help="Master .dss file (default AGENT3_TEST_FEEDER)")
    a = ap.parse_args()
    if a.case:
        a.bus, a.station_type, a.ports, a.kw_per_port = CASES[a.case]
    asyncio.run(main(a.bus, a.station_type, a.ports, a.kw_per_port, a.out, a.scrub, a.feeder))
