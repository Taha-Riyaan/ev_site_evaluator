"""Code rounding of numbers in the delivered answer's sentences, for the reader (replaces the Reviewer's LLM rounding
rule). Applied when the Orchestrator builds the final output (agent1/nodes.py, finish), to whichever ok interpretation
is delivered (reviewed, the flagged pass-1 response, or Agent 5's reply after review_unavailable), and by recheck.

- Fields: summary, relative_summary, points[].text, limiting_factor.description, required_statements[].text. Never
  the values fields, the limiting factor's value or anything else.
- Only a number followed by a unit (pu, % or 'percent', kW, kvar; a space or none between), or a list or range of
  numbers ending in one ('fell by 0.0211..., 0.0116... and 0.0167... pu', 'from 0.9255... to 0.9157... pu',
  '0.92, 0.93 or 0.94 pu': the unit applies to each). Each number must be a data value (or its magnitude), exactly
  or rounded: escalation.matches_data_rounded; one that isn't stays as written. pu -> at most 4 decimal places;
  %, kW and kvar -> at most 1. Shorter numbers aren't padded. The sign stays as written.
- A sequence of stations (stage 2): the data values matched against include the SequenceResult's (agent5.checks
  input_numbers reads the request's parts), and the templates are the sequence's.
- Left alone: digits inside identifiers (agent names, rule and check IDs, element and node names: the same
  identifiers the number check skips), and a number written exactly as in code's own required-statement templates
  (e.g. R-TX's '5.75%' transformer impedance, a spec value).
"""

from __future__ import annotations

import re
from typing import Optional

from agent1.escalation import identifier_spans, input_names, matches_data_rounded
from agent5.checks import input_numbers
from agent5.models import InterpretationResult, InterpretRequest
from rubric import evaluate_rules
from study_view import from_request

PLACES = {"pu": 4, "%": 1, "percent": 1, "kw": 1, "kvar": 1}
_NUM = r"[-+]?\d+(?:\.\d+)?"
# between the numbers of a list or range: ', ', ', and ', ', or ', ' and ', ' or ', ' to '
_SEP = r"(?:\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or|to)\s+)"
# one number, or a list or range of numbers, followed by its unit (which applies to every number in it)
_WITH_UNIT = re.compile(rf"(?<![\w.])(?P<nums>{_NUM}(?:{_SEP}{_NUM})*)(?P<gap>\s?)"
                        r"(?P<unit>pu|%|kW|kvar|percent)(?![A-Za-z0-9_])", re.IGNORECASE)
_ONE = re.compile(_NUM)

Change = tuple[str, str, str]   # (field, old, new)


def template_numbers(request: InterpretRequest) -> set[str]:
    """Numbers (as written, with a unit after them or after their list) in code's required-statement templates."""
    ev = evaluate_rules(from_request(request))   # a sequence: its own templates (stage 2)
    return {n.group(0) for s in ev.required_statements for m in _WITH_UNIT.finditer(s.template or "")
            for n in _ONE.finditer(m.group("nums"))}


def round_text(text: str, known: set[float], names: set[str], keep: frozenset[str] | set[str] = frozenset()
               ) -> tuple[str, list[tuple[str, str]]]:
    """The text with its long data numbers rounded, and the (old, new) changes: one per number with its unit, or per
    list or range ('from 0.9255... to 0.9157... pu')."""
    skip = identifier_spans(text, names)
    changes: list[tuple[str, str]] = []

    def one(num: str, start: int, end: int, places: int) -> str:
        written = len(num.split(".")[1]) if "." in num else 0
        if (written <= places or num in keep or any(s < end and start < e for s, e in skip)
                or not matches_data_rounded(float(num), known)):
            return num
        new = f"{float(num):.{places}f}"
        return "+" + new if num.startswith("+") else new

    def repl(m: re.Match) -> str:
        nums, gap, unit = m.group("nums"), m.group("gap"), m.group("unit")
        places, base = PLACES[unit.lower()], m.start("nums")
        out, last = [], 0
        for n in _ONE.finditer(nums):
            out += [nums[last:n.start()], one(n.group(0), base + n.start(), base + n.end(), places)]
            last = n.end()
        new = "".join(out) + nums[last:]
        if new != nums:
            changes.append((m.group(0), new + gap + unit))
        return new + gap + unit

    return _WITH_UNIT.sub(repl, text), changes


def round_sentences(result: InterpretationResult, request: InterpretRequest
                    ) -> tuple[InterpretationResult, list[Change]]:
    """A copy of an ok interpretation with the numbers in its sentences rounded, and the changes (field, old, new).
    Anything else (a failed result) is returned unchanged."""
    if result.status != "ok":
        return result, []
    known, names, keep = input_numbers(request), input_names(request), template_numbers(request)
    changes: list[Change] = []

    def fix(field: str, text: Optional[str]) -> Optional[str]:
        if not text:
            return text
        new, done = round_text(text, known, names, keep)
        changes.extend((field, old, rounded) for old, rounded in done)
        return new

    update: dict = {
        "summary": fix("summary", result.summary),
        "relative_summary": fix("relative_summary", result.relative_summary),
        "points": [p.model_copy(update={"text": fix(f"points[{i}].text", p.text)}) for i, p in enumerate(result.points)],
        "required_statements": [s.model_copy(update={"text": fix(f"required_statements[{s.statement_id}].text", s.text)})
                                for s in result.required_statements],
    }
    if result.limiting_factor is not None:
        update["limiting_factor"] = result.limiting_factor.model_copy(
            update={"description": fix("limiting_factor.description", result.limiting_factor.description)})
    if not changes:
        return result, []
    return result.model_copy(update=update), changes
