"""Agent 6 (Reviewer) runner. Contract §3-§9 and §12.

1. Code builds what Agent 5 received: the rule evaluation (with each required statement's must_cover items)
   and RelativeFacts (rubric.py), plus the data itself (agent5.runner.input_data, so the size matches Agent 5's).
2. The LLM gets Agent 5's response (points numbered by their original index), the required statements and the
   data, and answers with a ReviewSubmission: approved, edited (a list of edits to named editable fields) or
   major_issue (a reason).
3. Code checks every submission and applies the edits to a deep copy of Agent 5's result (agent6/checks.py).
   All problems go back in one message.
4. Up to max_attempts (3). Each retry gets the exact errors from the previous attempt.
   - service error: the model call raised (API, rate limit, network, timeout)
   - output error: the reply didn't fit the schema, or failed a check
   failure_type is 'service' only if every attempt failed with a service error.
5. If all attempts fail: ReviewResult(status='failed'). Never raises for an LLM problem. Raises ValueError for a
   calling error (an Agent 5 result whose status isn't 'ok': contract §2).

Structured output: `with_structured_output(ReviewSubmission, include_raw=True, method="json_schema")`, as Agent 5.
Writes runs/<run_id>/agent6/transcript.jsonl (attempt_N/ for pass 2).

Several stations in sequence (stage 2, 2026-12-15): the request carries the sequence fields Agent 5 received; code
builds the same study view, so the rule evaluation, RelativeFacts and Agent 5's checks (run on an edited copy) read
the combined comparison. The prompt's "Several stations" section is sent only for a sequence (as Agent 5's).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from agent5.models import InterpretationResult, InterpretRequest
from agent5.runner import _raw_output, _validation_problems, agent_dir, input_data, prompt_text
from agent6.checks import check_review, field_value
from agent6.models import REVIEWER_VERSION, ReviewRequest, ReviewResult, ReviewSubmission
from agent6.settings import Agent6Settings, load_settings
from rubric import RelativeFacts, RuleEvaluation, build_relative_facts, evaluate_rules
from study_view import from_request

PROMPT_PATH = Path(__file__).resolve().parent / "REVIEW_PROMPT.md"


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------


def response_view(result: InterpretationResult) -> dict:
    """Agent 5's response as the LLM sees it: every field it reviews, points numbered by their original index."""
    data = result.model_dump(mode="json", include={
        "verdict", "confidence", "summary", "relative_summary", "limiting_factor", "points", "required_statements",
        "rules_applied", "allowed_verdicts", "allowed_confidence", "guidance_used"})
    data["points"] = [{"index": i, **p} for i, p in enumerate(data["points"])]
    return data


def statements_text(evaluation: RuleEvaluation) -> str:
    lines = ["## Required statements: what each must still cover after an edit", ""]
    for s in evaluation.required_statements:
        lines += [f"- **{s.statement_id}**: {'; '.join(s.must_cover)}", f"  - code's template: {s.template}"]
    return "\n".join(lines) + "\n"


def pass_text(review_pass: int) -> str:
    if review_pass == 1:
        return "## This review: pass 1\nThe first review of Agent 5's response.\n"
    return ("## This review: pass 2 (the last one)\nAn earlier review found a major issue, and Agent 5 rewrote the "
            "response with that issue as guidance (`guidance_used`). Approve or edit as usual. A major issue now "
            "reroutes nothing: the response goes to the user as Agent 5 wrote it, with a notice that a problem could "
            "not be fixed.\n")


def first_message(request: ReviewRequest, evaluation: RuleEvaluation, relative_facts: RelativeFacts) -> str:
    data = input_data(_interpret_request(request), relative_facts)
    return "\n".join([
        pass_text(request.review_pass),
        "## The response to review (Agent 5's)\nPoints are numbered by `index`; an edit names a point as "
        "points[<index>], by this original number.\n\n" + json.dumps(response_view(request.interpretation), indent=1)
        + "\n",
        statements_text(evaluation),
        "## The data Agent 5 received\n\n" + json.dumps(data, indent=1),
    ])


def retry_message(attempt: int, max_attempts: int, problems: list[str], last_output: Optional[dict]) -> str:
    shown = json.dumps(last_output, indent=1) if last_output is not None else "(nothing usable)"
    return (f"Your previous answer (attempt {attempt} of {max_attempts}) failed these checks. Fix exactly these and "
            "answer again; everything else in the instructions still applies.\n"
            + "\n".join(f"- {p}" for p in problems) + f"\n\nYour previous answer was:\n{shown}")


def _interpret_request(request: ReviewRequest) -> InterpretRequest:
    """Agent 5's input, rebuilt from the review request (for Agent 5's data view and checks)."""
    if request.is_sequence:
        return InterpretRequest(run_id=request.run_id, sequence_result=request.sequence_result,
                                step_checks=request.step_checks, station_profiles=request.station_profiles)
    return InterpretRequest(run_id=request.run_id, grid_result=request.grid_result,
                            check_result=request.check_result, station_profile=request.station_profile)


def edit_log(edits, original: InterpretationResult) -> list[dict]:
    """The edits with their reasons and the old values, for the transcript."""
    return [{"field": e.field, "kind": e.kind, "reason": e.reason, "old": field_value(original, e.field),
             "new": e.new_value} for e in edits]


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


async def run_reviewer(request: ReviewRequest, *, runs_root: Optional[Path] = None,
                       settings: Optional[Agent6Settings] = None, llm=None, attempt: int = 1) -> ReviewResult:
    """Review one Agent 5 response.

    `runs_root` defaults to settings.runs_dir. `llm` is any LangChain chat model or a test stand-in; if None, one
    is built from request.llm_model, else the settings model. `attempt` > 1 (pass 2) writes to agent6/attempt_N/.
    """
    from langchain_core.messages import HumanMessage, SystemMessage

    original = request.interpretation
    if original.status != "ok":
        raise ValueError(f"Agent 6 only reviews an 'ok' InterpretationResult; got status '{original.status}'")
    if not request.is_sequence and request.grid_result.status != "ok":
        raise ValueError(f"Agent 6 needs an 'ok' GridResult; got status '{request.grid_result.status}'")
    settings = settings or load_settings()
    model_name = request.llm_model or settings.llm_model
    model_label = getattr(llm, "model_label", None) or model_name  # stand-ins identify themselves

    run_dir = agent_dir(runs_root or settings.runs_dir, request.run_id, "agent6", attempt)
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "transcript.jsonl").open("a", encoding="utf-8") as f:  # append: never overwrite
        def log(kind: str, data: Any) -> None:
            f.write(json.dumps({"kind": kind, "data": data}, default=str) + "\n")
            f.flush()

        inputs = ("Agent 5's response (below), and the sequence result, the steps' Agent 4 results and the station "
                  "profiles" if request.is_sequence
                  else "Agent 5's response (below), and the Agent 3, Agent 4 and station-profile slots")
        log("request", {"run_id": request.run_id, "attempt": attempt, "review_pass": request.review_pass,
                        "llm_model": model_label, "inputs": inputs})
        log("agent5_response", original.model_dump(mode="json"))
        interpret_request = _interpret_request(request)
        view = from_request(interpret_request)
        evaluation = evaluate_rules(view)
        log("rule_evaluation", evaluation.model_dump(mode="json"))
        relative_facts = build_relative_facts(view)
        log("relative_facts", relative_facts.model_dump(mode="json"))

        common = dict(review_pass=request.review_pass, llm_model=model_label, reviewer_version=REVIEWER_VERSION)
        base = [SystemMessage(content=prompt_text(PROMPT_PATH, request.is_sequence)),
                HumanMessage(content=first_message(request, evaluation, relative_facts))]
        messages = base
        errors: list[str] = []
        kinds: list[str] = []
        n = 0

        for n in range(1, settings.max_attempts + 1):
            log("llm_prompt", {"attempt": n, "messages": [{"role": m.type, "content": m.content} for m in messages]})
            try:
                if llm is None:
                    from langchain.chat_models import init_chat_model
                    llm = init_chat_model(model_name, max_tokens=settings.llm_max_tokens)
                out = await llm.with_structured_output(ReviewSubmission, include_raw=True,
                                                       method="json_schema").ainvoke(messages)
            except Exception as e:  # the call itself failed: API, rate limit, network, timeout
                error = " ".join(f"service: {type(e).__name__}: {e}".split())[:500]
                log("llm_error", {"attempt": n, "error": error})
                errors.append(error)
                kinds.append("service")
                continue  # same messages: there's nothing to correct

            parsed, raw = out.get("parsed"), out.get("raw")
            data = parsed.model_dump(mode="json") if parsed is not None else _raw_output(raw)
            log("llm_reply", {"attempt": n, "output": data,
                              "parsing_error": str(out.get("parsing_error")) if out.get("parsing_error") else None})
            edited = None
            if data is None:
                problems = [f"schema: no usable structured output ({out.get('parsing_error')})"]
            else:
                try:
                    sub = ReviewSubmission.model_validate(data)
                except ValidationError as e:
                    problems = _validation_problems(e)
                else:
                    problems, edited = check_review(sub, original, evaluation, interpret_request, relative_facts)
            log("checks", {"attempt": n, "problems": problems})

            if not problems:
                if sub.outcome == "approved":
                    result = ReviewResult(status="approved", interpretation=original, attempts=n, **common)
                elif sub.outcome == "edited":
                    log("edits", edit_log(sub.edits, original))
                    result = ReviewResult(status="edited", interpretation=edited, edits=sub.edits, attempts=n,
                                          **common)
                else:
                    result = ReviewResult(status="major_issue", issue=sub.issue, attempts=n, **common)
                log("result", result.model_dump(mode="json"))
                return result

            errors.append("output: " + "; ".join(problems))
            kinds.append("output")
            messages = base + [HumanMessage(content=retry_message(n, settings.max_attempts, problems, data))]

        result = ReviewResult(status="failed", failure_type="service" if all(k == "service" for k in kinds) else "output",
                              attempt_errors=errors, attempts=n, **common)
        log("result", result.model_dump(mode="json"))
        return result


def run_sync(request: ReviewRequest, **kwargs) -> ReviewResult:
    return asyncio.run(run_reviewer(request, **kwargs))
