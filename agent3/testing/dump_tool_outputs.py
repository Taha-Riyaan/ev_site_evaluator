"""Dump the exact text PowerMCP's OpenDSS tools return over MCP, as Agent 3's runner receives it.

No LLM, no API calls. Same server command, stdio filter and ONE stateful session as
`agent3.runner.run_grid_agent`; tools are called with `tool.ainvoke` and the text is taken with
`runner._content_text`, exactly as the runner does.

Output: runs/tests/tool_dumps/<UTC stamp>/NNN_<tool>.txt (raw text) plus index.json,
or the folder given with --out.

Run from the project root:
    python -m agent3.testing.dump_tool_outputs                     # 3000 kW (the default)
    python -m agent3.testing.dump_tool_outputs --kw 600 --out agent3/testing/fixtures/tool_outputs/kw600 --scrub
    python -m agent3.testing.dump_tool_outputs --feeder C:/path/to/Master.dss --bus m1047325 --kw 600

--scrub replaces the feeder's folder with <FEEDER_DIR> in the saved text and index (use it for anything
committed, e.g. the test fixtures). Without it the text is saved exactly as the runner receives it.
--feeder (default AGENT3_TEST_FEEDER) and --bus (default 60) pick another feeder and charger bus.
A solve that doesn't converge is retried with max_iterations 50, then 100 (SKILL.md's rule); a feeder
whose first solve converges (the 123-bus) gives exactly the same calls as before. Every solve passes
max_control_iter=AGENT3_MAX_CONTROL_ITER (default 100), as SKILL.md v0.3.3 does.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path

from config import FILTER_SCRIPT
from agent3.runner import _content_text, server_command_problem, utc_stamp
from agent3.settings import load_settings

BUS = "60"
KW = 3000.0  # default; --kw overrides
CHARGER = "ev_charger_60"
V_MIN, V_MAX = 0.95, 1.05


def _scrub(text: str, feeder: Path) -> str:
    """The feeder's folder -> <FEEDER_DIR>, as plain text and JSON-escaped (once and twice)."""
    folder = str(feeder.parent)
    for form in (json.dumps(json.dumps(folder)[1:-1])[1:-1], json.dumps(folder)[1:-1], folder):
        text = text.replace(form, "<FEEDER_DIR>")
    return text


async def main(kw: float = KW, out: Path | None = None, scrub: bool = False,
               feeder: Path | None = None, bus: str = BUS) -> Path:
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_mcp_adapters.tools import load_mcp_tools

    settings = load_settings()
    if feeder is None:
        if settings.test_feeder is None:
            raise SystemExit("Set AGENT3_TEST_FEEDER to the IEEE123Master.dss path (see .env.example), or give --feeder.")
        feeder = Path(settings.test_feeder)
    feeder = Path(feeder)
    charger = CHARGER if bus == BUS else f"ev_charger_{bus}"
    bad = server_command_problem(settings)
    if bad:
        raise SystemExit(bad)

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
            saved, saved_args = (_scrub(text, feeder), json.loads(_scrub(json.dumps(kwargs), feeder))) if scrub                 else (text, kwargs)
            (out_dir / f"{n:03d}_{name}.txt").write_text(saved, encoding="utf-8")
            index.append({"call": n, "tool": name, "args": saved_args, "chars": len(saved), "first_200": saved[:200]})
            (out_dir / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")
            print(f"{n:03d} {name} ({len(text)} chars)", flush=True)
            return text

        async def readings(cap_names: list[str]) -> None:
            await call("get_results_summary_records")
            await call("get_violation_voltage_ln_nodes_records", v_min_pu=V_MIN, v_max_pu=V_MAX)
            await call("get_violation_currents_elements_records", current_limit_type="norm_amps")
            await call("get_current_loading_percent_records", current_limit_type="norm_amps")
            await call("get_voltage_mag_ln_nodes_records")
            await call("get_transformers_records")
            for c in cap_names:
                await call("get_element_data", element_class="capacitor", element_name=c)

        # a. load and inspect
        await call("compile_opendss_file", dss_file=str(feeder), force_recompile=True)
        await call("get_model_summary_records")
        buses = json.loads(await call("get_buses_records"))["payload"]  # tools wrap results in {"success", "payload"}
        await call("get_regcontrols_records")
        pd = json.loads(await call("get_pd_elements_records"))["payload"]

        names = [n.lower() for n in buses["name"]]
        kv_ln = buses["kv_base"][names.index(bus.lower())]
        kv_ll = kv_ln * math.sqrt(3)
        caps = [n.split(".", 1)[1] for n in pd["name"] if n.lower().startswith("capacitor.")]
        print(f"bus {bus}: kv_base(LN)={kv_ln} -> charger kV={kv_ll}; capacitors={caps}", flush=True)

        async def solve() -> None:
            """solve_snapshot, then SKILL.md's retries (50, 100) only if it didn't converge; every call with
            max_control_iter=AGENT3_MAX_CONTROL_ITER, as SKILL.md (v0.3.3) says."""
            mci = settings.max_control_iter
            text = await call("solve_snapshot", max_control_iter=mci)
            for max_it in (50, 100):
                try:
                    if json.loads(text)["payload"].get("converged"):
                        return
                except (ValueError, KeyError, TypeError, AttributeError):
                    return  # not a normal solve result: keep it as is, no retry
                text = await call("solve_snapshot", max_iterations=max_it, max_control_iter=mci)

        # b. readings BEFORE any solve
        await call("get_results_summary_records")
        await call("get_voltage_mag_ln_nodes_records")

        # c. baseline solve and readings
        await solve()
        await readings(caps)

        # d. add the charger
        await call("is_element_in_model", element_class="load", element_name=charger)
        await call("add_element", element_class="load", element_name=charger,
                   properties={"bus1": f"{bus}.1.2.3", "phases": 3, "kV": kv_ll, "kW": kw,
                               "pf": 1.0, "model": 1, "conn": "wye", "status": "fixed"})

        # e. readings AFTER add_element, BEFORE solving (stale-state behaviour)
        await call("get_results_summary_records")
        await call("get_voltage_mag_ln_nodes_records")

        # f. confirm, solve, readings
        await call("is_element_in_model", element_class="load", element_name=charger)
        await call("get_element_data", element_class="load", element_name=charger)
        await solve()
        await readings(caps)

    print(f"\nwrote {len(index)} calls to {out_dir}")
    return out_dir


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--kw", type=float, default=KW, help="Charger kW (default 3000)")
    ap.add_argument("--out", type=Path, help="Output folder (default runs/tests/tool_dumps/<stamp>/)")
    ap.add_argument("--scrub", action="store_true", help="Replace the feeder folder with <FEEDER_DIR>")
    ap.add_argument("--feeder", type=Path, help="Master .dss file (default AGENT3_TEST_FEEDER)")
    ap.add_argument("--bus", default=BUS, help=f"Charger bus (default {BUS})")
    a = ap.parse_args()
    asyncio.run(main(a.kw, a.out, a.scrub, a.feeder, a.bus))
