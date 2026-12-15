"""Offline tests for Agent 6 (Reviewer). No API key, no LLM, no grid.

    python -m pytest agent6/testing -q

Fixtures: the frozen ok_600 / ok_2400 GridResults, CheckResults from Agent 4's runner with its scripted reviewer,
Agent 5 results from Agent 5's real runner with its scripted stand-in (so each passed Agent 5's checks), and the
planted-problem answers in planted.py. Agent 6's LLM is the scripted ScriptedResponseReviewer.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import ValidationError

from agent4.models import CheckRequest, CheckResult
from agent5.runner import prompt_text
from agent4.runner import run_result_checker
from agent4.settings import load_settings as load_agent4_settings
from agent4.testing.standin import ScriptedReviewer
from agent5.models import InterpretationResult, InterpretRequest
from agent5.runner import run_interpreter
from agent5.settings import load_settings as load_agent5_settings
from agent5.testing.standin import ScriptedInterpreter
from agent5.testing.test_interpreter import valid_2400, valid_600
from agent6.checks import field_value, parse_field
from agent6.models import ReviewRequest, ReviewResult, ReviewSubmission
from agent6.runner import PROMPT_PATH, run_reviewer
from agent6.settings import load_settings
from agent6.testing.planted import PLANTED, Planted
from agent6.testing.standin import APPROVE, ScriptedResponseReviewer
from fixtures import load_grid_result
from rubric import RuleEvaluation, evaluate_rules
from station import StationProfile

S = load_settings()
RUN_ID = "20261207T000000Z_test06"
PROFILES = {"ok_600": StationProfile(station_type="dc_fast", ports=4, kw_per_port=150.0),
            "ok_2400": StationProfile(station_type="dc_fast", ports=16, kw_per_port=150.0)}


@pytest.fixture(scope="module")
def check_results(tmp_path_factory) -> dict[tuple[str, bool], CheckResult]:
    """Agent 4 on each fixture: all plausible, and (for R-C1) with a Q2 'unsure' warning."""
    root = tmp_path_factory.mktemp("agent4_runs")
    out = {}
    for case in PROFILES:
        for warn in (False, True):
            llm = ScriptedReviewer(ratings={"Q2": "unsure"} if warn else None)
            out[case, warn] = asyncio.run(run_result_checker(
                CheckRequest(run_id=RUN_ID, grid_result=load_grid_result(case), station_profile=PROFILES[case]),
                runs_root=root, settings=load_agent4_settings(), llm=llm))
    return out


def interpret_request(case: str, cr: CheckResult) -> InterpretRequest:
    return InterpretRequest(run_id=RUN_ID, grid_result=load_grid_result(case), check_result=cr,
                            station_profile=PROFILES[case])


def evaluation(case: str, cr: CheckResult) -> RuleEvaluation:
    return evaluate_rules(load_grid_result(case), cr, PROFILES[case])


def agent5_result(case: str, cr: CheckResult, answer: dict, tmp_path) -> InterpretationResult:
    """Agent 5's real runner on a scripted answer: the result it returns (it must pass Agent 5's checks)."""
    r = asyncio.run(run_interpreter(interpret_request(case, cr), runs_root=tmp_path / "a5", settings=load_agent5_settings(),
                                    llm=ScriptedInterpreter([answer])))
    assert r.status == "ok" and r.attempts == 1, r.failure
    return r


@pytest.fixture
def r600(check_results, tmp_path) -> InterpretationResult:
    cr = check_results["ok_600", False]
    return agent5_result("ok_600", cr, valid_600(evaluation("ok_600", cr)), tmp_path)


def review_request(r: InterpretationResult, cr: CheckResult, case: str = "ok_600", **kw) -> ReviewRequest:
    return ReviewRequest(run_id=RUN_ID, interpretation=r, grid_result=load_grid_result(case), check_result=cr,
                         station_profile=PROFILES[case], **{"review_pass": 1, **kw})


def review(request: ReviewRequest, llm, tmp_path, **kw) -> ReviewResult:
    return asyncio.run(run_reviewer(request, runs_root=tmp_path, settings=S, llm=llm, **kw))


def edit(field, new_value, kind="clarity", reason="r") -> dict:
    return {"field": field, "new_value": new_value, "kind": kind, "reason": reason}


def edited(*edits) -> dict:
    return {"outcome": "edited", "edits": list(edits), "issue": None}


def locked_view(r: InterpretationResult) -> dict:
    """Everything Agent 6 may never change (contract §6)."""
    return {"verdict": r.verdict, "confidence": r.confidence, "rules_applied": r.rules_applied,
            "allowed": (r.allowed_verdicts, r.allowed_confidence),
            "lf": None if r.limiting_factor is None else r.limiting_factor.model_dump(exclude={"description"}),
            "bookkeeping": (r.status, r.attempts, r.guidance_used, r.llm_model, r.contract_version, r.followup_request),
            "point_locks": [(p.kind, p.values, p.factor_id) for p in r.points]}


# ---------------------------------------------------------------- the three outcomes


def test_approve_returns_agent5_result_unchanged(r600, check_results, tmp_path):
    llm = ScriptedResponseReviewer()
    rr = review(review_request(r600, check_results["ok_600", False]), llm, tmp_path)
    assert (rr.status, rr.attempts, rr.edits, rr.issue, rr.review_pass) == ("approved", 1, [], None, 1)
    assert rr.interpretation == r600 and rr.llm_model == "scripted-response-reviewer" and rr.reviewer_version == "0.1.0"
    assert llm.structured_kwargs == {"method": "json_schema"}          # native structured output, raw reply kept


def test_edit_for_clarity(r600, check_results, tmp_path):
    new = "Voltage stays within limits; the thermal results can't be trusted on placeholder ratings."
    rr = review(review_request(r600, check_results["ok_600", False]),
                ScriptedResponseReviewer([edited(edit("summary", new))]), tmp_path)
    assert rr.status == "edited" and rr.interpretation.summary == new and rr.edits[0].kind == "clarity"
    assert rr.interpretation.model_copy(update={"summary": r600.summary}) == r600      # nothing else changed
    assert r600.summary != new                                                         # Agent 5's result untouched


def test_edit_for_a_factual_slip(r600, check_results, tmp_path):
    new = "Voltage stays between 0.9678 and 1.0497 pu with the charger connected."
    rr = review(review_request(r600, check_results["ok_600", False]),
                ScriptedResponseReviewer([edited(edit("points[0].text", new, "factual"))]), tmp_path)
    assert rr.status == "edited" and rr.interpretation.points[0].text == new
    assert locked_view(rr.interpretation) == locked_view(r600)


def test_a_clearly_incorrect_point_is_removed(r600, check_results, tmp_path):
    rr = review(review_request(r600, check_results["ok_600", False]),
                ScriptedResponseReviewer([edited(edit("points[1].remove", "true", "factual"))]), tmp_path)
    assert rr.status == "edited" and len(rr.interpretation.points) == len(r600.points) - 1
    assert rr.interpretation.points == [r600.points[0], r600.points[2]]


def test_indices_refer_to_the_original_list_and_removals_come_last(r600, check_results, tmp_path):
    rr = review(review_request(r600, check_results["ok_600", False]), ScriptedResponseReviewer([edited(
        edit("points[0].remove", "true", "factual"), edit("points[2].text", "Losses rose (F-A11 context)."),
        edit("points[1].section", "relative", "factual"), edit("points[1].in_summary", "false"))]), tmp_path)
    p = rr.interpretation.points
    assert [x.text for x in p] == [r600.points[1].text, "Losses rose (F-A11 context)."]
    assert (p[0].section, p[0].in_summary) == ("relative", False)


def test_major_issue_has_no_answer(r600, check_results, tmp_path):
    reason = "The relative summary argues from unchanged baseline violations and never names the new ones."
    rr = review(review_request(r600, check_results["ok_600", False]),
                ScriptedResponseReviewer([{"outcome": "major_issue", "edits": [], "issue": {"reason": reason}}]), tmp_path)
    assert (rr.status, rr.interpretation, rr.issue.reason, rr.edits) == ("major_issue", None, reason, [])


def test_other_editable_fields(check_results, tmp_path):
    cr = check_results["ok_2400", False]
    r = agent5_result("ok_2400", cr, valid_2400(evaluation("ok_2400", cr)), tmp_path)
    rr = review(review_request(r, cr, "ok_2400"), ScriptedResponseReviewer([edited(
        edit("relative_summary", "The station creates 1 new service-level undervoltage at its building bus."),
        edit("limiting_factor.description", "The lowest new voltage, at the building bus (0.9491 pu).", "factual"),
        edit("required_statements[R-B4].text", "This verdict covers the requested 2,400 kW station only."))]), tmp_path)
    i = rr.interpretation
    assert rr.status == "edited" and i.limiting_factor.description.startswith("The lowest new voltage")
    assert (i.limiting_factor.element, i.limiting_factor.value) == (r.limiting_factor.element, r.limiting_factor.value)
    assert i.relative_summary.startswith("The station creates") and locked_view(i) == locked_view(r)
    assert next(s.text for s in i.required_statements if s.statement_id == "R-B4").endswith("station only.")


# ---------------------------------------------------------------- check 2: editable fields only, then fixed


@pytest.mark.parametrize("field,expect", [
    ("verdict", "is locked"), ("confidence", "is locked"), ("limiting_factor.value", "is locked"),
    ("limiting_factor.element", "is locked"), ("points[0].values", "is locked"), ("points[0].factor_id", "is locked"),
    ("rules_applied", "is locked"), ("guidance_used", "is locked"),
    ("headline", "isn't an editable field"), ("points[0].colour", "isn't an editable field"),
    ("points[9].text", "there is no point 9"), ("required_statements[R-XX].text", "no required statement 'R-XX'"),
    ("limiting_factor.description", "no limiting factor to describe"),     # good verdict: none
])
def test_a_locked_or_unknown_field_is_rejected_then_fixed(field, expect, r600, check_results, tmp_path):
    good = edited(edit("summary", "Voltage stays within limits."))
    llm = ScriptedResponseReviewer([edited(edit(field, "x")), good])
    rr = review(review_request(r600, check_results["ok_600", False]), llm, tmp_path)
    assert rr.status == "edited" and rr.attempts == 2 and rr.interpretation.summary == "Voltage stays within limits."
    retry = llm.prompts[1][-1].content
    assert f"2 edits[0] field '{field}'" in retry and expect in retry


@pytest.mark.parametrize("bad,expect", [
    (edit("points[0].section", "middle"), "must be 'overall' or 'relative'"),
    (edit("points[0].in_summary", "yes"), "must be 'true' or 'false'"),
    (edit("points[0].remove", "false"), "must be 'true'"),
    (edit("points[0].text", "  "), "is blank"),
])
def test_a_value_that_does_not_fit_the_field_is_rejected(bad, expect, r600, check_results, tmp_path):
    llm = ScriptedResponseReviewer([edited(bad), APPROVE])
    rr = review(review_request(r600, check_results["ok_600", False]), llm, tmp_path)
    assert rr.status == "approved" and rr.attempts == 2 and expect in llm.prompts[1][-1].content


def test_at_most_one_edit_per_field(r600, check_results, tmp_path):
    llm = ScriptedResponseReviewer([edited(edit("summary", "a"), edit(" summary ", "b")), APPROVE])
    review(review_request(r600, check_results["ok_600", False]), llm, tmp_path)
    assert "2 edits[1] field ' summary ': this field is already edited" in llm.prompts[1][-1].content


# ---------------------------------------------------------------- check 3: Agent 5's checks on the edited copy


@pytest.mark.parametrize("bad_edit,expect", [
    (edit("required_statements[R-LIM].text", " "), "check 5 required statement R-LIM is missing or empty"),
    (edit("summary", ""), "check 6 summary is empty"),
    (edit("relative_summary", " "), "check 8 relative_summary is empty"),
    (edit("points[2].remove", "true", "factual"), "check 9 points has no relative-section point"),
    (edit("points[2].section", "overall", "factual"), "check 9 points has no relative-section point"),
])
def test_an_edit_that_breaks_agent5_guarantees_is_rejected_then_fixed(bad_edit, expect, r600, check_results, tmp_path):
    llm = ScriptedResponseReviewer([edited(bad_edit), edited(edit("summary", "Voltage stays within limits."))])
    rr = review(review_request(r600, check_results["ok_600", False]), llm, tmp_path)
    assert rr.status == "edited" and rr.attempts == 2
    assert f"3 the edited response fails the interpreter's {expect}" in llm.prompts[1][-1].content


def test_removing_every_point_fails_check_6(r600, check_results, tmp_path):
    llm = ScriptedResponseReviewer([edited(*[edit(f"points[{i}].remove", "true") for i in range(3)]), APPROVE])
    review(review_request(r600, check_results["ok_600", False]), llm, tmp_path)
    assert "check 6 points is empty" in llm.prompts[1][-1].content


def test_the_r_c1_exception_passes_the_checks(check_results, tmp_path):
    """Agent 6 removes check IDs from R-C1, keeping each warning in plain words (contract §4.2, item 3). Code's
    template has no IDs since 2026-12-07, so the ID is planted in Agent 5's text."""
    cr = check_results["ok_600", True]
    sub = valid_600(evaluation("ok_600", cr))
    for s in sub["required_statements"]:
        if s["statement_id"] == "R-C1":
            s["text"] = "The result checker raised 1 warning. Q2: unsure about the violations."
    r = agent5_result("ok_600", cr, sub, tmp_path)
    assert "Q2" in field_value(r, "required_statements[R-C1].text")
    rr = review(review_request(r, cr), ScriptedResponseReviewer([edited(edit(
        "required_statements[R-C1].text", "The result checker raised 1 warning: it was unsure about the violations."))]),
        tmp_path)
    assert rr.status == "edited" and "Q2" not in field_value(rr.interpretation, "required_statements[R-C1].text")


# ---------------------------------------------------------------- check 1: the outcome and its fields agree


@pytest.mark.parametrize("reply,expect", [
    ({"outcome": "major_issue", "edits": [], "issue": None}, "1 outcome 'major_issue' needs an issue with a reason"),
    ({"outcome": "major_issue", "edits": [], "issue": {"reason": "  "}}, "1 outcome 'major_issue' needs an issue"),
    ({"outcome": "edited", "edits": [], "issue": None}, "1 outcome 'edited' needs at least one edit"),
    ({"outcome": "approved", "edits": [edit("summary", "x")], "issue": None}, "1 outcome 'approved' carries no edits"),
    ({"outcome": "major_issue", "edits": [edit("summary", "x")], "issue": {"reason": "wrong"}},
     "1 outcome 'major_issue' carries no edits"),
    ({"outcome": "approved", "edits": [], "issue": {"reason": "x"}}, "1 issue is only for 'major_issue'"),
])
def test_outcome_and_fields_must_agree(reply, expect, r600, check_results, tmp_path):
    llm = ScriptedResponseReviewer([reply, APPROVE])
    rr = review(review_request(r600, check_results["ok_600", False]), llm, tmp_path)
    assert rr.status == "approved" and rr.attempts == 2 and expect in llm.prompts[1][-1].content


# ---------------------------------------------------------------- failures: output and service


def test_all_attempts_fail_as_output(r600, check_results, tmp_path):
    rr = review(review_request(r600, check_results["ok_600", False]),
                ScriptedResponseReviewer([edited(edit("verdict", "bad"))] * 3), tmp_path)
    assert (rr.status, rr.failure_type, rr.attempts, rr.interpretation) == ("failed", "output", 3, None)
    assert len(rr.attempt_errors) == 3 and all(e.startswith("output: 2 edits[0] field 'verdict' is locked")
                                               for e in rr.attempt_errors)


def test_all_attempts_fail_as_service(r600, check_results, tmp_path):
    rr = review(review_request(r600, check_results["ok_600", False]),
                ScriptedResponseReviewer([RuntimeError("429 rate limit")] * 3), tmp_path)
    assert (rr.status, rr.failure_type, rr.attempts) == ("failed", "service", 3)
    assert rr.attempt_errors[0] == "service: RuntimeError: 429 rate limit"


def test_mixed_failures_are_output(r600, check_results, tmp_path):
    rr = review(review_request(r600, check_results["ok_600", False]), ScriptedResponseReviewer(
        [RuntimeError("timeout"), {"outcome": "maybe", "edits": []}, RuntimeError("timeout")]), tmp_path)
    assert (rr.status, rr.failure_type) == ("failed", "output") and "schema outcome" in rr.attempt_errors[1]


def test_service_error_then_success(r600, check_results, tmp_path):
    llm = ScriptedResponseReviewer([RuntimeError("529 overloaded"), APPROVE])
    rr = review(review_request(r600, check_results["ok_600", False]), llm, tmp_path)
    assert rr.status == "approved" and rr.attempts == 2
    assert llm.prompts[0] == llm.prompts[1]                  # same messages: there was nothing to correct


def test_max_attempts_setting(r600, check_results, tmp_path):
    rr = asyncio.run(run_reviewer(review_request(r600, check_results["ok_600", False]), runs_root=tmp_path,
                                  settings=load_settings(max_attempts=1),
                                  llm=ScriptedResponseReviewer([RuntimeError("x")])))
    assert (rr.status, rr.attempts) == ("failed", 1)


# ---------------------------------------------------------------- the planted problems (contract §13)


@pytest.mark.parametrize("planted", PLANTED, ids=[p.name for p in PLANTED])
def test_planted_problem_passes_agent5_and_is_fixed_by_one_edit(planted: Planted, check_results, tmp_path):
    cr = check_results[planted.case, planted.warnings]
    r = agent5_result(planted.case, cr, planted.answer(evaluation(planted.case, cr)), tmp_path)  # Agent 5 accepts it
    before = field_value(r, planted.fix["field"])
    if planted.problem:
        assert planted.problem in before
    llm = ScriptedResponseReviewer([edited(planted.fix)])
    rr = review(review_request(r, cr, planted.case), llm, tmp_path)
    assert rr.status == "edited" and rr.attempts == 1 and rr.edits[0].kind == planted.fix["kind"]
    after = field_value(rr.interpretation, planted.fix["field"])
    if planted.problem:
        assert planted.problem not in after
    if planted.fixed:
        assert planted.fixed in after
    assert after != before and locked_view(rr.interpretation) == locked_view(r)
    assert json.dumps(r.model_dump(mode="json")["summary"]) in llm.prompts[0][1].content   # the LLM saw the response


def test_point_in_the_wrong_section_moves_to_relative(check_results, tmp_path):
    planted = next(p for p in PLANTED if p.name == "point_in_the_wrong_section")
    cr = check_results[planted.case, planted.warnings]
    r = agent5_result(planted.case, cr, planted.answer(evaluation(planted.case, cr)), tmp_path)
    rr = review(review_request(r, cr, planted.case), ScriptedResponseReviewer([edited(planted.fix)]), tmp_path)
    assert (r.points[1].section, rr.interpretation.points[1].section) == ("overall", "relative")


def test_pre_existing_point_moves_from_overall_to_relative(check_results, tmp_path):
    planted = next(p for p in PLANTED if p.name == "pre_existing_point_in_overall")
    cr = check_results[planted.case, planted.warnings]
    r = agent5_result(planted.case, cr, planted.answer(evaluation(planted.case, cr)), tmp_path)
    rr = review(review_request(r, cr, planted.case), ScriptedResponseReviewer([edited(planted.fix)]), tmp_path)
    assert r.points[1].factor_id == "F-A5"
    assert (r.points[1].section, rr.interpretation.points[1].section) == ("overall", "relative")


def test_a_point_that_only_describes_internal_steps_is_removed_as_clarity(check_results, tmp_path):
    cr = check_results["ok_600", False]
    sub = valid_600(evaluation("ok_600", cr))
    internal = "The result checker found the numbers plausible, with no warnings and no review flag."
    sub["points"].append({"kind": "context", "section": "overall", "in_summary": False, "factor_id": None,
                          "text": internal})
    r = agent5_result("ok_600", cr, sub, tmp_path)                       # Agent 5's checks accept it
    fix = {"field": "points[3].remove", "kind": "clarity", "new_value": "true",
           "reason": "the point only describes the tool's internal checking and says nothing about the site"}
    rr = review(review_request(r, cr, "ok_600"), ScriptedResponseReviewer([edited(fix)]), tmp_path)
    assert rr.status == "edited" and rr.edits[0].kind == "clarity"
    assert [p.text for p in rr.interpretation.points] == [p.text for p in r.points[:3]]


def test_a_coarsely_rounded_data_value_is_approved_unchanged(check_results, tmp_path):
    """'about 179%' for line.l115's 179.40...%: a data value, rounded; the review approves it as it is."""
    cr = check_results["ok_600", False]
    sub = {**valid_600(evaluation("ok_600", cr)),
           "summary": "Voltage stays within limits; line.l115 reaches about 179% on placeholder ratings."}
    r = agent5_result("ok_600", cr, sub, tmp_path)
    rr = review(review_request(r, cr, "ok_600"), ScriptedResponseReviewer([APPROVE]), tmp_path)
    assert rr.status == "approved" and rr.interpretation == r and "about 179%" in rr.interpretation.summary


def test_negative_drop_is_rewritten_and_the_reference_tier_kept(check_results, tmp_path):
    planted = next(p for p in PLANTED if p.name == "negative_drop_keeps_a_reference_tier")
    cr = check_results[planted.case, planted.warnings]
    r = agent5_result(planted.case, cr, planted.answer(evaluation(planted.case, cr)), tmp_path)
    rr = review(review_request(r, cr, planted.case), ScriptedResponseReviewer([edited(planted.fix)]), tmp_path)
    after = rr.interpretation.relative_summary
    assert "fell by 0.0093 pu" in after and "-0.0093" not in after
    assert "ANSI C84.1 Range B (1.05 to 1.058 pu)" in r.relative_summary and "ANSI C84.1 Range B (1.05 to 1.058 pu)" in after


# ---------------------------------------------------------------- calling errors, models, transcript, prompt, schema


def test_a_failed_agent5_result_raises(check_results, tmp_path):
    cr = check_results["ok_600", False]
    failed = asyncio.run(run_interpreter(interpret_request("ok_600", cr), runs_root=tmp_path,
                                         settings=load_agent5_settings(),
                                         llm=ScriptedInterpreter([RuntimeError("x")] * 3)))
    with pytest.raises(ValueError, match="only reviews an 'ok' InterpretationResult"):
        review(review_request(failed, cr), ScriptedResponseReviewer(), tmp_path)


def test_review_result_status_consistency(r600):
    common = dict(review_pass=1, attempts=1, llm_model="m")
    with pytest.raises(ValidationError):
        ReviewResult(status="approved", **common)                                       # no answer
    with pytest.raises(ValidationError):
        ReviewResult(status="major_issue", interpretation=r600, issue={"reason": "x"}, **common)
    with pytest.raises(ValidationError):
        ReviewResult(status="failed", **common)                                         # no failure_type
    with pytest.raises(ValidationError):
        ReviewResult(status="edited", interpretation=r600, **common)                    # no edits
    ok = ReviewResult(status="failed", failure_type="service", attempt_errors=["x"], **common)
    assert ReviewResult.model_validate_json(ok.model_dump_json()) == ok


def test_request_pass_is_1_or_2(r600, check_results):
    with pytest.raises(ValidationError):
        review_request(r600, check_results["ok_600", False], review_pass=3)


def test_transcript_and_pass_2_folder(r600, check_results, tmp_path):
    req = review_request(r600, check_results["ok_600", False])
    review(req, ScriptedResponseReviewer([edited(edit("verdict", "bad")),
                                          edited(edit("summary", "Voltage stays within limits.", reason="why"))]),
           tmp_path)
    review(req.model_copy(update={"review_pass": 2}), ScriptedResponseReviewer(), tmp_path, attempt=2)
    base = tmp_path / RUN_ID / "agent6"
    entries = [json.loads(x) for x in (base / "transcript.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [e["kind"] for e in entries] == ["request", "agent5_response", "rule_evaluation", "relative_facts",
                                            "llm_prompt", "llm_reply", "checks", "llm_prompt", "llm_reply", "checks",
                                            "edits", "result"]
    assert entries[1]["data"]["summary"] == r600.summary                       # Agent 5's original response
    assert entries[10]["data"] == [{"field": "summary", "kind": "clarity", "reason": "why", "old": r600.summary,
                                    "new": "Voltage stays within limits."}]
    assert entries[-1]["data"]["interpretation"]["summary"] == "Voltage stays within limits."   # the final response
    pass2 = [json.loads(x) for x in (base / "attempt_2" / "transcript.jsonl").read_text(encoding="utf-8").splitlines()]
    assert pass2[0]["data"]["review_pass"] == 2 and pass2[-1]["data"]["status"] == "approved"


def test_first_message_holds_the_response_statements_and_data(r600, check_results, tmp_path):
    llm = ScriptedResponseReviewer()
    review(review_request(r600, check_results["ok_600", False], review_pass=2), llm, tmp_path)
    system, first = llm.prompts[0][0].content, llm.prompts[0][1].content
    assert system == prompt_text(PROMPT_PATH, False)                  # one station: without the sequence section
    assert "## Several stations" not in system
    assert "## This review: pass 2 (the last one)" in first and '"index": 2' in first
    assert "- **R-B4**: the verdict covers the requested station only" in first
    assert '"relative_facts"' in first and '"grid_result"' in first and '"check_result"' in first


def test_prompt_states_the_standard():
    text = PROMPT_PATH.read_text(encoding="utf-8")
    for phrase in ("Your default is to approve", "technical reader with a low power-systems background",
                   "don't over-explain", "The R-C1 exception", "Never remove a point for length",
                   "only with the data value it came from right beside it", "about 8% below normal voltage (0.9158 pu)",
                   # after the third live recheck (2026-12-07)
                   "A data value rounded more coarsely is fine and is not an edit",
                   "a point that **only describes the tool's internal steps** and says nothing about the site",
                   "This is for real failures only, and should be rare", "the regulator taps rose",
                   "four regulators tapped up and two tapped down", "You never change the verdict",
                   # added after the first live recheck (2026-12-07)
                   "always belongs in RELATIVE: move it every time it's in OVERALL",
                   "\"82 thermal violations\" becomes \"21 new and 61 made worse thermal violations\"",
                   "wording about the tool's internal steps", "Wording must never clash with the verdict",
                   # after the second live recheck (2026-12-07): code rounds, so no rounding rule
                   "code rounds the numbers in sentences for the reader after your review",
                   "A voltage drop is written as a positive amount with a direction word",
                   "1.05 to 1.058 pu is the \"tolerable, but not for long\" zone", "**not invented facts**",
                   "over the normal rating but under the emergency rating", "a thermal \"row\", the violation \"table\"",
                   "any reason the response gives for them must match `rules_applied`"):
        assert phrase in text, phrase
    for gone in ("pu values to at most 4 decimal places", "Round numbers in sentences"):
        assert gone not in text, gone


def test_schema_survives_the_anthropic_transform():
    """Strict mode: every field survives, enums stay enums, new_value is plain text, and there is no map."""
    from anthropic import transform_schema
    t = transform_schema(ReviewSubmission)
    assert set(t["properties"]) == {"outcome", "edits", "issue"}
    assert t["properties"]["outcome"]["enum"] == ["approved", "edited", "major_issue"]
    e = t["$defs"]["Edit"]["properties"]
    assert set(e) == {"field", "new_value", "kind", "reason"} and e["new_value"]["type"] == "string"
    assert e["kind"]["enum"] == ["clarity", "factual"] and set(t["$defs"]["Edit"]["required"]) == set(e)
    assert set(t["$defs"]["MajorIssue"]["properties"]) == {"reason"}
    assert "additionalProperties\": {" not in json.dumps(t)


def test_parse_field():
    assert parse_field("points[12].in_summary").index == 12
    assert parse_field("required_statements[R-LIM].text").statement_id == "R-LIM"
    assert parse_field("verdict") is None and parse_field("points[-1].text") is None


def test_settings_override(monkeypatch):
    monkeypatch.setenv("AGENT6_LLM_MODEL", "openai:some-model")
    monkeypatch.setenv("AGENT6_MAX_ATTEMPTS", "2")
    s = load_settings()
    assert s.llm_model == "openai:some-model" and s.max_attempts == 2


def test_model_override_is_used(r600, check_results, tmp_path):
    req = review_request(r600, check_results["ok_600", False], llm_model="openai:other-model")
    assert review(req, ScriptedResponseReviewer(model_label=None), tmp_path).llm_model == "openai:other-model"
    req = review_request(r600, check_results["ok_600", False])
    assert review(req, ScriptedResponseReviewer(model_label=None), tmp_path).llm_model == S.llm_model
