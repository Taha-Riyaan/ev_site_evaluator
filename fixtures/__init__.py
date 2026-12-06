"""Shared test fixtures: frozen Agent 3 `GridResult`s used by the tests of Agents 4 and 5 and the Orchestrator.

    from fixtures import load_grid_result
    gr = load_grid_result("ok_600")      # or "ok_2400"

The files in grid_results/ were made by `python -m fixtures.make_grid_results`: Agent 3's runner
with the scripted stand-in (ProcedureStandIn) on the IEEE 123-bus feeder through the real
PowerMCP server, so the comparison is computed by Agent 3's own code. No LLM was involved.
`request.model_file` is stored as the file name only (no machine-specific path).

fixtures/test_fixtures.py checks that they still match a fresh stand-in run (needs AGENT3_TEST_FEEDER).
"""

from __future__ import annotations

from pathlib import Path

from agent3.models import GridResult

HERE = Path(__file__).resolve().parent
GRID_DIR = HERE / "grid_results"

# case -> (station type, ports, kW per port) at bus 60: DC fast cases of Agent 3's answer key. Since v0.4.0 each
# station connects through a new transformer; ok_2400 replaced ok_3000 (3,000 kW is above the largest 480 V
# pad-mount, 2,500 kVA, so it now stops before the study).
GRID_CASES: dict[str, tuple[str, int, float]] = {"ok_600": ("dc_fast", 4, 150.0), "ok_2400": ("dc_fast", 16, 150.0)}


def case_kw(case: str) -> float:
    _, ports, kw_per_port = GRID_CASES[case]
    return ports * kw_per_port


def grid_result_path(case: str) -> Path:
    return GRID_DIR / f"{case}.json"


def load_grid_result(case: str) -> GridResult:
    """A validated GridResult for one case. Each call returns a fresh object, so tests may change it."""
    return GridResult.model_validate_json(grid_result_path(case).read_text(encoding="utf-8"))
