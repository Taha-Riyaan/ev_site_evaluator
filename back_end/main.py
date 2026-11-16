"""HTTP API for starting an EV site evaluation."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from agent1.graph import run_evaluation
from agent1.models import EvaluationRequest, FinalOutput

app = FastAPI(title="EV Site Evaluator API")


@app.post("/api/evaluations", response_model=FinalOutput)
async def create_evaluation(request: EvaluationRequest) -> FinalOutput:
    """Run an evaluation and return its final result."""
    state = await run_evaluation(request)
    if state.final_output is None:
        raise RuntimeError("Evaluation finished without producing a final output")
    return state.final_output


app.mount(
    "/",
    StaticFiles(directory=Path(__file__).resolve().parent.parent / "front_end", html=True),
    name="frontend",
)