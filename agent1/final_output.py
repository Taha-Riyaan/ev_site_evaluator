"""The final output (Orchestrator contract §2.11, §4.6): an envelope around the answer.

- completed: the reviewed answer (verdict_source 'agent5'): Agent 5's InterpretationResult as Agent 6 approved or
  edited it, or as Agent 5 wrote it with a review notice. The envelope never rewrites it. Or the escalation's
  rule-assigned verdict (verdict_source 'rule_assigned', with Agent 5's failed result kept unchanged; no review).
- otherwise: a stop reason and a plain-language user_message from one fixed template per stop reason:
  what happened and what the user can do next. No cause is stated unless it is known.
Notices: review_flagged_issue / review_unavailable when the review couldn't settle the answer (Agent 6 contract §10;
not_reviewed was removed with Agent 6); needs_review when Agent 4 set it; rule_assigned_verdict for a
rule-assigned verdict; level2_power_above_208v from the intake (a warning: the run continued).
connection_summary: one line from Agent 3's connection plan (where and how the station was connected).

Several stations in sequence (stage 1, 2026-12-15): a completed sequence has no interpretation and no verdict
(`sequence_output`: the notice sequence_facts_only, the steps' summary line, one connection line per station,
'Step k: ...'); a stopped one (`sequence_stop_output`) is the usual stop envelope with failed_step, and its
user_message names the step and bus and says where the earlier steps' results are.
"""

from __future__ import annotations

from typing import Optional

from agent1.intake import LEVEL2_MAX_KW_PER_PORT_208V
from agent1.models import FAILED_STOP_REASONS, FailedStep, FinalOutput, RuleAssignment
from agent3.models import ConnectionPlan, GridResult
from agent4.models import CheckResult
from agent5.models import InterpretationResult

# One fixed template per stop reason. Placeholders are filled from the run; a missing one reads "unknown".
USER_MESSAGES: dict[str, str] = {
    "invalid_input":
        "The request couldn't be used: {detail}. Correct the form and run it again.",
    "setup_problem":
        "The grid model couldn't be loaded, so no study was run: {detail}. This is a setup problem: check the "
        "model file and the configuration, then try again.",
    "bus_not_found":
        "Bus '{bus}' isn't in the grid model, so no study was run. Check the bus name and try again.",
    "phase_mismatch":
        "Bus '{bus}' doesn't have all three phases, so a three-phase station can't be connected there and no "
        "verdict was given. The tool won't pick another bus for you: choose a three-phase bus and try again.",
    "multiple_service_transformers":
        "{detail} The tool won't choose a building for you, so no study was run.",
    "bus_level_not_supported":
        "The station can't be connected at bus '{bus}', so no study was run: {detail}. Choose a bus at a suitable "
        "voltage and try again.",
    "station_too_large":
        "The station is too large to study as one site, so no study was run: {detail}. Sites this large are served "
        "by several transformers or at high voltage, which this tool doesn't model; you could study a smaller station.",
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


# Plain-language text for each notice (the CLI prints it; the web form has its own copy in front_end/script.js).
NOTICE_TEXT: dict[str, str] = {
    "review_flagged_issue": ("An automatic review found a problem with this explanation that could not be fixed. "
                             "The verdict follows the rules, but check the explanation against the results."),
    "review_unavailable": "The explanation could not be reviewed automatically.",
    "needs_review": "The result checker flagged these numbers for review.",
    "rule_assigned_verdict": "The verdict was assigned by the rules, not by the interpreter.",
    "level2_power_above_208v": (f"kW per port is above what Level 2 can deliver at 208 V (80 A x 208 V = "
                                f"{LEVEL2_MAX_KW_PER_PORT_208V} kW). The study used the kW entered."),
    "sequence_facts_only": ("The stations were studied in sequence and each step was checked, but no overall verdict "
                            "was produced. See the step table and the comparison with the original grid."),
}


def connection_summary(gr: Optional[GridResult]) -> Optional[str]:
    """One line from Agent 3's connection plan, or None if there is none."""
    plan = gr.run_facts.connection if gr is not None else None
    return plan_summary(plan)


def plan_summary(plan: Optional[ConnectionPlan]) -> Optional[str]:
    """One line from a connection plan, or None without one."""
    if plan is None:
        return None
    level = "feeder bus" if plan.chosen_bus_level == "feeder" else "low-voltage bus"
    head = f"Bus {plan.chosen_bus} ({level}, {plan.chosen_bus_kv_ll:.4g} kV): "
    if plan.action == "direct":
        how = f"connected directly (it is the building bus, {plan.building_bus_kv_ll:.4g} kV)"
    elif plan.action == "existing_transformer":
        how = (f"through existing transformer {plan.existing_transformer} to building bus {plan.building_bus} "
               f"({plan.building_bus_kv_ll:.4g} kV)")
    else:
        txs = "; ".join(f"new {t.kva:g} kVA transformer {t.name} ({t.kv_hv_ll:.4g} to {t.kv_lv_ll:g} kV, "
                        f"{t.xhl_pct:g}% impedance)" for t in plan.transformers)
        how = f"{txs} to new building bus {plan.building_bus}"
    if any(ld.pair for ld in plan.loads):
        loads = "loads on wire pairs " + ", ".join(
            f"{ld.pair} {ld.kw:g} kW ({ld.ports} port{'s' if ld.ports != 1 else ''})" for ld in plan.loads)
    else:
        loads = ", ".join(f"one three-phase {ld.kw:g} kW load" for ld in plan.loads)
    return f"{head}{how}; {loads}."


class _Blank(dict):
    def __missing__(self, key):
        return "unknown"


def describe_failure(agent: str, outcome: str, detail: Optional[str] = None) -> str:
    """'<what failed>' (plus the detail, if any), for limit_reached's user_message."""
    text = LAST_FAILURE_TEXT.get((agent, outcome), f"{agent} ended with '{outcome}'")
    return f"{text} ({detail})" if detail else text


def user_message(stop_reason: str, **context) -> str:
    return USER_MESSAGES[stop_reason].format_map(_Blank({k: v for k, v in context.items() if v is not None}))


def notices(needs_review: bool, rule_assigned: bool, extra: tuple = (), review_notice: Optional[str] = None) -> list[str]:
    out = [review_notice] if review_notice else []
    if needs_review:
        out.append("needs_review")
    if rule_assigned:
        out.append("rule_assigned_verdict")
    out += [n for n in extra if n not in out]
    return out


def build_final_output(*, run_id: str, steps: int,
                       interpretation: Optional[InterpretationResult] = None,
                       check_result: Optional[CheckResult] = None,
                       assignment: Optional[RuleAssignment] = None,
                       extra_notices: tuple = (), connection_summary: Optional[str] = None,
                       review_notice: Optional[str] = None,
                       stop_reason: Optional[str] = None, **message_context) -> FinalOutput:
    """The envelope for one run. Exactly one of: an ok interpretation, a rule assignment, or a stop reason.
    `interpretation` is the answer as the run delivers it (the reviewed one: agent1/nodes.py, delivered_answer, with
    the numbers in its sentences rounded by agent1/rounding.py).
    `extra_notices`: the intake's warnings; `connection_summary`: one line from Agent 3's connection plan;
    `review_notice`: review_flagged_issue or review_unavailable, for an answer the review couldn't settle."""
    needs_review = bool(check_result and check_result.needs_review)
    common = dict(run_id=run_id, needs_review=needs_review, run_folder=f"{run_id}/", steps=steps,
                  connection_summary=connection_summary)
    extra = tuple(extra_notices)

    if stop_reason is None and interpretation is not None and interpretation.status == "ok":
        return FinalOutput(run_status="completed", interpretation=interpretation, verdict_source="agent5",
                           notices=notices(needs_review, False, extra, review_notice), **common)
    if stop_reason is None and assignment is not None:
        return FinalOutput(run_status="completed", interpretation=interpretation, verdict_source="rule_assigned",
                           assigned_verdict=assignment.verdict, assigned_reason=assignment.reason,
                           assigned_confidence=assignment.confidence,
                           notices=notices(needs_review, True, extra), **common)
    if stop_reason is None:
        raise ValueError("a run without an ok interpretation or a rule assignment needs a stop_reason")
    return FinalOutput(run_status="failed" if stop_reason in FAILED_STOP_REASONS else "stopped",
                       interpretation=interpretation, stop_reason=stop_reason,
                       user_message=user_message(stop_reason, **message_context),
                       notices=notices(needs_review, False, extra), **common)


# --------------------------------------------------------------------------
# Several stations in sequence (stage 1)
# --------------------------------------------------------------------------


def sequence_connection_summary(plans: list[tuple[int, Optional[ConnectionPlan]]]) -> Optional[str]:
    """One line per station, 'Step k: ...', for the stations that have a plan."""
    lines = [f"Step {k}: {plan_summary(p)}" for k, p in plans if p is not None]
    return "\n".join(lines) or None


def sequence_output(*, run_id: str, steps: int, needs_review: bool, extra_notices: tuple = (),
                    steps_summary: str, connection_summary: Optional[str]) -> FinalOutput:
    """A completed sequence: no interpretation and no verdict; the notice sequence_facts_only (temporary, removed
    in stage 2), needs_review if any step set it, the intake's warnings."""
    return FinalOutput(run_id=run_id, run_status="completed", needs_review=needs_review,
                       notices=notices(needs_review, False, ("sequence_facts_only", *extra_notices)),
                       run_folder=f"{run_id}/", steps=steps, steps_summary=steps_summary,
                       connection_summary=connection_summary)


def sequence_stop_output(out: FinalOutput, *, step: int, bus: str, total: int, before_steps: bool,
                         needs_review: bool, steps_summary: str, connection_summary: Optional[str]) -> FinalOutput:
    """A stopped sequence: the usual stop envelope (`out`, from build_final_output) with failed_step, the step (or
    the station the up-front check stopped at) and its bus named in the user message, and where the earlier steps'
    results are."""
    if before_steps:
        message = f"Station {step} of {total} (bus {bus}) stopped the up-front check, before any step ran. " + \
            out.user_message
    else:
        message = f"Step {step} of {total} (bus {bus}) stopped the sequence. " + out.user_message
        if step > 1:
            done = "step 1" if step == 2 else f"steps 1 to {step - 1}"
            message += f" The results of the earlier {'step' if step == 2 else 'steps'} ({done}) are in the run folder."
    data = {**out.model_dump(), "user_message": message, "failed_step": FailedStep(step=step, bus=bus).model_dump(),
            "steps_summary": steps_summary, "connection_summary": connection_summary,
            "needs_review": needs_review or out.needs_review}
    data["notices"] = notices(data["needs_review"], False, tuple(n for n in out.notices if n != "needs_review"))
    return FinalOutput.model_validate(data)
