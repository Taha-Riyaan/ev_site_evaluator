"""The final output (Orchestrator contract §2.11, §4.6): an envelope around Agent 5's answer.

- completed: Agent 5's InterpretationResult, unchanged (verdict_source 'agent5'), or the escalation's
  rule-assigned verdict (verdict_source 'rule_assigned', with Agent 5's failed result kept unchanged).
- otherwise: a stop reason and a plain-language user_message from one fixed template per stop reason:
  what happened and what the user can do next. No cause is stated unless it is known.
Notices: not_reviewed always (until Agent 6 exists); illustrative_mapping in demo mode; needs_review
when Agent 4 set it; rule_assigned_verdict for a rule-assigned verdict.
"""

from __future__ import annotations

from typing import Optional

from agent1.models import FAILED_STOP_REASONS, FinalOutput, RuleAssignment
from agent4.models import CheckResult
from agent5.models import InterpretationResult

# One fixed template per stop reason. Placeholders are filled from the run; a missing one reads "unknown".
USER_MESSAGES: dict[str, str] = {
    "invalid_input":
        "The request couldn't be used: {detail}. Correct the form and run it again.",
    "not_three_phase":
        "This tool only checks three-phase stations for now, and a {station_type} station uses a {phases}-phase "
        "connection, so no grid study was run. You could check a three-phase station type (dc_fast or "
        "level2_commercial) instead.",
    "site_not_resolved":
        "The site couldn't be matched to a point on the grid: {detail}. Check the location and try again.",
    "setup_problem":
        "The grid model couldn't be loaded, so no study was run: {detail}. This is a setup problem: check the "
        "model file and the configuration, then try again.",
    "bus_not_found":
        "Bus '{bus}' isn't in the grid model, so no study was run. Check the bus name and try again.",
    "phase_mismatch":
        "Bus '{bus}' doesn't have all three phases, so a three-phase station can't be connected there and no "
        "verdict was given. The tool won't pick another bus for you: choose a three-phase bus and try again.",
    "charger_not_converged":
        "The feeder could not be solved with this charger, so no verdict could be given. You could try a smaller "
        "station.",
    "base_not_converged":
        "The grid model doesn't solve even without the station, so the site couldn't be evaluated. The feeder "
        "model needs checking before this site can be studied.",
    "blocked_by_checker":
        "The grid results didn't pass the consistency checks, so no verdict was given: {detail}. You can run the "
        "evaluation again.",
    "limit_reached":
        "The run stopped after reaching its retry limit for {limit}, so no verdict was given. The last problem "
        "was: {last_failure}. You can run the evaluation again later.",
    "service_unavailable":
        "An AI service the tool depends on couldn't be reached, so no verdict was given. Try again later.",
    "interpretation_failed":
        "The grid study finished, but its results couldn't be turned into a checked verdict, and no violation rule "
        "gave one either, so no verdict was given. You can run the evaluation again.",
    "grid_study_failed":
        "The grid study didn't finish, so no verdict was given: {detail}. Running it again is unlikely to help until "
        "that problem is fixed.",
}

# Plain-language names for the failures that can lead to limit_reached ((agent, outcome) -> text).
LAST_FAILURE_TEXT: dict[tuple[str, str], str] = {
    ("agent3", "charger_add_failed"): "the grid study couldn't add the charger to the feeder model",
    ("agent3", "step_limit_reached"): "the grid study ran out of steps before finishing",
    ("agent3", "unexpected_error"): "the grid study's AI service couldn't be reached",
    ("agent4", "blocked"): "the result checker found the grid numbers inconsistent",
    ("agent5", "service"): "the interpreter's AI service couldn't be reached",
    ("agent5", "output"): "the interpreter's answers kept failing the checks",
}


class _Blank(dict):
    def __missing__(self, key):
        return "unknown"


def describe_failure(agent: str, outcome: str, detail: Optional[str] = None) -> str:
    """'<what failed>' (plus the detail, if any), for limit_reached's user_message."""
    text = LAST_FAILURE_TEXT.get((agent, outcome), f"{agent} ended with '{outcome}'")
    return f"{text} ({detail})" if detail else text


def user_message(stop_reason: str, **context) -> str:
    return USER_MESSAGES[stop_reason].format_map(_Blank({k: v for k, v in context.items() if v is not None}))


def notices(mode: str, needs_review: bool, rule_assigned: bool) -> list[str]:
    out = ["not_reviewed"]
    if mode == "demo":
        out.append("illustrative_mapping")
    if needs_review:
        out.append("needs_review")
    if rule_assigned:
        out.append("rule_assigned_verdict")
    return out


def build_final_output(*, run_id: str, mode: str, steps: int,
                       interpretation: Optional[InterpretationResult] = None,
                       check_result: Optional[CheckResult] = None,
                       assignment: Optional[RuleAssignment] = None,
                       stop_reason: Optional[str] = None, **message_context) -> FinalOutput:
    """The envelope for one run. Exactly one of: an ok interpretation, a rule assignment, or a stop reason."""
    needs_review = bool(check_result and check_result.needs_review)
    common = dict(run_id=run_id, needs_review=needs_review, run_folder=f"{run_id}/", steps=steps)

    if stop_reason is None and interpretation is not None and interpretation.status == "ok":
        return FinalOutput(run_status="completed", interpretation=interpretation, verdict_source="agent5",
                           notices=notices(mode, needs_review, False), **common)
    if stop_reason is None and assignment is not None:
        return FinalOutput(run_status="completed", interpretation=interpretation, verdict_source="rule_assigned",
                           assigned_verdict=assignment.verdict, assigned_reason=assignment.reason,
                           assigned_confidence=assignment.confidence,
                           notices=notices(mode, needs_review, True), **common)
    if stop_reason is None:
        raise ValueError("a run without an ok interpretation or a rule assignment needs a stop_reason")
    return FinalOutput(run_status="failed" if stop_reason in FAILED_STOP_REASONS else "stopped",
                       interpretation=interpretation, stop_reason=stop_reason,
                       user_message=user_message(stop_reason, **message_context),
                       notices=notices(mode, needs_review, False), **common)
