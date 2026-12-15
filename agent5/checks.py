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
8-10. two-section content and a relative limiting factor (also exposed for the future Reviewer)

Several stations in sequence (stage 2, 2026-12-15): the checks read a study view (study_view.py). On a sequence,
check 3 also accepts every station's site-bus and building-bus nodes, check 4 accepts any number in the sequence
result (the step table and step numbers included), the step checks and the station profiles, and check 10 reads the
combined comparison (original vs final). For one station everything is as before.
"""

from __future__ import annotations

import math
import re
from typing import Any

from agent3.models import GridResult
from agent5.models import InterpretationSubmission, InterpretRequest
from rubric import RelativeFacts, RuleEvaluation, build_relative_facts, ruled_out_by
from study_view import StudyView, as_view, from_request, request_parts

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


def input_numbers(request: InterpretRequest, relative_facts: RelativeFacts | None = None) -> set[float]:
    """Every number in the input, including code-built relative facts, using the same recursive walk. One station:
    the GridResult, CheckResult and station profile; a sequence: the sequence result, the step checks and the
    station profiles."""
    out: set[float] = set()
    for part in request_parts(request):
        _walk_numbers(part.model_dump(mode="json"), out)
    if relative_facts is None:
        relative_facts = build_relative_facts(from_request(request))
    _walk_numbers(relative_facts.model_dump(mode="json"), out)
    return out


def input_elements(source: GridResult | StudyView) -> set[str]:
    """Names a limiting factor may point to: violation nodes and elements in either snapshot, the
    charger-bus nodes ('<bus>.<node>'), the building-bus nodes ('<building bus>.<node>'), the largest-drop node,
    and regulator and capacitor names. A sequence: every station's site-bus and building-bus nodes."""
    v = as_view(source)
    out: set[str] = set()
    for s in (v.baseline, v.with_station):
        if s is None:
            continue
        out.update(x.node for x in s.voltage_violations)
        out.update(t.element for t in s.thermal_violations)
        if not v.is_sequence:
            station = v.stations[0]
            out.update(f"{station.bus}.{n}" for n in s.charger_bus_v_pu)
            if station.connection is not None:
                out.update(f"{station.building_bus}.{n}" for n in (s.building_bus_v_pu or {}))
        out.update(s.regulator_taps)
        out.update(s.capacitor_states)
    if v.is_sequence:
        for station in v.stations:
            for values in (station.site_bus_v_pu_original, station.site_bus_v_pu_final):
                out.update(f"{station.bus}.{n}" for n in (values or {}))
            if station.building_bus is not None:
                out.update(f"{station.building_bus}.{n}" for n in (station.building_bus_v_pu_final or {}))
    if v.comparison is not None and v.comparison.largest_voltage_drop is not None:
        out.add(v.comparison.largest_voltage_drop.node)
    return out


def _is_known(x: float, known: set[float]) -> bool:
    return not (isinstance(x, float) and math.isnan(x)) and x in known  # exact equality, no tolerance


def check_two_section_requirements(sub: InterpretationSubmission, source: GridResult | StudyView) -> list[str]:
    """Checks 8-10, available for Agent 6 to import and reuse independently. A sequence: check 10 reads the combined
    comparison (original vs final)."""
    v = as_view(source)
    problems: list[str] = []
    if not sub.relative_summary.strip():
        problems.append("8 relative_summary is empty: explain what the charger changed and how it supports the verdict")
    if not any(point.section == "relative" for point in sub.points):
        problems.append("9 points has no relative-section point: include at least one Point with section='relative'")

    factor = sub.limiting_factor
    if (sub.verdict in ("marginal", "bad") and factor is not None
            and factor.element in input_elements(v)):
        controls = any(
            factor.element in snapshot.regulator_taps or factor.element in snapshot.capacitor_states
            for snapshot in (v.baseline, v.with_station)
            if snapshot is not None
        )
        rows = [row for row in (v.comparison.violation_table if v.comparison is not None else [])
                if row.element == factor.element]
        if not controls and not any(row.label in ("new", "made_worse") for row in rows):
            labels = ", ".join(sorted({row.label for row in rows})) or "no violation-table label"
            problems.append(
                f"10 limiting_factor.element '{factor.element}' is labelled {labels}; choose a new or made_worse "
                "violation, or a regulator or capacitor"
            )
    return problems


def check_submission(sub: InterpretationSubmission, evaluation: RuleEvaluation,
                     request: InterpretRequest, relative_facts: RelativeFacts | None = None) -> list[str]:
    """Every problem with one submission, each a one-line message the LLM can act on. Empty = accepted."""
    problems: list[str] = []
    why = ruled_out_by(evaluation)
    view = from_request(request)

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
    if sub.limiting_factor is not None and sub.limiting_factor.element not in input_elements(view):
        problems.append(f"3 limiting_factor.element '{sub.limiting_factor.element}' isn't in the input data: use a node or "
                        "element exactly as written in the violation lists, a charger-bus node ('<bus>.<node>'), a "
                        "building-bus node, the largest-drop node, or a regulator or capacitor name")

    # 4. no invented numbers
    known = input_numbers(request, relative_facts)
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
    problems.extend(check_two_section_requirements(sub, view))
    return problems
