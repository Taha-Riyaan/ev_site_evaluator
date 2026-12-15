"""The agents the graph calls, as one replaceable bundle (so tests can swap in stand-ins).

Each entry has one fixed shape, and the default adapters call the real agents:
- agent3(GridRequest, run_id=..., run_dir=...) -> GridResult        (Agent 3's run_grid_agent)
- agent4(CheckRequest, runs_root=..., attempt=...[, run_dir=...]) -> CheckResult  (Agent 4's run_result_checker;
  run_dir only in a sequence step: runs/<run_id>/step_NN/agent4/[attempt_N/])
- agent5(InterpretRequest, runs_root=..., attempt=...) -> InterpretationResult
- agent6(ReviewRequest, runs_root=..., attempt=...) -> ReviewResult   (Agent 6's run_reviewer)
- router(RouteQuestion, schema) -> a `schema` instance (or dict)   (the bounded LLM, §2.7)
- sleep(seconds): the wait before a service retry
- sequence_check(list[GridRequest], run_dir=...) -> SequencePlan  (Agent 3's plan_sequence: the up-front check of a
  sequence of stations, code only, no LLM)
The agents stay stateless; only the node wrappers (agent1/nodes.py) touch the run state.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, create_model

from agent1.settings import Agent1Settings
from agent3.models import GridRequest, GridResult
from agent3.runner import SequencePlan
from agent4.models import CheckRequest, CheckResult
from agent5.models import InterpretationResult, InterpretRequest
from agent6.models import ReviewRequest, ReviewResult


class RouteQuestion(BaseModel):
    """What the bounded LLM is asked when no routing rule matches."""

    model_config = ConfigDict(extra="forbid")

    agent: str = Field(description="The agent that just ran.")
    outcome: str = Field(description="Its status or outcome, which no routing rule covers.")
    detail: Optional[str] = Field(default=None, description="Its own one-line reason, if any.")
    allowed_actions: list[str] = Field(description="The only actions that may be chosen.")
    history: list[str] = Field(description="The run so far, one line per step.")


def choice_schema(allowed_actions: list[str]) -> type[BaseModel]:
    """The bounded LLM's structured output, with `action` limited to this call's allowed actions."""
    return create_model(
        "RouteChoice",
        __config__=ConfigDict(extra="forbid"),
        # explicit enum: with a single allowed action pydantic writes `const`, which strict JSON-schema mode drops
        action=(Literal[tuple(allowed_actions)], Field(description="One of: " + ", ".join(allowed_actions),
                                                       json_schema_extra={"enum": list(allowed_actions)})),
        reason=(str, Field(description="One line: why this action.")),
        note=(Optional[str], Field(default=None, description="Only for rerunning agent5: a corrective note that "
                                                             "points to data already in the run, with no new numbers.")),
    )


ROUTER_PROMPT = """You are the router of an EV charging site evaluator. An agent returned an outcome that no routing \
rule covers. Choose what happens next, from the allowed actions only:
- rerun_<agent>: run the agent that just ran again
- back_to_<agent>: go back to an earlier agent; every later result is discarded
- stop: stop the run and report the problem to the user
Reruns cost money and count against the run's limits, so only rerun when it can plausibly help. If unsure, stop. \
Give a one-line reason."""


@dataclass
class Agents:
    agent3: Callable[..., Awaitable[GridResult]]
    agent4: Callable[..., Awaitable[CheckResult]]
    agent5: Callable[..., Awaitable[InterpretationResult]]
    agent6: Callable[..., Awaitable[ReviewResult]]
    router: Callable[[RouteQuestion, type], Awaitable[Any]]
    sleep: Callable[[float], Awaitable[None]] = field(default=asyncio.sleep)
    sequence_check: Optional[Callable[..., Awaitable[SequencePlan]]] = None


def default_agents(settings: Agent1Settings, llm3=None, llm4=None, llm5=None, llm6=None, router_llm=None) -> Agents:
    """The real agents (each with its own settings). The optional llmN are passed through, e.g. stand-ins."""
    from agent3.runner import plan_sequence, run_grid_agent
    from agent3.settings import load_settings as load3
    from agent4.runner import run_result_checker
    from agent4.settings import load_settings as load4
    from agent5.runner import run_interpreter
    from agent5.settings import load_settings as load5
    from agent6.runner import run_reviewer
    from agent6.settings import load_settings as load6

    async def agent3(request: GridRequest, *, run_id: str, run_dir: Path) -> GridResult:
        run = await run_grid_agent(request, load3(), llm=llm3, run_id=run_id, run_dir=run_dir)
        return run.result

    async def agent4(request: CheckRequest, *, runs_root: Path, attempt: int,
                     run_dir: Optional[Path] = None) -> CheckResult:
        return await run_result_checker(request, runs_root=runs_root, settings=load4(), llm=llm4, attempt=attempt,
                                        run_dir=run_dir)

    async def agent5(request: InterpretRequest, *, runs_root: Path, attempt: int) -> InterpretationResult:
        return await run_interpreter(request, runs_root=runs_root, settings=load5(), llm=llm5, attempt=attempt)

    async def agent6(request: ReviewRequest, *, runs_root: Path, attempt: int) -> ReviewResult:
        return await run_reviewer(request, runs_root=runs_root, settings=load6(), llm=llm6, attempt=attempt)

    async def router(question: RouteQuestion, schema: type) -> Any:
        from langchain_core.messages import HumanMessage, SystemMessage
        model = router_llm
        if model is None:
            from langchain.chat_models import init_chat_model
            model = init_chat_model(settings.llm_model, max_tokens=1024)
        return await model.with_structured_output(schema, method="json_schema").ainvoke(
            [SystemMessage(content=ROUTER_PROMPT), HumanMessage(content=json.dumps(question.model_dump(), indent=1))])

    async def sequence_check(requests: list[GridRequest], *, run_dir: Path) -> SequencePlan:
        return await plan_sequence(requests, load3(), run_dir=run_dir)

    return Agents(agent3=agent3, agent4=agent4, agent5=agent5, agent6=agent6, router=router,
                  sequence_check=sequence_check)
