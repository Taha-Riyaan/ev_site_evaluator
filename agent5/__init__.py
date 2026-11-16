"""Agent 5 (Interpreter): turns checked grid results into a verdict, confidence, summary, points,
limiting factor and required statements. Code rules out options first (rubric.py); the LLM picks
among what's left; code checks every submission.

Entry point: `agent5.runner.run_interpreter(InterpretRequest) -> InterpretationResult`.
Contract: docs/agent_contracts/agent5_interpreter.md.
"""
