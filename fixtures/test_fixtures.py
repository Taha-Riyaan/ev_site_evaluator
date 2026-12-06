"""Checks on the shared GridResult fixtures.

    python -m pytest fixtures -q
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agent3.settings import load_settings
from fixtures import GRID_CASES, case_kw, load_grid_result
from fixtures.make_grid_results import fresh_grid_result

S = load_settings()
needs_feeder = pytest.mark.skipif(not S.test_feeder or not Path(S.test_feeder).is_file(),
                                  reason="AGENT3_TEST_FEEDER not set")


@pytest.mark.parametrize("case", sorted(GRID_CASES))
def test_fixture_loads_as_a_valid_ok_result(case):
    gr = load_grid_result(case)
    assert gr.status == "ok" and gr.comparison is not None
    assert gr.request.bus == "60" and gr.request.charger.kw == case_kw(case)
    assert "/" not in gr.request.model_file and "\\" not in gr.request.model_file  # no machine-specific path
    master = gr.run_facts.connection.station_master
    assert "/" not in master and "\\" not in master


@needs_feeder
@pytest.mark.parametrize("case", sorted(GRID_CASES))
def test_fixture_matches_a_fresh_standin_run(case, tmp_path):
    """If this fails, Agent 3 or the feeder changed: regenerate with `python -m fixtures.make_grid_results`."""
    fresh = asyncio.run(fresh_grid_result(case, S, tmp_path))
    assert fresh == load_grid_result(case)
