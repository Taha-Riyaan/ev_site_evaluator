"""Single-station regression (stage 2 of several stations in sequence, 2026-12-15): a single-station run behaves
exactly as before stage 2. The golden file fixtures/regression/single_station.json was written by the pre-change code
(agent1/testing/single_station_regression.py); each part of a fresh snapshot must equal it. Scripted agents only: no
LLM, no grid, no cost.

    python -m pytest agent1/testing/test_single_station_regression.py -q
"""

from __future__ import annotations

import json

import pytest

from agent1.testing.single_station_regression import GOLDEN, snapshot


@pytest.fixture(scope="module")
def now_and_before():
    now = json.loads(json.dumps(snapshot(), sort_keys=True))
    before = json.loads(GOLDEN.read_text(encoding="utf-8"))
    return now, before


@pytest.mark.parametrize("part", ["rules", "checks", "review", "messages", "runs"])
def test_single_station_behaviour_is_unchanged(part, now_and_before):
    """rules: the rule evaluation (fired rules, allowed choices, required statements) and RelativeFacts; checks:
    Agent 5's check results and the numbers, names and elements they accept; review: Agent 6's checks and edited
    copies, and the code rounding; messages: what Agents 5 and 6 send their LLM (the prompt files' version line
    aside); runs: the Orchestrator's routes, notes and final outputs for scripted runs."""
    now, before = now_and_before
    assert set(now[part]) == set(before[part])
    for key in before[part]:
        assert now[part][key] == before[part][key], f"{part}/{key} changed"
