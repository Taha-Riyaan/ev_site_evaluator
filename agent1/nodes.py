"""The LangGraph node wrappers (Orchestrator contract §2.3-§2.10).

A wrapper is the only code that touches the run state. It reads what its agent needs, builds the
agent's input, calls the agent, writes the output to that agent's own slot, decides the next step
from the routing table, and appends a HistoryEntry. The agents stay stateless.

Each node returns a partial state update, including `next_node`, which the graph's conditional
edges follow. Token use is captured around every agent call with LangChain's usage-metadata
callback, without changing any agent.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from langchain_core.callbacks import get_usage_metadata_callback

from agent1.agents import Agents, RouteQuestion, choice_schema
from agent1.escalation import guidance_for, note_numbers_not_in_run, rule_assignment
from agent1.final_output import build_final_output, describe_failure
from agent1.intake import grid_request, intake, site_request
from agent1.limits import count_move
from agent1.models import HistoryEntry, ModelTokens
from agent1.routing import lookup, route_text
from agent1.settings import Agent1Settings
from agent4.models import CheckRequest
from agent5.models import InterpretRequest
from state import AGENT_ORDER, PendingChoice, RunState, StopInfo, cleared_after

# When the bounded LLM stops the run (or its call fails): the stop reason, by the agent that just ran.
LLM_STOP_REASON = {"orchestrator": "invalid_input", "agent2": "site_not_resolved", "agent3": "grid_study_failed",
                   "agent4": "blocked_by_checker", "agent5": "interpretation_failed"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def agent_dir(runs_root: Path, run_id: str, agent: str, attempt: int = 1) -> Path:
    """runs/<run_id>/<agent>/ for the first run, runs/<run_id>/<agent>/attempt_N/ for a rerun."""
    d = Path(runs_root) / run_id / agent
    return d if attempt <= 1 else d / f"attempt_{attempt}"


class _Usage:
    def __init__(self):
        self.tokens: dict[str, Any] = {}


@contextmanager
def token_usage() -> Iterator[_Usage]:
    """Collects LLM token use inside the block. Empty if no LangChain chat model was called (e.g. stand-ins)."""
    out = _Usage()
    with get_usage_metadata_callback() as cb:
        yield out
    usage = cb.usage_metadata
    if usage:
        by_model = {name: ModelTokens(input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0))
                    for name, u in sorted(usage.items())}
        out.tokens = {"input_tokens": sum(t.input_tokens for t in by_model.values()),
                      "output_tokens": sum(t.output_tokens for t in by_model.values()),
                      "llm_model": "+".join(by_model), "tokens_by_model": by_model}


class Nodes:
    def __init__(self, settings: Agent1Settings, agents: Agents):
        self.settings = settings
        self.agents = agents

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _mode(state: RunState) -> str:
        if state.request is not None:
            return state.request.mode
        form = state.form if isinstance(state.form, dict) else {}
        return form.get("mode") if form.get("mode") in ("developer", "demo") else "developer"

    @staticmethod
    def _entry(state: RunState, agent: str, attempt: int, started: datetime, outcome: str, route: str,
               tokens: Optional[dict] = None, note: Optional[str] = None) -> HistoryEntry:
        return HistoryEntry(step=len(state.history) + 1, agent=agent, attempt=attempt, started_at=started,
                            ended_at=_now(), outcome=outcome, route=route, note=note, **(tokens or {}))

    @staticmethod
    def _attempt(state: RunState, agent: str) -> tuple[int, dict[str, int]]:
        n = state.attempts.get(agent, 0) + 1
        return n, {**state.attempts, agent: n}

    async def _act(self, state: RunState, *, action: str, target: Optional[str], route: str, agent: str,
                   outcome: str, stop_reason: Optional[str] = None, on_limit: str = "limit_reached",
                   ctx: Optional[dict] = None, detail: Optional[str] = None) -> tuple[dict, str]:
        """Carry out one routing action. Returns (state updates, route text for the history)."""
        ctx = dict(ctx or {})
        if action == "next_agent":
            return {"next_node": "finish" if target == "end" else target}, route
        if action == "stop":
            return {"stop": StopInfo(stop_reason=stop_reason, context=ctx), "next_node": "finish"}, route
        if action == "escalate":
            return {"next_node": "escalate"}, route
        # rerun / back_to / wait_and_retry: a reroute, checked against the limits
        check = count_move(state.counters, action, target, self.settings)
        if check.limit_hit:
            ctx.update(limit=check.limit_hit, last_failure=describe_failure(agent, outcome, detail))
            ctx.setdefault("detail", detail)
            return ({"stop": StopInfo(stop_reason=on_limit, context=ctx), "next_node": "finish"},
                    f"{route}; limit reached: {check.limit_hit} -> stop: {on_limit}")
        if action == "wait_and_retry":
            await self.agents.sleep(self.settings.retry_wait_seconds)
        return {"counters": check.counters, "next_node": target, **cleared_after(target)}, route

    async def _follow_table(self, state: RunState, agent: str, outcome: str, *, ctx: dict,
                            detail: Optional[str] = None, **facts) -> tuple[dict, str]:
        rule = lookup(agent, outcome, mode=self._mode(state), **facts)
        if rule is None:  # no rule: the bounded LLM decides
            return ({"pending_choice": PendingChoice(agent=agent, outcome=outcome, detail=detail),
                     "next_node": "route_llm"}, "-> route_llm (no matching rule)")
        return await self._act(state, action=rule.action, target=rule.target, route=route_text(rule), agent=agent,
                               outcome=outcome, stop_reason=rule.stop_reason, on_limit=rule.on_limit, ctx=ctx,
                               detail=detail)

    # ------------------------------------------------------------------ intake (the orchestrator itself)

    async def intake(self, state: RunState) -> dict:
        started = _now()
        result = intake(state.form, self.settings)
        updates: dict = {"request": result.request, "station_profile": result.profile}
        outcome = "ok" if result.ok else result.stop_reason
        ctx = {"detail": result.detail}
        if result.profile is not None:
            ctx.update(station_type=result.profile.station_type, phases=result.profile.phases)

        # ---- HUMAN CHECKPOINT (§2.10), off by default (AGENT1_HUMAN_CHECKPOINT) -------------------------
        # The place to confirm the parsed input with the user before the grid run. It only applies once the
        # free-text front end exists; until then there is nothing to confirm, so this does nothing.
        if result.ok and self.settings.human_checkpoint:
            pass
        # -----------------------------------------------------------------------------------------------

        moves, route = await self._follow_table(state, "orchestrator", outcome, ctx=ctx, detail=result.detail)
        return {**updates, **moves,
                "history": state.history + [self._entry(state, "orchestrator", 1, started, outcome, route)]}

    # ------------------------------------------------------------------ Agent 2

    async def agent2(self, state: RunState) -> dict:
        started = _now()
        attempt, attempts = self._attempt(state, "agent2")
        site = self.agents.agent2(site_request(state.request, state.run_id))
        moves, route = await self._follow_table(state, "agent2", site.status, ctx={"detail": site.reason},
                                                detail=site.reason)
        return {"site_result": site, "attempts": attempts, **moves,
                "history": state.history + [self._entry(state, "agent2", attempt, started, site.status, route)]}

    # ------------------------------------------------------------------ Agent 3 (async)

    async def agent3(self, state: RunState) -> dict:
        started = _now()
        attempt, attempts = self._attempt(state, "agent3")
        request = grid_request(state.site_result, state.station_profile, self.settings, load_level=state.load_level,
                               level_model_file=state.level_model_file)
        run_dir = agent_dir(self.settings.runs_dir, state.run_id, "agent3", attempt)
        with token_usage() as usage:
            gr = await self.agents.agent3(request, run_id=state.run_id, run_dir=run_dir)
        ctx = {"detail": gr.reason, "bus": request.bus}
        moves, route = await self._follow_table(state, "agent3", gr.status, ctx=ctx, detail=gr.reason,
                                                llm_call_failed=gr.llm_call_failed)
        # `moves` comes last: a reroute's clearing of later slots wins over this node's own writes
        return {"grid_result": gr, "attempts": attempts, **moves, "history": state.history + [
            self._entry(state, "agent3", attempt, started, gr.status, route, usage.tokens)]}

    # ------------------------------------------------------------------ Agent 4

    async def agent4(self, state: RunState) -> dict:
        started = _now()
        attempt, attempts = self._attempt(state, "agent4")
        request = CheckRequest(run_id=state.run_id, grid_result=state.grid_result, station_profile=state.station_profile)
        with token_usage() as usage:
            cr = await self.agents.agent4(request, runs_root=self.settings.runs_dir, attempt=attempt)
        detail = cr.block.reason if cr.block else None
        moves, route = await self._follow_table(state, "agent4", cr.outcome, ctx={"detail": detail}, detail=detail)
        return {"check_result": cr, "attempts": attempts, **moves,
                "history": state.history + [
                    self._entry(state, "agent4", attempt, started, cr.outcome, route, usage.tokens)]}

    # ------------------------------------------------------------------ Agent 5

    def _interpret_request(self, state: RunState) -> InterpretRequest:
        return InterpretRequest(run_id=state.run_id, grid_result=state.grid_result, check_result=state.check_result,
                                station_profile=state.station_profile, guidance=state.agent5_guidance,
                                llm_model=state.agent5_model)

    async def agent5(self, state: RunState) -> dict:
        started = _now()
        attempt, attempts = self._attempt(state, "agent5")
        request = self._interpret_request(state)
        with token_usage() as usage:
            ir = await self.agents.agent5(request, runs_root=self.settings.runs_dir, attempt=attempt)
        detail = ir.failure.failure_type if ir.failure else None
        moves, route = await self._follow_table(state, "agent5", ir.status, ctx={"detail": detail}, detail=detail)
        notes = [f"guidance: {request.guidance}"] if request.guidance else []
        if request.llm_model:
            notes.append(f"model override: {request.llm_model}")
        return {"interpretation": ir, "attempts": attempts, **moves,
                "history": state.history + [self._entry(state, "agent5", attempt, started, ir.status, route,
                                                        usage.tokens, "; ".join(notes) or None)]}

    # ------------------------------------------------------------------ the Agent 5 escalation ladder (§2.5)

    async def escalate(self, state: RunState) -> dict:
        """service -> wait and rerun; output -> rerun with guidance and/or the escalation model; once the
        Agent 5 rerun limit is reached -> the rule-assigned verdict if a violation rule fired, else stop."""
        started = _now()
        ir = state.interpretation
        failure = ir.failure
        if failure.failure_type == "service":
            action, guidance, model = "wait_and_retry", state.agent5_guidance, state.agent5_model
            how = "wait, then rerun agent5"
        else:
            guidance = guidance_for(ir, self._interpret_request(state))
            model = self.settings.escalation_model or state.agent5_model
            if guidance is None and self.settings.escalation_model is None:  # no template fits: the bounded LLM
                pending = PendingChoice(agent="agent5", outcome="failed",
                                        detail=failure.attempt_errors[-1] if failure.attempt_errors else None)
                route = "-> route_llm (no guidance template)"
                return {"pending_choice": pending, "next_node": "route_llm", "history": state.history + [
                    self._entry(state, "orchestrator", 1, started, f"escalation ({failure.failure_type})", route)]}
            action = "rerun"
            how = "rerun agent5" + (" with guidance" if guidance else "") + (f" on {model}" if model else "")

        check = count_move(state.counters, action, "agent5", self.settings)
        if check.limit_hit:  # the last resort
            assignment = rule_assignment(failure.fired_rules)
            if assignment is not None:
                updates = {"assignment": assignment, "next_node": "finish"}
                route = f"limit reached: {check.limit_hit} -> rule-assigned verdict (escalation)"
            else:
                reason = "service_unavailable" if failure.failure_type == "service" else "interpretation_failed"
                updates = {"stop": StopInfo(stop_reason=reason, context={
                    "limit": check.limit_hit, "last_failure": describe_failure("agent5", failure.failure_type)}),
                    "next_node": "finish"}
                route = f"limit reached: {check.limit_hit} -> stop: {reason} (escalation)"
        else:
            if action == "wait_and_retry":
                await self.agents.sleep(self.settings.retry_wait_seconds)
            updates = {"counters": check.counters, "agent5_guidance": guidance, "agent5_model": model,
                       "next_node": "agent5"}
            route = f"{how} (escalation)"
        return {**updates, "history": state.history + [
            self._entry(state, "orchestrator", 1, started, f"escalation ({failure.failure_type})", route, note=guidance)]}

    # ------------------------------------------------------------------ the bounded LLM (§2.7)

    async def route_llm(self, state: RunState) -> dict:
        started = _now()
        pending = state.pending_choice
        ran = pending.agent
        earlier = AGENT_ORDER[:AGENT_ORDER.index(ran)] if ran in AGENT_ORDER else ()
        allowed = ([f"rerun_{ran}"] if ran in AGENT_ORDER else []) + [f"back_to_{a}" for a in earlier] + ["stop"]
        schema = choice_schema(allowed)
        question = RouteQuestion(agent=ran, outcome=pending.outcome, detail=pending.detail, allowed_actions=allowed,
                                 history=[f"{e.step}. {e.agent} (attempt {e.attempt}): {e.outcome}; {e.route}"
                                          for e in state.history])
        stop_reason = LLM_STOP_REASON.get(ran, "grid_study_failed")
        ctx = {"detail": pending.detail or pending.outcome}
        updates: dict = {"pending_choice": None}
        with token_usage() as usage:
            try:
                reply = await self.agents.router(question, schema)
                choice = schema.model_validate(reply.model_dump() if hasattr(reply, "model_dump") else reply)
            except Exception as e:  # the call failed, or the pick is outside the allowed list: stop and report
                error = " ".join(f"{type(e).__name__}: {e}".split())[:300]
                updates.update(stop=StopInfo(stop_reason=stop_reason, context=ctx), next_node="finish")
                route = f"stop: {stop_reason} (llm_choice failed: {error})"
                return {**updates, "history": state.history + [
                    self._entry(state, "orchestrator", 1, started, "llm_choice: none", route, usage.tokens)]}

        if choice.action == "stop":
            moves, route = await self._act(state, action="stop", target=None, stop_reason=stop_reason, ctx=ctx,
                                           route=f"stop: {stop_reason} (llm_choice)", agent=ran, outcome=pending.outcome)
        else:
            kind, target = choice.action.rsplit("_", 1)
            action = "rerun" if kind == "rerun" else "back_to"
            moves, route = await self._act(state, action=action, target=target, ctx=ctx, agent=ran,
                                           outcome=pending.outcome, detail=pending.detail,
                                           route=f"{action.replace('_', ' ')} {target} (llm_choice)")
            if target == "agent5" and moves.get("next_node") == "agent5":
                # Guardrail 2: an LLM-written note may not add numbers. A rejected note means a rerun without one.
                moves["agent5_guidance"] = None
                if choice.note:
                    invented = note_numbers_not_in_run(choice.note, state.interpretation.failure
                                                       if state.interpretation else None, state.grid_result)
                    if invented:
                        route += f"; note rejected (numbers not in the run: {', '.join(map(str, invented))}), " \
                                 "rerun without guidance"
                    else:
                        moves["agent5_guidance"] = choice.note
        return {**updates, **moves, "history": state.history + [
            self._entry(state, "orchestrator", 1, started, f"llm_choice: {choice.action}", route, usage.tokens,
                        choice.reason)]}

    # ------------------------------------------------------------------ the end of the run

    async def finish(self, state: RunState) -> dict:
        stop = state.stop
        out = build_final_output(
            run_id=state.run_id, mode=self._mode(state), steps=len(state.history),
            interpretation=state.interpretation, check_result=state.check_result, assignment=state.assignment,
            stop_reason=stop.stop_reason if stop else None, **(stop.context if stop else {}))
        folder = Path(self.settings.runs_dir) / state.run_id / "orchestrator"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "final_output.json").write_text(out.model_dump_json(indent=2), encoding="utf-8")
        (folder / "history.json").write_text(
            json.dumps([e.model_dump(mode="json") for e in state.history], indent=2), encoding="utf-8")
        return {"final_output": out, "next_node": None}
