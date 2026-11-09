"""Agent 1 (Orchestrator). Takes the user's form, routes the run through Agents 2-5, and wraps the
answer in the final output. Contract: docs/agent_contracts/agent1_orchestrator.md.

Phase 3 (plain code): intake, the routing table, limits, history and cost, the final output, and the
Agent 5 escalation pieces. Phase 4 wires them into a LangGraph graph.
"""
