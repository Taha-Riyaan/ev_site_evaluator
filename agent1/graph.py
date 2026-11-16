"""The Orchestrator's LangGraph graph (contract §2.3-§2.10), with SQLite checkpointing.

    intake -> agent2 -> agent3 -> agent4 -> agent5 -> finish     (the normal path)
    plus: escalate (Agent 5's ladder), route_llm (the bounded LLM), reruns and back_to moves

Every node sets `next_node`; one conditional edge per node follows it. The run ID (Agent 3's format,
<UTC stamp>_<6 hex>) is the checkpoint thread ID, so a run interrupted by a failure can resume with
`resume_evaluation(run_id)` from its last completed step, without paying for Agent 3 again.

    final = (await run_evaluation(form)).final_output
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph

from agent1 import models as m1
from agent1.agents import Agents, default_agents
from agent1.nodes import Nodes
from agent1.settings import Agent1Settings, load_settings
from agent2 import models as m2
from agent3 import models as m3
from agent3.runner import utc_stamp
from agent4 import models as m4
from agent5 import models as m5
import rubric
import state as st
import station

NODES = ("intake", "agent2", "agent3", "agent4", "agent5", "escalate", "route_llm", "finish")
RECURSION_LIMIT = 100  # LangGraph's own step cap; the run's real limits are the counters (§2.6)

# Our model classes, allowed when a checkpoint is loaded (everything else is refused, not just warned about).
_CHECKPOINT_CLASSES = [
    m1.EvaluationRequest, m1.Counters, m1.HistoryEntry, m1.ModelTokens, m1.RuleAssignment, m1.FinalOutput,
    m2.SiteResult, m3.GridResult, m4.CheckResult, m5.InterpretationResult,
    st.RunState, st.StopInfo, st.PendingChoice, station.StationProfile, rubric.FiredRule,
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
                         run_id: Optional[str] = None, checkpointer=None) -> st.RunState:
    """Run one evaluation from the form (a dict, JSON text or an EvaluationRequest). Returns the final run state;
    its `final_output` is the answer. Without a checkpointer, the configured SQLite file is used."""
    settings = settings or load_settings()
    agents = agents or default_agents(settings)
    run_id = run_id or new_run_id()
    start = st.RunState(run_id=run_id, created_at=datetime.now(timezone.utc), form=form)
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
