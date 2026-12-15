"""HTTP API for the EV site evaluator, and the web form (front_end/).

POST /api/evaluations runs one evaluation (the whole pipeline, or every load level for load_levels "standard")
and answers when it has finished, with the FinalOutput of each run, unchanged, plus its steps, token use and cost.
?standin=true uses the free scripted stand-ins (the CLI's --standin): plumbing only, not a real study.

GET /api/form-settings gives the web form the settings it needs (2026-12-15: the most stations in a sequence,
AGENT1_MAX_STATIONS); the intake still checks the number of stations on every run.

POST /api/evaluations/upload is the web form's route: the same evaluation, on a feeder folder the user uploads
(multipart). The folder is saved in runs/<run_id>/feeder/ and the chosen master .dss becomes the form's
model_file, so every agent studies it. The runs folder must be inside FLOW_ALLOWED_ROOTS (the grid tool reads
only files there); this is checked before anything is saved.

Each evaluation runs on its own thread with its own event loop. On Windows, uvicorn's --reload mode uses an
event loop that can't start subprocesses, and Agent 3 starts the PowerMCP server as one; a fresh loop on a
worker thread can. It also keeps the server responsive during a run that takes minutes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path, PurePosixPath
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_serializer

from agent1.agents import Agents
from agent1.graph import LevelsOutcome, new_run_id, run_evaluation, run_evaluation_levels, wants_levels
from agent1.history import run_cost_detail, step_cost_detail
from agent1.load_levels import level_name
from agent1.models import EvaluationRequest, FinalOutput, HistoryEntry
from agent1.settings import Agent1Settings, load_settings
from agent3.models import omit_when_empty
from config import ModelPrice
from derived_models import _under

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
    steps: Optional[dict] = Field(default=None, description=(
        "Several stations in sequence: the content of runs/<run_id>/steps.json (the step table, the original-vs-"
        "final counts, the summary line, the failed step if any). Left out for one station."))

    @model_serializer(mode="wrap")
    def _omit_empty_steps(self, handler):
        return omit_when_empty(handler(self), ("steps",))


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


class FormSettings(_Strict):
    max_stations: int = Field(description="The most stations in a sequence (AGENT1_MAX_STATIONS).")


@app.get("/api/form-settings", response_model=FormSettings)
async def form_settings():
    return FormSettings(max_stations=load_settings().max_stations)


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
                              total_cost_notes=run.cost_notes, steps=getattr(state, "steps_json", None))


@app.post("/api/evaluations", response_model=EvaluationResponse)
async def create_evaluation(request: EvaluationRequest,
                            standin: bool = Query(default=False, description="Free scripted stand-ins: "
                                                                             "plumbing only, not a real study.")):
    """Run an evaluation and answer when it has finished. Invalid forms get 422 before anything runs; a run that
    stops normally answers 200 with its stop reason; an error during the run answers 500 with its message."""
    return await _run(request, standin, load_settings(), new_run_id())


async def _run(request: EvaluationRequest, standin: bool, settings: Agent1Settings, run_id: str):
    agents = None
    if standin:
        from agent1.testing.standins import standin_agents
        agents = standin_agents(settings)
    where = (f"bus {request.bus}" if request.stations is None
             else f"{len(request.stations)} stations: " + ", ".join(s.bus for s in request.stations))
    log.info("evaluation %s started (%s, %s%s)", run_id, where, request.load_levels, ", stand-in" if standin else "")
    try:
        response = await asyncio.to_thread(_evaluate, request, run_id, settings, agents, standin)
    except Exception as e:  # the run itself failed: say what happened and where its files are
        log.exception("evaluation %s failed", run_id)
        return JSONResponse(status_code=500, content={
            "detail": " ".join(f"{type(e).__name__}: {e}".split())[:500], "run_id": run_id,
            "run_folder": str(Path(settings.runs_dir) / run_id)})
    log.info("evaluation %s finished", run_id)
    return response


# --------------------------------------------------------------------------
# The endpoint with an uploaded feeder folder (the web form)
# --------------------------------------------------------------------------

FEEDER_FOLDER = "feeder"  # runs/<run_id>/feeder/


def _relative_paths(paths: list[str]) -> list[PurePosixPath]:
    """The browser's relative paths ('123Bus/sub/x.dss'), checked (no absolute paths, drives or '..') and with the
    chosen folder's own name removed, so its contents go straight into runs/<run_id>/feeder/."""
    parts = []
    for raw in paths:
        p = PurePosixPath(raw.replace("\\", "/"))
        if not raw.strip() or p.is_absolute() or any(x in ("", ".", "..") or ":" in x for x in p.parts):
            raise HTTPException(status_code=400, detail=f"unusable file path in the upload: {raw!r}")
        parts.append(p.parts)
    tops = {pp[0] for pp in parts}
    if len(tops) == 1 and all(len(pp) > 1 for pp in parts):
        parts = [pp[1:] for pp in parts]
    return [PurePosixPath(*pp) for pp in parts]


def _save_feeder(files: list[UploadFile], rel: list[PurePosixPath], dest: Path) -> None:
    root = dest.resolve()
    for upload, r in zip(files, rel):
        target = (dest / r).resolve()
        target.relative_to(root)  # _relative_paths already rules out escapes; belt and braces
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as out:
            shutil.copyfileobj(upload.file, out)


@app.post("/api/evaluations/upload", response_model=EvaluationResponse)
async def create_evaluation_with_feeder(
        form: str = Form(description="The EvaluationRequest as JSON; its model_file is replaced by the upload's."),
        master: str = Form(description="The master .dss file: one of `paths`."),
        paths: list[str] = Form(description="Each file's path inside the chosen folder, in the order of `files`."),
        files: list[UploadFile] = File(description="Every file of the feeder folder."),
        standin: bool = Query(default=False, description="Free scripted stand-ins: plumbing only, not a real study.")):
    """Save the uploaded feeder folder in runs/<run_id>/feeder/ and run the evaluation on its master file. An
    invalid form gets 422 and an unusable upload 400, both before anything is saved or run; otherwise as
    POST /api/evaluations."""
    try:
        request = EvaluationRequest.model_validate(json.loads(form))
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail=f"the form isn't valid JSON: {e}") from e
    except ValidationError as e:
        raise RequestValidationError([{**err, "loc": ("body", *err["loc"])} for err in e.errors(include_url=False)])
    if len(paths) != len(files):
        raise HTTPException(status_code=400, detail=f"{len(files)} files but {len(paths)} paths in the upload")
    if master not in paths:
        raise HTTPException(status_code=400, detail=f"the master file {master!r} isn't in the uploaded folder")
    if not master.lower().endswith(".dss"):
        raise HTTPException(status_code=400, detail=f"the master file must be a .dss file, not {master!r}")
    rel = _relative_paths(paths)

    settings = load_settings()
    run_id = new_run_id()
    dest = Path(settings.runs_dir) / run_id / FEEDER_FOLDER
    if not settings.allowed_roots or not _under(dest, settings.allowed_roots):
        raise HTTPException(status_code=400, detail=(
            f"uploaded feeders are saved in {Path(settings.runs_dir).as_posix()}, which is outside FLOW_ALLOWED_ROOTS "
            f"({settings.allowed_roots}), so the grid tool couldn't read them: add that folder to FLOW_ALLOWED_ROOTS"))
    await asyncio.to_thread(_save_feeder, files, rel, dest)
    model_file = (dest / rel[paths.index(master)]).as_posix()
    log.info("evaluation %s: feeder folder saved (%d files), master %s", run_id, len(files), model_file)
    return await _run(request.model_copy(update={"model_file": model_file}), standin, settings, run_id)


app.mount(
    "/",
    StaticFiles(directory=Path(__file__).resolve().parent.parent / "front_end", html=True),
    name="frontend",
)
