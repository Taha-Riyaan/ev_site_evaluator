"""Agent 6: the code checks on each submission (contract §8), and applying the edits (§6-§7). Pure functions.

No review checks of its own: the judgement is the LLM's. These only keep the output well-formed and keep
Agent 5's guarantees true after an edit. All problems are returned together, so they go back in one message.
1. the outcome and its fields agree: 'edited' has at least one edit; 'approved' and 'major_issue' have none;
   'major_issue' has an issue with a reason; only 'major_issue' has an issue
2. every edit names an editable field that exists (a valid point index, a statement_id in the response), with a
   value that fits it; at most one edit per field
3. the edited copy passes Agent 5's checks 1-10 (agent5/checks.py), run unchanged

Applying edits: code changes a deep copy of Agent 5's result, and only the editable fields (contract §6). Point
indices refer to Agent 5's original list; removals are applied last. There is no way to name a locked field.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple, Optional

from pydantic import ValidationError

from agent5.checks import check_submission
from agent5.models import InterpretationResult, InterpretationSubmission, InterpretRequest
from agent6.models import Edit, ReviewSubmission
from rubric import RelativeFacts, RuleEvaluation

EDITABLE_FIELDS = ("summary", "relative_summary", "points[<index>].text", "points[<index>].section",
                   "points[<index>].in_summary", "points[<index>].remove", "limiting_factor.description",
                   "required_statements[<statement_id>].text")

_FIELD = re.compile(
    r"^(?P<top>summary|relative_summary|limiting_factor\.description)$"
    r"|^points\[(?P<index>\d+)\]\.(?P<attr>text|section|in_summary|remove)$"
    r"|^required_statements\[(?P<sid>[^\[\]]+)\]\.text$")

# Locked fields (contract §6), named so the error can say "locked" rather than "unknown".
_LOCKED = re.compile(
    r"^(verdict|confidence|limiting_factor(\.(element|kind|value))?|rules_applied|allowed_verdicts|allowed_confidence"
    r"|status|attempts|guidance_used|llm_model|contract_version|followup_request|failure"
    r"|points(\[\d+\](\.(kind|values|factor_id))?)?|required_statements(\[[^\[\]]+\](\.statement_id)?)?)$")

_SECTIONS = ("overall", "relative")
_BOOLS = {"true": True, "false": False}


class Target(NamedTuple):
    """A parsed editable field: what it names, and the value it takes."""

    where: str                    # 'summary', 'relative_summary', 'limiting_factor.description', 'point', 'statement'
    index: Optional[int] = None   # for a point
    attr: Optional[str] = None    # for a point: text, section, in_summary, remove
    statement_id: Optional[str] = None


def parse_field(field: str) -> Optional[Target]:
    """The editable field an Edit names, or None if it isn't one (locked, unknown or malformed)."""
    m = _FIELD.match(field.strip())
    if m is None:
        return None
    if m["top"]:
        return Target(where=m["top"])
    if m["index"] is not None:
        return Target(where="point", index=int(m["index"]), attr=m["attr"])
    return Target(where="statement", statement_id=m["sid"].strip())


def field_value(result: InterpretationResult, field: str) -> Any:
    """The current value of an editable field in `result` (for the transcript and the recheck report). None if the
    field doesn't exist there."""
    t = parse_field(field)
    if t is None:
        return None
    if t.where in ("summary", "relative_summary"):
        return getattr(result, t.where)
    if t.where == "limiting_factor.description":
        return result.limiting_factor.description if result.limiting_factor else None
    if t.where == "point":
        if t.index >= len(result.points):
            return None
        return False if t.attr == "remove" else getattr(result.points[t.index], t.attr)
    return next((s.text for s in result.required_statements if s.statement_id == t.statement_id), None)


def _value(edit: Edit, t: Target) -> tuple[Any, Optional[str]]:
    """(the value to write, or a problem). Text is kept as written."""
    raw = edit.new_value.strip().lower()
    if t.attr == "section":
        return (raw, None) if raw in _SECTIONS else (None, "must be 'overall' or 'relative'")
    if t.attr == "in_summary":
        return (_BOOLS[raw], None) if raw in _BOOLS else (None, "must be 'true' or 'false'")
    if t.attr == "remove":
        return (True, None) if raw == "true" else (None, "must be 'true' (leave the point out of the edits to keep it)")
    if t.where in ("point", "limiting_factor.description") and not edit.new_value.strip():
        return None, "is blank: write the new text (to drop a point, use points[<index>].remove)"
    return edit.new_value, None


def check_edits(edits: list[Edit], original: InterpretationResult) -> tuple[list[str], list[tuple[Target, Any]]]:
    """Check 2. (problems, the valid edits as (target, value)) in order."""
    problems: list[str] = []
    valid: list[tuple[Target, Any]] = []
    seen: set[Target] = set()
    statement_ids = [s.statement_id for s in original.required_statements]
    for i, e in enumerate(edits):
        where = f"2 edits[{i}] field '{e.field}'"
        t = parse_field(e.field)
        if t is None:
            what = "is locked: it can't be changed" if _LOCKED.match(e.field.strip()) else "isn't an editable field"
            problems.append(f"{where} {what}. Editable fields: {', '.join(EDITABLE_FIELDS)}")
            continue
        if t.where == "point" and t.index >= len(original.points):
            problems.append(f"{where}: there is no point {t.index}; the points are numbered 0 to "
                            f"{len(original.points) - 1} in the original list")
            continue
        if t.where == "statement" and t.statement_id not in statement_ids:
            problems.append(f"{where}: the response has no required statement '{t.statement_id}' (it has: "
                            f"{', '.join(statement_ids) or 'none'})")
            continue
        if t.where == "limiting_factor.description" and original.limiting_factor is None:
            problems.append(f"{where}: the response has no limiting factor to describe")
            continue
        if t in seen:
            problems.append(f"{where}: this field is already edited; give at most one edit per field")
            continue
        seen.add(t)
        value, problem = _value(e, t)
        if problem is not None:
            problems.append(f"{where}: new_value '{e.new_value}' {problem}")
            continue
        valid.append((t, value))
    return problems, valid


def apply_edits(original: InterpretationResult, valid: list[tuple[Target, Any]]) -> dict:
    """A deep copy of Agent 5's result (as data) with the edits applied. Removals last, by original index."""
    data = original.model_dump(mode="python")
    removed: set[int] = set()
    for t, value in valid:
        if t.where in ("summary", "relative_summary"):
            data[t.where] = value
        elif t.where == "limiting_factor.description":
            data["limiting_factor"]["description"] = value
        elif t.where == "point":
            if t.attr == "remove":
                removed.add(t.index)
            else:
                data["points"][t.index][t.attr] = value
        else:
            for s in data["required_statements"]:
                if s["statement_id"] == t.statement_id:
                    s["text"] = value
    data["points"] = [p for i, p in enumerate(data["points"]) if i not in removed]
    return data


def check_outcome(sub: ReviewSubmission) -> list[str]:
    """Check 1: the outcome and its fields agree."""
    problems: list[str] = []
    if sub.outcome == "edited" and not sub.edits:
        problems.append("1 outcome 'edited' needs at least one edit; if nothing needs changing, the outcome is "
                        "'approved'")
    if sub.outcome != "edited" and sub.edits:
        problems.append(f"1 outcome '{sub.outcome}' carries no edits: leave edits empty, or use 'edited'")
    if sub.outcome == "major_issue" and (sub.issue is None or not sub.issue.reason.strip()):
        problems.append("1 outcome 'major_issue' needs an issue with a reason: one or two lines naming what is wrong, "
                        "pointing only to data in the input")
    if sub.outcome != "major_issue" and sub.issue is not None:
        problems.append(f"1 issue is only for 'major_issue': leave it empty for '{sub.outcome}'")
    return problems


def check_review(sub: ReviewSubmission, original: InterpretationResult, evaluation: RuleEvaluation,
                 request: InterpretRequest, relative_facts: Optional[RelativeFacts] = None
                 ) -> tuple[list[str], Optional[InterpretationResult]]:
    """Every problem with one submission (empty = accepted), and the edited copy when the outcome is 'edited'
    and every check passed (None otherwise)."""
    problems = check_outcome(sub)
    if sub.outcome != "edited" or not sub.edits:
        return problems, None

    edit_problems, valid = check_edits(sub.edits, original)
    problems += edit_problems
    data = apply_edits(original, valid)

    # 3. Agent 5's checks 1-10, run unchanged on the edited copy (only the editable fields can differ)
    submitted = {k: data[k] for k in InterpretationSubmission.model_fields}
    try:
        as_submission = InterpretationSubmission.model_validate(submitted)
    except ValidationError as e:   # not expected: the edits only write text, a section or a flag
        problems += [f"3 the edited response doesn't fit Agent 5's schema: {x['loc']}: {x['msg']}" for x in e.errors()]
        return problems, None
    problems += [f"3 the edited response fails the interpreter's check {p}"
                 for p in check_submission(as_submission, evaluation, request, relative_facts)]
    if problems:
        return problems, None
    try:
        return [], InterpretationResult.model_validate(data)
    except ValidationError as e:
        return [f"3 the edited response isn't a valid result: {x['msg']}" for x in e.errors()], None
