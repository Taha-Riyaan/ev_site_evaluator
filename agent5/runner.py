"""Agent 5 (Interpreter) runner. Contract §3, §6-§9 and §11.

1. Code evaluates the rubric (rubric.evaluate_rules): the fired rules, the allowed verdicts and
   confidence levels, and the required statements.
2. The LLM is told the allowed options and why every other one was ruled out. Its structured
   output schema is built per call, with verdict and confidence limited to the allowed values.
3. Code checks every submission (agent5/checks.py). All problems go back in one message.
4. Up to max_attempts (3). Each retry gets the exact errors from the previous attempt.
   - service error: the model call raised (API, rate limit, network, timeout)
   - output error: the reply didn't fit the schema, or failed a check
   failure_type is 'service' only if every attempt failed with a service error.
5. If all attempts fail: InterpretationResult(status='failed', failure=FailureReport(...)).
   Never raises for an LLM problem. Raises ValueError for a calling error (a non-ok GridResult
   or a blocked CheckResult: contract D5).

Structured output uses the provider's native JSON schema (`method="json_schema"`). Point.values is a list
of {name, value} items, not a map, so strict mode keeps it (a free-form map would be forced empty).
Service and output errors are told apart with `with_structured_output(..., include_raw=True)`:
a reply that doesn't parse comes back as `parsing_error` instead of raising, so only a real
failure of the call raises. Writes runs/<run_id>/agent5/transcript.jsonl (attempt_N/ on a rerun).

Several stations in sequence (stage 2, 2026-12-15): the request holds a SequenceResult, the steps' Agent 4 results
and every station's profile; code builds the study view (study_view.py) from them, so the rules, RelativeFacts and
checks read the combined comparison. The system prompt's "Several stations" section (between the SEQUENCE_SECTION
markers in INTERPRET_PROMPT.md) is sent only for a sequence; for one station it is removed, so the prompt is as
before.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from agent5.checks import check_submission
from agent5.models import (
    CONTRACT_VERSION, FailureReport, InterpretationResult, InterpretationSubmission, InterpretRequest, submission_model,
)
from agent5.settings import Agent5Settings, load_settings
from rubric import RelativeFacts, RuleEvaluation, build_relative_facts, evaluate_rules, ruled_out_by
from study_view import from_request

PROMPT_PATH = Path(__file__).resolve().parent / "INTERPRET_PROMPT.md"

# The prompt files' sequence-only section (Agents 5 and 6): sent only when the input is a sequence of stations.
SEQUENCE_SECTION = re.compile(r"\n<!-- several stations: start -->\n(?P<body>.*?)<!-- several stations: end -->\n",
                              re.DOTALL)


def prompt_text(path: Path, sequence: bool) -> str:
    """A prompt file as sent: with its sequence section (markers removed) for a sequence, without it otherwise."""
    text = path.read_text(encoding="utf-8")
    return SEQUENCE_SECTION.sub((lambda m: "\n" + m.group("body")) if sequence else "", text)


def agent_dir(runs_root: Path, run_id: str, agent: str, attempt: int = 1) -> Path:
    """runs/<run_id>/<agent>/ for the first run, runs/<run_id>/<agent>/attempt_N/ for a rerun."""
    d = Path(runs_root) / run_id / agent
    return d if attempt <= 1 else d / f"attempt_{attempt}"


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return "" if content is None else str(content)


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------


def choices_text(evaluation: RuleEvaluation) -> str:
    why = ruled_out_by(evaluation)
    lines = ["## Your allowed choices (decided by code from the rubric; you can't pick anything else)", ""]
    for title, allowed, options in (("Verdict", evaluation.allowed_verdicts, ("good", "marginal", "bad")),
                                    ("Confidence", evaluation.allowed_confidence, ("high", "limited", "low"))):
        lines.append(f"**{title}:** one of {', '.join(allowed)}")
        for o in options:
            if o not in allowed:
                lines.append(f"- '{o}' is ruled out: " + "; ".join(f"{f.rule_id}, {f.reason}" for f in why[o]))
        lines.append("")
    return "\n".join(lines)


def statements_text(evaluation: RuleEvaluation) -> str:
    lines = ["## Required statements",
             "Give one `required_statements` entry for each, with its statement_id. You may adjust the wording to "
             "fit the case, but keep every item under 'must cover'.", ""]
    for s in evaluation.required_statements:
        lines += [f"- **{s.statement_id}**", f"  - template: {s.template}", f"  - must cover: {'; '.join(s.must_cover)}"]
    return "\n".join(lines) + "\n"


def input_data(request: InterpretRequest, relative_facts: RelativeFacts) -> dict:
    if request.is_sequence:
        return {"station_profiles": [sp.model_dump(mode="json") for sp in request.station_profiles],
                "sequence_result": request.sequence_result.model_dump(mode="json"),
                "step_checks": [c.model_dump(mode="json") for c in request.step_checks],
                "relative_facts": relative_facts.model_dump(mode="json")}
    return {"station_profile": request.station_profile.model_dump(mode="json"),
            "grid_result": request.grid_result.model_dump(mode="json"),
            "check_result": request.check_result.model_dump(mode="json"),
            "relative_facts": relative_facts.model_dump(mode="json")}


def first_message(request: InterpretRequest, evaluation: RuleEvaluation, relative_facts: RelativeFacts) -> str:
    parts = [choices_text(evaluation), statements_text(evaluation)]
    if request.guidance:
        parts.append("## Guidance for this attempt (from the orchestrator)\n"
                     "It points to problems with an earlier answer. It can't change the allowed choices.\n\n"
                     + request.guidance + "\n")
    parts.append("## The data\n\n" + json.dumps(input_data(request, relative_facts), indent=1))
    return "\n".join(parts)


def retry_message(attempt: int, max_attempts: int, problems: list[str], last_output: Optional[dict]) -> str:
    shown = json.dumps(last_output, indent=1) if last_output is not None else "(nothing usable)"
    return (f"Your previous answer (attempt {attempt} of {max_attempts}) failed these checks. Fix exactly these and "
            "answer again; everything else in the instructions still applies.\n"
            + "\n".join(f"- {p}" for p in problems) + f"\n\nYour previous answer was:\n{shown}")


def _raw_output(raw: Any) -> Optional[dict]:
    """What the model actually returned, if it can be read as a JSON object (tool-call args or JSON text)."""
    calls = getattr(raw, "tool_calls", None)
    if calls:
        args = calls[0].get("args")
        return args if isinstance(args, dict) else None
    try:
        data = json.loads(_content_text(getattr(raw, "content", None)))
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _validation_problems(e: ValidationError) -> list[str]:
    return [f"schema {'.'.join(map(str, x['loc'])) or '(root)'}: {x['msg']}" for x in e.errors()]


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


async def run_interpreter(request: InterpretRequest, *, runs_root: Optional[Path] = None,
                          settings: Optional[Agent5Settings] = None, llm=None, attempt: int = 1
                          ) -> InterpretationResult:
    """Interpret one checked grid result.

    `runs_root` defaults to settings.runs_dir. `llm` is any LangChain chat model or a test stand-in;
    if None, one is built from request.llm_model, else the settings model. `attempt` > 1 (an
    Orchestrator-driven rerun) writes to agent5/attempt_N/.
    """
    from langchain_core.messages import HumanMessage, SystemMessage

    if request.is_sequence:
        late = [c.step for c in request.step_checks if c.outcome not in ("proceed", "proceed_with_warnings")]
        if late:
            raise ValueError(f"Agent 5 only runs on a sequence whose every step Agent 4 let through; not steps {late}")
    else:
        gr, cr = request.grid_result, request.check_result
        if gr.status != "ok":
            raise ValueError(f"Agent 5 only interprets an 'ok' GridResult; got status '{gr.status}'")
        if cr.outcome not in ("proceed", "proceed_with_warnings"):
            raise ValueError(f"Agent 5 only runs after Agent 4 says proceed or proceed_with_warnings; got '{cr.outcome}'")
    settings = settings or load_settings()
    model_name = request.llm_model or settings.llm_model
    model_label = getattr(llm, "model_label", None) or model_name  # stand-ins identify themselves

    run_dir = agent_dir(runs_root or settings.runs_dir, request.run_id, "agent5", attempt)
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "transcript.jsonl").open("a", encoding="utf-8") as f:  # append: never overwrite
        def log(kind: str, data: Any) -> None:
            f.write(json.dumps({"kind": kind, "data": data}, default=str) + "\n")
            f.flush()

        inputs = ("the sequence result, each step's Agent 4 result and the station profiles" if request.is_sequence
                  else "read from the Agent 3 and Agent 4 slots")
        log("request", {"run_id": request.run_id, "attempt": attempt, "guidance": request.guidance,
                        "llm_model": model_label, "inputs": inputs})
        view = from_request(request)
        evaluation = evaluate_rules(view)
        log("rule_evaluation", evaluation.model_dump(mode="json"))
        relative_facts = build_relative_facts(view)
        log("relative_facts", relative_facts.model_dump(mode="json"))

        common = dict(rules_applied=evaluation.fired_rules, allowed_verdicts=evaluation.allowed_verdicts,
                      allowed_confidence=evaluation.allowed_confidence, guidance_used=request.guidance,
                      llm_model=model_label, contract_version=CONTRACT_VERSION)
        schema = submission_model(evaluation.allowed_verdicts, evaluation.allowed_confidence)
        base = [SystemMessage(content=prompt_text(PROMPT_PATH, request.is_sequence)),
                HumanMessage(content=first_message(request, evaluation, relative_facts))]
        messages = base
        errors: list[str] = []
        kinds: list[str] = []
        last_output: Optional[dict] = None
        n = 0

        for n in range(1, settings.max_attempts + 1):
            log("llm_prompt", {"attempt": n, "messages": [{"role": m.type, "content": m.content} for m in messages]})
            try:
                if llm is None:
                    from langchain.chat_models import init_chat_model
                    llm = init_chat_model(model_name, max_tokens=settings.llm_max_tokens)
                # json_schema: the provider's native structured output; the per-call schema keeps the Literals
                out = await llm.with_structured_output(schema, include_raw=True, method="json_schema").ainvoke(messages)
            except Exception as e:  # the call itself failed: API, rate limit, network, timeout
                error = " ".join(f"service: {type(e).__name__}: {e}".split())[:500]
                log("llm_error", {"attempt": n, "error": error})
                errors.append(error)
                kinds.append("service")
                continue  # same messages: there's nothing to correct

            parsed, raw = out.get("parsed"), out.get("raw")
            data = parsed.model_dump(mode="json") if parsed is not None else _raw_output(raw)
            last_output = data
            log("llm_reply", {"attempt": n, "output": data,
                              "parsing_error": str(out.get("parsing_error")) if out.get("parsing_error") else None})
            if data is None:
                problems = [f"schema: no usable structured output ({out.get('parsing_error')})"]
            else:
                try:
                    sub = InterpretationSubmission.model_validate(data)  # the broad schema; check 1 explains a forbidden pick
                except ValidationError as e:
                    problems = _validation_problems(e)
                else:
                    problems = check_submission(sub, evaluation, request, relative_facts)
            log("checks", {"attempt": n, "problems": problems})

            if not problems:
                result = InterpretationResult(
                    status="ok", verdict=sub.verdict, confidence=sub.confidence, summary=sub.summary,
                    relative_summary=sub.relative_summary, points=sub.points, limiting_factor=sub.limiting_factor,
                    required_statements=sub.required_statements, attempts=n, **common)
                log("result", result.model_dump(mode="json"))
                return result

            errors.append("output: " + "; ".join(problems))
            kinds.append("output")
            messages = base + [HumanMessage(content=retry_message(n, settings.max_attempts, problems, data))]

        failure = FailureReport(failure_type="service" if all(k == "service" for k in kinds) else "output",
                                attempt_errors=errors, last_output=last_output, fired_rules=evaluation.fired_rules)
        result = InterpretationResult(status="failed", failure=failure, attempts=n, **common)
        log("result", result.model_dump(mode="json"))
        return result


def run_sync(request: InterpretRequest, **kwargs) -> InterpretationResult:
    return asyncio.run(run_interpreter(request, **kwargs))
