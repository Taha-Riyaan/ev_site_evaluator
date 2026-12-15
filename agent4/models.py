"""Agent 4 (Result Checker): input and output models. Contract §3 and §9.

- CheckRequest is what the node wrapper builds from the run state.
- LLMReviewSubmission is the LLM's structured output (Layer 2). LLMReview adds the model
  actually used, which code fills in (the same split as Agent 3's AgentSubmission / GridResult).
- CheckResult references Agent 3's numbers; it never copies the snapshots or the comparison.

Values are kept exactly as received. NaN and infinities (which C04 exists to catch) are
written to JSON as the constants NaN / Infinity, so a CheckResult holding them still loads back.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent3.models import GridResult
from station import StationProfile

CHECKER_VERSION = "0.3.0"  # 0.2.0 (2026-11-30): the building bus in C04/C10; the connection in the review.
# 0.3.0 (2026-12-15): in a sequence, the review input holds the earlier stations' connection plans

CheckId = Literal["C01", "C02", "C04", "C09", "C10"]
CheckOutcome = Literal["pass", "warn", "fail", "skipped"]
Rating = Literal["plausible", "unsure", "implausible"]
QuestionId = Literal["Q1", "Q2", "Q3"]
QUESTION_IDS: tuple[str, ...] = ("Q1", "Q2", "Q3")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", ser_json_inf_nan="constants")


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------


class CheckRequest(_Strict):
    """What Agent 4 receives. Built by the node wrapper from Agent 3's and the Orchestrator's slots."""

    run_id: str = Field(description="The run this check belongs to, e.g. '20261108T171900Z_4fbe57'.")
    grid_result: GridResult = Field(description="Agent 3's full output. Agent 4 only runs on status 'ok'.")
    station_profile: StationProfile


# --------------------------------------------------------------------------
# Layer 1
# --------------------------------------------------------------------------


class CheckItem(_Strict):
    """The result of one code check."""

    check_id: CheckId
    outcome: CheckOutcome
    detail: str = Field(description="One line, with the numbers.")
    values: dict[str, float] = Field(description="The numbers the check used, exactly as received.")


# --------------------------------------------------------------------------
# Layer 2
# --------------------------------------------------------------------------


class QuestionAnswer(_Strict):
    question_id: QuestionId = Field(
        description="Q1: does the size of the voltage change fit the charger's size and type? "
        "Q2: do the new and worsened violations make sense? Q3: do the numbers form a coherent picture overall?"
    )
    rating: Rating
    reason: str = Field(description="One line, citing numbers from the input only.")


class OverallRating(_Strict):
    rating: Rating
    reason: str = Field(description="One line, citing numbers from the input only.")


class LLMReviewSubmission(_Strict):
    """The LLM's structured output: Q1-Q3, each once, plus an overall rating. No verdict on the site."""

    answers: list[QuestionAnswer] = Field(description="Exactly one answer each for Q1, Q2 and Q3.")
    overall: OverallRating

    @model_validator(mode="after")
    def _one_answer_per_question(self) -> "LLMReviewSubmission":
        ids = [a.question_id for a in self.answers]
        if sorted(ids) != list(QUESTION_IDS):
            raise ValueError(f"answers must hold Q1, Q2 and Q3 exactly once each; got {ids}")
        return self


class LLMReview(LLMReviewSubmission):
    llm_model: str = Field(description="The model actually used. Filled in by code.")


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


class CheckWarning(_Strict):
    """Something the Interpreter must mention. (Named CheckWarning to avoid Python's built-in Warning.)"""

    source: Literal["code", "llm"]
    check_id: str = Field(description="A check (e.g. 'C04') or a question ('Q1'..'Q3', 'overall', 'llm_unavailable').")
    message: str = Field(description="One line, with the numbers.")


class BlockInfo(_Strict):
    failed_checks: list[CheckId]
    reason: str = Field(description="One line.")
    suggested_next: Literal["rerun_grid_agent", "stop"] = Field(description="A suggestion only: the Orchestrator decides.")


class CheckerSettingsUsed(_Strict):
    """The Agent 4 settings in force for this check (contract §4)."""

    llm_model: str
    sanity_v_min_pu: float
    sanity_v_max_pu: float
    v_rise_tolerance_pu: float


class CheckResult(_Strict):
    """What Agent 4 returns. References the grid data in Agent 3's slot; doesn't copy it."""

    outcome: Literal["proceed", "proceed_with_warnings", "blocked"]
    needs_review: bool = Field(description="True if the LLM rated anything 'implausible'. The final answer must show it.")
    code_checks: list[CheckItem] = Field(description="One item per Layer 1 check.")
    llm_review: Optional[LLMReview] = Field(default=None, description="Empty if the LLM call failed.")
    warnings: list[CheckWarning] = Field(default_factory=list, description="Everything the Interpreter must mention.")
    block: Optional[BlockInfo] = Field(default=None, description="Only when blocked.")
    checker_version: str = CHECKER_VERSION
    settings_used: CheckerSettingsUsed

    @model_validator(mode="after")
    def _block_only_when_blocked(self) -> "CheckResult":
        if (self.outcome == "blocked") != (self.block is not None):
            raise ValueError("block must be present if and only if the outcome is 'blocked'")
        return self
