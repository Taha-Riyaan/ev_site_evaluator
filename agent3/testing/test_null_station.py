"""The null-station test (v0.4.1, Option B): the station model's control-state lines reproduce the baseline.

Why it exists: from v0.4.1 the with-station solve starts from the baseline's settled regulator taps and capacitor
states, copied into the station model by code (`prepare_station_model`: the Redirect, one line per regulator and
per capacitor, then the station's elements). This test proves the copy is exact: re-solving the feeder from those
lines alone, or with the station's transformer and 0 kW loads added, lands on the baseline itself. So in a real
study any difference between the baseline and the with-station run comes from the station alone, not from the
state lines.

Two cases per feeder, both as modelled (no load level):
  (i)  the Redirect + the state lines only;
  (ii) the same + the station's transformer and its loads at 0 kW (the real station model's text, with kW 0).
Each must match the baseline on every regulator tap (at its tap winding), every capacitor state and every node
voltage (LN, pu).

The solver tolerance: every solve here, the baseline's included, runs with `Set Tolerance=1e-10` (written into the
test's own master files: PowerMCP's solve_snapshot has no tolerance argument). At OpenDSS's default tolerance the
8500-node feeder differs by up to 3.17e-4 pu between two such solves (probe 1, 2026-12-16): that gap comes from
where the solver stops iterating, not from the state lines. 1e-10 is ARBITRARY, chosen only to remove that
stopping-point gap inside this test; it is not a sourced value, and the study itself keeps OpenDSS's default.

The match margin for node voltages, VOLTAGE_MARGIN_PU = 1e-7 pu: a PLACEHOLDER, not a sourced value, set from
what this test measured (2026-12-16):
  - case (i): largest difference 2.2e-12 pu (123-bus) and 3.8e-11 pu (8500): the state lines reproduce the
    baseline to the solver's tolerance;
  - case (ii): 1.7e-8 pu (123-bus) and 3.2e-8 pu (8500). That gap is the station transformer itself: OpenDSS
    connects a tiny reactance to ground on every transformer winding (property ppm_antifloat, default 1 ppm, so a
    winding never floats; OpenDSS Transformer properties). A one-off probe with ppm_antifloat=0 on the station
    transformer brought case (ii) down to 1.3e-10 pu (123-bus) and 3.6e-11 pu (8500). So it is an effect of the
    station's elements, which a real study keeps, not of the state lines.
1e-7 is about 3 x the largest gap measured, and four orders of magnitude below a wrong state line (one regulator
tap step is 0.00625 pu), so a wrong copy can never pass. Taps and capacitor states are discrete and must match
exactly.

Free: the real PowerMCP server (no LLM). It writes its master files into each feeder's `_derived` folder
(<model stem>__nulltest_<case>.dss); the feeder's own files are never changed.
    python -m pytest agent3/testing/test_null_station.py -q -s
Needs AGENT3_TEST_FEEDER (IEEE 123-bus) and AGENT3_TEST_FEEDER_8500 (IEEE 8500-node Master.dss); a feeder whose
setting is missing is skipped.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from config import FILTER_SCRIPT
from agent3.connection import (
    Stop, load_line, plan_connection, relative_ref, state_lines, station_folder, station_master_text,
)
from agent3.extract import capacitor_names, ln_node_values, parse_states, regulator_windings, tap_at_winding, \
    transformer_table
from agent3.models import ChargerSpec, GridRequest
from agent3.runner import _content_text, baseline_controls
from agent3.settings import load_settings

S = load_settings()
TOLERANCE = "Set Tolerance=1e-10"   # arbitrary: see the module docstring
VOLTAGE_MARGIN_PU = 1e-7            # placeholder: see the module docstring

# feeder -> (its setting, the bus the station goes at: the study's usual DC fast case there, 4 x 150 kW)
FEEDERS = {"ieee123": (S.test_feeder, "60"), "ieee8500": (S.test_feeder_8500, "m1047325")}


def _feeder(name: str) -> tuple[Path, str]:
    path, bus = FEEDERS[name]
    if path is None or not Path(path).is_file():
        setting = "AGENT3_TEST_FEEDER" if name == "ieee123" else "AGENT3_TEST_FEEDER_8500"
        pytest.skip(f"{setting} not set (or not a file)")
    return Path(path), bus


async def _study(model: Path, bus: str) -> dict:
    """Solve the baseline at the test's tolerance, write cases (i) and (ii), solve each, and return every reading:
    {case: {"taps": {...}, "caps": {...}, "volts": {...}, "converged": bool}} plus the texts written."""
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_mcp_adapters.tools import load_mcp_tools

    command, args = S.mcp_command, list(S.mcp_args)
    if S.filter_server_stdout:
        command, args = sys.executable, [str(FILTER_SCRIPT), command, *args]
    client = MultiServerMCPClient({"opendss": {"transport": "stdio", "command": command, "args": args,
                                               "env": S.server_env()}})
    folder = station_folder(model, S.allowed_roots)
    out: dict = {}
    async with client.session("opendss") as session:
        tools = {t.name: t for t in await load_mcp_tools(session)}

        async def call(name: str, **kw):
            res = await tools[name].ainvoke({"name": name, "args": kw, "id": f"null_{name}", "type": "tool_call"})
            obj = json.loads(_content_text(getattr(res, "content", res)))
            assert obj.get("success") is not False, f"{name} {kw}: {obj}"
            return obj.get("payload")

        async def compile_and_solve(path: Path) -> bool:
            await call("compile_opendss_file", dss_file=str(path), force_recompile=True)
            s = await call("solve_snapshot", max_control_iter=S.max_control_iter)
            for max_it in (50, 100):   # SKILL.md's retry rule
                if s.get("converged"):
                    break
                s = await call("solve_snapshot", max_iterations=max_it, max_control_iter=S.max_control_iter)
            return bool(s.get("converged"))

        async def read(regs: dict[str, int], caps: list[str]) -> dict:
            table = transformer_table(await call("get_transformers_records"))
            return {"taps": {r.lower(): float(tap_at_winding(table[r.lower()], w)) for r, w in regs.items()},
                    "caps": {c.lower(): parse_states((await call("get_element_data", element_class="capacitor",
                                                                 element_name=c))["states"][0]) for c in caps},
                    "volts": ln_node_values(await call("get_voltage_mag_ln_nodes_records"))}

        # the plan for case (ii): the study's connection rule on the feeder as compiled
        await call("compile_opendss_file", dss_file=str(model), force_recompile=True)
        request = GridRequest(model_file=str(model), bus=bus, charger=ChargerSpec(
            kw=600.0, station_type="dc_fast", ports=4, kw_per_port=150.0))
        plan = plan_connection(request, await call("get_buses_records"), await call("get_transformers_records"),
                               (await call("get_loads_records") or {}).get("name") or [], S.service_max_kv_ll)
        assert not isinstance(plan, Stop), plan
        plan0 = plan.model_copy(update={"loads": [ld.model_copy(update={"kw": 0.0}) for ld in plan.loads]})

        # the baseline, at the test's tolerance
        ref = relative_ref(model, folder)
        base_master = folder / f"{model.stem}__nulltest_base.dss"
        base_master.write_text(f'Redirect "{ref}"\n{TOLERANCE}\n', encoding="utf-8")
        converged = await compile_and_solve(base_master)
        regcontrols, pd = await call("get_regcontrols_records"), await call("get_pd_elements_records")
        regs, caps = regulator_windings(regcontrols), capacitor_names(pd)
        cap_data = {c: await call("get_element_data", element_class="capacitor", element_name=c) for c in caps}
        controls = baseline_controls(regcontrols, pd, await call("get_transformers_records"), cap_data)
        out["baseline"] = {**await read(regs, caps), "converged": converged}

        # (i) the Redirect + the state lines; (ii) the real station model's text with 0 kW loads
        lines_i = [f'Redirect "{ref}"', TOLERANCE, *state_lines(controls)]
        text_ii = station_master_text(model, plan0, folder, controls).replace(
            f'Redirect "{ref}"\n', f'Redirect "{ref}"\n{TOLERANCE}\n', 1)
        assert all(load_line(ld) in text_ii for ld in plan0.loads) and "kW=0.0" in text_ii
        for case, text in (("states_only", "\n".join(lines_i) + "\n"), ("station_0kw", text_ii)):
            path = folder / f"{model.stem}__nulltest_{case}.dss"
            path.write_text(text, encoding="utf-8")
            converged = await compile_and_solve(path)
            out[case] = {**await read(regs, caps), "converged": converged}
        out["controls"] = controls
    return out


@pytest.fixture(scope="module", params=sorted(FEEDERS))
def study(request):
    model, bus = _feeder(request.param)
    return request.param, asyncio.run(_study(model, bus))


@pytest.mark.parametrize("case", ["states_only", "station_0kw"])
def test_the_state_lines_reproduce_the_baseline(study, case):
    feeder, r = study
    base, got = r["baseline"], r[case]
    assert base["converged"] and got["converged"]
    assert r["controls"].regulators or r["controls"].capacitors, "nothing to copy on this feeder"
    assert got["taps"] == base["taps"], f"{feeder} {case}: taps differ"
    assert got["caps"] == base["caps"], f"{feeder} {case}: capacitor states differ"
    missing = sorted(set(base["volts"]) - set(got["volts"]))
    assert not missing, f"{feeder} {case}: baseline nodes missing: {missing[:5]}"
    diffs = {n: abs(got["volts"][n] - v) for n, v in base["volts"].items()}
    worst = max(diffs, key=diffs.get)
    print(f"\n{feeder} {case}: {len(diffs)} nodes, largest |dV| {diffs[worst]:.3e} pu at {worst}; "
          f"{len(base['taps'])} taps, {len(base['caps'])} capacitors equal")
    assert diffs[worst] <= VOLTAGE_MARGIN_PU, f"{feeder} {case}: {worst} differs by {diffs[worst]!r} pu"
