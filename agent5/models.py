"""Agent 5 (Interpreter): input and output models. Contract §5-§9.

- InterpretRequest is what the node wrapper builds from the run state.
- RuleEvaluation, FiredRule, RequiredStatement live in the shared `rubric` module (so the
  Reviewer can import them) and are re-exported here.
- InterpretationSubmission is the LLM's structured output. Per call, `submission_model()` builds
  a subclass whose `verdict` and `confidence` are Literals of only the allowed values, so the
  schema the LLM sees can't express a forbidden choice. Code still checks every submission.
- InterpretationResult is what Agent 5 returns: the accepted submission plus what code fills in.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from agent3.models import GridResult
from agent4.models import CheckResult
from rubric import Confidence, FiredRule, RequiredStatement, RuleEvaluation, Verdict
from station import StationProfile

__all__ = [
    "CONTRACT_VERSION", "InterpretRequest", "RuleEvaluation", "FiredRule", "RequiredStatement", "NamedValue", "Point",
    "LimitingFactor", "StatementText", "InterpretationSubmission", "submission_model", "FailureReport",
    "InterpretationResult",
]

CONTRACT_VERSION = "0.2.0"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", ser_json_inf_nan="constants")


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------


class InterpretRequest(_Strict):
    """What Agent 5 receives. Built by the node wrapper from the run state's slots."""

    run_id: str = Field(description="The run this belongs to.")
    grid_result: GridResult = Field(description="Agent 3's output. Its status must be 'ok'.")
    check_result: CheckResult = Field(description="Agent 4's output. Its outcome must be proceed or proceed_with_warnings.")
    station_profile: StationProfile
    guidance: Optional[str] = Field(
        default=None,
        description="The Orchestrator's corrective note for a rerun. It may only point to data already in the input.",
    )
    llm_model: Optional[str] = Field(
        default=None, description="A model override for this call. Without it: AGENT5_LLM_MODEL, then FLOW_LLM_MODEL.")


# --------------------------------------------------------------------------
# The LLM's structured output
# --------------------------------------------------------------------------


class NamedValue(_Strict):
    """One number a point relies on. (A list of these, not a name -> number map: strict JSON-schema structured
    output can't express a map with free-form keys, and would force it to be empty.)"""

    name: str = Field(description="What the number is, e.g. 'with_charger v_max_pu' or 'line.l115 loading_pct'.")
    value: float = Field(description="Copied EXACTLY as it appears in the input (every digit).")


class Point(_Strict):
    """One point behind the decision."""

    kind: Literal["reason", "risk", "caveat", "context"] = Field(description="What role it played.")
    section: Literal["overall", "relative"] = Field(description="Which assessment section this point supports.")
    text: str = Field(description="One short sentence.")
    values: Optional[list[NamedValue]] = Field(
        default=None, description="The numbers it relies on, each copied EXACTLY as it appears in the input (every digit).")
    in_summary: bool = Field(description="Whether the summary for this section mentions it, or it was factored in without being mentioned.")
    factor_id: Optional[str] = Field(default=None, description="The rubric item it relates to, if any, e.g. 'F-A7' or 'V-A1'.")


class LimitingFactor(_Strict):
    """The main thing driving the verdict. Required for marginal and bad."""

    element: str = Field(description="A node or element exactly as it appears in the input data, e.g. '150r.1' or 'line.l116'.")
    kind: Literal["overvoltage", "undervoltage", "thermal", "other"]
    value: float = Field(description="Its value, copied exactly as in the input.")
    description: str = Field(description="One line.")


class StatementText(_Strict):
    statement_id: str = Field(description="A statement_id from the required statements, e.g. 'R-LIM'.")
    text: str = Field(description="The statement. It may adjust the template's wording but must cover all of its items.")


class InterpretationSubmission(_Strict):
    """The LLM's answer. `verdict` and `confidence` are narrowed per call by submission_model()."""

    verdict: Verdict = Field(description="Your pick, from the allowed verdicts.")
    confidence: Confidence = Field(description="Your pick, from the allowed confidence levels.")
    summary: str = Field(description="OVERALL: the condition of the feeder with the charger connected.")
    relative_summary: str = Field(
        description="RELATIVE: what the charger changed versus baseline, and why those changes support the verdict."
    )
    points: list[Point] = Field(
        description="Every point behind the decision, tagged overall or relative, whether mentioned in that section's summary or not.")
    limiting_factor: Optional[LimitingFactor] = Field(
        default=None, description="Required when the verdict is marginal or bad; optional (usually empty) for good.")
    required_statements: list[StatementText] = Field(description="One entry for every required statement.")


def submission_model(allowed_verdicts: list[str], allowed_confidence: list[str]) -> type[InterpretationSubmission]:
    """InterpretationSubmission with verdict and confidence limited to this call's allowed values.

    The explicit `enum` matters when only one value is allowed (e.g. confidence 'low' after C-5): pydantic then
    writes `const`, which strict JSON-schema mode doesn't support and moves into the description, leaving any
    string allowed. An `enum` survives."""
    return create_model(
        "InterpretationSubmission",
        __base__=InterpretationSubmission,
        __doc__=InterpretationSubmission.__doc__,
        verdict=(Literal[tuple(allowed_verdicts)],
                 Field(description="Your pick: one of " + ", ".join(allowed_verdicts),
                       json_schema_extra={"enum": list(allowed_verdicts)})),
        confidence=(Literal[tuple(allowed_confidence)],
                    Field(description="Your pick: one of " + ", ".join(allowed_confidence),
                          json_schema_extra={"enum": list(allowed_confidence)})),
    )


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


class FailureReport(_Strict):
    """For the Orchestrator's escalation when every attempt failed."""

    failure_type: Literal["service", "output"] = Field(
        description="service: every attempt failed with an API, rate-limit or network error. "
        "output: malformed output, missing fields or a forbidden option on at least one attempt.")
    attempt_errors: list[str] = Field(description="The error from each attempt, in order.")
    last_output: Optional[dict[str, Any]] = Field(default=None, description="What the LLM last returned, if anything.")
    fired_rules: list[FiredRule] = Field(description="So the Orchestrator can fall back to a rule-based verdict.")


class InterpretationResult(_Strict):
    """What Agent 5 returns. References the grid data; it repeats only the numbers its points and rules cite."""

    status: Literal["ok", "failed"]
    verdict: Optional[Verdict] = None
    confidence: Optional[Confidence] = None
    summary: Optional[str] = Field(default=None, description="OVERALL assessment of the feeder with the charger connected.")
    relative_summary: str = Field(
        default="",
        description="RELATIVE assessment of what the charger changed versus baseline. Empty only for legacy saved results.",
    )
    points: list[Point] = Field(default_factory=list)
    limiting_factor: Optional[LimitingFactor] = None
    required_statements: list[StatementText] = Field(default_factory=list)
    rules_applied: list[FiredRule] = Field(description="From RuleEvaluation, filled in by code.")
    allowed_verdicts: list[Verdict] = Field(description="From RuleEvaluation, filled in by code.")
    allowed_confidence: list[Confidence] = Field(description="From RuleEvaluation, filled in by code.")
    followup_request: None = Field(default=None, description="Reserved for later; always empty.")
    failure: Optional[FailureReport] = Field(default=None, description="When failed.")
    attempts: int = Field(ge=0, description="Counted by code.")
    guidance_used: Optional[str] = Field(default=None, description="The guidance this call received, for tracing.")
    llm_model: str = Field(description="The model actually used.")
    contract_version: str = CONTRACT_VERSION

    @model_validator(mode="before")
    @classmethod
    def _legacy_points_are_overall(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not isinstance(data.get("points"), list):
            return data
        migrated = dict(data)
        migrated["points"] = [
            {**point, "section": "overall"} if isinstance(point, dict) and "section" not in point else point
            for point in data["points"]
        ]
        return migrated

    @model_validator(mode="after")
    def _status_consistency(self) -> "InterpretationResult":
        if self.status == "ok":
            missing = [n for n in ("verdict", "confidence", "summary") if getattr(self, n) is None]
            if missing or self.failure is not None:
                raise ValueError(f"status 'ok' needs verdict, confidence and summary and no failure (missing: {missing})")
            if "relative_summary" in self.model_fields_set and not self.relative_summary.strip():
                raise ValueError("status 'ok' needs a non-empty relative_summary")
        elif self.failure is None:
            raise ValueError("status 'failed' needs a failure report")
        return self
