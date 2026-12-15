"""Offline tests for Agent 4 (Result Checker) and the shared StationProfile. No API key, no LLM, no grid.

    python -m pytest agent4/testing -q

Fixtures: the frozen ok_600 / ok_2400 GridResults in fixtures/grid_results/ (Agent 3's runner
with its scripted stand-in on the IEEE 123-bus feeder). Broken copies are made with model_copy,
which skips validation: Agent 3's validators would reject most of them (e.g. an 'ok' result
without a snapshot), so the checks are tested on these constructed objects directly.
"""

from __future__ import annotations

import asyncio
import json
import math

import pytest
from pydantic import ValidationError

from agent3.models import ChargerSpec, GridRequest, GridResult, RunFacts, VoltageViolation
from agent4 import checks as K
from agent4.models import CheckRequest, CheckResult, LLMReviewSubmission
from agent4.review import review_input
from agent4.runner import decide, run_result_checker
from agent4.settings import Agent4Settings, load_settings
from agent4.testing.standin import ScriptedReviewer
from fixtures import load_grid_result
from station import StationProfile

S = load_settings()
CASES = ("ok_600", "ok_2400")
PROFILES = {"ok_600": dict(station_type="dc_fast", ports=4, kw_per_port=150.0),
            "ok_2400": dict(station_type="dc_fast", ports=16, kw_per_port=150.0)}


@pytest.fixture(params=CASES)
def case(request):
    return request.param


def gr_of(case: str) -> GridResult:
    return load_grid_result(case)


def with_snap(gr: GridResult, name: str, **update) -> GridResult:
    """A copy of gr with fields of one snapshot replaced (no validation)."""
    return gr.model_copy(update={name: getattr(gr, name).model_copy(update=update)})


def with_comparison(gr: GridResult, **update) -> GridResult:
    return gr.model_copy(update={"comparison": gr.comparison.model_copy(update=update)})


def check_request(gr: GridResult, case: str = "ok_600") -> CheckRequest:
    return CheckRequest(run_id="20261109T000000Z_test01", grid_result=gr,
                        station_profile=StationProfile(**PROFILES[case]))


def run(gr: GridResult, tmp_path, llm=None, case="ok_600", **kw) -> CheckResult:
    return asyncio.run(run_result_checker(check_request(gr, case), runs_root=tmp_path, settings=S,
                                          llm=llm or ScriptedReviewer(), **kw))


# ---------------------------------------------------------------- the real fixtures (contract §10)


def test_checks_on_ok_600():
    """600 kW DC fast behind a new 750 kVA transformer: the lowest voltage is the new building bus's node 1."""
    items = {c.check_id: c for c in K.run_code_checks(gr_of("ok_600"), S)}
    assert {k: c.outcome for k, c in items.items()} == {"C01": "pass", "C02": "pass", "C04": "pass", "C09": "pass",
                                                       "C10": "skipped"}
    assert items["C04"].values["with_charger.v_min_pu"] == 0.9678007627272887  # exact, unrounded
    assert items["C04"].values["with_charger.building_bus_v_pu.ev_bldg_60.1"] == 0.9678007627272887
    assert not any(k.startswith("baseline.building_bus") for k in items["C04"].values)  # new bus: none in the baseline
    assert items["C10"].values == {"tap_changes": 3, "capacitor_changes": 0}
    assert "3 regulator tap change(s)" in items["C10"].detail


def test_checks_on_ok_2400():
    items = {c.check_id: c for c in K.run_code_checks(gr_of("ok_2400"), S)}
    assert {k: c.outcome for k, c in items.items()} == {"C01": "pass", "C02": "pass", "C04": "pass", "C09": "pass",
                                                       "C10": "skipped"}
    assert items["C04"].values["with_charger.v_min_pu"] == 0.9491399551275245  # >= 0.8
    assert items["C09"].values["with_charger.undervoltages_listed"] == 1
    assert items["C10"].values == {"tap_changes": 5, "capacitor_changes": 0}
    assert "5 regulator tap change(s)" in items["C10"].detail


def test_every_item_has_a_detail_and_its_values(case):
    for item in K.run_code_checks(gr_of(case), S):
        assert item.detail and "\n" not in item.detail
        if item.check_id in ("C04", "C09", "C10"):
            assert item.values


# ---------------------------------------------------------------- C01 / C02


@pytest.mark.parametrize("name,fn", [("baseline", K.c01_baseline_exists), ("with_charger", K.c02_with_charger_exists)])
def test_missing_snapshot_fails(case, name, fn):
    gr = gr_of(case)
    assert fn(gr).outcome == "pass"
    broken = gr.model_copy(update={name: None})
    assert fn(broken).outcome == "fail" and "missing" in fn(broken).detail


# ---------------------------------------------------------------- C04


def c04(gr):
    return K.c04_voltages_possible(gr, S.sanity_v_min_pu, S.sanity_v_max_pu)


@pytest.mark.parametrize("field,value", [("v_min_pu", float("nan")), ("v_max_pu", float("inf"))])
def test_c04_non_finite_fails(case, field, value):
    item = c04(with_snap(gr_of(case), "with_charger", **{field: value}))
    assert item.outcome == "fail" and f"with_charger.{field}" in item.detail


def test_c04_non_finite_charger_bus_node_fails(case):
    gr = gr_of(case)
    item = c04(with_snap(gr, "baseline", charger_bus_v_pu={**gr.baseline.charger_bus_v_pu, "2": float("nan")}))
    assert item.outcome == "fail" and "baseline.charger_bus_v_pu.60.2" in item.detail


@pytest.mark.parametrize("value", [0.0, -0.5])
def test_c04_zero_or_negative_fails(case, value):
    gr = gr_of(case)
    item = c04(with_snap(gr, "with_charger", charger_bus_v_pu={**gr.with_charger.charger_bus_v_pu, "1": value}))
    assert item.outcome == "fail" and "with_charger.charger_bus_v_pu.60.1" in item.detail


def test_c04_outside_sanity_range_warns(case):
    item = c04(with_snap(gr_of(case), "with_charger", v_min_pu=0.79))
    assert item.outcome == "warn" and "with_charger.v_min_pu = 0.79" in item.detail
    assert "physical plausibility range, placeholder, no source" in item.detail and "Range B" not in item.detail
    item = c04(with_snap(gr_of(case), "baseline", v_max_pu=1.21))
    assert item.outcome == "warn"


def test_c04_default_range_is_0_8_to_1_2():
    assert (S.sanity_v_min_pu, S.sanity_v_max_pu) == (0.8, 1.2)
    assert (Agent4Settings.model_fields["sanity_v_min_pu"].default,
            Agent4Settings.model_fields["sanity_v_max_pu"].default) == (0.8, 1.2)


@pytest.mark.parametrize("field,value", [("v_min_pu", 0.91), ("v_max_pu", 1.06), ("v_min_pu", 0.8), ("v_max_pu", 1.2)])
def test_c04_values_that_were_warnings_under_the_old_range_now_pass(case, field, value):
    """0.91 and 1.06 pu were outside the old ANSI Range B range; 0.8 and 1.2 are the new inclusive bounds."""
    assert c04(with_snap(gr_of(case), "with_charger", **{field: value})).outcome == "pass"


def test_c04_sanity_bounds_are_inclusive():
    item = c04(with_snap(gr_of("ok_600"), "with_charger", v_min_pu=S.sanity_v_min_pu))
    assert item.outcome == "pass"


def test_c04_fail_wins_over_warn():
    item = c04(with_snap(gr_of("ok_600"), "with_charger", v_min_pu=0.5, v_max_pu=float("nan")))
    assert item.outcome == "fail"


# ---------------------------------------------------------------- C09


def test_c09_max_over_limit_with_no_overvoltage_listed_fails():
    item = K.c09_limits_match_lists(with_snap(gr_of("ok_600"), "with_charger", v_max_pu=1.06))
    assert item.outcome == "fail" and "with_charger max V 1.06 > 1.05 but no overvoltage listed" in item.detail


def test_c09_undervoltage_listed_with_min_within_limit_fails():
    item = K.c09_limits_match_lists(with_snap(gr_of("ok_2400"), "with_charger", v_min_pu=0.95))
    assert item.outcome == "fail" and "lists 1 undervoltage(s) but min V 0.95 >= 0.95" in item.detail


def test_c09_min_under_limit_with_no_undervoltage_listed_fails():
    item = K.c09_limits_match_lists(with_snap(gr_of("ok_600"), "baseline", v_min_pu=0.94))
    assert item.outcome == "fail" and "baseline min V 0.94 < 0.95" in item.detail


def test_c09_value_exactly_at_a_limit_is_not_a_violation():
    gr = with_snap(gr_of("ok_600"), "with_charger", v_max_pu=1.05, v_min_pu=0.95)
    assert K.c09_limits_match_lists(gr).outcome == "pass"


def _only_not_assessed(gr: GridResult, name: str = "with_charger") -> GridResult:
    """Move every listed violation of one snapshot to voltage_not_assessed (as if all were at a >= 100 kV bus)."""
    s = getattr(gr, name)
    moved = [v.model_copy(update={"level": "not_assessed"}) for v in s.voltage_violations]
    return with_snap(gr, name, voltage_violations=[], voltage_not_assessed=moved)


def test_c09_counts_not_assessed_violations_as_listed():
    """The feeder's min/max cover every node. A min under the limit explained only by a not-assessed node is fine."""
    gr = _only_not_assessed(gr_of("ok_2400"))
    assert gr.with_charger.voltage_violations == [] and len(gr.with_charger.voltage_not_assessed) == 1
    assert gr.with_charger.v_min_pu < gr.request.limits.v_min_pu
    item = K.c09_limits_match_lists(gr)
    assert item.outcome == "pass" and "(1 at not-assessed levels)" in item.detail
    assert item.values["with_charger.undervoltages_listed"] == 1
    # without the not-assessed list the same snapshot would be a false C09 failure
    assert K.c09_limits_match_lists(gr.model_copy(update={"with_charger": gr.with_charger.model_copy(
        update={"voltage_not_assessed": []})})).outcome == "fail"


def test_c09_counts_not_assessed_undervoltages_too():
    gr = gr_of("ok_600")
    under = VoltageViolation(node="9.1", kind="undervoltage", value_pu=0.9, level="not_assessed")
    only = with_snap(gr, "with_charger", v_min_pu=0.9, voltage_violations=[], voltage_not_assessed=[under])
    assert K.c09_limits_match_lists(only).outcome == "pass"
    nothing = with_snap(gr, "with_charger", v_min_pu=0.9, voltage_violations=[], voltage_not_assessed=[])
    assert K.c09_limits_match_lists(nothing).outcome == "fail"


def test_c09_not_assessed_violation_with_min_max_within_limits_fails():
    gr = gr_of("ok_600")
    over = VoltageViolation(node="9.1", kind="overvoltage", value_pu=1.2, level="not_assessed")
    item = K.c09_limits_match_lists(with_snap(gr, "with_charger", voltage_not_assessed=[over]))
    assert item.outcome == "fail" and "lists 1 overvoltage(s) but max V" in item.detail


def test_c09_uses_the_request_limits():
    gr = gr_of("ok_600")
    tight = gr.request.model_copy(update={"limits": gr.request.limits.model_copy(update={"v_max_pu": 1.04})})
    item = K.c09_limits_match_lists(gr.model_copy(update={"request": tight}))
    assert item.outcome == "fail" and item.values["v_max"] == 1.04


# ---------------------------------------------------------------- C10


def no_controls(gr: GridResult, **update) -> GridResult:
    """The fixture's comparison with no tap or capacitor change (both fixtures move regulator taps), plus `update`."""
    return with_comparison(gr, **{"tap_changes": {}, "capacitor_changes": {}, **update})


def test_c10_rise_without_tap_changes_warns():
    gr = no_controls(gr_of("ok_600"), charger_bus_delta_v_pu={"1": 0.002, "2": -0.006, "3": -0.006})
    item = K.c10_charger_bus_no_rise(gr, S.v_rise_tolerance_pu)
    assert item.outcome == "warn" and "60.1 +0.002" in item.detail


def test_c10_covers_the_building_bus_when_it_existed_before():
    """An existing building bus (direct or existing-transformer connection) has baseline voltages: a rise there warns."""
    gr = no_controls(gr_of("ok_600"), building_bus_delta_v_pu={"1": 0.003, "2": -0.01, "3": -0.01})
    item = K.c10_charger_bus_no_rise(gr, S.v_rise_tolerance_pu)
    assert item.outcome == "warn" and "ev_bldg_60.1 +0.003" in item.detail
    assert item.values["delta_v_pu.ev_bldg_60.2"] == -0.01 and "delta_v_pu.60.1" in item.values


def test_c10_passes_on_the_fixture_without_controls():
    gr = no_controls(gr_of("ok_600"))
    deltas = gr.comparison.charger_bus_delta_v_pu  # all three fell (about -0.0093, -0.0064, -0.0066)
    item = K.c10_charger_bus_no_rise(gr, S.v_rise_tolerance_pu)
    assert item.outcome == "pass" and all(d < 0 for d in deltas.values())
    assert item.values == {**{f"delta_v_pu.60.{n}": d for n, d in deltas.items()}, "v_rise_tolerance_pu": 0.001}


def test_c10_same_rise_with_tap_changes_is_skipped():
    taps = gr_of("ok_2400").comparison.tap_changes
    gr = with_comparison(gr_of("ok_600"), charger_bus_delta_v_pu={"1": 0.002, "2": -0.006, "3": -0.006},
                         tap_changes=taps)
    item = K.c10_charger_bus_no_rise(gr, S.v_rise_tolerance_pu)
    assert item.outcome == "skipped" and "regulator tap change" in item.detail


def test_c10_capacitor_change_also_skips():
    gr = no_controls(gr_of("ok_600"), charger_bus_delta_v_pu={"1": 0.002}, capacitor_changes={"c83": "[1] -> [0]"})
    assert K.c10_charger_bus_no_rise(gr, S.v_rise_tolerance_pu).outcome == "skipped"


def test_c10_rise_exactly_at_the_tolerance_passes():
    gr = no_controls(gr_of("ok_600"), charger_bus_delta_v_pu={"1": 0.001, "2": 0.0, "3": -0.006})
    assert K.c10_charger_bus_no_rise(gr, 0.001).outcome == "pass"


# ---------------------------------------------------------------- Layer 2 and the outcome (runner)


def test_all_plausible_proceeds(case, tmp_path):
    r = run(gr_of(case), tmp_path, case=case)
    assert r.outcome == "proceed" and not r.needs_review and r.warnings == [] and r.block is None
    assert r.llm_review.llm_model == "scripted-reviewer"
    assert [a.question_id for a in r.llm_review.answers] == ["Q1", "Q2", "Q3"]


def test_one_unsure_proceeds_with_warnings(tmp_path):
    r = run(gr_of("ok_600"), tmp_path, ScriptedReviewer(ratings={"Q2": "unsure"}))
    assert r.outcome == "proceed_with_warnings" and not r.needs_review
    assert [(w.source, w.check_id) for w in r.warnings] == [("llm", "Q2")]


def test_one_implausible_sets_needs_review(tmp_path):
    r = run(gr_of("ok_600"), tmp_path, ScriptedReviewer(ratings={"Q1": "implausible"}))
    assert r.outcome == "proceed_with_warnings" and r.needs_review
    assert [(w.source, w.check_id) for w in r.warnings] == [("llm", "Q1")]


def test_overall_implausible_sets_needs_review(tmp_path):
    r = run(gr_of("ok_600"), tmp_path, ScriptedReviewer(ratings={"overall": "implausible"}))
    assert r.outcome == "proceed_with_warnings" and r.needs_review
    assert r.warnings[0].check_id == "overall"


def test_llm_call_fails_gives_llm_unavailable(tmp_path):
    r = run(gr_of("ok_600"), tmp_path, ScriptedReviewer(error=RuntimeError("rate limit exceeded")))
    assert r.llm_review is None and r.outcome == "proceed_with_warnings" and not r.needs_review
    assert [(w.source, w.check_id) for w in r.warnings] == [("llm", "llm_unavailable")]
    assert "rate limit exceeded" in r.warnings[0].message


def test_reply_that_does_not_fit_the_schema_counts_as_unavailable(tmp_path):
    bad = {"answers": [{"question_id": "Q1", "rating": "plausible", "reason": "x"}],
           "overall": {"rating": "plausible", "reason": "x"}}  # Q2 and Q3 missing
    r = run(gr_of("ok_600"), tmp_path, ScriptedReviewer(reply=bad))
    assert r.llm_review is None and r.warnings[0].check_id == "llm_unavailable" and "Q1, Q2 and Q3" in r.warnings[0].message


def test_layer1_fail_blocks_even_when_the_llm_says_plausible(tmp_path):
    broken = with_snap(gr_of("ok_600"), "with_charger", v_max_pu=1.06)
    r = run(broken, tmp_path)
    assert r.outcome == "blocked" and r.llm_review is not None and r.llm_review.overall.rating == "plausible"
    assert r.block.failed_checks == ["C09"] and r.block.suggested_next == "rerun_grid_agent"
    assert "1.06 > 1.05" in r.block.reason


def test_code_warn_proceeds_with_a_code_warning(tmp_path):
    gr = no_controls(gr_of("ok_600"), charger_bus_delta_v_pu={"1": 0.002, "2": -0.006, "3": -0.006})
    r = run(gr, tmp_path)
    assert r.outcome == "proceed_with_warnings"
    assert [(w.source, w.check_id) for w in r.warnings] == [("code", "C10")]


def test_decide_is_pure_and_matches_the_runner(tmp_path):
    gr = gr_of("ok_600")
    r = run(gr, tmp_path)
    assert decide(r.code_checks, r.llm_review, None, r.settings_used) == r


def test_settings_used_and_version(tmp_path):
    r = run(gr_of("ok_600"), tmp_path)
    assert r.checker_version == "0.3.0"
    assert r.settings_used.model_dump() == {"llm_model": S.llm_model, "sanity_v_min_pu": 0.8,
                                            "sanity_v_max_pu": 1.2, "v_rise_tolerance_pu": 0.001}


# ---------------------------------------------------------------- what the LLM gets


def test_llm_input_is_exactly_the_contract_list(tmp_path):
    llm = ScriptedReviewer()
    run(gr_of("ok_600"), tmp_path, llm)
    assert llm.schema is LLMReviewSubmission
    sent = json.loads(llm.messages[1].content.split("\n\n", 1)[1])
    assert set(sent) == {"station_profile", "charger_kw", "connection", "baseline", "with_charger", "comparison",
                         "caveats", "code_checks"}
    assert sent["charger_kw"] == 600.0 and sent["station_profile"]["total_kw"] == 600.0
    assert sent["connection"]["action"] == "new_transformer" and sent["connection"]["transformers"][0]["kva"] == 750.0
    assert "station_master" not in sent["connection"]   # a machine path the reviewer doesn't need
    assert "run_facts" not in json.dumps(sent) and "transcript" not in json.dumps(sent)
    assert "No verdict on the site" in llm.messages[0].content


def test_a_sequence_step_sends_the_earlier_stations_without_file_paths(tmp_path):
    """Checker 0.3.0: a step of a sequence adds the earlier stations' connection plans (no station_master); the
    baseline already includes them. The code checks are unchanged."""
    from agent3.models import PriorStation
    gr = gr_of("ok_600")
    prior = PriorStation(bus="67", charger=gr.request.charger, connection=gr.run_facts.connection)
    gr2 = gr.model_copy(update={"request": gr.request.model_copy(update={"prior_stations": [prior]})})
    llm = ScriptedReviewer()
    r = run(gr2, tmp_path, llm)
    sent = json.loads(llm.messages[1].content.split("\n\n", 1)[1])
    assert set(sent) == {"station_profile", "charger_kw", "connection", "baseline", "with_charger", "comparison",
                         "caveats", "code_checks", "prior_stations"}
    assert sent["prior_stations"][0]["chosen_bus"] == "60" and "station_master" not in sent["prior_stations"][0]
    assert "IEEE123Master" not in json.dumps(sent["prior_stations"])
    assert "The baseline already includes them" in llm.messages[0].content
    assert r.code_checks == run(gr, tmp_path / "one").code_checks                # the same code checks


def test_run_dir_is_the_exact_folder(tmp_path):
    target = tmp_path / "runs" / "x" / "step_02" / "agent4"
    asyncio.run(run_result_checker(check_request(gr_of("ok_600")), runs_root=tmp_path / "elsewhere", settings=S,
                                   llm=ScriptedReviewer(), run_dir=target))
    assert (target / "transcript.jsonl").is_file() and not (tmp_path / "elsewhere").exists()


def test_review_input_keeps_full_precision():
    data = review_input(check_request(gr_of("ok_2400"), "ok_2400"), [])
    assert data["with_charger"]["v_min_pu"] == 0.9491399551275245


# ---------------------------------------------------------------- the entry point and the transcript


def test_non_ok_grid_result_raises(tmp_path):
    failed = GridResult(status="bus_not_found", failed_stage="bus_check", reason="bus '999' not found",
                        run_facts=RunFacts(procedure_version="0.2.0"),
                        request=GridRequest(model_file="IEEE123Master.dss", bus="999", charger=ChargerSpec(kw=600)),
                        tool_calls_used=3, submission_attempts=1, llm_model="scripted-standin")
    with pytest.raises(ValueError, match="bus_not_found"):
        run(failed, tmp_path)


def test_transcript_is_written_to_the_run_folder(tmp_path):
    run(gr_of("ok_600"), tmp_path)
    path = tmp_path / "20261109T000000Z_test01" / "agent4" / "transcript.jsonl"
    kinds = [json.loads(line)["kind"] for line in path.read_text(encoding="utf-8").splitlines()]
    assert kinds == ["request", "code_checks", "llm_prompt", "llm_reply", "result"]


def test_rerun_writes_to_attempt_folder(tmp_path):
    run(gr_of("ok_600"), tmp_path)
    run(gr_of("ok_600"), tmp_path, ScriptedReviewer(error=RuntimeError("down")), attempt=2)
    base = tmp_path / "20261109T000000Z_test01" / "agent4"
    first = base / "transcript.jsonl"
    second = base / "attempt_2" / "transcript.jsonl"
    assert len(first.read_text(encoding="utf-8").splitlines()) == 5  # untouched
    assert "llm_error" in second.read_text(encoding="utf-8")


def test_default_runs_root_is_the_settings_runs_dir(tmp_path):
    s = S.model_copy(update={"runs_dir": tmp_path})
    asyncio.run(run_result_checker(check_request(gr_of("ok_600")), settings=s, llm=ScriptedReviewer()))
    assert (tmp_path / "20261109T000000Z_test01" / "agent4" / "transcript.jsonl").is_file()


# ---------------------------------------------------------------- models


def test_check_result_json_round_trip(case, tmp_path):
    r = run(gr_of(case), tmp_path, ScriptedReviewer(ratings={"Q2": "unsure"}), case=case)
    assert CheckResult.model_validate(r.model_dump(mode="json")) == r
    assert CheckResult.model_validate_json(r.model_dump_json()) == r


def test_nan_grid_result_cannot_reach_agent4():
    """CheckRequest re-runs Agent 3's validators on the GridResult: V2 rejects a NaN min/max."""
    with pytest.raises(ValidationError, match="V2"):
        check_request(with_snap(gr_of("ok_600"), "with_charger", v_max_pu=float("nan")))


def test_blocked_check_result_round_trips_with_nan(tmp_path):
    broken = with_snap(gr_of("ok_600"), "with_charger", v_max_pu=float("nan"))
    req = CheckRequest.model_construct(run_id="20261109T000000Z_test01", grid_result=broken,
                                       station_profile=StationProfile(**PROFILES["ok_600"]))  # skip validation
    r = asyncio.run(run_result_checker(req, runs_root=tmp_path, settings=S, llm=ScriptedReviewer()))
    assert r.outcome == "blocked" and r.block.failed_checks == ["C04"]
    back = CheckResult.model_validate_json(r.model_dump_json())
    assert math.isnan(back.code_checks[2].values["with_charger.v_max_pu"])


def test_check_result_block_only_when_blocked(tmp_path):
    r = run(gr_of("ok_600"), tmp_path)
    with pytest.raises(ValidationError, match="block must be present"):
        CheckResult.model_validate({**r.model_dump(), "outcome": "blocked"})


def test_llm_review_needs_each_question_once():
    a = {"rating": "plausible", "reason": "x"}
    with pytest.raises(ValidationError, match="exactly once"):
        LLMReviewSubmission(answers=[{"question_id": "Q1", **a}, {"question_id": "Q1", **a},
                                     {"question_id": "Q3", **a}], overall=a)


def test_settings_override_and_defaults(monkeypatch):
    monkeypatch.setenv("AGENT4_LLM_MODEL", "openai:some-model")
    monkeypatch.setenv("AGENT4_SANITY_V_MIN_PU", "0.9")
    s = load_settings()
    assert s.llm_model == "openai:some-model" and s.sanity_v_min_pu == 0.9
    monkeypatch.delenv("AGENT4_LLM_MODEL")
    monkeypatch.delenv("AGENT4_SANITY_V_MIN_PU")
    s = load_settings()
    assert s.llm_model != "openai:some-model"  # back to FLOW_LLM_MODEL
    assert s.sanity_v_min_pu == 0.8 and s.sanity_v_max_pu == 1.2 and s.v_rise_tolerance_pu == 0.001


# ---------------------------------------------------------------- StationProfile


@pytest.mark.parametrize("station_type,phases", [("dc_fast", 3), ("level2_commercial", 3)])
def test_station_profile_derives_total_and_phases(station_type, phases):
    p = StationProfile(station_type=station_type, ports=4, kw_per_port=150, simultaneity=0.5)
    assert p.total_kw == 4 * 150 * 0.5 and p.phases == phases


def test_station_profile_json_round_trip():
    p = StationProfile(station_type="dc_fast", ports=4, kw_per_port=150)
    assert p.simultaneity == 1.0 and p.total_kw == 600.0
    assert StationProfile.model_validate(p.model_dump(mode="json")) == p
    assert StationProfile.model_validate_json(p.model_dump_json()) == p


@pytest.mark.parametrize("bad", [dict(total_kw=500), dict(phases=1), dict(simultaneity=0), dict(simultaneity=1.2),
                                 dict(ports=0), dict(kw_per_port=0), dict(station_type="level3"), dict(extra=1),
                                 dict(station_type="level2_home")])  # removed 2026-11-30: now an unknown type
def test_station_profile_rejects(bad):
    with pytest.raises(ValidationError):
        StationProfile(**{"station_type": "dc_fast", "ports": 4, "kw_per_port": 150, **bad})


# ---------------------------------------------------------------- after the first live run: json_schema


def test_review_uses_native_json_schema_output(tmp_path):
    llm = ScriptedReviewer()
    run(gr_of("ok_600"), tmp_path, llm)
    assert llm.structured_kwargs == {"method": "json_schema"}


def test_review_schema_survives_the_anthropic_transform():
    """json_schema mode sends the schema through the SDK's transform: nothing in it may be lost."""
    from anthropic import transform_schema
    t = transform_schema(LLMReviewSubmission)
    assert set(t["properties"]) == {"answers", "overall"}
    qa = t["$defs"]["QuestionAnswer"]
    assert set(qa["properties"]) == {"question_id", "rating", "reason"}
    assert qa["properties"]["rating"]["enum"] == ["plausible", "unsure", "implausible"]
