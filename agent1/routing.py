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
marker), so the rule stays data. Rows are tried in order; the first match wins. The routing is the same
in both modes for now (bus_not_found stops in demo mode too, until the real Agent 2 exists); `modes`
lets a later row differ by mode.

`on_limit`: the stop reason when the rule's move would pass a limit (default limit_reached). Agent 4
blocking again after Agent 3's rerun stops with blocked_by_checker.
"""

from __future__ import annotations

from typing import Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict

from agent1.models import AgentName, StopReason
from agent2.models import Mode

Action = Literal["next_agent", "rerun", "back_to", "wait_and_retry", "stop", "escalate"]
Target = Literal["agent2", "agent3", "agent4", "agent5", "end"]


class RouteRule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    agent: AgentName
    outcomes: tuple[str, ...]
    action: Action
    target: Optional[Target] = None
    stop_reason: Optional[StopReason] = None
    condition: Optional[str] = None  # a key of CONDITIONS
    modes: tuple[Mode, ...] = ("developer", "demo")
    on_limit: StopReason = "limit_reached"
    note: str = ""


# --------------------------------------------------------------------------
# Conditions (named, so the table stays data)
# --------------------------------------------------------------------------


CONDITIONS: dict[str, Callable[[dict], bool]] = {
    # Agent 3's runner-owned marker: the LLM call itself failed (API, credits, network, rate limit)
    "llm_call_failed": lambda facts: bool(facts.get("llm_call_failed")),
}


# --------------------------------------------------------------------------
# The table
# --------------------------------------------------------------------------


def _r(rule_id, agent, outcomes, action, target=None, stop_reason=None, condition=None, note="",
       on_limit="limit_reached"):
    return RouteRule(rule_id=rule_id, agent=agent, outcomes=tuple(outcomes), action=action, target=target,
                     stop_reason=stop_reason, condition=condition, note=note, on_limit=on_limit)


ROUTING_TABLE: tuple[RouteRule, ...] = (
    # Intake (the orchestrator itself)
    _r("R-INTAKE-OK", "orchestrator", ["ok"], "next_agent", "agent2", note="normal path"),
    _r("R-INTAKE-INVALID", "orchestrator", ["invalid_input"], "stop", stop_reason="invalid_input",
       note="a field is invalid: stop before any agent runs"),
    _r("R-INTAKE-NOT-THREE-PHASE", "orchestrator", ["not_three_phase"], "stop", stop_reason="not_three_phase",
       note="only three-phase stations for now: stop before any agent runs"),
    # Agent 2
    _r("R-A2-OK", "agent2", ["ok"], "next_agent", "agent3", note="normal path"),
    _r("R-A2-CANNOT-PARSE", "agent2", ["cannot_parse"], "stop", stop_reason="site_not_resolved"),
    _r("R-A2-OUTSIDE-COVERAGE", "agent2", ["outside_coverage"], "stop", stop_reason="site_not_resolved"),
    # Agent 3
    _r("R-A3-OK", "agent3", ["ok"], "next_agent", "agent4", note="normal path"),
    _r("R-A3-MODEL-NOT-FOUND", "agent3", ["model_not_found"], "stop", stop_reason="setup_problem"),
    _r("R-A3-COMPILE-FAILED", "agent3", ["compile_failed"], "stop", stop_reason="setup_problem"),
    _r("R-A3-BUS-NOT-FOUND", "agent3", ["bus_not_found"], "stop", stop_reason="bus_not_found",
       note="both modes for now: the demo stub would return the same bus again"),
    _r("R-A3-PHASE-MISMATCH", "agent3", ["phase_mismatch"], "stop", stop_reason="phase_mismatch",
       note="never pick another bus automatically"),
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
    _r("R-A4-PROCEED", "agent4", ["proceed"], "next_agent", "agent5", note="normal path"),
    _r("R-A4-PROCEED-WITH-WARNINGS", "agent4", ["proceed_with_warnings"], "next_agent", "agent5",
       note="normal path; needs_review must appear in the final output"),
    _r("R-A4-BLOCKED", "agent4", ["blocked"], "back_to", "agent3",
       note="rerun Agent 3 once (most likely a copying slip), then stop; suggested_next is advice only",
       on_limit="blocked_by_checker"),
    # Agent 5
    _r("R-A5-OK", "agent5", ["ok"], "next_agent", "end", note="normal path: build the final output"),
    _r("R-A5-FAILED", "agent5", ["failed"], "escalate", note="the escalation ladder (§2.5)"),
)


def lookup(agent: str, outcome: str, *, mode: str = "developer", **facts) -> Optional[RouteRule]:
    """The first matching rule, or None ('no match': the bounded LLM decides).

    `facts` are named values from the agent's output that conditions read, e.g. llm_call_failed=True."""
    for rule in ROUTING_TABLE:
        if rule.agent != agent or outcome not in rule.outcomes or mode not in rule.modes:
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
