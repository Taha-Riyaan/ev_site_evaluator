"""Agent 4 (Result Checker) runner: Layer 1 (code checks), then Layer 2 (one LLM review),
then the outcome logic (contract §8). Writes runs/<run_id>/agent4/transcript.jsonl.

Stateless: a plain async function with a typed input and output. Agent 4 only runs on an `ok`
GridResult (contract §2); anything else is a calling error and raises ValueError. An LLM
problem never raises: the review is left empty and a warning is added.

Outcome:
1. any Layer 1 fail -> blocked
2. otherwise any warn, any LLM 'unsure' or 'implausible', or the LLM unavailable -> proceed_with_warnings
3. otherwise -> proceed
needs_review is set by any 'implausible' rating. The LLM never blocks.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Optional

from agent4.checks import run_code_checks
from agent4.models import (
    CHECKER_VERSION, BlockInfo, CheckItem, CheckRequest, CheckResult, CheckWarning, CheckerSettingsUsed, LLMReview,
)
from agent4.review import run_review
from agent4.settings import Agent4Settings, load_settings

# Checks whose failure most likely means a run or copying problem in Agent 3 (contract §6).
RERUN_GRID_AGENT_CHECKS = {"C01", "C02", "C04", "C09"}


def agent_dir(runs_root: Path, run_id: str, agent: str, attempt: int = 1) -> Path:
    """runs/<run_id>/<agent>/ for the first run, runs/<run_id>/<agent>/attempt_N/ for a rerun."""
    d = Path(runs_root) / run_id / agent
    return d if attempt <= 1 else d / f"attempt_{attempt}"


def decide(code_checks: list[CheckItem], review: Optional[LLMReview], llm_error: Optional[str],
           settings_used: CheckerSettingsUsed) -> CheckResult:
    """The outcome logic (contract §8). Pure."""
    warnings = [CheckWarning(source="code", check_id=c.check_id, message=c.detail)
                for c in code_checks if c.outcome == "warn"]
    ratings = []
    if review is not None:
        ratings = [(a.question_id, a.rating, a.reason) for a in review.answers]
        ratings.append(("overall", review.overall.rating, review.overall.reason))
        warnings += [CheckWarning(source="llm", check_id=qid, message=f"{rating}: {reason}")
                     for qid, rating, reason in ratings if rating in ("unsure", "implausible")]
    else:
        warnings.append(CheckWarning(source="llm", check_id="llm_unavailable",
                                     message=f"LLM review unavailable: {llm_error or 'no reply'}"))
    needs_review = any(rating == "implausible" for _, rating, _ in ratings)

    failed = [c for c in code_checks if c.outcome == "fail"]
    block = None
    if failed:
        outcome = "blocked"
        ids = [c.check_id for c in failed]
        block = BlockInfo(failed_checks=ids, reason="; ".join(f"{c.check_id}: {c.detail}" for c in failed),
                          suggested_next="rerun_grid_agent" if set(ids) <= RERUN_GRID_AGENT_CHECKS else "stop")
    elif warnings:
        outcome = "proceed_with_warnings"
    else:
        outcome = "proceed"

    return CheckResult(outcome=outcome, needs_review=needs_review, code_checks=code_checks, llm_review=review,
                       warnings=warnings, block=block, checker_version=CHECKER_VERSION, settings_used=settings_used)


async def run_result_checker(request: CheckRequest, *, runs_root: Optional[Path] = None,
                             settings: Optional[Agent4Settings] = None, llm=None, attempt: int = 1,
                             run_dir: Optional[Path] = None) -> CheckResult:
    """Check one Agent 3 result.

    `runs_root` defaults to settings.runs_dir (tests and checklists pass their own folder).
    `llm` is any LangChain chat model, or a test stand-in; if None, one is built from settings.
    `attempt` > 1 writes to agent4/attempt_N/, so a rerun never overwrites the first transcript.
    `run_dir`, if given, is the exact folder to write to instead (like Agent 3's: the Orchestrator passes
    runs/<run_id>/step_NN/agent4/[attempt_N/] for a step of a sequence).
    """
    gr = request.grid_result
    if gr.status != "ok":
        raise ValueError(f"Agent 4 only checks an 'ok' GridResult; got status '{gr.status}' "
                         f"({gr.failed_stage}: {gr.reason}). Route it from Agent 3's own failure report instead.")
    settings = settings or load_settings()
    settings_used = CheckerSettingsUsed(llm_model=settings.llm_model, sanity_v_min_pu=settings.sanity_v_min_pu,
                                        sanity_v_max_pu=settings.sanity_v_max_pu,
                                        v_rise_tolerance_pu=settings.v_rise_tolerance_pu)

    run_dir = Path(run_dir) if run_dir is not None else agent_dir(runs_root or settings.runs_dir, request.run_id,
                                                                  "agent4", attempt)
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "transcript.jsonl").open("a", encoding="utf-8") as f:  # append: never overwrite
        def log(kind: str, data: Any) -> None:
            f.write(json.dumps({"kind": kind, "data": data}, default=str) + "\n")
            f.flush()

        log("request", {"run_id": request.run_id, "attempt": attempt,
                        "station_profile": request.station_profile.model_dump(mode="json"),
                        "grid_result": "read from Agent 3's slot (runs/<run_id>/agent3/)",
                        "settings_used": settings_used.model_dump(mode="json")})
        code_checks = run_code_checks(gr, settings)
        log("code_checks", [c.model_dump(mode="json") for c in code_checks])
        review, error = await run_review(request, code_checks, settings, llm=llm, log=log)
        result = decide(code_checks, review, error, settings_used)
        log("result", result.model_dump(mode="json"))
    return result


def run_sync(request: CheckRequest, **kwargs) -> CheckResult:
    return asyncio.run(run_result_checker(request, **kwargs))
