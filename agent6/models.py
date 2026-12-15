"""Agent 6 (Reviewer): input and output models. Contract §3, §7 and §9.

- ReviewRequest is what the node wrapper builds from the run state.
- ReviewSubmission (with Edit and MajorIssue) is the LLM's structured output. The LLM never returns a
  response: it names edits to editable fields, and code applies them to a copy of Agent 5's result
  (agent6/edits.py), so a locked field can't be written.
- ReviewResult is what Agent 6 returns.

Strict JSON-schema mode (Agent 5 contract §15): no free-form maps and no single-value `const`. Edit.new_value is
plain text for every field: 'overall' / 'relative' for a section, 'true' / 'false' for in_summary, 'true' for
remove. Code checks the value against the field (check 2), so no union type is needed in the schema.

Several stations in sequence (stage 2, 2026-12-15): ReviewRequest takes the same optional sequence fields as Agent 5's
InterpretRequest (sequence_result, step_checks, station_profiles) instead of the one-station fields.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from agent3.models import GridResult, omit_when_empty
from agent4.models import CheckResult
from agent5.models import SEQUENCE_FIELDS, InterpretationResult, check_one_kind
from sequence_models import SequenceResult, StepCheck
from station import StationProfile

__all__ = ["REVIEWER_VERSION", "ReviewRequest", "Edit", "MajorIssue", "ReviewSubmission", "ReviewResult"]

REVIEWER_VERSION = "0.1.0"

ReviewStatus = Literal["approved", "edited", "major_issue", "failed"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", ser_json_inf_nan="constants")


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------


class ReviewRequest(_Strict):
    """What Agent 6 receives. Built by the node wrapper from the run state's slots."""

    run_id: str = Field(description="The run this belongs to.")
    interpretation: InterpretationResult = Field(description="Agent 5's response to review. Its status must be 'ok'.")
    grid_result: Optional[GridResult] = Field(
        default=None, description="One station: Agent 3's output: the data the text is checked against.")
    check_result: Optional[CheckResult] = Field(
        default=None, description="One station: Agent 4's output: its warnings must be mentioned (R-C1).")
    station_profile: Optional[StationProfile] = Field(default=None, description="One station: its profile.")
    sequence_result: Optional[SequenceResult] = Field(
        default=None, description="A sequence: the original grid against the grid with every station (as Agent 5 "
                                  "received it). Not with the one-station fields.")
    step_checks: list[StepCheck] = Field(default_factory=list, description="A sequence: each step's Agent 4 result.")
    station_profiles: list[StationProfile] = Field(default_factory=list,
                                                   description="A sequence: every station's profile, in step order.")
    review_pass: Literal[1, 2] = Field(
        description="1 on the first review; 2 when reviewing Agent 5's rerun after a major issue. On pass 2 a major "
                    "issue reroutes nothing.")
    llm_model: Optional[str] = Field(
        default=None, description="A model override for this call. Without it: AGENT6_LLM_MODEL, then FLOW_LLM_MODEL.")

    @model_validator(mode="after")
    def _one_kind(self) -> "ReviewRequest":
        check_one_kind(self)
        return self

    @model_serializer(mode="wrap")
    def _omit_sequence_fields(self, handler):
        data = omit_when_empty(handler(self), SEQUENCE_FIELDS)
        if self.sequence_result is not None:
            data = {k: v for k, v in data.items() if k not in ("grid_result", "check_result", "station_profile")}
        return data

    @property
    def is_sequence(self) -> bool:
        return self.sequence_result is not None


# --------------------------------------------------------------------------
# The LLM's structured output
# --------------------------------------------------------------------------


class Edit(_Strict):
    """One change to one editable field of Agent 5's response."""

    field: str = Field(
        description="The editable field: summary, relative_summary, points[<index>].text, points[<index>].section, "
                    "points[<index>].in_summary, points[<index>].remove, limiting_factor.description, "
                    "required_statements[<statement_id>].text. Indices refer to the original list of points.")
    new_value: str = Field(
        description="The replacement text. For .section: 'overall' or 'relative'. For .in_summary: 'true' or 'false'. "
                    "For .remove: 'true'.")
    kind: Literal["clarity", "factual"] = Field(
        description="clarity: verbosity, confusing or AI-facing language. factual: a small factual slip, or a clearly "
                    "incorrect point removed.")
    reason: str = Field(description="One line: what was wrong. For the run folder only; never shown to the user.")


class MajorIssue(_Strict):
    """Why the response is wrong in substance. The reason becomes Agent 5's guidance for a rerun."""

    reason: str = Field(
        description="One or two lines naming what is wrong, pointing only to data already in the input. No new facts "
                    "or numbers; a number, if cited, copied exactly from the data.")


class ReviewSubmission(_Strict):
    """The LLM's answer: approve (B), edit (A) or report a major issue (C)."""

    outcome: Literal["approved", "edited", "major_issue"] = Field(
        description="approved: clear and correct as written (the default). edited: one or more problems fixed by the "
                    "edits. major_issue: wrong in substance; can't be fixed by rewording.")
    edits: list[Edit] = Field(
        description="One entry per changed field when edited, at most one per field. Empty for approved and "
                    "major_issue.")
    issue: Optional[MajorIssue] = Field(default=None, description="Only for major_issue; empty otherwise.")


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


class ReviewResult(_Strict):
    """What Agent 6 returns. Only `interpretation` (and a notice, where one applies) reaches the user."""

    status: ReviewStatus = Field(description="The outcome; 'failed' after all attempts fail.")
    interpretation: Optional[InterpretationResult] = Field(
        default=None, description="The response that goes to the user: Agent 5's result when approved, the edited "
                                  "copy when edited. Empty for major_issue and failed.")
    edits: list[Edit] = Field(default_factory=list, description="The edits applied, with reasons. Run folder only.")
    issue: Optional[MajorIssue] = Field(default=None, description="When major_issue.")
    review_pass: Literal[1, 2] = Field(description="From the request.")
    attempts: int = Field(ge=0, description="Counted by code.")
    failure_type: Optional[Literal["service", "output"]] = Field(
        default=None, description="When failed. 'service' only if every attempt failed with a service error.")
    attempt_errors: list[str] = Field(default_factory=list, description="When failed: the error from each attempt.")
    llm_model: str = Field(description="The model actually used.")
    reviewer_version: str = REVIEWER_VERSION

    @model_validator(mode="after")
    def _status_consistency(self) -> "ReviewResult":
        has_answer = self.interpretation is not None
        if self.status in ("approved", "edited"):
            if not has_answer or self.interpretation.status != "ok":
                raise ValueError(f"status '{self.status}' needs an ok interpretation")
            if self.issue is not None or self.failure_type is not None:
                raise ValueError(f"status '{self.status}' has no issue and no failure_type")
            if (self.status == "edited") != bool(self.edits):
                raise ValueError("'edited' needs at least one edit; 'approved' has none")
        elif self.status == "major_issue":
            if has_answer or self.edits or self.issue is None or self.failure_type is not None:
                raise ValueError("status 'major_issue' needs an issue, and no interpretation, edits or failure_type")
        else:  # failed
            if has_answer or self.edits or self.issue is not None or self.failure_type is None:
                raise ValueError("status 'failed' needs a failure_type, and no interpretation, edits or issue")
        return self
