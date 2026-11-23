"""HTTP API for the EV site evaluator, and the web form (front_end/).

POST /api/evaluations runs one evaluation (the whole pipeline, or every load level for load_levels "standard")
and answers when it has finished, with the FinalOutput of each run, unchanged, plus its steps, token use and cost.
?standin=true uses the free scripted stand-ins (the CLI's --standin): plumbing only, not a real study.

Each evaluation runs on its own thread with its own event loop. On Windows, uvicorn's --reload mode uses an
event loop that can't start subprocesses, and Agent 3 starts the PowerMCP server as one; a fresh loop on a
worker thread can. It also keeps the server responsive during a run that takes minutes.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from agent1.agents import Agents
from agent1.graph import LevelsOutcome, new_run_id, run_evaluation, run_evaluation_levels, wants_levels
from agent1.history import run_cost_detail, step_cost_detail
from agent1.load_levels import level_name
from agent1.models import EvaluationRequest, FinalOutput, HistoryEntry
from agent1.settings import Agent1Settings, load_settings
from config import ModelPrice

log = logging.getLogger("uvicorn.error")  # shows in the uvicorn console

app = FastAPI(title="EV Site Evaluator API")


# --------------------------------------------------------------------------
# The response
# --------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Step(_Strict):
    """One history entry, with its cost from FLOW_LLM_PRICES (empty if a model has no price, or no LLM ran)."""

    step: int
    agent: str
    attempt: int
    outcome: str
    route: str
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    llm_model: Optional[str] = None
    cost_usd: Optional[float] = None
    cost_notes: list[str] = Field(default_factory=list, description="Why cost_usd is empty: a missing price.")
    note: Optional[str] = None


class RunResult(_Strict):
    """One run: the whole evaluation, or one load level of it."""

    run_id: str
    level: Optional[str] = Field(default=None, description="The load level ('as modelled', '0.7'...); "
                                                           "empty for a single-level evaluation.")
    final_output: Optional[FinalOutput] = Field(default=None, description="Unchanged. Empty only if this level's "
                                                                          "run ended with an error.")
    error: Optional[str] = Field(default=None, description="The error that ended this level's run, if any.")
    steps: list[Step] = Field(default_factory=list)
    cost_usd: Optional[float] = Field(default=None, description="Empty if any LLM step can't be priced.")
    cost_notes: list[str] = Field(default_factory=list, description="The steps' cost notes, each once.")
    run_folder: str = Field(description="Where the run's files are on the server.")


class EvaluationResponse(_Strict):
    run_id: str
    test_mode: bool = Field(description="True for a stand-in run: scripted results, not a real study.")
    runs: list[RunResult] = Field(description="One run, or one per load level.")
    levels_summary: Optional[str] = Field(default=None, description="The code-built summary line, for load levels.")
    total_cost_usd: Optional[float] = Field(default=None, description="Empty if any LLM step can't be priced.")
    total_cost_notes: list[str] = Field(default_factory=list, description="Why total_cost_usd is empty.")


def _steps(history: list[HistoryEntry], prices: dict[str, ModelPrice]) -> list[Step]:
    steps = []
    for e in history:
        cost, notes = step_cost_detail(e, prices)
        steps.append(Step(step=e.step, agent=e.agent, attempt=e.attempt, outcome=e.outcome, route=e.route,
                          input_tokens=e.input_tokens, output_tokens=e.output_tokens, llm_model=e.llm_model,
                          cost_usd=cost, cost_notes=notes, note=e.note))
    return steps


def _run_result(run_id: str, final: Optional[FinalOutput], history: list[HistoryEntry], settings: Agent1Settings,
                level: Optional[str] = None, error: Optional[str] = None) -> RunResult:
    prices = settings.llm_prices
    cost, notes = run_cost_detail(history, prices) if history else (None, [])
    return RunResult(run_id=run_id, level=level, final_output=final, error=error, steps=_steps(history, prices),
                     cost_usd=cost, cost_notes=notes, run_folder=str(Path(settings.runs_dir) / run_id))


def _levels_response(outcome: LevelsOutcome, settings: Agent1Settings, test_mode: bool) -> EvaluationResponse:
    if outcome.stopped is not None:  # stopped before any level ran (e.g. invalid input)
        final, history = outcome.stopped
        run = _run_result(outcome.run_id, final, history, settings)
        return EvaluationResponse(run_id=outcome.run_id, test_mode=test_mode, runs=[run],
                                  levels_summary=outcome.record.get("summary"), total_cost_usd=run.cost_usd,
                                  total_cost_notes=run.cost_notes)
    runs = [_run_result(lr.run_id, lr.state.final_output if lr.state else None, lr.state.history if lr.state else [],
                        settings, level=level_name(lr.multiplier), error=lr.error) for lr in outcome.levels]
    return EvaluationResponse(run_id=outcome.run_id, test_mode=test_mode, runs=runs,
                              levels_summary=outcome.record["summary"],
                              total_cost_usd=outcome.record["total_cost_usd"],
                              total_cost_notes=outcome.record.get("total_cost_notes", []))


# --------------------------------------------------------------------------
# The endpoint
# --------------------------------------------------------------------------


def _evaluate(request: EvaluationRequest, run_id: str, settings: Agent1Settings,
              agents: Optional[Agents], test_mode: bool) -> EvaluationResponse:
    """Runs on a worker thread, in its own event loop (see the module docstring)."""
    if wants_levels(request):
        outcome = asyncio.run(run_evaluation_levels(request, settings=settings, agents=agents, run_id=run_id))
        return _levels_response(outcome, settings, test_mode)
    state = asyncio.run(run_evaluation(request, settings=settings, agents=agents, run_id=run_id))
    if state.final_output is None:
        raise RuntimeError("the evaluation finished without a final output")
    run = _run_result(run_id, state.final_output, state.history, settings)
    return EvaluationResponse(run_id=run_id, test_mode=test_mode, runs=[run], total_cost_usd=run.cost_usd,
                              total_cost_notes=run.cost_notes)


@app.post("/api/evaluations", response_model=EvaluationResponse)
async def create_evaluation(request: EvaluationRequest,
                            standin: bool = Query(default=False, description="Free scripted stand-ins: "
                                                                             "plumbing only, not a real study.")):
    """Run an evaluation and answer when it has finished. Invalid forms get 422 before anything runs; a run that
    stops normally answers 200 with its stop reason; an error during the run answers 500 with its message."""
    settings = load_settings()
    agents = None
    if standin:
        from agent1.testing.standins import standin_agents
        agents = standin_agents(settings)
    run_id = new_run_id()
    log.info("evaluation %s started (bus %s, %s%s)", run_id, request.bus, request.load_levels,
             ", stand-in" if standin else "")
    try:
        response = await asyncio.to_thread(_evaluate, request, run_id, settings, agents, standin)
    except Exception as e:  # the run itself failed: say what happened and where its files are
        log.exception("evaluation %s failed", run_id)
        return JSONResponse(status_code=500, content={
            "detail": " ".join(f"{type(e).__name__}: {e}".split())[:500], "run_id": run_id,
            "run_folder": str(Path(settings.runs_dir) / run_id)})
    log.info("evaluation %s finished", run_id)
    return response


app.mount(
    "/",
    StaticFiles(directory=Path(__file__).resolve().parent.parent / "front_end", html=True),
    name="frontend",
)
