"""Agent 1 (Orchestrator) models. Orchestrator contract §4.1, §4.4 (counters), §4.5 and §4.6.

RunState itself (§4.4) is built in phase 4 (state.py).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from agent5.models import InterpretationResult
from station import StationProfile

AgentName = Literal["orchestrator", "agent3", "agent4", "agent5", "agent6"]

StopReason = Literal[
    "invalid_input", "setup_problem", "bus_not_found", "phase_mismatch",
    "multiple_service_transformers", "bus_level_not_supported", "station_too_large",
    "charger_not_converged", "base_not_converged", "blocked_by_checker", "limit_reached", "service_unavailable",
    "interpretation_failed", "grid_study_failed",
]
# run_status 'failed' for these; 'stopped' for every other stop reason (contract §4.6, decided in phase 0)
FAILED_STOP_REASONS: frozenset[str] = frozenset(
    {"setup_problem", "service_unavailable", "interpretation_failed", "grid_study_failed"})

# not_reviewed was removed with Agent 6 (2026-12-07); review_flagged_issue and review_unavailable came with it
Notice = Literal["review_flagged_issue", "review_unavailable", "needs_review", "rule_assigned_verdict",
                 "level2_power_above_208v"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------
# The form (§4.1)
# --------------------------------------------------------------------------


NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class EvaluationRequest(_Strict):
    """The user's form: the bus to test, optionally the feeder, and the station."""

    bus: NonEmpty = Field(description="The bus to test, passed to Agent 3 as given (surrounding spaces removed).")
    model_file: Optional[NonEmpty] = Field(
        default=None, description="The feeder's master .dss file. Default: FLOW_DEFAULT_MODEL_FILE.")
    station_profile: StationProfile
    load_levels: Literal["as_modelled", "standard"] = Field(
        default="as_modelled",
        description="'as_modelled': one study at the model's own load level. 'standard': three "
                    "independent studies, as modelled and with the model's loads scaled by 0.7 and 0.4 "
                    "(agent1/load_levels.py: LEVEL_SETS).")


# --------------------------------------------------------------------------
# Counters (§2.6, §4.4) and history (§4.5)
# --------------------------------------------------------------------------


class Counters(_Strict):
    agent3_reruns: int = 0
    agent5_reruns: int = 0
    reroutes: int = 0


class ModelTokens(_Strict):
    input_tokens: int = Field(default=0, description="All input tokens, cache reads and writes included (as "
                                                     "LangChain reports them).")
    output_tokens: int = 0
    cache_read_tokens: int = Field(default=0, description="The part of input_tokens read from the prompt cache.")
    cache_write_tokens: int = Field(default=0, description="The part of input_tokens written to the prompt cache "
                                                           "(5-minute writes).")


class HistoryEntry(_Strict):
    """One step of the run. Token totals, plus the per-model breakdown when one is reported (a step can use
    more than one model, e.g. Agent 5 on an escalation model); cost is priced per model from it."""

    step: int = Field(ge=1, description="Order in the run.")
    agent: AgentName
    attempt: int = Field(ge=1, description="1 for the first run of that agent, 2 for a rerun...")
    started_at: datetime
    ended_at: datetime
    outcome: str = Field(description="The agent's status or outcome.")
    route: str = Field(description="Where the run went next, and the rule that sent it there.")
    input_tokens: Optional[int] = Field(default=None, description="From LangChain's usage report. Empty without an LLM.")
    output_tokens: Optional[int] = None
    llm_model: Optional[str] = Field(
        default=None, description="The model(s) the tokens belong to, as the provider reports them ('a+b' for two).")
    tokens_by_model: Optional[dict[str, ModelTokens]] = Field(
        default=None, description="Per-model usage from LangChain's usage report; FLOW_LLM_PRICES keys on these names.")
    note: Optional[str] = Field(default=None, description="e.g. the guidance used for an Agent 5 rerun.")


# --------------------------------------------------------------------------
# The final output (§4.6)
# --------------------------------------------------------------------------


class RuleAssignment(_Strict):
    """The escalation's last resort (§2.5): only when a violation rule (V-A1 to V-A4) fired."""

    verdict: Literal["bad"] = "bad"
    confidence: Literal["low"] = "low"
    reason: str = Field(description="One line naming the violation rule(s) and the numbers.")


class FinalOutput(_Strict):
    """The envelope around the answer: Agent 5's response as reviewed by Agent 6. The envelope never rewrites it."""

    run_id: str
    run_status: Literal["completed", "stopped", "failed"]
    interpretation: Optional[InterpretationResult] = Field(
        default=None, description="The answer itself: Agent 5's response as Agent 6 approved or edited it (or as Agent 5 "
                                  "wrote it, with a review notice). Unchanged by the envelope.")
    verdict_source: Optional[Literal["agent5", "rule_assigned"]] = None
    assigned_verdict: Optional[Literal["bad"]] = None
    assigned_reason: Optional[str] = None
    assigned_confidence: Optional[Literal["low"]] = None
    needs_review: bool = Field(description="From Agent 4.")
    notices: list[Notice]
    stop_reason: Optional[StopReason] = None
    user_message: Optional[str] = Field(default=None, description="Plain language: what happened and what to do next.")
    connection_summary: Optional[str] = Field(
        default=None, description="One line, built by code from Agent 3's connection plan: where and how the station "
                                  "was connected. Empty when no plan was built (e.g. the run stopped at the bus check).")
    run_folder: str = Field(description="Relative to the runs folder.")
    steps: int = Field(ge=0, description="The number of history entries.")

    @model_validator(mode="after")
    def _consistent(self) -> "FinalOutput":
        assigned = (self.assigned_verdict, self.assigned_reason, self.assigned_confidence)
        if self.run_status == "completed":
            if self.stop_reason is not None or self.verdict_source is None:
                raise ValueError("a completed run has a verdict_source and no stop_reason")
            if self.verdict_source == "agent5" and (self.interpretation is None or self.interpretation.status != "ok"
                                                    or any(a is not None for a in assigned)):
                raise ValueError("verdict_source 'agent5' needs an ok interpretation and no assigned verdict")
            if self.verdict_source == "rule_assigned" and any(a is None for a in assigned):
                raise ValueError("verdict_source 'rule_assigned' needs assigned_verdict, _reason and _confidence")
        else:
            if self.stop_reason is None or not self.user_message:
                raise ValueError("a run without a verdict needs a stop_reason and a user_message")
            if self.verdict_source is not None or any(a is not None for a in assigned):
                raise ValueError("a run without a verdict has no verdict_source or assigned verdict")
            expected = "failed" if self.stop_reason in FAILED_STOP_REASONS else "stopped"
            if self.run_status != expected:
                raise ValueError(f"stop_reason '{self.stop_reason}' means run_status '{expected}'")
        return self
