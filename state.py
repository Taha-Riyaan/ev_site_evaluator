"""The LangGraph run state (Orchestrator contract §4.4): one typed slot per agent's output, plus the
counters, the history log and the final output.

- Each slot is written only by its agent's node wrapper (agent1/nodes.py). Agents never see the state.
- Going back to an earlier agent clears every later slot (§2.8). Clearing only goes downstream; the
  files on disk are never touched.
- `review` (Agent 6) and `followups` (option D) exist but are always empty for now.

The fields under "routing bookkeeping" are the Orchestrator's own working values (where to go next,
why the run stopped, the guidance for an Agent 5 rerun); they are not agent outputs.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from agent1.models import Counters, EvaluationRequest, FinalOutput, HistoryEntry, RuleAssignment, StopReason
from agent3.models import GridResult
from agent4.models import CheckResult
from agent5.models import InterpretationResult
from station import StationProfile

# The agents in path order, and the slot each one writes.
AGENT_ORDER: tuple[str, ...] = ("agent3", "agent4", "agent5")
SLOTS: dict[str, str] = {"agent3": "grid_result", "agent4": "check_result", "agent5": "interpretation"}


class StopInfo(BaseModel):
    """Why the run stops, and the values its user_message template needs."""

    model_config = ConfigDict(extra="forbid")

    stop_reason: StopReason
    context: dict[str, Any] = Field(default_factory=dict)


class PendingChoice(BaseModel):
    """An outcome no routing rule matched: the bounded LLM decides what happens next (§2.7)."""

    model_config = ConfigDict(extra="forbid")

    agent: str
    outcome: str
    detail: Optional[str] = None


class RunState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    created_at: datetime
    form: Any = Field(default=None, description="The form as entered (it may be invalid).")
    request: Optional[EvaluationRequest] = Field(default=None, description="The validated form, after intake.")
    station_profile: Optional[StationProfile] = Field(default=None, description="With total_kw and phases filled in.")

    # --- slots: one per agent ---
    grid_result: Optional[GridResult] = None
    check_result: Optional[CheckResult] = None
    interpretation: Optional[InterpretationResult] = None
    review: None = Field(default=None, description="Reserved for Agent 6; always empty for now.")
    followups: list[Any] = Field(default_factory=list, description="Reserved for follow-up studies; always empty for now.")

    counters: Counters = Field(default_factory=Counters)
    history: list[HistoryEntry] = Field(default_factory=list)
    final_output: Optional[FinalOutput] = None

    # --- routing bookkeeping ---
    next_node: Optional[str] = None
    attempts: dict[str, int] = Field(default_factory=dict, description="How many times each agent has run.")
    stop: Optional[StopInfo] = None
    assignment: Optional[RuleAssignment] = None
    pending_choice: Optional[PendingChoice] = None
    agent5_guidance: Optional[str] = None
    agent5_model: Optional[str] = None
    intake_notices: list[str] = Field(default_factory=list, description="Warnings from the intake (e.g. the "
                                                                        "Level 2 power warning) for the final output.")

    # --- load level (D4): set for each level's run by agent1/graph.py run_evaluation_levels; empty otherwise ---
    load_level: Optional[str] = Field(default=None, description="'as_modelled' or the multiplier, e.g. '0.7'. "
                                                                "Empty = as modelled.")
    level_model_file: Optional[str] = Field(
        default=None, description="The generated master Agent 3 studies instead of the form's model file "
                                  "(a level other than as modelled).")


def cleared_after(target: str) -> dict[str, None]:
    """The slot updates for going back to `target`: every slot after it is emptied (§2.8)."""
    later = AGENT_ORDER[AGENT_ORDER.index(target) + 1:] if target in AGENT_ORDER else ()
    return {SLOTS[a]: None for a in later}
