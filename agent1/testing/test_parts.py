"""Offline tests for the Orchestrator's plain-code parts (phase 3): intake, the routing table, limits,
history and cost, the final output, and the Agent 5 escalation pieces. No LLM, no grid, no LangGraph.

    python -m pytest agent1/testing -q
"""

from __future__ import annotations

import asyncio
import typing
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from agent1.escalation import failed_check_codes, guidance_for, rule_assignment
from agent1.final_output import NOTICE_TEXT, USER_MESSAGES, build_final_output, describe_failure, user_message
from agent1.history import run_cost, step_cost
from agent1.intake import grid_request, intake
from agent1.limits import count_move
from agent1.models import Counters, FinalOutput, HistoryEntry, Notice, RuleAssignment, StopReason
from agent1.routing import ROUTING_TABLE, lookup, route_text
from agent1.settings import load_settings
from agent4.models import CheckRequest
from agent4.runner import run_result_checker
from agent4.settings import load_settings as load_agent4_settings
from agent4.testing.standin import ScriptedReviewer
from agent5.checks import _walk_numbers, input_numbers
from agent5.models import InterpretRequest
from agent5.runner import run_interpreter
from agent5.settings import load_settings as load_agent5_settings
from agent5.testing.standin import ScriptedInterpreter
from agent5.testing.test_interpreter import valid_2400, valid_600
from config import ModelPrice
from fixtures import load_grid_result
from rubric import FiredRule, evaluate_rules
from station import StationProfile

FEEDER = "C:/feeders/123Bus/IEEE123Master.dss"
S = load_settings(default_model_file=FEEDER)
RUN_ID = "20261109T000000Z_test01"
PROFILE = {"station_type": "dc_fast", "ports": 4, "kw_per_port": 150}


# ---------------------------------------------------------------- intake


def test_intake_fills_the_default_feeder():
    r = intake({"bus": "60", "station_profile": PROFILE}, S)
    assert r.ok and r.request.model_file == S.default_model_file.as_posix() and r.stop_reason is None
    assert r.request.station_profile.total_kw == 600.0 and r.request.station_profile.phases == 3


def test_intake_keeps_a_given_model_file():
    r = intake({"bus": "60", "model_file": "C:/other.dss", "station_profile": PROFILE}, S)
    assert r.ok and r.request.model_file == "C:/other.dss"


def test_intake_strips_the_bus():
    r = intake({"bus": " 60 ", "station_profile": PROFILE}, S)
    assert r.ok and r.request.bus == "60"


def test_intake_accepts_json_text():
    r = intake('{"bus": "60", "station_profile": '
               '{"station_type": "level2_commercial", "ports": 10, "kw_per_port": 19.2, "simultaneity": 0.5}}', S)
    assert r.ok and r.request.station_profile.total_kw == 10 * 19.2 * 0.5 and r.request.station_profile.phases == 3


@pytest.mark.parametrize("form,expect", [
    ({"station_profile": PROFILE}, "bus: field required"),
    ({"bus": "  ", "station_profile": PROFILE}, "bus: string should have at least 1 character"),
    ({"bus": "60", "model_file": "", "station_profile": PROFILE}, "model_file: string should have at least 1"),
    ({"bus": "60"}, "station_profile"),
    ({"bus": "60", "station_profile": {**PROFILE, "ports": 0}}, "ports"),
    ({"bus": "60", "station_profile": {**PROFILE, "simultaneity": 1.5}}, "simultaneity"),
    ({"bus": "60", "station_profile": {**PROFILE, "total_kw": 999}}, "total_kw"),
    ({"bus": "60", "station_profile": PROFILE, "colour": "red"}, "colour"),
    ("not json", "json"),
])
def test_intake_rejects_invalid_forms(form, expect):
    r = intake(form, S)
    assert not r.ok and r.stop_reason == "invalid_input" and expect.lower() in r.detail.lower(), r.detail


def test_intake_without_any_feeder_is_invalid():
    r = intake({"bus": "60", "station_profile": PROFILE}, load_settings(default_model_file=None))
    assert r.stop_reason == "invalid_input" and "FLOW_DEFAULT_MODEL_FILE" in r.detail


def test_intake_rejects_level2_home_as_an_unknown_type():
    """level2_home was removed (2026-11-30): it is now an unknown station type, rejected before any agent."""
    r = intake({"bus": "60", "station_profile": {"station_type": "level2_home", "ports": 1, "kw_per_port": 7.2}}, S)
    assert r.stop_reason == "invalid_input" and "station_type" in r.detail


@pytest.mark.parametrize("kw_per_port,warned", [(16.63, False), (16.64, False), (16.65, True), (19.2, True)])
def test_level2_power_warning(kw_per_port, warned):
    """80 A x 208 V = 16.64 kW per port: above it, a notice; the run continues."""
    r = intake({"bus": "60", "station_profile": {"station_type": "level2_commercial", "ports": 4,
                                                 "kw_per_port": kw_per_port}}, S)
    assert r.ok and r.notices == (["level2_power_above_208v"] if warned else [])


def test_no_level2_power_warning_for_dc_fast():
    r = intake({"bus": "60", "station_profile": {"station_type": "dc_fast", "ports": 4, "kw_per_port": 150}}, S)
    assert r.ok and r.notices == []


def test_level2_warning_constant_and_text():
    from agent1.final_output import NOTICE_TEXT
    from agent1.intake import LEVEL2_MAX_KW_PER_PORT_208V
    assert LEVEL2_MAX_KW_PER_PORT_208V == 16.64
    assert "above what Level 2 can deliver at 208 V (80 A x 208 V = 16.64 kW)" in NOTICE_TEXT["level2_power_above_208v"]


def test_request_for_agent3():
    r = intake({"bus": "60", "station_profile": PROFILE}, S)
    g = grid_request(r.request, r.request.station_profile, S)
    assert g.bus == "60" and g.model_file == S.default_model_file.as_posix() and g.charger.kw == 600.0
    assert g.charger.power_factor == 1.0 and g.charger.phases == 3
    assert (g.charger.station_type, g.charger.ports, g.charger.kw_per_port, g.charger.simultaneity) == \
        ("dc_fast", 4, 150.0, 1.0)


def test_request_for_agent3_carries_the_level2_station():
    form = {"bus": "60", "station_profile": {"station_type": "level2_commercial", "ports": 5, "kw_per_port": 7,
                                             "simultaneity": 0.8}}
    r = intake(form, S)
    g = grid_request(r.request, r.request.station_profile, S)
    assert (g.charger.station_type, g.charger.ports, g.charger.kw_per_port, g.charger.simultaneity) == \
        ("level2_commercial", 5, 7.0, 0.8)
    assert g.charger.kw == 5 * 7 * 0.8
    assert (g.limits.v_min_pu, g.limits.v_max_pu, g.limits.thermal_limit_pct) == (S.v_min_pu, S.v_max_pu,
                                                                                   S.thermal_limit_pct)


# ---------------------------------------------------------------- the routing table (every row of §2.4)


LLM_FAIL = dict(llm_call_failed=True)
ROWS = [
    # (agent, outcome, kwargs, rule_id, action, target, stop_reason)
    ("orchestrator", "ok", {}, "R-INTAKE-OK", "next_agent", "agent3", None),
    ("orchestrator", "invalid_input", {}, "R-INTAKE-INVALID", "stop", None, "invalid_input"),
    # several stations in sequence: the intake goes to the up-front check; Agent 4's proceed ends the step
    ("orchestrator", "ok", dict(sequence=True), "R-INTAKE-SEQUENCE", "next_agent", "sequence_check", None),
    ("orchestrator", "ok", dict(sequence=False), "R-INTAKE-OK", "next_agent", "agent3", None),
    ("orchestrator", "invalid_input", dict(sequence=True), "R-INTAKE-INVALID", "stop", None, "invalid_input"),
    ("orchestrator", "step_done", dict(last_step=True), "R-SEQ-COMPLETE", "next_agent", "agent5", None),   # stage 2
    ("agent4", "proceed", dict(sequence=True), "R-A4-PROCEED-STEP", "next_agent", "step_end", None),
    ("agent4", "proceed_with_warnings", dict(sequence=True), "R-A4-PROCEED-STEP", "next_agent", "step_end", None),
    ("agent4", "blocked", dict(sequence=True), "R-A4-BLOCKED", "back_to", "agent3", None),
    ("agent3", "ok", dict(sequence=True), "R-A3-OK", "next_agent", "agent4", None),
    ("agent3", "ok", {}, "R-A3-OK", "next_agent", "agent4", None),
    ("agent3", "model_not_found", {}, "R-A3-MODEL-NOT-FOUND", "stop", None, "setup_problem"),
    ("agent3", "compile_failed", {}, "R-A3-COMPILE-FAILED", "stop", None, "setup_problem"),
    ("agent3", "bus_not_found", {}, "R-A3-BUS-NOT-FOUND", "stop", None, "bus_not_found"),
    ("agent3", "phase_mismatch", {}, "R-A3-PHASE-MISMATCH", "stop", None, "phase_mismatch"),
    ("agent3", "multiple_service_transformers", {}, "R-A3-MULTIPLE-TRANSFORMERS", "stop", None,
     "multiple_service_transformers"),
    ("agent3", "bus_level_not_supported", {}, "R-A3-BUS-LEVEL", "stop", None, "bus_level_not_supported"),
    ("agent3", "station_too_large", {}, "R-A3-STATION-TOO-LARGE", "stop", None, "station_too_large"),
    ("agent3", "charger_add_failed", {}, "R-A3-CHARGER-ADD-FAILED", "rerun", "agent3", None),
    ("agent3", "step_limit_reached", {}, "R-A3-STEP-LIMIT-REACHED", "rerun", "agent3", None),
    ("agent3", "base_not_converged", {}, "R-A3-BASE-NOT-CONVERGED", "stop", None, "base_not_converged"),
    ("agent3", "charger_not_converged", {}, "R-A3-CHARGER-NOT-CONVERGED", "stop", None, "charger_not_converged"),
    ("agent3", "unexpected_error", LLM_FAIL, "R-A3-UNEXPECTED-LLM-CALL", "wait_and_retry", "agent3", None),
    ("agent3", "unexpected_error", dict(llm_call_failed=False), "R-A3-UNEXPECTED-OTHER", "stop", None,
     "grid_study_failed"),
    ("agent3", "unexpected_error", {}, "R-A3-UNEXPECTED-OTHER", "stop", None, "grid_study_failed"),
    # the text alone no longer matters: only the marker does
    ("agent3", "unexpected_error", dict(llm_call_failed=False, reason="LLM call failed: x"), "R-A3-UNEXPECTED-OTHER",
     "stop", None, "grid_study_failed"),
    ("agent4", "proceed", {}, "R-A4-PROCEED", "next_agent", "agent5", None),
    ("agent4", "proceed_with_warnings", {}, "R-A4-PROCEED-WITH-WARNINGS", "next_agent", "agent5", None),
    ("agent4", "blocked", {}, "R-A4-BLOCKED", "back_to", "agent3", None),
    ("agent5", "ok", {}, "R-A5-OK", "next_agent", "agent6", None),
    ("agent5", "ok", dict(review_rerun_after="major_issue"), "R-A5-OK", "next_agent", "agent6", None),
    ("agent5", "ok", dict(review_rerun_after="failed"), "R-A5-OK", "next_agent", "agent6", None),
    ("agent5", "failed", dict(review_rerun_after="major_issue"), "R-A5-REVIEW-RERUN-FAILED", "next_agent", "end",
     None),
    ("agent5", "failed", dict(review_rerun_after="failed"), "R-A5-REVIEW-RERUN-FAILED-NO-REVIEW", "next_agent", "end",
     None),
    ("agent5", "failed", {}, "R-A5-FAILED", "escalate", None, None),
    ("agent5", "failed", dict(review_rerun_after=None), "R-A5-FAILED", "escalate", None, None),
    # Agent 6 (the Reviewer)
    ("agent6", "approved", dict(review_pass=1), "R-A6-APPROVED", "next_agent", "end", None),
    ("agent6", "approved", dict(review_pass=2), "R-A6-APPROVED", "next_agent", "end", None),
    ("agent6", "edited", dict(review_pass=1), "R-A6-EDITED", "next_agent", "end", None),
    ("agent6", "edited", dict(review_pass=2), "R-A6-EDITED", "next_agent", "end", None),
    ("agent6", "major_issue", dict(review_pass=1), "R-A6-ISSUE-PASS1", "back_to", "agent5", None),
    ("agent6", "failed", dict(review_pass=1), "R-A6-FAILED-PASS1", "back_to", "agent5", None),
    ("agent6", "major_issue", dict(review_pass=2), "R-A6-ISSUE-PASS2", "next_agent", "end", None),
    ("agent6", "failed", dict(review_pass=2), "R-A6-FAILED-PASS2", "next_agent", "end", None),
]


@pytest.mark.parametrize("agent,outcome,kw,rule_id,action,target,stop_reason", ROWS)
def test_routing_row(agent, outcome, kw, rule_id, action, target, stop_reason):
    rule = lookup(agent, outcome, **kw)
    assert (rule.rule_id, rule.action, rule.target, rule.stop_reason) == (rule_id, action, target, stop_reason)


def test_every_table_row_is_tested_and_ids_are_unique():
    ids = [r.rule_id for r in ROUTING_TABLE]
    assert len(ids) == len(set(ids))
    assert set(ids) == {row[3] for row in ROWS}


@pytest.mark.parametrize("agent,outcome", [("agent3", "solar_flare"), ("agent4", "maybe"), ("agent6", "ok"),
                                           ("agent5", "partial"), ("agent2", "ok")])
def test_unknown_outcome_is_no_match(agent, outcome):
    assert lookup(agent, outcome) is None


def test_a_real_llm_call_failure_is_marked_and_routed_to_the_retry():
    """Agent 3's real loop with a fake LLM that fails: the runner sets the marker, the table retries."""
    from agent3.models import ChargerSpec, GridRequest
    from agent3.runner import run_loop
    from agent3.settings import load_settings as load_agent3_settings

    class FailingLLM:
        model_label = "scripted-standin"
        def bind_tools(self, tools): return self
        async def ainvoke(self, messages): raise ConnectionError("network unreachable")

    req = GridRequest(model_file="IEEE123Master.dss", bus="60", charger=ChargerSpec(kw=600))
    run = asyncio.run(run_loop(req, FailingLLM(), [], load_agent3_settings(), lambda k, d: None))
    gr = run.result
    assert gr.status == "unexpected_error" and gr.llm_call_failed is True
    rule = lookup("agent3", gr.status, llm_call_failed=gr.llm_call_failed)
    assert (rule.rule_id, rule.action, rule.target) == ("R-A3-UNEXPECTED-LLM-CALL", "wait_and_retry", "agent3")


def test_review_rules_carry_their_notices():
    """review_flagged_issue only follows a real major issue; a failed review gives review_unavailable."""
    assert lookup("agent5", "failed", review_rerun_after="major_issue").notice == "review_flagged_issue"
    assert lookup("agent5", "failed", review_rerun_after="failed").notice == "review_unavailable"
    assert lookup("agent6", "major_issue", review_pass=2).notice == "review_flagged_issue"
    assert lookup("agent6", "failed", review_pass=2).notice == "review_unavailable"
    # past a limit: deliver the pass-1 response, don't stop
    assert lookup("agent6", "major_issue", review_pass=1).on_limit_notice == "review_flagged_issue"
    assert lookup("agent6", "failed", review_pass=1).on_limit_notice == "review_unavailable"
    assert all(lookup("agent6", o, review_pass=n).notice is None for o in ("approved", "edited") for n in (1, 2))
    assert lookup("agent6", "major_issue") is None    # no pass given: no rule (never happens; the node always gives it)


def test_blocked_again_stops_with_blocked_by_checker():
    assert lookup("agent4", "blocked").on_limit == "blocked_by_checker"
    assert {r.on_limit for r in ROUTING_TABLE if r.rule_id != "R-A4-BLOCKED"} == {"limit_reached"}


def test_route_text_names_the_rule():
    assert route_text(lookup("agent3", "ok")) == "-> agent4 (R-A3-OK)"
    assert route_text(lookup("agent3", "bus_not_found")) == "stop: bus_not_found (R-A3-BUS-NOT-FOUND)"
    assert route_text(lookup("agent4", "blocked")) == "back to agent3 (R-A4-BLOCKED)"
    assert route_text(lookup("agent5", "failed")) == "escalate (R-A5-FAILED)"
    assert route_text(lookup("agent5", "ok")) == "-> agent6 (R-A5-OK)"
    assert route_text(lookup("agent6", "major_issue", review_pass=1)) == "back to agent5 (R-A6-ISSUE-PASS1)"
    assert route_text(lookup("agent6", "edited", review_pass=2)) == "-> end (R-A6-EDITED)"


def test_stop_reasons_in_the_table_are_all_known():
    known = set(typing.get_args(StopReason))
    assert {r.stop_reason for r in ROUTING_TABLE if r.stop_reason} <= known


# ---------------------------------------------------------------- limits (§2.6)


def test_agent3_rerun_limit_at_and_over():
    c = Counters()
    first = count_move(c, "rerun", "agent3", S)
    assert first.limit_hit is None and first.counters == Counters(agent3_reruns=1, reroutes=1)   # at the limit
    second = count_move(first.counters, "back_to", "agent3", S)
    assert second.limit_hit == "Agent 3 reruns (1)" and second.counters == first.counters        # over it


def test_agent5_rerun_limit_at_and_over():
    c = Counters()
    for _ in range(2):
        c, hit = count_move(c, "rerun", "agent5", S)
        assert hit is None
    assert c == Counters(agent5_reruns=2, reroutes=2)
    assert count_move(c, "wait_and_retry", "agent5", S).limit_hit == "Agent 5 reruns (2)"


def test_total_reroute_limit_at_and_over():
    c = Counters(agent5_reruns=1, reroutes=2)
    c, hit = count_move(c, "back_to", "agent4", S)
    assert hit is None and c.reroutes == 3                                                       # at the limit
    assert count_move(c, "back_to", "agent4", S).limit_hit == "total reroutes (3)"               # over it


@pytest.mark.parametrize("action", ["next_agent", "stop", "escalate"])
def test_forward_moves_and_stops_are_free(action):
    c = Counters(agent3_reruns=1, agent5_reruns=2, reroutes=3)
    assert count_move(c, action, "agent4", S) == (c, None)


def test_limits_come_from_settings(monkeypatch):
    monkeypatch.setenv("AGENT1_MAX_REROUTES", "5")
    s = load_settings()
    assert (s.max_agent3_reruns, s.max_agent5_reruns, s.max_reroutes) == (1, 2, 5)


# ---------------------------------------------------------------- history and cost (§4.5)


def entry(**kw) -> HistoryEntry:
    t = datetime(2026, 11, 9, tzinfo=timezone.utc)
    return HistoryEntry(**{"step": 1, "agent": "agent3", "attempt": 1, "started_at": t, "ended_at": t, "outcome": "ok",
                           "route": "-> agent4 (R-A3-OK)", **kw})


PRICES = {"claude-sonnet-5-5": ModelPrice(input_usd_per_mtok=2.0, output_usd_per_mtok=10.0)}


def test_step_cost_from_tokens():
    e = entry(input_tokens=1_000_000, output_tokens=10_000, llm_model="claude-sonnet-5-5")
    assert step_cost(e, PRICES) == 2.0 + 0.1


@pytest.mark.parametrize("kw,prices", [
    (dict(input_tokens=10, output_tokens=10, llm_model="unknown-model"), PRICES),               # no price for it
    (dict(input_tokens=10, output_tokens=10, llm_model="claude-sonnet-5-5"), {"claude-sonnet-5-5": ModelPrice()}),
    (dict(input_tokens=None, output_tokens=None, llm_model=None), PRICES),                     # a step without an LLM
])
def test_missing_price_or_tokens_gives_empty_cost_not_zero(kw, prices):
    assert step_cost(entry(**kw), prices) is None


def test_run_cost():
    priced = entry(input_tokens=1_000_000, output_tokens=0, llm_model="claude-sonnet-5-5")
    no_llm = entry(step=2, agent="orchestrator")
    assert run_cost([priced, no_llm], PRICES) == 2.0
    assert run_cost([priced, entry(step=3, input_tokens=5, output_tokens=5, llm_model="x")], PRICES) is None


# ---------------------------------------------------------------- prompt caching: tokens and cache-aware cost

# Sonnet 5.5, US dollars per million tokens (Anthropic's Sonnet 5.5 page, confirmed 2026-11-22)
SONNET_55 = ModelPrice(input_usd_per_mtok=2.0, output_usd_per_mtok=10.0, cache_read_usd_per_mtok=0.10,
                       cache_write_usd_per_mtok=2.50)


def cached_entry(model="claude-sonnet-5-5", step=1, **tokens) -> HistoryEntry:
    from agent1.models import ModelTokens
    t = ModelTokens(**tokens)
    return entry(step=step, input_tokens=t.input_tokens, output_tokens=t.output_tokens, llm_model=model,
                 tokens_by_model={model: t})


def test_cost_with_uncached_input_only():
    from agent1.history import step_cost_detail
    e = cached_entry(input_tokens=1_000_000, output_tokens=100_000)
    assert step_cost_detail(e, {"claude-sonnet-5-5": SONNET_55}) == ((1_000_000 * 2.0 + 100_000 * 10.0) / 1e6, [])


def test_cost_with_cache_reads_and_writes_prices_each_part():
    from agent1.history import step_cost_detail
    e = cached_entry(input_tokens=187_705, output_tokens=6_000, cache_read_tokens=150_000, cache_write_tokens=20_000)
    cost, notes = step_cost_detail(e, {"claude-sonnet-5-5": SONNET_55})
    # 17,705 uncached x $2 + 150,000 reads x $0.10 + 20,000 writes x $2.50 + 6,000 out x $10, per million
    assert notes == [] and cost == pytest.approx(0.03541 + 0.015 + 0.05 + 0.06, abs=1e-12)
    assert cost == pytest.approx(0.16041, abs=1e-12)


def test_missing_cache_read_price_with_reads_gives_empty_cost_and_a_note():
    from agent1.history import run_cost_detail, step_cost_detail
    prices = {"claude-sonnet-5-5": SONNET_55.model_copy(update={"cache_read_usd_per_mtok": None})}
    e = cached_entry(input_tokens=1000, output_tokens=10, cache_read_tokens=500)
    note = "No cache_read_usd_per_mtok in FLOW_LLM_PRICES for claude-sonnet-5-5."
    assert step_cost_detail(e, prices) == (None, [note])
    assert run_cost_detail([e], prices) == (None, [note])


def test_missing_price_for_tokens_not_used_is_priced_normally():
    from agent1.history import step_cost_detail
    no_cache = {"claude-sonnet-5-5": ModelPrice(input_usd_per_mtok=2.0, output_usd_per_mtok=10.0)}
    e = cached_entry(input_tokens=1_000_000, output_tokens=0)            # no cache reads or writes
    assert step_cost_detail(e, no_cache) == (2.0, [])
    e = cached_entry(input_tokens=1_000_000, output_tokens=0, cache_write_tokens=1_000_000)
    assert step_cost_detail(e, {"claude-sonnet-5-5": ModelPrice(cache_write_usd_per_mtok=2.5)}) == (2.5, [])


def test_missing_model_entry_gives_empty_cost_and_a_note():
    from agent1.history import step_cost_detail
    e = cached_entry(model="claude-opus-5-5", input_tokens=10, output_tokens=10)
    assert step_cost_detail(e, {"claude-sonnet-5-5": SONNET_55}) == (
        None, ["No entry in FLOW_LLM_PRICES for claude-opus-5-5."])


def test_run_total_is_empty_when_any_step_is_empty_with_the_notes_once():
    from agent1.history import run_cost_detail
    prices = {"claude-sonnet-5-5": SONNET_55}
    priced = cached_entry(input_tokens=1_000_000, output_tokens=0)
    unpriced = cached_entry(model="x", step=2, input_tokens=5, output_tokens=5)
    again = cached_entry(model="x", step=3, input_tokens=5, output_tokens=5)
    assert run_cost_detail([priced], prices) == (2.0, [])
    assert run_cost_detail([priced, unpriced, again], prices) == (None, ["No entry in FLOW_LLM_PRICES for x."])
    assert run_cost([priced, unpriced], prices) is None


def test_old_run_log_without_cache_fields_loads_and_prices_as_before():
    """A history.json entry written before the cache fields existed."""
    from agent1.history import step_cost_detail
    old = {"step": 2, "agent": "agent3", "attempt": 1, "started_at": "2026-11-20T10:00:00Z",
           "ended_at": "2026-11-20T10:05:00Z", "outcome": "ok", "route": "-> agent4 (R-A3-OK)",
           "input_tokens": 187705, "output_tokens": 5000, "llm_model": "claude-sonnet-5-5",
           "tokens_by_model": {"claude-sonnet-5-5": {"input_tokens": 187705, "output_tokens": 5000}}, "note": None}
    e = HistoryEntry.model_validate(old)
    t = e.tokens_by_model["claude-sonnet-5-5"]
    assert (t.cache_read_tokens, t.cache_write_tokens) == (0, 0)
    old_prices = {"claude-sonnet-5-5": ModelPrice(input_usd_per_mtok=2.0, output_usd_per_mtok=10.0)}
    assert step_cost_detail(e, old_prices) == ((187705 * 2.0 + 5000 * 10.0) / 1_000_000, [])
    legacy = HistoryEntry.model_validate({k: v for k, v in old.items() if k != "tokens_by_model"})  # totals only
    assert step_cost(legacy, old_prices) == step_cost(e, old_prices)


@pytest.mark.parametrize("details,reads,writes", [
    ({"cache_read": 600, "cache_creation": 0, "ephemeral_5m_input_tokens": 300, "ephemeral_1h_input_tokens": 0},
     600, 300),                                                       # the 5-minute figure when reported
    ({"cache_read": 600, "cache_creation": 300}, 600, 300),           # otherwise cache_creation
    (None, 0, 0),                                                     # no details at all
])
def test_token_usage_keeps_the_cache_breakdown(details, reads, writes):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from agent1.models import ModelTokens
    from agent1.nodes import token_usage
    usage = {"input_tokens": 1000, "output_tokens": 10, "total_tokens": 1010}
    if details is not None:
        usage["input_token_details"] = details
    model = GenericFakeChatModel(messages=iter([AIMessage(content="ok", usage_metadata=usage,
                                                          response_metadata={"model_name": "claude-sonnet-5-5"})]))
    with token_usage() as u:
        asyncio.run(model.ainvoke("x"))
    assert u.tokens["tokens_by_model"] == {"claude-sonnet-5-5": ModelTokens(
        input_tokens=1000, output_tokens=10, cache_read_tokens=reads, cache_write_tokens=writes)}
    assert (u.tokens["input_tokens"], u.tokens["output_tokens"]) == (1000, 10)  # input stays LangChain's total


def test_price_table_shape_in_settings(monkeypatch):
    monkeypatch.setenv("FLOW_LLM_PRICES", '{"claude-sonnet-5-5": {"input_usd_per_mtok": 2, "output_usd_per_mtok": 10}}')
    # _env_file=None: ignore the developer's real .env, whose own FLOW_LLM_PRICES would be merged into the result
    assert load_settings(_env_file=None).llm_prices == {
        "claude-sonnet-5-5": ModelPrice(input_usd_per_mtok=2, output_usd_per_mtok=10)}


def test_history_entry_round_trip():
    e = entry(input_tokens=1400000, output_tokens=9000, llm_model="claude-sonnet-5-5", note="guidance used")
    assert HistoryEntry.model_validate_json(e.model_dump_json()) == e


# ---------------------------------------------------------------- shared Agent 4 / Agent 5 results


PROFILES = {"ok_600": StationProfile(**PROFILE), "ok_2400": StationProfile(station_type="dc_fast", ports=16,
                                                                         kw_per_port=150)}


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    root = tmp_path_factory.mktemp("runs")
    out = {}
    for case in PROFILES:
        gr = load_grid_result(case)
        cr = asyncio.run(run_result_checker(CheckRequest(run_id=RUN_ID, grid_result=gr, station_profile=PROFILES[case]),
                                            runs_root=root, settings=load_agent4_settings(), llm=ScriptedReviewer()))
        out[case] = InterpretRequest(run_id=RUN_ID, grid_result=gr, check_result=cr, station_profile=PROFILES[case])
    out["root"] = root
    return out


def interpret(runs, case, replies):
    req = runs[case]
    return asyncio.run(run_interpreter(req, runs_root=runs["root"], settings=load_agent5_settings(),
                                       llm=ScriptedInterpreter(replies)))


def ev(req):
    return evaluate_rules(req.grid_result, req.check_result, req.station_profile)


# ---------------------------------------------------------------- the final output (§4.6)


STOP_CONTEXT = dict(detail="something specific", bus="26", limit="Agent 3 reruns (1)",
                    last_failure=describe_failure("agent4", "blocked", "C09: with_charger max V 1.06 > 1.05"))


@pytest.mark.parametrize("stop_reason", list(typing.get_args(StopReason)))
def test_every_stop_reason_has_a_message(stop_reason):
    out = build_final_output(run_id=RUN_ID, steps=3, stop_reason=stop_reason, **STOP_CONTEXT)
    assert out.user_message and "{" not in out.user_message and "unknown" not in out.user_message
    assert out.run_status == ("failed" if stop_reason in ("setup_problem", "service_unavailable",
                                                          "interpretation_failed", "grid_study_failed") else "stopped")
    assert out.verdict_source is None and out.notices == [] and out.run_folder == f"{RUN_ID}/"
    assert set(USER_MESSAGES) == set(typing.get_args(StopReason))


def test_connection_summary_from_the_plan():
    from agent1.final_output import connection_summary
    gr = load_grid_result("ok_600")
    assert connection_summary(gr) == ("Bus 60 (feeder bus, 4.16 kV): new 750 kVA transformer ev_tx_60 (4.16 to 0.48 kV, "
                                      "5.75% impedance) to new building bus ev_bldg_60; one three-phase 600 kW load.")
    plan = gr.run_facts.connection.model_dump()
    plan.update(action="direct", chosen_bus="b208", chosen_bus_level="low_voltage", chosen_bus_kv_ll=0.208,
                building_bus="b208", building_bus_kv_ll=0.208, transformers=[], new_buses={},
                loads=[dict(name="x_ab", bus1="b208.1.2", phases=1, kv=0.208, kw=14.0, pair="A-B", ports=2),
                       dict(name="x_bc", bus1="b208.2.3", phases=1, kv=0.208, kw=7.0, pair="B-C", ports=1)])
    from agent3.models import ConnectionPlan
    direct = gr.model_copy(update={"run_facts": gr.run_facts.model_copy(
        update={"connection": ConnectionPlan.model_validate(plan)})})
    assert connection_summary(direct) == ("Bus b208 (low-voltage bus, 0.208 kV): connected directly (it is the building "
                                          "bus, 0.208 kV); loads on wire pairs A-B 14 kW (2 ports), B-C 7 kW (1 port).")
    assert connection_summary(None) is None
    no_plan = gr.model_copy(update={"run_facts": gr.run_facts.model_copy(update={"connection": None})})
    assert connection_summary(no_plan) is None


def test_final_output_carries_the_intake_notice_and_the_connection():
    out = build_final_output(run_id=RUN_ID, steps=3, stop_reason="phase_mismatch", bus="26", detail="x",
                             extra_notices=("level2_power_above_208v",), connection_summary="Bus 26 ...")
    assert out.notices == ["level2_power_above_208v"] and out.connection_summary == "Bus 26 ..."
    assert FinalOutput.model_validate_json(out.model_dump_json()) == out


@pytest.mark.parametrize("stop_reason,phrase", [
    ("multiple_service_transformers", "The tool won't choose a building for you"),
    ("bus_level_not_supported", "can't be connected at bus '26'"),
    ("station_too_large", "too large to study as one site"),
])
def test_new_stop_messages(stop_reason, phrase):
    out = build_final_output(run_id=RUN_ID, steps=2, stop_reason=stop_reason, bus="26", detail="the reason")
    assert phrase in out.user_message and "the reason" in out.user_message and out.run_status == "stopped"


def test_charger_not_converged_states_no_cause():
    msg = user_message("charger_not_converged")
    assert msg == ("The feeder could not be solved with this charger, so no verdict could be given. You could try a "
                   "smaller station.")


def test_limit_reached_names_the_last_failure():
    msg = user_message("limit_reached", limit="Agent 3 reruns (1)",
                       last_failure=describe_failure("agent4", "blocked", "C09: max V 1.06 > 1.05"))
    assert "Agent 3 reruns (1)" in msg and "the result checker found the grid numbers inconsistent (C09" in msg


def test_completed_run_keeps_the_interpretation_unchanged(runs):
    r = interpret(runs, "ok_600", [valid_600(ev(runs["ok_600"]))])
    out = build_final_output(run_id=RUN_ID, steps=5, interpretation=r,
                             check_result=runs["ok_600"].check_result)
    assert out.run_status == "completed" and out.verdict_source == "agent5" and out.stop_reason is None
    assert out.interpretation == r                                     # unchanged
    assert out.notices == [] and out.needs_review is False and out.user_message is None
    assert FinalOutput.model_validate_json(out.model_dump_json()) == out


def test_notices_needs_review(runs):
    r = interpret(runs, "ok_600", [valid_600(ev(runs["ok_600"]))])
    cr = runs["ok_600"].check_result.model_copy(update={"needs_review": True})
    out = build_final_output(run_id=RUN_ID, steps=4, interpretation=r, check_result=cr)
    assert out.notices == ["needs_review"] and out.needs_review


@pytest.mark.parametrize("notice", ["review_flagged_issue", "review_unavailable"])
def test_review_notices_and_not_reviewed_gone(runs, notice):
    r = interpret(runs, "ok_600", [valid_600(ev(runs["ok_600"]))])
    cr = runs["ok_600"].check_result.model_copy(update={"needs_review": True})
    out = build_final_output(run_id=RUN_ID, steps=6, interpretation=r, check_result=cr, review_notice=notice,
                             extra_notices=("level2_power_above_208v",))
    assert out.notices == [notice, "needs_review", "level2_power_above_208v"] and out.interpretation == r
    assert FinalOutput.model_validate_json(out.model_dump_json()) == out
    assert "not_reviewed" not in typing.get_args(Notice) and "not_reviewed" not in NOTICE_TEXT
    with pytest.raises(ValidationError):
        FinalOutput(run_id=RUN_ID, run_status="stopped", stop_reason="phase_mismatch", user_message="x",
                    needs_review=False, notices=["not_reviewed"], run_folder="x/", steps=1)


def test_review_notice_texts():
    assert NOTICE_TEXT["review_flagged_issue"] == (
        "An automatic review found a problem with this explanation that could not be fixed. The verdict follows the "
        "rules, but check the explanation against the results.")
    assert NOTICE_TEXT["review_unavailable"] == "The explanation could not be reviewed automatically."
    assert set(NOTICE_TEXT) == set(typing.get_args(Notice))


def test_rule_assigned_verdict(runs):
    failed = interpret(runs, "ok_2400", [RuntimeError("down")] * 3)
    assignment = rule_assignment(failed.failure.fired_rules)
    out = build_final_output(run_id=RUN_ID, steps=7, interpretation=failed,
                             check_result=runs["ok_2400"].check_result, assignment=assignment)
    assert out.run_status == "completed" and out.verdict_source == "rule_assigned"
    assert (out.assigned_verdict, out.assigned_confidence) == ("bad", "low")
    assert out.assigned_reason.startswith("V-A1: 1 new undervoltage(s)")
    assert out.interpretation == failed and "rule_assigned_verdict" in out.notices


def test_final_output_rejects_inconsistent_envelopes():
    with pytest.raises(ValidationError):
        FinalOutput(run_id=RUN_ID, run_status="completed", needs_review=False, notices=[],
                    run_folder="x/", steps=1)                                  # completed without a verdict
    with pytest.raises(ValidationError, match="run_status 'failed'"):
        FinalOutput(run_id=RUN_ID, run_status="stopped", stop_reason="setup_problem", user_message="x",
                    needs_review=False, notices=[], run_folder="x/", steps=1)
    with pytest.raises(ValueError, match="needs a stop_reason"):
        build_final_output(run_id=RUN_ID, steps=1)


# ---------------------------------------------------------------- escalation (§2.5)


def test_guidance_for_a_forbidden_verdict(runs):
    req = runs["ok_2400"]
    forbidden = {**valid_2400(ev(req)), "verdict": "good"}
    failed = interpret(runs, "ok_2400", [forbidden] * 3)
    assert failed.failure.failure_type == "output" and failed_check_codes(failed, req) == ["1"]
    note = guidance_for(failed, req)
    assert note.startswith("Your verdict 'good' isn't allowed: rule V-A1 fired (1 new undervoltage(s); worst at ")
    assert note.endswith("Choose marginal or bad, and explain why.")
    found: set = set()
    _walk_numbers(note, found)
    assert found and found <= input_numbers(req)          # the note adds no new numbers


def test_guidance_for_a_forbidden_confidence(runs):
    req = runs["ok_600"]
    failed = interpret(runs, "ok_600", [{**valid_600(ev(req)), "confidence": "high"}] * 3)
    assert guidance_for(failed, req).startswith("Your confidence 'high' isn't allowed: rule C-1 fired (")


@pytest.mark.parametrize("breaks,codes,phrase", [
    (lambda s: {**s, "limiting_factor": None}, ["2"], "A bad verdict needs a limiting factor"),
    (lambda s: {**s, "limiting_factor": {**s["limiting_factor"], "element": "ev_bldg_60"}}, ["3"], "isn't in the data"),
    (lambda s: {**s, "points": [{**s["points"][0], "values": [{"name": "x", "value": 0.9491}]}]}, ["4"], "every digit"),
    (lambda s: {**s, "required_statements": []}, ["5"], "R-B2, R-B4, R-TX, R-LIM"),
    (lambda s: {**s, "points": []}, ["6", "9"], "at least one point"),
    (lambda s: {"verdict": "bad"}, ["schema"], "required format"),
])
def test_guidance_templates(breaks, codes, phrase, runs):
    req = runs["ok_2400"]
    failed = interpret(runs, "ok_2400", [breaks(valid_2400(ev(req)))] * 3)
    assert failed_check_codes(failed, req) == codes
    assert phrase in guidance_for(failed, req)


def test_no_guidance_for_a_service_failure(runs):
    failed = interpret(runs, "ok_600", [RuntimeError("429")] * 3)
    assert failed.failure.failure_type == "service" and guidance_for(failed, runs["ok_600"]) is None


def test_fallback_with_a_violation_rule(runs):
    a = rule_assignment(ev(runs["ok_2400"]).fired_rules)                      # V-A1 and C-1 fired
    assert a == RuleAssignment(reason=a.reason) and (a.verdict, a.confidence) == ("bad", "low")
    assert a.reason.startswith("V-A1: 1 new undervoltage(s)") and "C-1" not in a.reason


def test_no_fallback_without_a_violation_rule(runs):
    assert rule_assignment(ev(runs["ok_600"]).fired_rules) is None            # only C-1
    only_vc = [FiredRule(rule_id="V-C2", rules_out=["good"], reason="needs_review", values={}),
               FiredRule(rule_id="V-C3", rules_out=["good"], reason="controls_not_settled", values={})]
    assert rule_assignment(only_vc) is None
    assert rule_assignment([]) is None


# ---------------------------------------------------------------- before phase 5: multi-model cost, guardrail 2


def test_multi_model_step_is_priced_per_model_and_summed():
    from agent1.models import ModelTokens
    prices = {**PRICES, "claude-opus-5-5": ModelPrice(input_usd_per_mtok=15.0, output_usd_per_mtok=75.0)}
    e = entry(input_tokens=3_000_000, output_tokens=20_000, llm_model="claude-opus-5-5+claude-sonnet-5-5",
              tokens_by_model={"claude-sonnet-5-5": ModelTokens(input_tokens=2_000_000, output_tokens=10_000),
                               "claude-opus-5-5": ModelTokens(input_tokens=1_000_000, output_tokens=10_000)})
    assert step_cost(e, prices) == (2 * 2.0 + 0.01 * 10.0) + (1 * 15.0 + 0.01 * 75.0)
    assert run_cost([e], prices) == step_cost(e, prices)
    assert step_cost(e, PRICES) is None              # claude-opus-5-5 has no price: empty, not a partial sum


def test_guardrail_2_finds_numbers_not_in_the_run(runs):
    from agent1.escalation import note_numbers_not_in_run
    req = runs["ok_2400"]
    failed = interpret(runs, "ok_2400", [{**valid_2400(ev(req)), "limiting_factor": None}] * 3)
    gr = req.grid_result
    worst = gr.with_charger.v_min_pu
    assert note_numbers_not_in_run(f"The worst undervoltage is {worst} pu at ev_bldg_60.1; name it.", failed.failure,
                                   gr) == []
    assert note_numbers_not_in_run("Choose the 1 new undervoltage as the reason.", failed.failure, gr) == []
    assert note_numbers_not_in_run("The undervoltage is 0.9123 pu; use 0.9491.", failed.failure, gr) == [0.9123, 0.9491]
    assert note_numbers_not_in_run("Name the limiting factor.", failed.failure, gr) == []


def test_guidance_template_for_check_7(runs):
    req = runs["ok_600"]
    good = valid_600(ev(req))
    bad = {**good, "points": [{**good["points"][0], "factor_id": "V-A1"}, *good["points"][1:]]}
    failed = interpret(runs, "ok_600", [bad] * 3)
    assert failed_check_codes(failed, req) == ["7"]
    assert guidance_for(failed, req) == ("A point's factor_id names a rule that didn't fire. Only these rules fired: "
                                         "C-1. Use one of them, a factor (F-...), or leave factor_id empty.")


def test_default_router_uses_native_json_schema_output(tmp_path):
    from agent1.agents import RouteQuestion, choice_schema, default_agents
    seen = {}

    class FakeRouterLLM:
        def with_structured_output(self, schema, **kwargs):
            seen.update(kwargs)
            return self
        async def ainvoke(self, messages):
            return {"action": "stop", "reason": "x"}

    agents = default_agents(load_settings(), router_llm=FakeRouterLLM())
    schema = choice_schema(["rerun_agent3", "stop"])
    q = RouteQuestion(agent="agent3", outcome="x", allowed_actions=["rerun_agent3", "stop"], history=[])
    assert asyncio.run(agents.router(q, schema)) == {"action": "stop", "reason": "x"}
    assert seen == {"method": "json_schema"}


def test_router_schema_survives_the_anthropic_transform():
    from anthropic import transform_schema
    from agent1.agents import choice_schema
    t = transform_schema(choice_schema(["rerun_agent5", "back_to_agent3", "stop"]))
    assert set(t["properties"]) == {"action", "reason", "note"}
    assert t["properties"]["action"]["enum"] == ["rerun_agent5", "back_to_agent3", "stop"]


def test_router_schema_keeps_a_single_allowed_action():
    from anthropic import transform_schema
    from agent1.agents import choice_schema
    assert transform_schema(choice_schema(["stop"]))["properties"]["action"]["enum"] == ["stop"]
