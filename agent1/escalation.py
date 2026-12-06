"""The Agent 5 escalation pieces (Orchestrator contract §2.5), as pure functions. Phase 4 runs the ladder.

- guidance_for(): a corrective note from a code template, for known output failures. To know which
  checks failed, it re-runs Agent 5's own checks on Agent 5's last output (the Orchestrator has all of
  Agent 5's input in the run state), rather than parsing the error text. The note only points to data
  already in the run: the fired rules' own reasons and the allowed choices. It never adds a number.
  None for a service failure, or when no template fits (then the bounded LLM writes one, phase 4).
- rule_assignment(): the last resort. Only if a violation rule (V-A1 to V-A4) fired: 'bad', with
  'low' confidence, marked rule-assigned. If only V-C2 / V-C3 fired, or none: None (interpretation_failed).
"""

from __future__ import annotations

from typing import Optional

from pydantic import ValidationError

from agent1.models import RuleAssignment
from agent3.models import GridResult
from agent5.checks import _walk_numbers, check_submission
from agent5.models import FailureReport, InterpretationResult, InterpretationSubmission, InterpretRequest
from rubric import VIOLATION_RULE_IDS, FiredRule, evaluate_rules, ruled_out_by


def _or(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def failed_check_codes(result: InterpretationResult, request: InterpretRequest) -> list[str]:
    """Which of Agent 5's checks (1-6, or 'schema') the last output failed, in order, without repeats."""
    last = result.failure.last_output if result.failure else None
    if last is None:
        return []
    try:
        sub = InterpretationSubmission.model_validate(last)
    except ValidationError:
        return ["schema"]
    evaluation = evaluate_rules(request.grid_result, request.check_result, request.station_profile)
    return list(dict.fromkeys(p.split(" ", 1)[0] for p in check_submission(sub, evaluation, request)))


def guidance_for(result: InterpretationResult, request: InterpretRequest) -> Optional[str]:
    """A corrective note for an Agent 5 rerun, or None if no template fits."""
    if result.status != "failed" or result.failure is None or result.failure.failure_type != "output":
        return None
    codes = failed_check_codes(result, request)
    if not codes:
        return None
    last = result.failure.last_output or {}
    evaluation = evaluate_rules(request.grid_result, request.check_result, request.station_profile)
    why = ruled_out_by(evaluation)
    notes: list[str] = []
    for code in codes:
        if code == "1":
            for field, allowed in (("verdict", evaluation.allowed_verdicts),
                                   ("confidence", evaluation.allowed_confidence)):
                pick = last.get(field)
                if pick is not None and pick not in allowed and pick in why:
                    rules = "; ".join(f"rule {f.rule_id} fired ({f.reason})" for f in why[pick])
                    notes.append(f"Your {field} '{pick}' isn't allowed: {rules}. Choose {_or(allowed)}, and explain why.")
        elif code == "2":
            notes.append(f"A {last.get('verdict')} verdict needs a limiting factor: name the element driving it, "
                         "exactly as written in the data, with its value.")
        elif code == "3":
            notes.append("Your limiting factor names an element that isn't in the data. Use a node or element exactly "
                         "as written in the violation lists, a charger-bus node written <bus>.<node>, a building-bus "
                         "node, the largest-drop node, or a regulator or capacitor name.")
        elif code == "4":
            notes.append("Some numbers in your answer don't appear in the data. Copy every number in values and in the "
                         "limiting factor exactly as it appears, every digit, and don't compute new ones.")
        elif code == "5":
            ids = [s.statement_id for s in evaluation.required_statements]
            notes.append(f"Include every required statement, each with its statement_id: {', '.join(ids)}.")
        elif code == "6":
            notes.append("Write an OVERALL summary, a RELATIVE summary, and list at least one point.")
        elif code == "7":
            fired = [f.rule_id for f in evaluation.fired_rules]
            notes.append("A point's factor_id names a rule that didn't fire. Only these rules fired: "
                         f"{', '.join(fired) or 'none'}. Use one of them, a factor (F-...), or leave factor_id empty.")
        elif code == "schema":
            notes.append("Your answer didn't match the required format: fill in every required field with the "
                         "right type.")
    return " ".join(notes) or None


def note_numbers_not_in_run(note: str, failure: Optional[FailureReport], grid_result: Optional[GridResult]) -> list[float]:
    """Guardrail 2 for an LLM-written note (§2.5): the numbers in the note that appear neither in Agent 5's
    failure report nor in the GridResult. Empty = the note may be passed to Agent 5.

    Standalone numbers only, the same matching as Agent 5's check 4 (digits inside names like '150r.2'
    don't count). Exact equality, no tolerance."""
    in_note: set[float] = set()
    _walk_numbers(note, in_note)
    known: set[float] = set()
    for part in (failure, grid_result):
        if part is not None:
            _walk_numbers(part.model_dump(mode="json"), known)
    return sorted(x for x in in_note if x not in known)


def rule_assignment(fired_rules: list[FiredRule]) -> Optional[RuleAssignment]:
    """'bad' with 'low' confidence if any violation rule (V-A1 to V-A4) fired; otherwise None."""
    violations = [f for f in fired_rules if f.rule_id in VIOLATION_RULE_IDS]
    if not violations:
        return None
    return RuleAssignment(reason="; ".join(f"{f.rule_id}: {f.reason}" for f in violations))
