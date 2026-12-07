"""Offline tests for agent1/rounding.py: code rounding of the numbers in the delivered answer's sentences.

    python -m pytest agent1/testing/test_rounding.py -q
"""

from __future__ import annotations

import asyncio

import pytest

from agent1.rounding import round_sentences, round_text
from agent4.models import CheckRequest
from agent4.runner import run_result_checker
from agent4.settings import load_settings as load_agent4_settings
from agent4.testing.standin import ScriptedReviewer
from agent5.models import InterpretationResult, InterpretRequest
from agent5.runner import run_interpreter
from agent5.settings import load_settings as load_agent5_settings
from agent5.testing.standin import ScriptedInterpreter
from agent5.testing.test_interpreter import valid_2400, valid_600
from fixtures import load_grid_result
from station import StationProfile

from agent1.testing.standins import PROFILES, rules_for


def request_for(case: str, tmp_path) -> InterpretRequest:
    gr, sp = load_grid_result(case), StationProfile(**PROFILES[case])
    cr = asyncio.run(run_result_checker(CheckRequest(run_id="r", grid_result=gr, station_profile=sp), runs_root=tmp_path,
                                        settings=load_agent4_settings(), llm=ScriptedReviewer()))
    return InterpretRequest(run_id="r", grid_result=gr, check_result=cr, station_profile=sp)


def answer(request: InterpretRequest, tmp_path, **changes) -> InterpretationResult:
    case = "ok_600" if request.grid_result.request.charger.kw == 600 else "ok_2400"
    base = (valid_600 if case == "ok_600" else valid_2400)(rules_for(case))
    r = asyncio.run(run_interpreter(request, runs_root=tmp_path, settings=load_agent5_settings(),
                                    llm=ScriptedInterpreter([{**base, **changes}])))
    assert r.status == "ok"
    return r


@pytest.fixture
def req600(tmp_path):
    return request_for("ok_600", tmp_path)


def test_long_pu_percent_kw_and_kvar_data_numbers_are_rounded(req600, tmp_path):
    gr = req600.grid_result
    v = gr.with_charger.v_min_pu
    loading = next(t.loading_pct for t in gr.with_charger.thermal_violations if t.element == "line.l115")
    dkw, dkvar = gr.comparison.delta_feeder_kw, gr.comparison.delta_feeder_kvar
    delta = gr.comparison.charger_bus_delta_v_pu["1"]
    r = answer(req600, tmp_path,
               summary=f"The minimum is {v} pu and line.l115 reaches {loading}% with the station.",
               relative_summary=f"Feeder load rose by {dkw} kW and {dkvar}kvar; phase 1 changed by {delta} pu.")
    out, changes = round_sentences(r, req600)
    assert out.summary == f"The minimum is {v:.4f} pu and line.l115 reaches {loading:.1f}% with the station."
    assert out.relative_summary == (f"Feeder load rose by {dkw:.1f} kW and {dkvar:.1f}kvar; "
                                    f"phase 1 changed by {delta:.4f} pu.")
    assert f"{delta:.4f}".startswith("-")                                     # the sign stays as written
    assert ("summary", f"{v} pu", f"{v:.4f} pu") in changes and len(changes) == 5
    assert r.summary.startswith(f"The minimum is {v} pu")                     # the input is not changed


def test_invented_short_and_unitless_numbers_are_left_alone(req600, tmp_path):
    v = req600.grid_result.with_charger.v_min_pu
    text = (f"An invented 0.123456789 pu and 12.3456789% stay; 0.95 pu and 1.0 pu aren't padded; a bare {v} "
            "without a unit stays.")
    r = answer(req600, tmp_path, summary=text)
    out, changes = round_sentences(r, req600)
    assert out.summary == text and changes == [] and out is r


def test_identifiers_and_template_numbers_are_left_alone(req600, tmp_path):
    loading = next(t.loading_pct for t in req600.grid_result.with_charger.thermal_violations
                   if t.element == "line.l115")
    r = answer(req600, tmp_path, summary=f"Agent 4 and rule V-A1: line.l115 at {loading}%, ev_bldg_60.1 and reg4a; "
                                         "the transformer impedance is 5.75%.")
    out, _ = round_sentences(r, req600)
    assert out.summary == (f"Agent 4 and rule V-A1: line.l115 at {loading:.1f}%, ev_bldg_60.1 and reg4a; "
                           "the transformer impedance is 5.75%.")
    r_tx = next(s.text for s in out.required_statements if s.statement_id == "R-TX")
    assert "5.75% impedance" in r_tx                                           # code's template keeps its spec value


def test_a_data_number_inside_an_identifier_is_not_rounded():
    """The identifier check runs before the rounding: a node name that reads as a long number keeps its digits."""
    assert round_text("node 12.345678 kW", {12.345678}, set()) == ("node 12.3 kW", [("12.345678 kW", "12.3 kW")])
    assert round_text("node 12.345678 kW", {12.345678}, {"12.345678"}) == ("node 12.345678 kW", [])


def _deltas(req: InterpretRequest) -> list[float]:
    return [req.grid_result.comparison.charger_bus_delta_v_pu[k] for k in ("1", "2", "3")]


def test_a_list_ending_in_a_unit_is_rounded(req600, tmp_path):
    d1, d2, d3 = (-d for d in _deltas(req600))                                # magnitudes: "fell by"
    r = answer(req600, tmp_path, relative_summary=f"The chosen bus fell by {d1}, {d2} and {d3} pu.")
    out, changes = round_sentences(r, req600)
    assert out.relative_summary == f"The chosen bus fell by {d1:.4f}, {d2:.4f} and {d3:.4f} pu."
    assert changes == [("relative_summary", f"{d1}, {d2} and {d3} pu", f"{d1:.4f}, {d2:.4f} and {d3:.4f} pu")]


def test_a_range_and_an_or_list_ending_in_a_unit_are_rounded(req600, tmp_path):
    drop = req600.grid_result.comparison.largest_voltage_drop
    b, w = drop.baseline_pu, drop.with_charger_pu
    d1, d2, d3 = _deltas(req600)
    r = answer(req600, tmp_path, summary=f"Node 63.1 went from {b} to {w} pu; the phases changed by {d1}, {d2} or {d3} pu.")
    out, _ = round_sentences(r, req600)
    assert out.summary == (f"Node 63.1 went from {b:.4f} to {w:.4f} pu; "
                           f"the phases changed by {d1:.4f}, {d2:.4f} or {d3:.4f} pu.")


def test_percent_is_treated_like_the_percent_sign(req600, tmp_path):
    row = next(t for t in req600.grid_result.comparison.violation_table if t.element == "line.l115")
    base, now = row.baseline_value, row.with_charger_value
    r = answer(req600, tmp_path, summary=f"line.l115 rose from {base} to {now} percent, and to {now}percent.")
    out, _ = round_sentences(r, req600)
    assert out.summary == f"line.l115 rose from {base:.1f} to {now:.1f} percent, and to {now:.1f}percent."


def test_in_a_list_an_invented_number_stays_and_the_others_are_rounded(req600, tmp_path):
    d1, _, d3 = (-d for d in _deltas(req600))
    r = answer(req600, tmp_path, relative_summary=f"It fell by {d1}, 0.123456789 and {d3} pu.")
    out, _ = round_sentences(r, req600)
    assert out.relative_summary == f"It fell by {d1:.4f}, 0.123456789 and {d3:.4f} pu."


def test_a_data_value_rounded_more_coarsely_is_left_alone(req600, tmp_path):
    """'about 179%' for 179.40...%: already shorter than code would round, so nothing changes."""
    text = "line.l115 reaches about 179% and node 63.1 is near 0.97 pu."
    r = answer(req600, tmp_path, summary=text)
    assert round_sentences(r, req600) == (r, [])


def test_values_and_the_limiting_factor_value_are_unchanged(tmp_path):
    req = request_for("ok_2400", tmp_path)
    r = answer(req, tmp_path)
    w = r.limiting_factor.value
    long_text = f"The building bus is at {w} pu."
    r = r.model_copy(update={
        "limiting_factor": r.limiting_factor.model_copy(update={"description": long_text}),
        "points": [p.model_copy(update={"text": long_text}) for p in r.points]})
    out, changes = round_sentences(r, req)
    assert out.limiting_factor.description == f"The building bus is at {w:.4f} pu." == out.points[0].text
    assert out.limiting_factor.value == w and [p.values for p in out.points] == [p.values for p in r.points]
    assert {c[0] for c in changes} == {"limiting_factor.description", "points[0].text"}


def test_a_failed_result_is_returned_unchanged(req600, tmp_path):
    failed = asyncio.run(run_interpreter(req600, runs_root=tmp_path, settings=load_agent5_settings(),
                                         llm=ScriptedInterpreter([RuntimeError("x")] * 3)))
    assert round_sentences(failed, req600) == (failed, [])
