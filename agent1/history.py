"""The history log's cost side (Orchestrator contract §4.5). Pure functions.

The log stores tokens only. Cost is worked out from the tokens with the price table in configuration
(FLOW_LLM_PRICES), so a price change never changes the logs.
- A step that used several models is priced per model (from its per-model usage) and summed.
- Input is priced in three parts: uncached (input_tokens minus cache reads and writes), cache reads and cache
  writes, each at its own price. A price field is needed only if the step used those tokens.
- The cost is empty (None), never zero or a partial sum, if any model the step used is missing from the price
  table, or lacks a price it needs, or if the tokens are missing. A missing price comes with a note saying which.
- Pricing never stops a run.
"""

from __future__ import annotations

from typing import Optional

from agent1.models import HistoryEntry, ModelTokens
from config import ModelPrice

Cost = tuple[Optional[float], list[str]]  # (US dollars or None, notes on what price is missing)


def _price(name: str, tokens: ModelTokens, prices: dict[str, ModelPrice]) -> Cost:
    price = prices.get(name)
    if price is None:
        return None, [f"No entry in FLOW_LLM_PRICES for {name}."]
    uncached = tokens.input_tokens - tokens.cache_read_tokens - tokens.cache_write_tokens
    parts = [(uncached, "input_usd_per_mtok"), (tokens.cache_read_tokens, "cache_read_usd_per_mtok"),
             (tokens.cache_write_tokens, "cache_write_usd_per_mtok"), (tokens.output_tokens, "output_usd_per_mtok")]
    used = [(n, field) for n, field in parts if n]
    notes = [f"No {field} in FLOW_LLM_PRICES for {name}." for _, field in used if getattr(price, field) is None]
    if notes:
        return None, notes
    return sum(n * getattr(price, field) for n, field in used) / 1_000_000, []


def step_cost_detail(entry: HistoryEntry, prices: dict[str, ModelPrice]) -> Cost:
    """US dollars for one step and the notes on missing prices. A step without an LLM costs None, with no note."""
    if entry.tokens_by_model:
        priced = [_price(name, t, prices) for name, t in entry.tokens_by_model.items()]
        notes = [n for _, ns in priced for n in ns]
        return (None, notes) if notes else (sum(c for c, _ in priced), [])
    if entry.llm_model is None or entry.input_tokens is None or entry.output_tokens is None:
        return None, []
    return _price(entry.llm_model, ModelTokens(input_tokens=entry.input_tokens, output_tokens=entry.output_tokens),
                  prices)


def run_cost_detail(history: list[HistoryEntry], prices: dict[str, ModelPrice]) -> Cost:
    """The total over every step that used an LLM, and the notes (each once). None if any of those steps
    can't be priced."""
    llm_steps = [e for e in history if e.input_tokens is not None or e.output_tokens is not None]
    priced = [step_cost_detail(e, prices) for e in llm_steps]
    notes = unique_notes(n for _, ns in priced for n in ns)
    if any(c is None for c, _ in priced):
        return None, notes
    return sum(c for c, _ in priced), notes


def step_cost(entry: HistoryEntry, prices: dict[str, ModelPrice]) -> Optional[float]:
    """US dollars for one step, or None if anything needed is missing. A step without an LLM costs None."""
    return step_cost_detail(entry, prices)[0]


def run_cost(history: list[HistoryEntry], prices: dict[str, ModelPrice]) -> Optional[float]:
    """The total over every step that used an LLM. None if any of those steps can't be priced."""
    return run_cost_detail(history, prices)[0]


def unique_notes(notes) -> list[str]:
    """The notes in order, each once."""
    return list(dict.fromkeys(notes))
