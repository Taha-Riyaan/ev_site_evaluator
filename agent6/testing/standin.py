"""Scripted stand-in for Agent 6's LLM, so the reviewer can be tested without an API key.

It mimics what Agent 6 uses from a LangChain chat model:
`llm.with_structured_output(schema, include_raw=True, method="json_schema").ainvoke(messages)`, which returns
{"raw": AIMessage, "parsed": model or None, "parsing_error": exception or None}.
A reply that doesn't fit the schema comes back as a parsing error, as it would from LangChain; an Exception in the
script is raised (a service error).
"""

from __future__ import annotations

from typing import Optional, Union

from langchain_core.messages import AIMessage
from pydantic import ValidationError

APPROVE = {"outcome": "approved", "edits": [], "issue": None}


class ScriptedResponseReviewer:
    """Plays one scripted reply per call, in order; with no script it approves every time.

        ScriptedResponseReviewer()                                        # approves (any number of calls)
        ScriptedResponseReviewer([edited_dict])                           # one edited review
        ScriptedResponseReviewer([locked_edit_dict, valid_dict])          # fixed on attempt 2
        ScriptedResponseReviewer([RuntimeError("429")] * 3)               # a service failure
    """

    def __init__(self, replies: Optional[list[Union[dict, Exception]]] = None,
                 model_label: Optional[str] = "scripted-response-reviewer"):
        self.replies = None if replies is None else list(replies)
        self.model_label = model_label
        self.calls = 0
        self.prompts: list[list] = []   # the messages of every call
        self.structured_kwargs: dict = {}

    def with_structured_output(self, schema, include_raw: bool = False, **kwargs):
        assert include_raw, "Agent 6 must ask for the raw reply, to tell service and output errors apart"
        self.structured_kwargs = kwargs
        self._schema = schema
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        self.prompts.append(list(messages))
        reply = APPROVE if self.replies is None else self.replies[self.calls - 1]
        if isinstance(reply, Exception):
            raise reply
        raw = AIMessage(content="", tool_calls=[{"name": self._schema.__name__, "args": reply,
                                                 "id": f"call_{self.calls}", "type": "tool_call"}])
        try:
            return {"raw": raw, "parsed": self._schema.model_validate(reply), "parsing_error": None}
        except ValidationError as e:
            return {"raw": raw, "parsed": None, "parsing_error": e}
