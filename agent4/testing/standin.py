"""Scripted stand-in for Agent 4's LLM review, so the checker can be tested without an API key.

It mimics the part of a LangChain chat model that Agent 4 uses:
`llm.with_structured_output(schema).ainvoke(messages)`.
"""

from __future__ import annotations

from typing import Optional

from agent4.models import LLMReviewSubmission


class ScriptedReviewer:
    """Returns fixed ratings (all 'plausible' unless overridden), or raises, or returns a broken reply.

        ScriptedReviewer()                                  # all plausible
        ScriptedReviewer(ratings={"Q2": "unsure"})          # one question changed
        ScriptedReviewer(ratings={"overall": "implausible"})
        ScriptedReviewer(error=RuntimeError("rate limit"))  # the call fails
        ScriptedReviewer(reply={"answers": [], ...})        # a reply that doesn't fit the schema
    """

    model_label = "scripted-reviewer"

    def __init__(self, ratings: Optional[dict[str, str]] = None, error: Optional[Exception] = None,
                 reply: Optional[dict] = None):
        self.ratings = {"Q1": "plausible", "Q2": "plausible", "Q3": "plausible", "overall": "plausible",
                        **(ratings or {})}
        self.error = error
        self.reply = reply
        self.calls = 0
        self.messages: list = []
        self.schema = None
        self.structured_kwargs: dict = {}

    def with_structured_output(self, schema, **kwargs):
        self.schema = schema
        self.structured_kwargs = kwargs
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        self.messages = list(messages)
        if self.error is not None:
            raise self.error
        if self.reply is not None:
            return self.reply
        return LLMReviewSubmission(
            answers=[{"question_id": q, "rating": self.ratings[q], "reason": f"scripted {self.ratings[q]} for {q}"}
                     for q in ("Q1", "Q2", "Q3")],
            overall={"rating": self.ratings["overall"], "reason": f"scripted {self.ratings['overall']} overall"},
        )
