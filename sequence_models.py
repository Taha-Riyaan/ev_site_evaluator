"""The sequence result and its parts: shared by the Orchestrator, the rubric and Agents 5 and 6 (several stations in
sequence; stage 1 2026-12-15, stage 2 2026-12-15).

These models were defined in agent1/models.py in stage 1. Stage 2 gives Agents 5 and 6 a SequenceResult as input,
and agent1/models.py imports Agent 5's models, so they live here (like station.py) and agent1/models.py re-exports
them unchanged.

Stage 2 added: SequenceResult.limits and .caveats (the union of every step's caveats, tagged with their steps, plus
the combined losses_decreased caveat), SequenceStation.power_factor, StepRow.violation_counts (a step's own counts by
label and kind), and StepCheck (a step's Agent 4 result, for the rules).
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from agent3.models import Caveat, Comparison, ConnectionPlan, Label, Limits, Snapshot, ViolationKind, ViolationRow
from agent4.models import CheckWarning

# The final output's notices (Orchestrator contract §4.6). not_reviewed was removed with Agent 6 (2026-12-07);
# sequence_facts_only (stage 1) was removed in stage 2, when a completed sequence got a verdict.
Notice = Literal["review_flagged_issue", "review_unavailable", "needs_review", "rule_assigned_verdict",
                 "level2_power_above_208v"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StepRow(_Strict):
    """One row of steps.json and of the sequence result's step table."""

    step: int
    bus: str
    station_type: str
    total_kw: float
    agent3_status: str
    agent4_outcome: str
    warnings: int
    needs_review: bool
    new: int
    made_worse: int
    resolved: int
    violation_counts: dict[Label, dict[ViolationKind, int]] = Field(
        default_factory=dict, description="Stage 2: the step's own comparison's counts by label and kind (its "
                                          "baseline: the earlier stations). new, made_worse and resolved are their "
                                          "totals.")
    notices: list[Notice] = Field(default_factory=list)
    cost_usd: Optional[float] = None
    cost_notes: list[str] = Field(default_factory=list)


class SequenceRow(ViolationRow):
    """A row of the original-vs-final comparison, with the step that first gave it."""

    first_step: Optional[int] = Field(
        default=None, description="new, made_worse and resolved rows: the first step whose own comparison gave the "
                                  "same element (and node and kind) the same label. Empty when no single step did "
                                  "(the change built up across steps), and for unchanged rows.")


class SequenceComparison(Comparison):
    violation_table: list[SequenceRow]


class SequenceStation(_Strict):
    """One station of a completed sequence, with its bus voltages before any station and after all of them."""

    step: int
    bus: str
    connection: Optional[ConnectionPlan] = None
    power_factor: float = Field(default=1.0, description="Stage 2: the power factor its study assumed (its request's "
                                                         "charger).")
    site_bus_v_pu_original: Optional[dict[str, float]] = Field(default=None, description="Before any station.")
    site_bus_v_pu_final: Optional[dict[str, float]] = Field(default=None, description="With every station.")
    building_bus_v_pu_final: Optional[dict[str, float]] = None
    note: Optional[str] = Field(default=None, description="Why a value is empty (e.g. a voltage table that "
                                                          "couldn't be read).")


class SequenceCaveat(Caveat):
    """A caveat of a sequence (stage 2): one step's Agent 3 caveat, with every step that carries the exact same one
    (code, detail, source and note), or code's caveat on the combined comparison (`steps` empty)."""

    steps: list[int] = Field(default_factory=list, description="The steps whose results carry it. Empty: raised by "
                                                               "code on the original-vs-final comparison.")


class StepCheck(_Strict):
    """One step's Agent 4 result, as the rules read it (stage 2)."""

    step: int
    bus: str
    outcome: str = Field(description="proceed or proceed_with_warnings (a completed step).")
    warnings: list[CheckWarning] = Field(default_factory=list)
    needs_review: bool = False


class SequenceResult(_Strict):
    """runs/<run_id>/sequence/sequence_result.json: the original grid against the grid with every station."""

    run_id: str
    original: Snapshot = Field(description="Step 1's baseline: the feeder without any station.")
    final: Snapshot = Field(description="The last step's with-station result: every station connected.")
    comparison: SequenceComparison = Field(
        description="Agent 3's comparison code on original and final, with the request's limits. Its chosen-bus and "
                    "building-bus deltas are left empty (the two snapshots are at different stations' buses); "
                    "`stations` holds each station's bus voltages.")
    stations: list[SequenceStation]
    step_table: list[StepRow]
    limits: Limits = Field(description="Stage 2: the request's limits (every step's), which the comparison used.")
    caveats: list[SequenceCaveat] = Field(
        default_factory=list, description="Stage 2: every step's caveats (exact duplicates merged, each with its "
                                          "steps), and code's losses_decreased caveat when losses fell from original "
                                          "to final while a tap or capacitor changed.")
