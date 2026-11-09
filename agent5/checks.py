"""Agent 5: the code checks on each submission (contract §8). Pure functions.

All problems are returned together, so they go back to the LLM in one message.
1. verdict and confidence are within the allowed sets
2. limiting_factor is present when the verdict is marginal or bad
3. limiting_factor.element exists in the input data
4. every number in Point.values and limiting_factor.value equals a number found in the input
5. every required statement_id is present, with non-empty text
6. at least one Point, and a non-empty summary
7. a point's factor_id that names a verdict or confidence rule (V-..., C-...) names one that fired
   (added after the first live run, 2026-11-09: a point was tagged V-A1 when only C-1 had fired)
"""

from __future__ import annotations

import math
import re
from typing import Any

from agent3.models import GridResult
from agent5.models import InterpretationSubmission, InterpretRequest
from rubric import RuleEvaluation, ruled_out_by

# A standalone number written inside a string, e.g. the 400.0 in "All lines have norm amps 400.0 (min = max)."
# Digits that are part of an identifier don't count: not the 150 or 2 in "150r.2", the 116 in "line.l116",
# or the digits of a run ID like "20261108T171900Z_4fbe57". A number may end a sentence ("400.0.").
_NUMBER_IN_TEXT = re.compile(r"(?<![\w.])[-+]?(?:\d+\.\d+|\d+)(?:[eE][-+]?\d+)?(?!\w)(?!\.\d)")


def _walk_numbers(node: Any, out: set[float]) -> None:
    if isinstance(node, bool):  # True == 1 in Python: never let a flag count as a number
        return
    if isinstance(node, (int, float)):
        out.add(float(node))
    elif isinstance(node, str):
        out.update(float(m) for m in _NUMBER_IN_TEXT.findall(node))
    elif isinstance(node, dict):
        for v in node.values():
            _walk_numbers(v, out)
    elif isinstance(node, (list, tuple)):
        for v in node:
            _walk_numbers(v, out)


def input_numbers(request: InterpretRequest) -> set[float]:
    """Every number in the input (grid_result, check_result, station_profile), from a recursive walk
    over their JSON form: numeric values, plus standalone numbers written inside text values (e.g. caveat
    details), but never digits inside identifiers such as node or element names."""
    out: set[float] = set()
    for part in (request.grid_result, request.check_result, request.station_profile):
        _walk_numbers(part.model_dump(mode="json"), out)
    return out


def input_elements(gr: GridResult) -> set[str]:
    """Names a limiting factor may point to: violation nodes and elements in either snapshot, the
    charger-bus nodes ('<bus>.<node>'), the largest-drop node, and regulator and capacitor names."""
    out: set[str] = set()
    for s in (gr.baseline, gr.with_charger):
        if s is None:
            continue
        out.update(v.node for v in s.voltage_violations)
        out.update(t.element for t in s.thermal_violations)
        out.update(f"{gr.request.bus}.{n}" for n in s.charger_bus_v_pu)
        out.update(s.regulator_taps)
        out.update(s.capacitor_states)
    if gr.comparison is not None and gr.comparison.largest_voltage_drop is not None:
        out.add(gr.comparison.largest_voltage_drop.node)
    return out


def _is_known(x: float, known: set[float]) -> bool:
    return not (isinstance(x, float) and math.isnan(x)) and x in known  # exact equality, no tolerance


def check_submission(sub: InterpretationSubmission, evaluation: RuleEvaluation,
                     request: InterpretRequest) -> list[str]:
    """Every problem with one submission, each a one-line message the LLM can act on. Empty = accepted."""
    problems: list[str] = []
    why = ruled_out_by(evaluation)

    # 1. allowed sets
    for field, pick, allowed in (("verdict", sub.verdict, evaluation.allowed_verdicts),
                                 ("confidence", sub.confidence, evaluation.allowed_confidence)):
        if pick not in allowed:
            rules = "; ".join(f"{f.rule_id} ({f.reason})" for f in why.get(pick, []))
            problems.append(f"1 {field} '{pick}' isn't allowed: ruled out by {rules}. Choose one of {', '.join(allowed)}")

    # 2. limiting factor for marginal / bad
    if sub.verdict in ("marginal", "bad") and sub.limiting_factor is None:
        problems.append(f"2 verdict '{sub.verdict}' needs a limiting_factor: the main element driving it, with its value")

    # 3. the limiting factor points to real data
    if sub.limiting_factor is not None and sub.limiting_factor.element not in input_elements(request.grid_result):
        problems.append(f"3 limiting_factor.element '{sub.limiting_factor.element}' isn't in the input data: use a node or "
                        "element exactly as written in the violation lists, a charger-bus node ('<bus>.<node>'), the "
                        "largest-drop node, or a regulator or capacitor name")

    # 4. no invented numbers
    known = input_numbers(request)
    for i, p in enumerate(sub.points):
        for nv in p.values or []:
            if not _is_known(nv.value, known):
                problems.append(f"4 points[{i}].values['{nv.name}'] = {nv.value} doesn't appear in the input: copy numbers exactly "
                                "as they appear (every digit), and don't compute new ones")
    if sub.limiting_factor is not None and not _is_known(sub.limiting_factor.value, known):
        problems.append(f"4 limiting_factor.value = {sub.limiting_factor.value} doesn't appear in the input: copy it "
                        "exactly as it appears (every digit)")

    # 5. every required statement, with text
    given = {s.statement_id: s.text for s in sub.required_statements}
    for req in evaluation.required_statements:
        if not given.get(req.statement_id, "").strip():
            problems.append(f"5 required statement {req.statement_id} is missing or empty: it must cover "
                            + "; ".join(req.must_cover))

    # 6. something to read
    if not sub.points:
        problems.append("6 points is empty: list every point behind the decision")
    if not sub.summary.strip():
        problems.append("6 summary is empty: write the overall assessment as a short paragraph")

    # 7. a rule named as a factor must be one that fired
    fired = [f.rule_id for f in evaluation.fired_rules]
    for i, p in enumerate(sub.points):
        fid = (p.factor_id or "").strip()
        if fid.upper().startswith(("V-", "C-")) and fid not in fired:
            problems.append(f"7 points[{i}].factor_id '{fid}' names a rule that didn't fire for this case (fired: "
                            f"{', '.join(fired) or 'none'}): use one of those, a factor (F-...), or leave it empty")
    return problems
