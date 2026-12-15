"""Agent 4, Layer 2: one LLM review in a fresh context (contract §7).

The LLM gets the station profile, the charger kW, the connection (Agent 3's connection plan, v0.4.0),
in a sequence the earlier stations' connection plans (checker 0.3.0; the baseline already includes them),
both snapshots, the computed comparison, the caveats and the Layer 1 results, and nothing else (not
Agent 3's transcript or its other run facts).
It answers Q1-Q3 plus an overall rating through structured output (LLMReviewSubmission).

Provider-neutral: LangChain `init_chat_model` with the settings' model string, then
`with_structured_output(..., method="json_schema")`, called asynchronously. Any failure (an exception, or output that
doesn't fit the schema) gives `None` plus the error text; this module never raises for it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Optional

from agent4.models import CheckItem, CheckRequest, LLMReview, LLMReviewSubmission
from agent4.settings import Agent4Settings

PROMPT_PATH = Path(__file__).resolve().parent / "REVIEW_PROMPT.md"


def review_input(request: CheckRequest, code_checks: list[CheckItem]) -> dict:
    """Exactly what the LLM sees (contract §7), as JSON-ready data."""
    gr = request.grid_result
    return {
        "station_profile": request.station_profile.model_dump(mode="json"),
        "charger_kw": gr.request.charger.kw,
        "connection": (gr.run_facts.connection.model_dump(mode="json", exclude={"station_master"})
                       if gr.run_facts.connection is not None else None),
        "baseline": gr.baseline.model_dump(mode="json") if gr.baseline else None,
        "with_charger": gr.with_charger.model_dump(mode="json") if gr.with_charger else None,
        "comparison": gr.comparison.model_dump(mode="json") if gr.comparison else None,
        "caveats": [c.model_dump(mode="json") for c in gr.caveats],
        "code_checks": [c.model_dump(mode="json") for c in code_checks],
        # v0.3.0: a sequence step's earlier stations (their plans, without file paths); left out for one station
        **({"prior_stations": [p.connection.model_dump(mode="json", exclude={"station_master"})
                               for p in gr.request.prior_stations]} if gr.request.prior_stations else {}),
    }


def review_messages(request: CheckRequest, code_checks: list[CheckItem]) -> list:
    from langchain_core.messages import HumanMessage, SystemMessage
    data = json.dumps(review_input(request, code_checks), indent=2)  # NaN stays NaN (json allows it)
    return [
        SystemMessage(content=PROMPT_PATH.read_text(encoding="utf-8")),
        HumanMessage(content="Review these grid study results. Answer Q1, Q2 and Q3, then give the overall rating.\n\n"
                             + data),
    ]


async def run_review(request: CheckRequest, code_checks: list[CheckItem], settings: Agent4Settings,
                     llm=None, log: Callable[[str, Any], None] = lambda k, d: None
                     ) -> tuple[Optional[LLMReview], Optional[str]]:
    """One structured-output call. Returns (review, None) or (None, error text). Never raises."""
    model_label = getattr(llm, "model_label", settings.llm_model)  # stand-ins identify themselves
    try:
        messages = review_messages(request, code_checks)
        log("llm_prompt", [{"role": m.type, "content": m.content} for m in messages])
        if llm is None:
            from langchain.chat_models import init_chat_model
            llm = init_chat_model(settings.llm_model, max_tokens=settings.llm_max_tokens)
        # json_schema: the provider's native structured output (forced tool calling isn't supported on every model)
        reply = await llm.with_structured_output(LLMReviewSubmission, method="json_schema").ainvoke(messages)
        if isinstance(reply, LLMReviewSubmission):
            reply = reply.model_dump()
        submission = LLMReviewSubmission.model_validate(reply)  # also catches a dict that doesn't fit
        log("llm_reply", submission.model_dump(mode="json"))
        return LLMReview(**submission.model_dump(), llm_model=model_label), None
    except Exception as e:  # API, network, rate limit, invalid structured output...
        error = " ".join(f"{type(e).__name__}: {e}".split())[:500]
        log("llm_error", error)
        return None, error
