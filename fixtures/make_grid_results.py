"""Regenerate the frozen GridResult fixtures (free: scripted stand-in, real PowerMCP, no LLM).

    python -m fixtures.make_grid_results

Needs FLOW_MCP_COMMAND / FLOW_MCP_ARGS and AGENT3_TEST_FEEDER in .env (station models go in the feeder's _derived folder). The runs themselves
go to a temporary folder; only the two result files are written, to fixtures/grid_results/.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from agent3.models import ChargerSpec, GridRequest, GridResult, Limits
from agent3.runner import run_grid_agent
from agent3.settings import Agent3Settings, load_settings
from agent3.testing.standin import ProcedureStandIn
from fixtures import GRID_CASES, GRID_DIR, grid_result_path


def request_for(case: str, settings: Agent3Settings) -> GridRequest:
    if not settings.test_feeder:
        raise SystemExit("Set AGENT3_TEST_FEEDER (the IEEE 123-bus master file).")
    station_type, ports, kw_per_port = GRID_CASES[case]
    return GridRequest(
        model_file=str(settings.test_feeder), bus="60",
        charger=ChargerSpec(kw=ports * kw_per_port, station_type=station_type, ports=ports, kw_per_port=kw_per_port),
        limits=Limits(v_min_pu=settings.v_min_pu, v_max_pu=settings.v_max_pu,
                      thermal_limit_pct=settings.thermal_limit_pct),
    )


def portable(result: GridResult) -> GridResult:
    """Store the model file and the station model by name only, so the fixture has no machine-specific path."""
    req = result.request.model_copy(update={"model_file": Path(result.request.model_file).name})
    rf = result.run_facts
    if rf.connection is not None and rf.connection.station_master:
        rf = rf.model_copy(update={"connection": rf.connection.model_copy(
            update={"station_master": Path(rf.connection.station_master).name})})
    return result.model_copy(update={"request": req, "run_facts": rf})


async def fresh_grid_result(case: str, settings: Agent3Settings, runs_root: Path) -> GridResult:
    run = await run_grid_agent(request_for(case, settings), settings,
                               llm=ProcedureStandIn(), runs_root=runs_root)
    if run.result.status != "ok":
        raise RuntimeError(f"{case}: stand-in run ended with {run.result.status}: {run.result.reason}")
    return portable(run.result)


def main() -> None:
    settings = load_settings()
    GRID_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for case in GRID_CASES:
            result = asyncio.run(fresh_grid_result(case, settings, Path(tmp)))
            GridResult.model_validate_json(result.model_dump_json())  # must load back
            grid_result_path(case).write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
            print(f"wrote {grid_result_path(case)}")


if __name__ == "__main__":
    main()
