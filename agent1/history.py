"""The history log's cost side (Orchestrator contract §4.5). Pure functions.

The log stores tokens only. Cost is worked out from the tokens with the price table in configuration
(FLOW_LLM_PRICES), so a price change never changes the logs.
- A step that used several models is priced per model (from its per-model usage) and summed.
- The cost is empty (None), never zero, if any model the step used is missing from the price table
  (or has no price), or if the tokens are missing.
"""

from __future__ import annotations

from typing import Optional

from agent1.models import HistoryEntry, ModelTokens
from config import ModelPrice


def _price(name: str, tokens: ModelTokens, prices: dict[str, ModelPrice]) -> Optional[float]:
    price = prices.get(name)
    if price is None or price.input_usd_per_mtok is None or price.output_usd_per_mtok is None:
        return None
    return (tokens.input_tokens * price.input_usd_per_mtok + tokens.output_tokens * price.output_usd_per_mtok) / 1_000_000


def step_cost(entry: HistoryEntry, prices: dict[str, ModelPrice]) -> Optional[float]:
    """US dollars for one step, or None if anything needed is missing. A step without an LLM costs None."""
    if entry.tokens_by_model:
        costs = [_price(name, t, prices) for name, t in entry.tokens_by_model.items()]
        return None if any(c is None for c in costs) else sum(costs)
    if entry.llm_model is None or entry.input_tokens is None or entry.output_tokens is None:
        return None
    return _price(entry.llm_model, ModelTokens(input_tokens=entry.input_tokens, output_tokens=entry.output_tokens),
                  prices)


def run_cost(history: list[HistoryEntry], prices: dict[str, ModelPrice]) -> Optional[float]:
    """The total over every step that used an LLM. None if any of those steps can't be priced."""
    llm_steps = [e for e in history if e.input_tokens is not None or e.output_tokens is not None]
    costs = [step_cost(e, prices) for e in llm_steps]
    if any(c is None for c in costs):
        return None
    return sum(costs)
