"""Agent 6 (Reviewer): makes sure the response the user reads is understandable and matches the data.
One LLM review of Agent 5's InterpretationResult; the LLM approves it, edits named editable fields, or
reports a major issue. Code applies the edits to a copy and re-runs Agent 5's checks on it.

Entry point: `agent6.runner.run_reviewer(ReviewRequest) -> ReviewResult`.
Contract: docs/agent_contracts/agent6_reviewer.md.
"""
