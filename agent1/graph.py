"""The Orchestrator's LangGraph graph (contract §2.3-§2.10), with SQLite checkpointing.

    intake -> agent3 -> agent4 -> agent5 -> agent6 -> finish     (the normal path)
    plus: escalate (Agent 5's ladder), route_llm (the bounded LLM), reruns and back_to moves (including the
    review-driven Agent 5 rerun after Agent 6's first review)

    intake -> sequence_check -> [agent3 -> agent4 -> step_end] x N -> agent5 -> agent6 -> finish
                                                       (several stations; stage 2: one verdict on the sequence)

Every node sets `next_node`; one conditional edge per node follows it. The run ID (Agent 3's format,
<UTC stamp>_<6 hex>) is the checkpoint thread ID, so a run interrupted by a failure can resume with
`resume_evaluation(run_id)` from its last completed step, without paying for Agent 3 again.

    final = (await run_evaluation(form)).final_output
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph

from agent1 import models as m1
from agent1.agents import Agents, default_agents
from agent1.final_output import build_final_output
from agent1.intake import intake
from agent1.load_levels import (
    LEVEL_SETS, LevelRun, LoadLevelError, derived_master, level_label, levels_record, run_id_suffix,
)
from agent1.nodes import Nodes
from agent1.settings import Agent1Settings, load_settings
from agent3 import models as m3
from agent3.runner import utc_stamp
from agent4 import models as m4
from agent5 import models as m5
from agent6 import models as m6
import rubric
import state as st
import station

NODES = ("intake", "sequence_check", "agent3", "agent4", "agent5", "agent6", "escalate", "route_llm", "step_end",
         "finish")
RECURSION_LIMIT = 100  # LangGraph's own step cap; the run's real limits are the counters (§2.6)

# Our model classes, allowed when a checkpoint is loaded (everything else is refused, not just warned about).
_CHECKPOINT_CLASSES = [
    m1.EvaluationRequest, m1.Counters, m1.HistoryEntry, m1.ModelTokens, m1.RuleAssignment, m1.FinalOutput,
    m3.GridResult, m4.CheckResult, m5.InterpretationResult, m6.ReviewResult, m6.Edit, m6.MajorIssue,
    st.RunState, st.StopInfo, st.PendingChoice, station.StationProfile, rubric.FiredRule,
    # several stations in sequence (stage 1)
    m1.StationEntry, m1.FailedStep, m1.StepRecord, m1.StepComparison, m1.ChangedRow, m1.AgentUsage, m1.StepRow,
    m1.SequenceResult, m1.SequenceComparison, m1.SequenceRow, m1.SequenceStation,
    m3.ConnectionPlan, m3.PlannedTransformer, m3.PlannedLoad, m3.PriorStation, m3.Snapshot, m3.ViolationRow,
    m3.TapChange, m4.CheckWarning,
    # stage 2: the sequence result's caveats and limits, the step records' caveats
    m1.SequenceCaveat, m1.StepCheck, m3.Caveat, m3.Limits, m3.VoltageViolation, m3.ThermalViolation,
    m3.VoltageChange,
]
CHECKPOINT_SERDE = JsonPlusSerializer(
    allowed_msgpack_modules=[(c.__module__, c.__name__) for c in _CHECKPOINT_CLASSES])


def new_run_id() -> str:
    return utc_stamp() + "_" + uuid.uuid4().hex[:6]


def build_graph(settings: Agent1Settings, agents: Agents, checkpointer=None):
    nodes = Nodes(settings, agents)
    g = StateGraph(st.RunState)
    for name in NODES:
        g.add_node(name, getattr(nodes, name))
    g.add_edge(START, "intake")
    targets = {n: n for n in NODES if n != "intake"}
    for name in NODES:
        if name != "finish":
            g.add_conditional_edges(name, lambda s: s.next_node, targets)
    g.add_edge("finish", END)
    return g.compile(checkpointer=checkpointer)


@asynccontextmanager
async def sqlite_checkpointer(path: Path) -> AsyncIterator[Any]:
    """LangGraph's async SQLite checkpointer at `path` (the Agent 3 node is async, so the saver must be too)."""
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(str(path)) as conn:
        yield AsyncSqliteSaver(conn, serde=CHECKPOINT_SERDE)


def _config(run_id: str) -> dict:
    return {"configurable": {"thread_id": run_id}, "recursion_limit": RECURSION_LIMIT}


async def run_evaluation(form: Any, *, settings: Optional[Agent1Settings] = None, agents: Optional[Agents] = None,
                         run_id: Optional[str] = None, checkpointer=None, load_level: Optional[str] = None,
                         level_model_file: Optional[str] = None) -> st.RunState:
    """Run one evaluation from the form (a dict, JSON text or an EvaluationRequest). Returns the final run state;
    its `final_output` is the answer. Without a checkpointer, the configured SQLite file is used.
    `load_level` and `level_model_file` are set by run_evaluation_levels() for one level's run."""
    settings = settings or load_settings()
    agents = agents or default_agents(settings)
    run_id = run_id or new_run_id()
    start = st.RunState(run_id=run_id, created_at=datetime.now(timezone.utc), form=form, load_level=load_level,
                        level_model_file=level_model_file)
    if checkpointer is not None:
        graph = build_graph(settings, agents, checkpointer)
        return st.RunState.model_validate(await graph.ainvoke(start, _config(run_id)))
    async with sqlite_checkpointer(settings.checkpoint_file()) as cp:
        graph = build_graph(settings, agents, cp)
        return st.RunState.model_validate(await graph.ainvoke(start, _config(run_id)))


async def resume_evaluation(run_id: str, *, settings: Optional[Agent1Settings] = None,
                            agents: Optional[Agents] = None, checkpointer=None) -> st.RunState:
    """Continue an interrupted run from its last checkpoint. Completed steps are not run again."""
    settings = settings or load_settings()
    agents = agents or default_agents(settings)
    if checkpointer is not None:
        graph = build_graph(settings, agents, checkpointer)
        return st.RunState.model_validate(await graph.ainvoke(None, _config(run_id)))
    async with sqlite_checkpointer(settings.checkpoint_file()) as cp:
        graph = build_graph(settings, agents, cp)
        return st.RunState.model_validate(await graph.ainvoke(None, _config(run_id)))


# --------------------------------------------------------------------------
# Load levels (D4): the whole pipeline once per level
# --------------------------------------------------------------------------


@dataclass
class LevelsOutcome:
    """A load-level evaluation: one complete run per level, or a stop before any level ran (`stopped`)."""

    run_id: str
    level_set: str
    levels: list[LevelRun] = field(default_factory=list)
    record: dict = field(default_factory=dict)                          # what levels.json holds
    stopped: Optional[tuple[m1.FinalOutput, list[m1.HistoryEntry]]] = None


def wants_sequence(form: Any) -> bool:
    """True when the form lists several stations (`stations`): one run through the graph, step after step."""
    if isinstance(form, m1.EvaluationRequest):
        return form.stations is not None
    return isinstance(form, dict) and form.get("stations") is not None


def wants_levels(form: Any) -> bool:
    """True when the form asks for more than one load level (the single-level path stays exactly as it was).
    A sequence of stations never takes this path: with load_levels 'standard' its intake stops it (invalid_input)."""
    if wants_sequence(form):
        return False
    if isinstance(form, m1.EvaluationRequest):
        choice = form.load_levels
    elif isinstance(form, dict):
        choice = form.get("load_levels")
    else:
        return False
    return len(LEVEL_SETS.get(choice, [None])) > 1


def _stop_before_levels(run_id: str, level_set: str, stop_reason: str, settings: Agent1Settings,
                        started: datetime, route: str, **context) -> LevelsOutcome:
    """The parent run stops before any level ran: one orchestrator step, the usual final output and history
    files under runs/<run_id>/orchestrator/, and levels.json with no levels."""
    entry = m1.HistoryEntry(step=1, agent="orchestrator", attempt=1, started_at=started,
                            ended_at=datetime.now(timezone.utc), outcome=stop_reason, route=route)
    out = build_final_output(run_id=run_id, steps=1, stop_reason=stop_reason, **context)
    folder = Path(settings.runs_dir) / run_id / "orchestrator"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "final_output.json").write_text(out.model_dump_json(indent=2), encoding="utf-8")
    (folder / "history.json").write_text(json.dumps([entry.model_dump(mode="json")], indent=2), encoding="utf-8")
    record = {"parent_run_id": run_id, "level_set": level_set, "summary": f"no level ran ({stop_reason})",
              "total_cost_usd": 0.0, "total_cost_notes": [], "stop_reason": stop_reason, "user_message": out.user_message, "levels": []}
    (Path(settings.runs_dir) / run_id / "levels.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return LevelsOutcome(run_id=run_id, level_set=level_set, record=record, stopped=(out, [entry]))


async def run_evaluation_levels(form: Any, *, settings: Optional[Agent1Settings] = None,
                                agents: Optional[Agents] = None, run_id: Optional[str] = None,
                                checkpointer=None) -> LevelsOutcome:
    """Evaluate the site at every load level of the form's level set (LEVEL_SETS), one level after another.

    Each level is a complete, normal run (Agents 3-6) with its own run ID (<run_id>_L100 = as modelled, _L070,
    _L040), run folder and checkpoint, so each can be resumed on its own. For a level other than as modelled,
    Agent 3 studies the level's generated master (agent1/load_levels.py), made from the form's model file. A stop or failure at one level doesn't stop the others. Writes
    runs/<run_id>/levels.json with one row per level and a code-built summary line. No extra LLM call."""
    settings = settings or load_settings()
    agents = agents or default_agents(settings)
    run_id = run_id or new_run_id()
    started = datetime.now(timezone.utc)

    # The same checks the graph's intake does, before anything is generated. A stop here ends the whole run.
    checked = intake(form, settings)
    if not checked.ok:
        ctx = {"detail": checked.detail}
        return _stop_before_levels(run_id, str(form.get("load_levels") if isinstance(form, dict) else "?"),
                                   checked.stop_reason, settings, started,
                                   f"stop: {checked.stop_reason} (load levels: intake)", **ctx)
    request = checked.request
    multipliers = LEVEL_SETS[request.load_levels]

    model_file = request.model_file
    try:
        masters = {m: None if m is None else derived_master(model_file, m, settings=settings).as_posix()
                   for m in multipliers}
    except LoadLevelError as e:
        return _stop_before_levels(run_id, request.load_levels, "invalid_input", settings, started,
                                   "stop: invalid_input (load levels: generated master files)", detail=str(e))

    levels: list[LevelRun] = []
    for m in multipliers:
        lr = LevelRun(multiplier=m, run_id=run_id + run_id_suffix(m), model_file=masters[m] or model_file)
        try:
            lr.state = await run_evaluation(form, settings=settings, agents=agents, run_id=lr.run_id,
                                            checkpointer=checkpointer, load_level=level_label(m),
                                            level_model_file=masters[m])
        except Exception as e:  # this level failed; the others still run, and this one can be resumed by its ID
            lr.error = " ".join(f"{type(e).__name__}: {e}".split())[:300]
        levels.append(lr)

    record = levels_record(run_id, request.load_levels, levels, settings.llm_prices)
    folder = Path(settings.runs_dir) / run_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "levels.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return LevelsOutcome(run_id=run_id, level_set=request.load_levels, levels=levels, record=record)
