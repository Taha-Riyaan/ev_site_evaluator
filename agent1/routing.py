"""The Orchestrator's routing table (contract §2.4) as data: one rule per row, each with an ID that
HistoryEntry.route names.

Each rule maps (the agent that just ran, its outcome) to an action:
- next_agent: forward on the normal path (target: the next agent, or 'end' to build the final output)
- rerun: run the same agent again (counts against its limit and the total)
- back_to: go back to an earlier agent (counts against that agent's limit and the total)
- wait_and_retry: a service problem; wait, then run the same agent again (counts like a rerun)
- stop: end the run with a stop reason
- escalate: Agent 5's failure ladder (§2.5), decided in the escalation code
No match -> None: the bounded LLM picks from the allowed actions (phase 4).

Conditions are named predicates over facts from the agent's output (e.g. Agent 3's llm_call_failed
marker), so the rule stays data. Rows are tried in order; the first match wins.

`on_limit`: the stop reason when the rule's move would pass a limit (default limit_reached). Agent 4
blocking again after Agent 3's rerun stops with blocked_by_checker.

The Reviewer (Agent 6, contract §10) adds two fields:
- `notice`: a rule that ends the run with an answer adds this notice to the final output (e.g. a major issue on
  the second review: Agent 5's reply goes out with review_flagged_issue).
- `on_limit_notice`: when set, a move past a limit doesn't stop the run: it ends with Agent 5's answer and this
  notice (the review-driven Agent 5 rerun when the limits are already used up).
review_flagged_issue only follows a real major issue; when the review itself failed, the notice is
review_unavailable.

Several stations in sequence (stage 1, 2026-12-15): two rows with the condition `sequence` send the intake to the
up-front check (node sequence_check) and Agent 4's proceed outcomes to the end of the step (node step_end), which
starts the next step or ends the run. Everything else inside a step follows the existing rows. The up-front check's
stops use Agent 3's rows.

Stage 2 (2026-12-15): R-SEQ-COMPLETE (condition `last_step`): the last step passed, so the end of the step builds the
sequence result (original vs final), resets the counters, and sends the run to Agent 5 on the whole sequence. From
there Agents 5 and 6 follow their existing rows, once. The bounded LLM after Agent 5 or 6 in a sequence may only
rerun Agent 5 or stop (agent1/nodes.py, route_llm): going back to Agent 3 or 4 would mean redoing a step.
"""

from __future__ import annotations

from typing import Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict

from agent1.models import AgentName, Notice, StopReason

Action = Literal["next_agent", "rerun", "back_to", "wait_and_retry", "stop", "escalate"]
Target = Literal["agent3", "agent4", "agent5", "agent6", "end", "sequence_check", "step_end"]


class RouteRule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    agent: AgentName
    outcomes: tuple[str, ...]
    action: Action
    target: Optional[Target] = None
    stop_reason: Optional[StopReason] = None
    condition: Optional[str] = None  # a key of CONDITIONS
    on_limit: StopReason = "limit_reached"
    notice: Optional[Notice] = None           # added to the final output when this rule ends the run
    on_limit_notice: Optional[Notice] = None  # past a limit: end with Agent 5's answer and this notice, not a stop
    note: str = ""


# --------------------------------------------------------------------------
# Conditions (named, so the table stays data)
# --------------------------------------------------------------------------


CONDITIONS: dict[str, Callable[[dict], bool]] = {
    # Agent 3's runner-owned marker: the LLM call itself failed (API, credits, network, rate limit)
    "llm_call_failed": lambda facts: bool(facts.get("llm_call_failed")),
    # Agent 5's run was the review-driven rerun; review_rerun_after = what Agent 6's first review returned
    "review_rerun_after_issue": lambda facts: facts.get("review_rerun_after") == "major_issue",
    "review_rerun_after_failed_review": lambda facts: facts.get("review_rerun_after") == "failed",
    # which review Agent 6 just did (ReviewResult.review_pass)
    "review_pass_1": lambda facts: facts.get("review_pass") == 1,
    "review_pass_2": lambda facts: facts.get("review_pass") == 2,
    # the run is a sequence of stations (stage 1)
    "sequence": lambda facts: bool(facts.get("sequence")),
    # the step that just ended was the sequence's last (stage 2)
    "last_step": lambda facts: bool(facts.get("last_step")),
}


# --------------------------------------------------------------------------
# The table
# --------------------------------------------------------------------------


def _r(rule_id, agent, outcomes, action, target=None, stop_reason=None, condition=None, note="",
       on_limit="limit_reached", notice=None, on_limit_notice=None):
    return RouteRule(rule_id=rule_id, agent=agent, outcomes=tuple(outcomes), action=action, target=target,
                     stop_reason=stop_reason, condition=condition, note=note, on_limit=on_limit, notice=notice,
                     on_limit_notice=on_limit_notice)


ROUTING_TABLE: tuple[RouteRule, ...] = (
    # Intake (the orchestrator itself)
    _r("R-INTAKE-SEQUENCE", "orchestrator", ["ok"], "next_agent", "sequence_check", condition="sequence",
       note="several stations: plan every station's connection before any step (code, no LLM)"),
    _r("R-INTAKE-OK", "orchestrator", ["ok"], "next_agent", "agent3", note="normal path"),
    _r("R-INTAKE-INVALID", "orchestrator", ["invalid_input"], "stop", stop_reason="invalid_input",
       note="a field is invalid: stop before any agent runs"),
    # The end of a sequence's last step (stage 2)
    _r("R-SEQ-COMPLETE", "orchestrator", ["step_done"], "next_agent", "agent5", condition="last_step",
       note="the last step passed: build the sequence result (original vs final), reset the counters, then Agent 5 "
            "on the whole sequence (one verdict), then Agent 6"),
    # Agent 3
    _r("R-A3-OK", "agent3", ["ok"], "next_agent", "agent4", note="normal path"),
    _r("R-A3-MODEL-NOT-FOUND", "agent3", ["model_not_found"], "stop", stop_reason="setup_problem"),
    _r("R-A3-COMPILE-FAILED", "agent3", ["compile_failed"], "stop", stop_reason="setup_problem"),
    _r("R-A3-BUS-NOT-FOUND", "agent3", ["bus_not_found"], "stop", stop_reason="bus_not_found"),
    _r("R-A3-PHASE-MISMATCH", "agent3", ["phase_mismatch"], "stop", stop_reason="phase_mismatch",
       note="never pick another bus automatically"),
    _r("R-A3-MULTIPLE-TRANSFORMERS", "agent3", ["multiple_service_transformers"], "stop",
       stop_reason="multiple_service_transformers",
       note="the bus feeds several buildings: the user picks a building bus; never pick one automatically"),
    _r("R-A3-BUS-LEVEL", "agent3", ["bus_level_not_supported"], "stop", stop_reason="bus_level_not_supported",
       note="the bus's voltage doesn't suit this station type (stopped in Agent 3's preflight, $0)"),
    _r("R-A3-STATION-TOO-LARGE", "agent3", ["station_too_large"], "stop", stop_reason="station_too_large",
       note="above the largest standard transformer (stopped in Agent 3's preflight, $0)"),
    _r("R-A3-CHARGER-ADD-FAILED", "agent3", ["charger_add_failed"], "rerun", "agent3", note="rerun once, then stop"),
    _r("R-A3-STEP-LIMIT-REACHED", "agent3", ["step_limit_reached"], "rerun", "agent3", note="rerun once, then stop"),
    _r("R-A3-BASE-NOT-CONVERGED", "agent3", ["base_not_converged"], "stop", stop_reason="base_not_converged",
       note="the feeder itself doesn't solve; Agent 3 already retried"),
    _r("R-A3-CHARGER-NOT-CONVERGED", "agent3", ["charger_not_converged"], "stop", stop_reason="charger_not_converged",
       note="no verdict and no stated cause"),
    _r("R-A3-UNEXPECTED-LLM-CALL", "agent3", ["unexpected_error"], "wait_and_retry", "agent3",
       condition="llm_call_failed", note="a service problem (GridResult.llm_call_failed): wait and retry once"),
    _r("R-A3-UNEXPECTED-OTHER", "agent3", ["unexpected_error"], "stop", stop_reason="grid_study_failed",
       note="not a service problem: a rerun costs about $3 and can't help"),
    # Agent 4
    _r("R-A4-PROCEED-STEP", "agent4", ["proceed", "proceed_with_warnings"], "next_agent", "step_end",
       condition="sequence", note="a step of a sequence: record the step, then the next step, or after the last "
                                  "one the sequence result and Agent 5 (R-SEQ-COMPLETE)"),
    _r("R-A4-PROCEED", "agent4", ["proceed"], "next_agent", "agent5", note="normal path"),
    _r("R-A4-PROCEED-WITH-WARNINGS", "agent4", ["proceed_with_warnings"], "next_agent", "agent5",
       note="normal path; needs_review must appear in the final output"),
    _r("R-A4-BLOCKED", "agent4", ["blocked"], "back_to", "agent3",
       note="rerun Agent 3 once (most likely a copying slip), then stop; suggested_next is advice only",
       on_limit="blocked_by_checker"),
    # Agent 5
    _r("R-A5-OK", "agent5", ["ok"], "next_agent", "agent6",
       note="normal path: on to the Reviewer (pass 1, or pass 2 after the review-driven rerun)"),
    _r("R-A5-REVIEW-RERUN-FAILED", "agent5", ["failed"], "next_agent", "end", condition="review_rerun_after_issue",
       notice="review_flagged_issue",
       note="the rerun after a major issue failed: the response Agent 6 flagged on pass 1 goes to the user with "
            "review_flagged_issue; no escalation, no further reruns"),
    _r("R-A5-REVIEW-RERUN-FAILED-NO-REVIEW", "agent5", ["failed"], "next_agent", "end",
       condition="review_rerun_after_failed_review", notice="review_unavailable",
       note="the rerun after a failed review failed: the pass-1 response goes to the user with review_unavailable "
            "(no review found an issue); no escalation, no further reruns"),
    _r("R-A5-FAILED", "agent5", ["failed"], "escalate", note="the escalation ladder (§2.5)"),
    # Agent 6 (the Reviewer; Agent 6 contract §10)
    _r("R-A6-APPROVED", "agent6", ["approved"], "next_agent", "end",
       note="either pass: the final output, with ReviewResult.interpretation (Agent 5's response unchanged)"),
    _r("R-A6-EDITED", "agent6", ["edited"], "next_agent", "end",
       note="either pass: the final output, with ReviewResult.interpretation (the edited copy)"),
    _r("R-A6-ISSUE-PASS1", "agent6", ["major_issue"], "back_to", "agent5", condition="review_pass_1",
       on_limit_notice="review_flagged_issue",
       note="rerun Agent 5 once, with the issue's reason as guidance, then Agent 6 pass 2; past a limit, the "
            "pass-1 response goes out with review_flagged_issue"),
    _r("R-A6-FAILED-PASS1", "agent6", ["failed"], "back_to", "agent5", condition="review_pass_1",
       on_limit_notice="review_unavailable",
       note="rerun Agent 5 once with the template note, then Agent 6 pass 2; past a limit, the pass-1 response "
            "goes out with review_unavailable (no review found an issue)"),
    _r("R-A6-ISSUE-PASS2", "agent6", ["major_issue"], "next_agent", "end", condition="review_pass_2",
       notice="review_flagged_issue", note="no further rerun: Agent 5's reply goes out with review_flagged_issue"),
    _r("R-A6-FAILED-PASS2", "agent6", ["failed"], "next_agent", "end", condition="review_pass_2",
       notice="review_unavailable", note="no further rerun: Agent 5's reply goes out with review_unavailable"),
)


def lookup(agent: str, outcome: str, **facts) -> Optional[RouteRule]:
    """The first matching rule, or None ('no match': the bounded LLM decides).

    `facts` are named values from the agent's output that conditions read, e.g. llm_call_failed=True."""
    for rule in ROUTING_TABLE:
        if rule.agent != agent or outcome not in rule.outcomes:
            continue
        if rule.condition is not None and not CONDITIONS[rule.condition](facts):
            continue
        return rule
    return None


def route_text(rule: RouteRule) -> str:
    """For HistoryEntry.route, e.g. '-> agent4 (R-A3-OK)' or 'stop: bus_not_found (R-A3-BUS-NOT-FOUND)'."""
    if rule.action == "stop":
        return f"stop: {rule.stop_reason} ({rule.rule_id})"
    if rule.action == "escalate":
        return f"escalate ({rule.rule_id})"
    verb = {"next_agent": "->", "rerun": "rerun", "back_to": "back to", "wait_and_retry": "wait, then retry"}[rule.action]
    return f"{verb} {rule.target} ({rule.rule_id})"
