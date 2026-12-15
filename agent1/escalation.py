"""The Agent 5 escalation pieces (Orchestrator contract §2.5), as pure functions. Phase 4 runs the ladder.

- guidance_for(): a corrective note from a code template, for known output failures. To know which
  checks failed, it re-runs Agent 5's own checks on Agent 5's last output (the Orchestrator has all of
  Agent 5's input in the run state), rather than parsing the error text. The note only points to data
  already in the run: the fired rules' own reasons and the allowed choices. It never adds a number.
  None for a service failure, or when no template fits (then the bounded LLM writes one, phase 4).
- rule_assignment(): the last resort. Only if a violation rule (V-A1 to V-A4) fired: 'bad', with
  'low' confidence, marked rule-assigned. If only V-C2 / V-C3 fired, or none: None (interpretation_failed).
- review_guidance() and guidance_numbers_not_in_input(): the guidance for the review-driven Agent 5 rerun (Agent 6
  contract §8, §10): the major issue's reason, or a template note when the review failed; a reason with a number
  that isn't in Agent 5's input, even rounded or with its sign dropped, is dropped (guardrail 2), and Agent 5 reruns without guidance.
  Digits inside agent names, rule and check IDs, and element names don't count as numbers.

Several stations in sequence (stage 2, 2026-12-15): every function reads Agent 5's input through the study view
(study_view.py), so on a sequence the rules are the combined comparison's and the numbers and names accepted include
the SequenceResult's (the step table and step numbers too), the step checks' and the station profiles'.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from pydantic import ValidationError

from agent1.models import RuleAssignment
from agent3.models import GridResult
from agent5.checks import _walk_numbers, check_submission, input_elements, input_numbers
from agent5.models import FailureReport, InterpretationResult, InterpretationSubmission, InterpretRequest
from agent6.models import ReviewResult
from rubric import VIOLATION_RULE_IDS, FiredRule, build_relative_facts, evaluate_rules, ruled_out_by
from study_view import from_request, request_parts

# The template note when Agent 6's first review failed on every attempt (Agent 6 contract §8)
REVIEW_FAILED_GUIDANCE = ("Agent 6 could not produce a valid review of this response; write it again, clearly and "
                          "checked against the data.")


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
    evaluation = evaluate_rules(from_request(request))
    return list(dict.fromkeys(p.split(" ", 1)[0] for p in check_submission(sub, evaluation, request)))


def guidance_for(result: InterpretationResult, request: InterpretRequest) -> Optional[str]:
    """A corrective note for an Agent 5 rerun, or None if no template fits."""
    if result.status != "failed" or result.failure is None or result.failure.failure_type != "output":
        return None
    codes = failed_check_codes(result, request)
    if not codes:
        return None
    last = result.failure.last_output or {}
    evaluation = evaluate_rules(from_request(request))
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


def note_numbers_not_in_run(note: str, failure: Optional[FailureReport], grid_result: Optional[GridResult],
                            sequence_result: Any = None) -> list[float]:
    """Guardrail 2 for an LLM-written note (§2.5): the numbers in the note that appear neither in Agent 5's
    failure report nor in the GridResult (a sequence: nor in the SequenceResult). Empty = the note may be passed to
    Agent 5.

    Standalone numbers only, the same matching as Agent 5's check 4 (digits inside names like '150r.2'
    don't count). Exact equality, no tolerance."""
    in_note: set[float] = set()
    _walk_numbers(note, in_note)
    known: set[float] = set()
    for part in (failure, grid_result, sequence_result):
        if part is not None:
            _walk_numbers(part.model_dump(mode="json"), known)
    return sorted(x for x in in_note if x not in known)


def rule_assignment(fired_rules: list[FiredRule]) -> Optional[RuleAssignment]:
    """'bad' with 'low' confidence if any violation rule (V-A1 to V-A4) fired; otherwise None."""
    violations = [f for f in fired_rules if f.rule_id in VIOLATION_RULE_IDS]
    if not violations:
        return None
    return RuleAssignment(reason="; ".join(f"{f.rule_id}: {f.reason}" for f in violations))


def review_guidance(review: ReviewResult) -> str:
    """The guidance for the review-driven Agent 5 rerun: the major issue's reason, or the template note when the
    review failed."""
    if review.status == "major_issue" and review.issue is not None:
        return review.issue.reason
    return REVIEW_FAILED_GUIDANCE


def shown_digits(x: float) -> int:
    """The decimal places a number was written with (0.9158 -> 4, 600 -> 0)."""
    text = repr(x)
    return len(text.split(".")[1]) if "." in text and not text.endswith(".0") else 0


def matches_data_rounded(x: float, known: set[float]) -> bool:
    """True if x is a data value or its magnitude (sign dropped), exactly or rounded to the digits x shows
    (0.9158 for 0.9157734695299958; 'fell by 0.0093' for -0.009329230725239834)."""
    digits = shown_digits(x)
    return any(round(v, digits) == x or round(-v, digits) == x for v in known)


# Identifiers whose digits are not values (Agent 6's major-issue reason only):
_AGENT_NAME = re.compile(r"\bagent\s*\d+\b", re.IGNORECASE)                  # "Agent 4"
_ID = re.compile(r"(?<![\w.\-])[A-Z]{1,3}(?:-[A-Z0-9]+)+(?![\w\-])(?!\.\d)"     # V-A1, C-1, R-LIM, F-A11, R-B4
                 r"|(?<![\w.\-])[A-Z]{1,3}\d+(?![\w\-])(?!\.\d)")              # C04, Q2
_TOKEN = re.compile(r"\w[\w.\-]*")                                             # a word, with dots and dashes


def _strings(node: Any, out: list[str]) -> None:
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for k, v in node.items():
            out.append(str(k))
            _strings(v, out)
    elif isinstance(node, (list, tuple)):
        for v in node:
            _strings(v, out)


def input_names(request: InterpretRequest) -> set[str]:
    """Element and node names in Agent 5's input, lower case: the names a limiting factor may point to
    (input_elements), plus every word with both a letter and a digit in the input's text and keys (e.g.
    sx2748781a.1, line.ln6291242-1, 150r.2). A dotted name also adds its parts that contain a letter
    (line.ln6291242-1 -> ln6291242-1; sx2748781a.1 -> sx2748781a), never a bare number."""
    view = from_request(request)
    names = set(input_elements(view))
    texts: list[str] = []
    for part in (*request_parts(request), build_relative_facts(view)):
        _strings(part.model_dump(mode="json"), texts)
    for text in texts:
        for token in _TOKEN.findall(text):
            token = token.rstrip(".-")
            if any(c.isalpha() for c in token) and any(c.isdigit() for c in token):
                names.add(token)
    for name in list(names):
        if "." in name:
            for piece in (name.split(".", 1)[1], name.rsplit(".", 1)[0]):
                if any(c.isalpha() for c in piece):
                    names.add(piece)
    return {n.lower() for n in names}


def identifier_spans(text: str, names: set[str]) -> list[tuple[int, int]]:
    """Where the text has an agent name, a rule or check ID, or an element or node name in `names` (lower case)."""
    spans = [m.span() for m in _AGENT_NAME.finditer(text)] + [m.span() for m in _ID.finditer(text)]
    spans += [m.span() for m in _TOKEN.finditer(text) if m.group(0).rstrip(".-").lower() in names]
    return spans


def strip_identifiers(text: str, names: set[str]) -> str:
    """The text with its identifiers (identifier_spans) blanked out, so their digits don't read as numbers."""
    chars = list(text)
    for start, end in identifier_spans(text, names):
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def guidance_numbers_not_in_input(note: str, request: InterpretRequest) -> list[float]:
    """Guardrail 2 for a reason Agent 6 wrote: the numbers in it that aren't in Agent 5's input (the GridResult,
    the CheckResult, the station profile and the code-built RelativeFacts). Empty = it may be passed to Agent 5.

    A number passes if it equals a data value or its magnitude (sign dropped), rounded to the digits shown (the
    matching recheck uses for the final response's sentences). Digits that are part of an identifier don't count: agent names ("Agent 4"), rule
    and check IDs (V-A1, C04, Q2) and element or node names in the input (sx2748781a.1, line.ln6291242-1).
    Stricter than this, note_numbers_not_in_run (the bounded LLM's note) stays exact."""
    in_note: set[float] = set()
    _walk_numbers(strip_identifiers(note, input_names(request)), in_note)
    known = input_numbers(request)
    return sorted(x for x in in_note if not matches_data_rounded(x, known))
