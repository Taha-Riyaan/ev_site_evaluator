"""The LangGraph node wrappers (Orchestrator contract §2.3-§2.10).

A wrapper is the only code that touches the run state. It reads what its agent needs, builds the
agent's input, calls the agent, writes the output to that agent's own slot, decides the next step
from the routing table, and appends a HistoryEntry. The agents stay stateless.

Each node returns a partial state update, including `next_node`, which the graph's conditional
edges follow. Token use is captured around every agent call with LangChain's usage-metadata
callback, without changing any agent.

Several stations in sequence (stage 1, 2026-12-15): `sequence_check` runs Agent 3's up-front check (code, no LLM)
after the intake; each step is Agent 3 then Agent 4 for the step's station (folders runs/<run_id>/step_NN/...);
`step_end` records a completed step, checks it against the previous one, resets the step's limits and starts the
next step. History entries inside a step carry `site_step`.
Stage 2 (2026-12-15): after the last step, `step_end` builds the sequence result (original vs final), applies the
combined losses rule (an inconsistency stops the run with grid_study_failed), resets the counters and sends the run
to Agent 5 (R-SEQ-COMPLETE). Agents 5 and 6 then read the sequence (`_interpret_request`, `_review_request`) and give
one verdict on it, under their usual rules; the bounded LLM after them may only rerun Agent 5 or stop.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from langchain_core.callbacks import get_usage_metadata_callback

from agent1.agents import Agents, RouteQuestion, choice_schema
from agent1.escalation import (
    guidance_for, guidance_numbers_not_in_input, note_numbers_not_in_run, review_guidance, rule_assignment,
)
from agent1.final_output import (
    build_final_output, connection_summary, describe_failure, sequence_connection_summary, sequence_stop_output,
)
from agent1.intake import charger_spec, grid_request, intake
from agent1.limits import count_move
from agent1.models import Counters, HistoryEntry, ModelTokens
from agent1.rounding import round_sentences
from agent1.routing import lookup, route_text
from agent1.sequence import (
    CHECK_FOLDER, SEQUENCE_FOLDER, combined_counts, combined_losses, sequence_result, snapshot_differences,
    step_agent_dir, step_checks, step_record, steps_record, write_json, write_step_files,
)
from agent1.settings import Agent1Settings
from agent3.models import GridRequest, PriorStation
from agent4.models import CheckRequest
from agent5.models import InterpretationResult, InterpretRequest
from agent6.models import ReviewRequest
from state import AGENT_ORDER, PendingChoice, RunState, StopInfo, cleared_after

# When the bounded LLM stops the run (or its call fails): the stop reason, by the agent that just ran.
LLM_STOP_REASON = {"orchestrator": "invalid_input", "agent3": "grid_study_failed", "agent4": "blocked_by_checker",
                   "agent5": "interpretation_failed", "agent6": "interpretation_failed"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def agent_dir(runs_root: Path, run_id: str, agent: str, attempt: int = 1) -> Path:
    """runs/<run_id>/<agent>/ for the first run, runs/<run_id>/<agent>/attempt_N/ for a rerun."""
    d = Path(runs_root) / run_id / agent
    return d if attempt <= 1 else d / f"attempt_{attempt}"


class _Usage:
    def __init__(self):
        self.tokens: dict[str, Any] = {}


def _model_tokens(u: dict) -> ModelTokens:
    """One model's usage. input_tokens stays LangChain's total (cache reads and writes included); the cache
    part comes from input_token_details. Writes: the 5-minute figure when reported (LangChain then sets
    cache_creation to 0), else cache_creation. 1-hour writes are never requested, so they are ignored."""
    details = u.get("input_token_details") or {}
    writes = details.get("ephemeral_5m_input_tokens")
    if writes is None:
        writes = details.get("cache_creation")
    return ModelTokens(input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0),
                       cache_read_tokens=details.get("cache_read") or 0, cache_write_tokens=writes or 0)


@contextmanager
def token_usage() -> Iterator[_Usage]:
    """Collects LLM token use inside the block. Empty if no LangChain chat model was called (e.g. stand-ins)."""
    out = _Usage()
    with get_usage_metadata_callback() as cb:
        yield out
    usage = cb.usage_metadata
    if usage:
        by_model = {name: _model_tokens(u) for name, u in sorted(usage.items())}
        out.tokens = {"input_tokens": sum(t.input_tokens for t in by_model.values()),
                      "output_tokens": sum(t.output_tokens for t in by_model.values()),
                      "llm_model": "+".join(by_model), "tokens_by_model": by_model}


def delivered_answer(state: RunState) -> Optional[InterpretationResult]:
    """The answer the final output carries (Agent 6 contract §10):
    1. Agent 6 approved or edited it: ReviewResult.interpretation (either pass);
    2. the review-driven Agent 5 rerun failed: the pass-1 response (with review_flagged_issue after a major issue,
       review_unavailable after a failed review);
    3. otherwise the interpretation slot: Agent 5's reply as written (a major issue or failed review on pass 2, or
       the pass-1 response when the limits were used up, each with its notice), or, for a rule-assigned verdict or
       a stop, Agent 5's failed result kept for tracing."""
    if state.review is not None and state.review.interpretation is not None:
        return state.review.interpretation
    if (state.review_notice is not None and state.flagged_interpretation is not None
            and (state.interpretation is None or state.interpretation.status != "ok")):
        return state.flagged_interpretation
    return state.interpretation


class Nodes:
    def __init__(self, settings: Agent1Settings, agents: Agents):
        self.settings = settings
        self.agents = agents

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _entry(state: RunState, agent: str, attempt: int, started: datetime, outcome: str, route: str,
               tokens: Optional[dict] = None, note: Optional[str] = None) -> HistoryEntry:
        return HistoryEntry(step=len(state.history) + 1, agent=agent, attempt=attempt, started_at=started,
                            ended_at=_now(), outcome=outcome, route=route, note=note,
                            site_step=state.current_step, **(tokens or {}))

    @staticmethod
    def _attempt(state: RunState, agent: str) -> tuple[int, dict[str, int]]:
        n = state.attempts.get(agent, 0) + 1
        return n, {**state.attempts, agent: n}

    async def _act(self, state: RunState, *, action: str, target: Optional[str], route: str, agent: str,
                   outcome: str, stop_reason: Optional[str] = None, on_limit: str = "limit_reached",
                   ctx: Optional[dict] = None, detail: Optional[str] = None, notice: Optional[str] = None,
                   on_limit_notice: Optional[str] = None) -> tuple[dict, str]:
        """Carry out one routing action. Returns (state updates, route text for the history).
        `notice`: the review notice when this move ends the run; `on_limit_notice`: past a limit, end the run with
        Agent 5's answer and this notice instead of stopping."""
        ctx = dict(ctx or {})
        if action == "next_agent":
            moves = {"next_node": "finish" if target == "end" else target}
            if notice is not None:
                moves["review_notice"] = notice
                route += f"; notice {notice}"
            return moves, route
        if action == "stop":
            return {"stop": StopInfo(stop_reason=stop_reason, context=ctx), "next_node": "finish"}, route
        if action == "escalate":
            return {"next_node": "escalate"}, route
        # rerun / back_to / wait_and_retry: a reroute, checked against the limits
        check = count_move(state.counters, action, target, self.settings)
        if check.limit_hit and on_limit_notice is not None:
            return ({"review_notice": on_limit_notice, "next_node": "finish"},
                    f"{route}; limit reached: {check.limit_hit} -> end with notice {on_limit_notice}")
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
        rule = lookup(agent, outcome, **facts)
        if rule is None:  # no rule: the bounded LLM decides
            return ({"pending_choice": PendingChoice(agent=agent, outcome=outcome, detail=detail),
                     "next_node": "route_llm"}, "-> route_llm (no matching rule)")
        return await self._act(state, action=rule.action, target=rule.target, route=route_text(rule), agent=agent,
                               outcome=outcome, stop_reason=rule.stop_reason, on_limit=rule.on_limit, ctx=ctx,
                               detail=detail, notice=rule.notice, on_limit_notice=rule.on_limit_notice)

    # ------------------------------------------------------------------ intake (the orchestrator itself)

    async def intake(self, state: RunState) -> dict:
        started = _now()
        result = intake(state.form, self.settings)
        updates: dict = {"request": result.request, "station_profile": result.profile,
                         "intake_notices": list(result.notices)}
        outcome = "ok" if result.ok else result.stop_reason
        ctx = {"detail": result.detail}

        # ---- HUMAN CHECKPOINT (§2.10), off by default (AGENT1_HUMAN_CHECKPOINT) -------------------------
        # The place to confirm the parsed input with the user before the grid run. It only applies once the
        # free-text front end exists; until then there is nothing to confirm, so this does nothing.
        if result.ok and self.settings.human_checkpoint:
            pass
        # -----------------------------------------------------------------------------------------------

        moves, route = await self._follow_table(state, "orchestrator", outcome, ctx=ctx, detail=result.detail,
                                                sequence=bool(result.ok and result.request.is_sequence))
        return {**updates, **moves,
                "history": state.history + [self._entry(state, "orchestrator", 1, started, outcome, route)]}

    # ------------------------------------------------------------------ the up-front check of a sequence

    def _step_request(self, state: RunState, step: int) -> GridRequest:
        """Step `step`'s request: its station, with the earlier stations and its own plan from the up-front check."""
        entries, plans = state.request.stations, state.sequence_plans
        prior = [PriorStation(bus=entries[i].bus, charger=charger_spec(entries[i].station_profile),
                              connection=plans[i]) for i in range(step - 1)]
        entry = entries[step - 1]
        return grid_request(state.request, entry.station_profile, self.settings, bus=entry.bus, prior_stations=prior,
                            planned_connection=plans[step - 1] if len(plans) >= step else None)

    async def sequence_check(self, state: RunState) -> dict:
        """Agent 3's up-front check (code, no LLM): every station's connection planned in order on the original
        feeder. Any stop ends the run before any step, with the station's normal stop reason and routing rule
        (Agent 3's rows)."""
        started = _now()
        entries = state.request.stations
        requests = [grid_request(state.request, e.station_profile, self.settings, bus=e.bus) for e in entries]
        sp = await self.agents.sequence_check(requests, run_dir=Path(self.settings.runs_dir) / state.run_id /
                                              CHECK_FOLDER)
        if sp.ok:
            route = f"-> agent3 (sequence check: {len(sp.plans)} stations planned; step 1)"
            return {"sequence_plans": sp.plans, "current_step": 1, "station_profile": entries[0].station_profile,
                    "attempts": {}, "next_node": "agent3",
                    "history": state.history + [self._entry(state, "agent3", 1, started, "ok", route)]}
        status, stage, reason = sp.stop
        k = sp.failed_index
        rule = lookup("agent3", status)
        if rule is not None and rule.action == "stop":
            stop_reason, route = rule.stop_reason, f"{route_text(rule)}; sequence check, station {k}"
        else:  # nothing in the preflight is worth a rerun: report it as a failed study
            stop_reason, route = "grid_study_failed", f"stop: grid_study_failed (sequence check, station {k})"
        ctx = {"detail": reason, "bus": entries[k - 1].bus}
        return {"stop": StopInfo(stop_reason=stop_reason, context=ctx), "precheck_stop_station": k,
                "next_node": "finish", "history": state.history + [
                    self._entry(state, "agent3", 1, started, status, route, note=f"station {k}: {reason}")]}

    # ------------------------------------------------------------------ Agent 3 (async)

    async def agent3(self, state: RunState) -> dict:
        started = _now()
        attempt, attempts = self._attempt(state, "agent3")
        if state.current_step is not None:  # a step of a sequence: its station, after the earlier ones
            request = self._step_request(state, state.current_step)
            run_dir = step_agent_dir(self.settings.runs_dir, state.run_id, state.current_step, "agent3", attempt)
        else:
            request = grid_request(state.request, state.station_profile, self.settings, load_level=state.load_level,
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
        step = {} if state.current_step is None else {"run_dir": step_agent_dir(
            self.settings.runs_dir, state.run_id, state.current_step, "agent4", attempt)}
        with token_usage() as usage:
            cr = await self.agents.agent4(request, runs_root=self.settings.runs_dir, attempt=attempt, **step)
        detail = cr.block.reason if cr.block else None
        moves, route = await self._follow_table(state, "agent4", cr.outcome, ctx={"detail": detail}, detail=detail,
                                                sequence=state.current_step is not None)
        return {"check_result": cr, "attempts": attempts, **moves,
                "history": state.history + [
                    self._entry(state, "agent4", attempt, started, cr.outcome, route, usage.tokens)]}

    # ------------------------------------------------------------------ Agent 5

    @staticmethod
    def _study_fields(state: RunState) -> dict:
        """What Agents 5 and 6 study: one station's slots, or (stage 2) the completed sequence."""
        if state.sequence_result is not None:
            return {"sequence_result": state.sequence_result, "step_checks": step_checks(state.steps),
                    "station_profiles": [e.station_profile for e in state.request.stations]}
        return {"grid_result": state.grid_result, "check_result": state.check_result,
                "station_profile": state.station_profile}

    def _interpret_request(self, state: RunState) -> InterpretRequest:
        return InterpretRequest(run_id=state.run_id, **self._study_fields(state), guidance=state.agent5_guidance,
                                llm_model=state.agent5_model)

    def _review_request(self, state: RunState) -> ReviewRequest:
        return ReviewRequest(run_id=state.run_id, interpretation=state.interpretation, **self._study_fields(state),
                             review_pass=state.review_pass)

    async def agent5(self, state: RunState) -> dict:
        started = _now()
        attempt, attempts = self._attempt(state, "agent5")
        request = self._interpret_request(state)
        with token_usage() as usage:
            ir = await self.agents.agent5(request, runs_root=self.settings.runs_dir, attempt=attempt)
        detail = ir.failure.failure_type if ir.failure else None
        # review_rerun_after: this run is the review-driven rerun (what the first review returned: major_issue or
        # failed), so a failure delivers the pass-1 response instead of escalating (R-A5-REVIEW-RERUN-FAILED,
        # R-A5-REVIEW-RERUN-FAILED-NO-REVIEW). The review slot is cleared by then, so it comes from the history.
        review_rerun_after = (next(e.outcome for e in reversed(state.history) if e.agent == "agent6")
                              if state.review_pass == 2 else None)
        moves, route = await self._follow_table(state, "agent5", ir.status, ctx={"detail": detail}, detail=detail,
                                                review_rerun_after=review_rerun_after)
        notes = [f"guidance: {request.guidance}"] if request.guidance else []
        if request.llm_model:
            notes.append(f"model override: {request.llm_model}")
        return {"interpretation": ir, "attempts": attempts, **moves,
                "history": state.history + [self._entry(state, "agent5", attempt, started, ir.status, route,
                                                        usage.tokens, "; ".join(notes) or None)]}

    # ------------------------------------------------------------------ Agent 6 (the Reviewer)

    async def agent6(self, state: RunState) -> dict:
        """Review Agent 5's ok response (Agent 6 contract §10). approved / edited -> the final output; major issue or
        failed on pass 1 -> rerun Agent 5 once with guidance (the issue's reason, or the template note), keeping the
        pass-1 response; on pass 2 -> the final output with Agent 5's reply and a notice."""
        started = _now()
        attempt, attempts = self._attempt(state, "agent6")
        request = self._review_request(state)
        with token_usage() as usage:
            rr = await self.agents.agent6(request, runs_root=self.settings.runs_dir, attempt=attempt)
        detail = rr.issue.reason if rr.issue else rr.failure_type
        moves, route = await self._follow_table(state, "agent6", rr.status, ctx={"detail": detail}, detail=detail,
                                                review_pass=rr.review_pass)
        if moves.get("next_node") == "agent5":   # the review-driven rerun (at most one per run)
            guidance = review_guidance(rr)
            # Guardrail 2 applies to the reason the LLM wrote, not to the code template (as for guidance_for's
            # templates; the template's "Agent 6" would otherwise read as an invented 6)
            invented = (guidance_numbers_not_in_input(guidance, self._interpret_request(state))
                        if rr.status == "major_issue" else [])
            if invented:
                guidance = None
                route += (f"; reason rejected (numbers not in the input: {', '.join(map(str, invented))}), "
                          "rerun without guidance")
            moves.update(review_pass=2, flagged_interpretation=state.interpretation, agent5_guidance=guidance)
        if rr.status == "edited":
            note = f"{len(rr.edits)} edit(s): " + ", ".join(f"{e.field} ({e.kind})" for e in rr.edits)
        elif rr.status == "major_issue":
            note = f"issue: {rr.issue.reason}"
        elif rr.status == "failed":
            note = f"review failed ({rr.failure_type})"
        else:
            note = None
        # `moves` comes last: a rerun of Agent 5 clears the review slot (§2.8); the review stays on disk
        return {"review": rr, "attempts": attempts, **moves, "history": state.history + [
            self._entry(state, "agent6", attempt, started, rr.status, route, usage.tokens, note)]}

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
        if state.sequence_result is not None and ran in ("agent5", "agent6"):
            # a completed sequence: going back to Agent 3 or 4 would mean redoing a step (stage 2)
            allowed = ["rerun_agent5", "stop"]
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
                    invented = note_numbers_not_in_run(
                        choice.note, state.interpretation.failure if state.interpretation else None,
                        None if state.sequence_result is not None else state.grid_result, state.sequence_result)
                    if invented:
                        route += f"; note rejected (numbers not in the run: {', '.join(map(str, invented))}), " \
                                 "rerun without guidance"
                    else:
                        moves["agent5_guidance"] = choice.note
        return {**updates, **moves, "history": state.history + [
            self._entry(state, "orchestrator", 1, started, f"llm_choice: {choice.action}", route, usage.tokens,
                        choice.reason)]}

    # ------------------------------------------------------------------ the end of a step (a sequence)

    async def step_end(self, state: RunState) -> dict:
        """Agent 4 let step k through: write its results in full, check its baseline against step k-1's
        with-station result (exact match; a mismatch stops the sequence with grid_study_failed), record the step,
        then reset the step's limits and slots and start step k+1, or end the run after the last step."""
        started = _now()
        k, gr, cr = state.current_step, state.grid_result, state.check_result
        entries = state.request.stations
        write_step_files(self.settings.runs_dir, state.run_id, k, gr, cr)
        consistent = None
        if k >= 2:
            diffs = snapshot_differences(state.previous_with_station, gr.baseline)
            consistent = not diffs
            if diffs:
                detail = (f"step {k}'s baseline isn't step {k - 1}'s with-station result, so the steps don't chain: "
                          + "; ".join(diffs))[:600]
                route = f"stop: grid_study_failed (consistency check, step {k})"
                return {"stop": StopInfo(stop_reason="grid_study_failed", context={"detail": detail}),
                        "next_node": "finish", "history": state.history + [
                            self._entry(state, "orchestrator", 1, started, "consistency_failed", route, note=detail)]}
        record = step_record(k, entries[k - 1], gr, cr, consistent=consistent, history=state.history,
                             prices=self.settings.llm_prices)
        updates: dict = {"steps": state.steps + [record], "previous_with_station": gr.with_charger}
        if k == 1:
            updates["first_grid_result"] = gr
        if k == len(entries):
            return self._sequence_complete(state, started, record, updates, consistent)
        else:
            # the next step: its own limits, attempts and slots (the counters are per step)
            route = f"-> agent3 (step {k + 1} of {len(entries)}; limits reset)"
            updates.update(current_step=k + 1, station_profile=entries[k].station_profile, attempts={},
                           counters=state.counters.model_copy(update={"agent3_reruns": 0, "reroutes": 0}),
                           grid_result=None, check_result=None, next_node="agent3")
        note = "consistency check passed" if consistent else None   # None: step 1 has no previous step
        return {**updates, "history": state.history + [
            self._entry(state, "orchestrator", 1, started, "step_done", route, note=note)]}

    def _sequence_complete(self, state: RunState, started: datetime, record, updates: dict,
                           consistent: Optional[bool]) -> dict:
        """The last step passed (stage 2): build the sequence result (original vs final) and write it; if losses fell
        from original to final with no tap or capacitor change, the combined result is inconsistent: stop with
        grid_study_failed. Otherwise reset the counters (Agents 5 and 6 get the normal limits, once) and go to Agent 5
        (R-SEQ-COMPLETE)."""
        k, entries, gr = state.current_step, state.request.stations, state.grid_result
        records = state.steps + [record]
        folder = Path(self.settings.runs_dir) / state.run_id
        first = updates.get("first_grid_result", state.first_grid_result)
        result = sequence_result(state.run_id, folder, entries, records, first, gr, gr.request.limits)
        write_json(folder / SEQUENCE_FOLDER / "sequence_result.json", result)
        updates["sequence_result"] = result
        notes = ["consistency check passed"] if consistent else []
        _, inconsistent = combined_losses(result.original, result.final, result.comparison)
        if inconsistent:
            route = "stop: grid_study_failed (combined comparison: original vs final)"
            updates.update(stop=StopInfo(stop_reason="grid_study_failed", context={"detail": inconsistent}),
                           next_node="finish")
            notes.append(inconsistent)
        else:
            rule = lookup("orchestrator", "step_done", last_step=True)
            route = (f"{route_text(rule)}; step {k} of {len(entries)} was the last: sequence result built, "
                     "limits reset")
            updates.update(next_node=rule.target, current_step=None, counters=Counters(), attempts={})
        return {**updates, "history": state.history + [
            self._entry(state, "orchestrator", 1, started, "step_done", route, note="; ".join(notes) or None)]}

    # ------------------------------------------------------------------ the end of the run

    async def finish(self, state: RunState) -> dict:
        if state.in_sequence:
            return self._finish_sequence(state)
        stop = state.stop
        answer = delivered_answer(state)
        if stop is None and answer is not None and answer.status == "ok":
            # code rounding of the numbers in its sentences (agent1/rounding.py); the agents' slots keep their text
            answer, _ = round_sentences(answer, self._interpret_request(state))
        out = build_final_output(
            run_id=state.run_id, steps=len(state.history),
            interpretation=answer, check_result=state.check_result, assignment=state.assignment,
            extra_notices=state.intake_notices, connection_summary=connection_summary(state.grid_result),
            review_notice=state.review_notice,
            stop_reason=stop.stop_reason if stop else None, **(stop.context if stop else {}))
        folder = Path(self.settings.runs_dir) / state.run_id / "orchestrator"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "final_output.json").write_text(out.model_dump_json(indent=2), encoding="utf-8")
        (folder / "history.json").write_text(
            json.dumps([e.model_dump(mode="json") for e in state.history], indent=2), encoding="utf-8")
        return {"final_output": out, "next_node": None}

    def _finish_sequence(self, state: RunState) -> dict:
        """The end of a sequence: steps.json always. Every step passed (stage 2): the answer as for one station
        (Agent 5's reviewed response, a rule-assigned verdict, or a stop after Agent 5 or 6, or the combined result's
        inconsistency), with the steps' summary line, one connection line per station, and needs_review if any step
        set it. A stop at a step or in the up-front check: the stop envelope with the failed step (stage 1)."""
        stop = state.stop
        entries = state.request.stations
        records = state.steps
        folder = Path(self.settings.runs_dir) / state.run_id
        needs_review = any(r.needs_review for r in records)
        plans = [(r.step, r.connection) for r in records]
        if state.sequence_result is not None:   # every step passed
            combined_stop = stop is not None and state.current_step is not None   # stopped at the end of the last step
            if combined_stop:
                failed = {"combined": True, "stop_reason": stop.stop_reason}
                record = steps_record(state.run_id, records, None, failed)
            else:
                record = steps_record(state.run_id, records, combined_counts(state.sequence_result.comparison))
            answer = delivered_answer(state)
            if stop is None and answer is not None and answer.status == "ok":
                answer, _ = round_sentences(answer, self._interpret_request(state))
            out = build_final_output(
                run_id=state.run_id, steps=len(state.history), interpretation=answer, assignment=state.assignment,
                extra_notices=state.intake_notices, connection_summary=sequence_connection_summary(plans),
                review_notice=state.review_notice, needs_review=needs_review, steps_summary=record["summary"],
                stop_reason=stop.stop_reason if stop else None, **(stop.context if stop else {}))
            if combined_stop:
                out = out.model_copy(update={"user_message": (
                    f"All {len(entries)} steps passed, but the original feeder and the feeder with every station "
                    "don't compare consistently. " + out.user_message + " The steps' results are in the run folder.")})
        else:
            before = state.precheck_stop_station is not None
            k = state.precheck_stop_station if before else state.current_step
            failed = {"step": k, "bus": entries[k - 1].bus, "stop_reason": stop.stop_reason, "before_steps": before}
            record = steps_record(state.run_id, records, None, failed)
            if not before and state.grid_result is not None and state.grid_result.run_facts.connection is not None:
                plans.append((k, state.grid_result.run_facts.connection))
            base = build_final_output(run_id=state.run_id, steps=len(state.history), check_result=state.check_result,
                                      extra_notices=state.intake_notices, stop_reason=stop.stop_reason,
                                      **stop.context)
            out = sequence_stop_output(base, step=k, bus=entries[k - 1].bus, total=len(entries), before_steps=before,
                                       needs_review=needs_review, steps_summary=record["summary"],
                                       connection_summary=sequence_connection_summary(plans))
        write_json(folder / "steps.json", record)
        write_json(folder / "orchestrator" / "final_output.json", out)
        (folder / "orchestrator" / "history.json").write_text(
            json.dumps([e.model_dump(mode="json") for e in state.history], indent=2), encoding="utf-8")
        return {"final_output": out, "steps_json": record, "next_node": None}
