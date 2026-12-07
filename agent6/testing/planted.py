"""Planted-problem fixtures for Agent 6 (contract §13): Agent 5 answers built from the ok_600 and ok_2400 fixtures
that pass every one of Agent 5's own checks but carry one problem only a reviewer would catch, each with the edit
that fixes it. Built by code from Agent 5's test answers (valid_600, valid_2400); nothing is stored on disk.

Each planted answer goes through Agent 5's real runner (with its scripted stand-in), so the tests can show that
Agent 5 accepts it, and then through Agent 6 with a scripted LLM that submits the fix.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from agent5.testing.test_interpreter import valid_2400, valid_600
from rubric import RuleEvaluation


@dataclass(frozen=True)
class Planted:
    name: str
    case: str                                   # the GridResult fixture: ok_600 or ok_2400
    warnings: bool                              # Agent 4 run with a Q2 'unsure' warning, so R-C1 applies
    answer: Callable[[RuleEvaluation], dict]    # Agent 5's answer, with the planted problem
    fix: dict                                   # the Edit (as data) that fixes it
    problem: str                                # planted text that must be gone after the fix
    fixed: str                                  # text that must be there after the fix


def _with(base: Callable[[RuleEvaluation], dict], change: Callable[[dict, RuleEvaluation], None]):
    def answer(ev: RuleEvaluation) -> dict:
        sub = base(ev)
        change(sub, ev)
        return sub
    return answer


def _statement(sub: dict, statement_id: str, text: str) -> None:
    for s in sub["required_statements"]:
        if s["statement_id"] == statement_id:
            s["text"] = text


def _summary(text: str):
    return lambda sub, ev: sub.update(summary=text)


def _wrong_section(sub: dict, ev: RuleEvaluation) -> None:
    sub["points"].append({"kind": "context", "section": "overall", "text": "Five regulators tapped up with the station.",
                          "in_summary": False, "factor_id": "F-A10"})   # a change from baseline: RELATIVE


def _pre_existing_in_overall(sub: dict, ev: RuleEvaluation) -> None:
    sub["points"].append({"kind": "context", "section": "overall",
                          "text": "Violations that were already there before the station and are unchanged are context "
                                  "only; the site didn't cause them.",
                          "in_summary": False, "factor_id": "F-A5"})   # unchanged pre-existing violations: RELATIVE


def _wrong_number(sub: dict, ev: RuleEvaluation) -> None:
    sub["points"][0]["text"] = "Voltage stays between 0.9706 and 1.0436 pu with the charger."   # not this run's values


PLANTED: tuple[Planted, ...] = (
    Planted(
        name="wrong_direction_word", case="ok_2400", warnings=False,
        answer=_with(valid_2400, _summary(
            "With the station, its new building bus has 1 service-level undervoltage, and the regulator taps fell "
            "to hold voltage on the feeder.")),
        fix={"field": "summary", "kind": "factual",
             "new_value": "With the station, its new building bus has 1 service-level undervoltage, and five "
                          "regulators tapped up to hold voltage on the feeder.",
             "reason": "summary said the taps fell; all five went up (reg1a, reg3a, reg4a, reg4b, reg4c)"},
        problem="taps fell", fixed="five regulators tapped up"),
    Planted(
        name="wrongly_copied_number", case="ok_600", warnings=False, answer=_with(valid_600, _wrong_number),
        fix={"field": "points[0].text", "kind": "factual",
             "new_value": "Voltage stays between 0.9678 and 1.0497 pu with the charger.",
             "reason": "the point quoted 0.9706 and 1.0436; this run's with-charger values are 0.9678 and 1.0497"},
        problem="0.9706", fixed="0.9678 and 1.0497"),
    Planted(
        name="point_in_the_wrong_section", case="ok_2400", warnings=False, answer=_with(valid_2400, _wrong_section),
        fix={"field": "points[1].section", "kind": "factual", "new_value": "relative",
             "reason": "tap changes are a change from baseline (F-A10): RELATIVE, not OVERALL"},
        problem="", fixed=""),
    Planted(
        name="verbose_summary", case="ok_600", warnings=False,
        answer=_with(valid_600, _summary(
            "Voltage stays within limits with the charger. To be clear, voltage stays within the limits. In other "
            "words, every voltage remains inside its limits with the charger connected, which means that voltage is "
            "within limits. The thermal results can't be trusted because the line ratings are placeholders.")),
        fix={"field": "summary", "kind": "clarity",
             "new_value": "Voltage stays within limits with the charger; the thermal results can't be trusted "
                          "because the line ratings are placeholders.",
             "reason": "the summary said voltage stays within limits four times"},
        problem="To be clear", fixed="Voltage stays within limits with the charger;"),
    Planted(
        # code's R-C1 template has no check IDs since 2026-12-07; Agent 5 is told not to add them, so plant one
        name="check_id_in_r_c1", case="ok_600", warnings=True,
        answer=_with(valid_600, lambda sub, ev: _statement(
            sub, "R-C1", "The result checker raised 1 warning. Q2: unsure whether the new and worsened violations "
                         "make sense.")),
        fix={"field": "required_statements[R-C1].text", "kind": "clarity",
             "new_value": "The result checker raised 1 warning: it was unsure whether the new and worsened "
                          "violations make sense.",
             "reason": "R-C1 named the internal check ID Q2; kept the warning in plain words (R-C1 exception)"},
        problem="Q2", fixed="unsure whether the new and worsened violations make sense"),
    Planted(
        name="statement_missing_a_must_cover_item", case="ok_600", warnings=False,
        answer=_with(valid_600, lambda sub, ev: _statement(sub, "R-B4", "Other new loads or stations are not included.")),
        fix={"field": "required_statements[R-B4].text", "kind": "factual",
             "new_value": "This verdict covers the requested station only (dc_fast, 600.0 kW at bus 60). Other new "
                          "loads or stations are not included.",
             "reason": "R-B4 lost its must-cover item: the verdict covers the requested station only"},
        problem="", fixed="covers the requested station only"),
    Planted(
        name="pre_existing_point_in_overall", case="ok_2400", warnings=False,
        answer=_with(valid_2400, _pre_existing_in_overall),
        fix={"field": "points[1].section", "kind": "factual", "new_value": "relative",
             "reason": "unchanged pre-existing violations (F-A5) always go in RELATIVE"},
        problem="", fixed=""),
    Planted(
        name="calculated_sum", case="ok_2400", warnings=False,
        answer=_with(valid_2400, lambda sub, ev: sub.update(
            relative_summary="With the station, 12 thermal violations are listed, but the line ratings are "
                             "placeholders, so they don't drive the verdict; the new undervoltage does.")),
        fix={"field": "relative_summary", "kind": "factual",
             "new_value": "With the station, 7 new and 5 made worse thermal violations are listed, but the line "
                          "ratings are placeholders, so they don't drive the verdict; the new undervoltage does.",
             "reason": "12 is a sum the Interpreter worked out; replaced with the data's counts (7 new, 5 made worse)"},
        problem="12 thermal violations", fixed="7 new and 5 made worse"),
    Planted(
        name="wrong_confidence_reason", case="ok_2400", warnings=False,
        answer=_with(valid_2400, lambda sub, ev: sub["points"].append(
            {"kind": "caveat", "section": "overall", "in_summary": False, "factor_id": None,
             "text": "The assumed transformer specs and power factor keep confidence at limited."})),
        fix={"field": "points[1].text", "kind": "factual",
             "new_value": "The placeholder line ratings keep confidence at limited: the thermal results can't be "
                          "trusted.",
             "reason": "only C-1 (placeholder line ratings) ruled out high confidence, per rules_applied"},
        problem="assumed transformer specs", fixed="placeholder line ratings keep confidence at limited"),
    Planted(
        # the drop is the problem; the reference-tier sentence is correct (ok_600's maximum is 1.0497 pu) and stays
        name="negative_drop_keeps_a_reference_tier", case="ok_600", warnings=False,
        answer=_with(valid_600, lambda sub, ev: sub.update(
            relative_summary="The chosen bus changed by -0.0093 pu on phase 1. No node enters ANSI C84.1 Range B "
                             "(1.05 to 1.058 pu), the tolerable, but not for long zone.")),
        fix={"field": "relative_summary", "kind": "clarity",
             "new_value": "The chosen bus fell by 0.0093 pu on phase 1. No node enters ANSI C84.1 Range B "
                          "(1.05 to 1.058 pu), the tolerable, but not for long zone.",
             "reason": "a drop written as a negative number; the reference tier is kept"},
        problem="-0.0093", fixed="the tolerable, but not for long zone"),
)
