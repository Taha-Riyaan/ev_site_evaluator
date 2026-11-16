"""Limits and counters (Orchestrator contract §2.6). Pure functions.

- Agent 3 reruns: at most max_agent3_reruns (1)
- Orchestrator-driven Agent 5 reruns: at most max_agent5_reruns (2)
- total reroutes: at most max_reroutes (3)
A reroute is every move that isn't forward along the normal path (rerun, back_to, wait_and_retry).
It counts against the target agent's own limit (Agents 3 and 5) AND against the total.
Reaching a limit means a move that would take a counter past it; the run then stops with limit_reached.
"""

from __future__ import annotations

from typing import NamedTuple, Optional

from agent1.models import Counters
from agent1.settings import Agent1Settings

REROUTE_ACTIONS = frozenset({"rerun", "back_to", "wait_and_retry"})


class LimitCheck(NamedTuple):
    counters: Counters          # the counters after the move (unchanged if it was refused)
    limit_hit: Optional[str]    # None if the move is allowed, else which limit, e.g. 'agent3 reruns (1)'


def count_move(counters: Counters, action: str, target: Optional[str], settings: Agent1Settings) -> LimitCheck:
    """Count one move. Forward moves and stops are free; a reroute is checked against the limits first."""
    if action not in REROUTE_ACTIONS:
        return LimitCheck(counters, None)
    new = counters.model_copy(update={"reroutes": counters.reroutes + 1})
    if target == "agent3":
        new = new.model_copy(update={"agent3_reruns": counters.agent3_reruns + 1})
    elif target == "agent5":
        new = new.model_copy(update={"agent5_reruns": counters.agent5_reruns + 1})

    if new.agent3_reruns > settings.max_agent3_reruns:
        return LimitCheck(counters, f"Agent 3 reruns ({settings.max_agent3_reruns})")
    if new.agent5_reruns > settings.max_agent5_reruns:
        return LimitCheck(counters, f"Agent 5 reruns ({settings.max_agent5_reruns})")
    if new.reroutes > settings.max_reroutes:
        return LimitCheck(counters, f"total reroutes ({settings.max_reroutes})")
    return LimitCheck(new, None)
