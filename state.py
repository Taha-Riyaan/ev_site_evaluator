"""The LangGraph run state (Orchestrator contract §4.4): one typed slot per agent's output, plus the
counters, the history log and the final output.

- Each slot is written only by its agent's node wrapper (agent1/nodes.py). Agents never see the state.
- Going back to an earlier agent clears every later slot (§2.8). Clearing only goes downstream; the
  files on disk are never touched.
- `review` holds Agent 6's ReviewResult (since 2026-12-07). `followups` (option D) is always empty for now.

The fields under "routing bookkeeping" are the Orchestrator's own working values (where to go next,
why the run stopped, the guidance for an Agent 5 rerun); they are not agent outputs.

Several stations in sequence (stage 1, 2026-12-15): the fields under "sequence" hold the up-front check's plans,
the current step and the completed steps' records. Going back within a step clears only that step's slots
(`cleared_after`), never `steps` or `sequence_plans`. All empty for a single station.
Stage 2: after the last step, `sequence_result` holds the original-vs-final result Agents 5 and 6 read, and
`current_step` is emptied (Agents 5 and 6 run outside any step). An Agent 5 rerun clears `review` as for one station,
never `steps` or `sequence_result`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from agent1.models import (
    Counters, EvaluationRequest, FinalOutput, HistoryEntry, Notice, RuleAssignment, SequenceResult, StepRecord,
    StopReason,
)
from agent3.models import ConnectionPlan, GridResult, Snapshot
from agent4.models import CheckResult
from agent5.models import InterpretationResult
from agent6.models import ReviewResult
from station import StationProfile

# The agents in path order, and the slot each one writes.
AGENT_ORDER: tuple[str, ...] = ("agent3", "agent4", "agent5", "agent6")
SLOTS: dict[str, str] = {"agent3": "grid_result", "agent4": "check_result", "agent5": "interpretation",
                         "agent6": "review"}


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
    review: Optional[ReviewResult] = Field(default=None, description="Agent 6's output. Cleared when Agent 5 reruns.")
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
    review_pass: Literal[1, 2] = Field(
        default=1, description="The pass of the next Agent 6 review: 2 once the review-driven Agent 5 rerun has been "
                               "ordered (at most one per run), which also marks that Agent 5 run as review-driven.")
    flagged_interpretation: Optional[InterpretationResult] = Field(
        default=None, description="The response Agent 6 flagged on pass 1 (a major issue or a failed review), kept "
                                  "outside the cleared slots: it goes to the user if the review-driven Agent 5 rerun "
                                  "fails, with review_flagged_issue after a major issue or review_unavailable after a "
                                  "failed review.")
    review_notice: Optional[Notice] = Field(
        default=None, description="The review notice for the final output, set by the rule that ends the run.")
    intake_notices: list[str] = Field(default_factory=list, description="Warnings from the intake (e.g. the "
                                                                        "Level 2 power warning) for the final output.")

    # --- load level (D4): set for each level's run by agent1/graph.py run_evaluation_levels; empty otherwise ---
    load_level: Optional[str] = Field(default=None, description="'as_modelled' or the multiplier, e.g. '0.7'. "
                                                                "Empty = as modelled.")
    level_model_file: Optional[str] = Field(
        default=None, description="The generated master Agent 3 studies instead of the form's model file "
                                  "(a level other than as modelled).")

    # --- sequence (several stations, stage 1): empty for a single station ---
    sequence_plans: list[ConnectionPlan] = Field(default_factory=list, description="The up-front check's plans, "
                                                                                    "one per station, in order.")
    current_step: Optional[int] = Field(default=None, description="The step being studied (1-based). Empty: not a "
                                                                  "sequence, or before step 1.")
    steps: list[StepRecord] = Field(default_factory=list, description="The completed steps' records.")
    previous_with_station: Optional[Snapshot] = Field(
        default=None, description="The previous step's with-station result, for the consistency check.")
    first_grid_result: Optional[GridResult] = Field(
        default=None, description="Step 1's result: its baseline is the original grid (the sequence result).")
    precheck_stop_station: Optional[int] = Field(
        default=None, description="The station the up-front check stopped at (1-based), if it stopped.")
    steps_json: Optional[dict[str, Any]] = Field(default=None, description="What runs/<run_id>/steps.json holds "
                                                                           "(written when the run ends).")
    sequence_result: Optional[SequenceResult] = Field(
        default=None, description="Stage 2: after the last step, the original grid against the grid with every station "
                                  "(also in runs/<run_id>/sequence/sequence_result.json). Agents 5 and 6 read it.")

    @property
    def in_sequence(self) -> bool:
        """A sequence of stations that reached the up-front check (its final output is a sequence's)."""
        return (self.request is not None and self.request.is_sequence
                and (self.current_step is not None or self.precheck_stop_station is not None
                     or self.sequence_result is not None))


def cleared_after(target: str) -> dict[str, None]:
    """The slot updates for going back to `target`: every slot after it is emptied (§2.8)."""
    later = AGENT_ORDER[AGENT_ORDER.index(target) + 1:] if target in AGENT_ORDER else ()
    return {SLOTS[a]: None for a in later}
