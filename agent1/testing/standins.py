"""Stand-ins for running the Orchestrator's graph offline: no LLM, no grid, no API key.

- Agent 3 is scripted (ScriptedGrid): it returns prepared GridResults in order and records each call.
- Agents 4, 5 and 6 are their REAL runners, driven by their own scripted LLM stand-ins, so the graph
  exercises real outcomes, guidance and reruns. Agent 6's stand-in approves unless given a script.
- The bounded LLM is scripted (ScriptedRouter).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional, Union

from agent1.agents import Agents
from agent3.models import GridRequest, GridResult, RunFacts
from agent4.models import CheckRequest, CheckResult
from agent4.runner import run_result_checker
from agent4.settings import load_settings as load_agent4_settings
from agent4.testing.standin import ScriptedReviewer
from agent5.runner import run_interpreter
from agent5.settings import load_settings as load_agent5_settings
from agent5.testing.standin import ScriptedInterpreter
from agent6.runner import run_reviewer
from agent6.settings import load_settings as load_agent6_settings
from agent6.testing.standin import ScriptedResponseReviewer
from fixtures import load_grid_result
from rubric import RuleEvaluation, evaluate_rules
from station import StationProfile

FEEDER = "C:/feeders/123Bus/IEEE123Master.dss"
PROFILES = {"ok_600": {"station_type": "dc_fast", "ports": 4, "kw_per_port": 150},
            "ok_2400": {"station_type": "dc_fast", "ports": 16, "kw_per_port": 150}}


def dev_form(case: str = "ok_600", bus: str = "60", **extra) -> dict:
    return {"bus": bus, "station_profile": PROFILES[case], **extra}


def gr_ok(case: str = "ok_600") -> GridResult:
    return load_grid_result(case)


def gr_broken(case: str = "ok_600") -> GridResult:
    """An 'ok' result Agent 4 blocks (C09: max V 1.06 > 1.05 with no overvoltage listed)."""
    gr = gr_ok(case)
    return gr.model_copy(update={"with_charger": gr.with_charger.model_copy(update={"v_max_pu": 1.06})})


def gr_fail(status: str, stage: str = "agent_loop", reason: str = "x", llm_call_failed: bool = False) -> GridResult:
    base = gr_ok().baseline if status == "charger_not_converged" else None
    return GridResult(status=status, failed_stage=stage, reason=reason, run_facts=RunFacts(procedure_version="0.2.0"),
                      baseline=base, request=gr_ok().request, tool_calls_used=5, submission_attempts=1,
                      llm_model="scripted-standin", llm_call_failed=llm_call_failed)


class ScriptedGrid:
    """Agent 3 stand-in: returns its outputs in order (the request is copied in), records every call."""

    def __init__(self, *outputs: Union[GridResult, Exception]):
        self.outputs = list(outputs)
        self.calls: list[dict] = []

    async def __call__(self, request: GridRequest, *, run_id: str, run_dir: Path) -> GridResult:
        self.calls.append({"request": request, "run_id": run_id, "run_dir": run_dir})
        out = self.outputs[len(self.calls) - 1]
        if isinstance(out, Exception):
            raise out
        return out.model_copy(update={"request": out.request.model_copy(update={
            "model_file": request.model_file, "bus": request.bus})})


class ScriptedRouter:
    """The bounded LLM: returns its replies in order (dicts), or raises an Exception in the list."""

    def __init__(self, *replies: Union[dict, Exception]):
        self.replies = list(replies)
        self.questions: list = []

    async def __call__(self, question, schema) -> Any:
        self.questions.append(question)
        reply = self.replies[len(self.questions) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply


class Sleeps:
    def __init__(self):
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def make_agents(grid: ScriptedGrid, *, reviewer: Optional[ScriptedReviewer] = None,
                interpreter: Optional[ScriptedInterpreter] = None, router: Optional[ScriptedRouter] = None,
                agent4: Any = None, response_reviewer: Optional[ScriptedResponseReviewer] = None) -> Agents:
    """`reviewer` is Agent 4's scripted LLM; `response_reviewer` is Agent 6's (approves every time by default)."""
    reviewer = reviewer or ScriptedReviewer()
    response_reviewer = response_reviewer or ScriptedResponseReviewer()

    async def run4(request: CheckRequest, *, runs_root: Path, attempt: int) -> CheckResult:
        return await run_result_checker(request, runs_root=runs_root, settings=load_agent4_settings(), llm=reviewer,
                                        attempt=attempt)

    async def run5(request, *, runs_root: Path, attempt: int):
        return await run_interpreter(request, runs_root=runs_root, settings=load_agent5_settings(), llm=interpreter,
                                     attempt=attempt)

    async def run6(request, *, runs_root: Path, attempt: int):
        return await run_reviewer(request, runs_root=runs_root, settings=load_agent6_settings(), llm=response_reviewer,
                                  attempt=attempt)

    return Agents(agent3=grid, agent4=agent4 or run4, agent5=run5, agent6=run6,
                  router=router or ScriptedRouter(), sleep=Sleeps())


def auto_answer(request) -> dict:
    """A valid Agent 5 answer for any case, built by code from the rules and the data (for free end-to-end
    runs). It is a plumbing stand-in, not an interpretation: the verdict is 'good' if allowed, else 'bad' when a
    violation rule fired, else 'marginal'; the confidence is the highest allowed."""
    from rubric import VIOLATION_RULE_IDS, build_relative_facts
    gr = request.grid_result
    ev = evaluate_rules(gr, request.check_result, request.station_profile)
    relative = build_relative_facts(gr)
    fired = {f.rule_id for f in ev.fired_rules}
    verdict = "good" if "good" in ev.allowed_verdicts else ("bad" if fired & set(VIOLATION_RULE_IDS) else "marginal")
    limiting = None
    if verdict != "good":
        rows = [r for r in gr.comparison.violation_table if r.label in ("new", "made_worse")]
        if rows:
            r = rows[0]
            limiting = {"element": r.element, "kind": r.kind, "value": r.with_charger_value,
                        "description": f"The worst {r.label.replace('_', ' ')} {r.kind} (stand-in)."}
        else:
            node, v = next(iter(gr.with_charger.charger_bus_v_pu.items()))
            limiting = {"element": f"{gr.request.bus}.{node}", "kind": "other", "value": v,
                        "description": "The charger bus (stand-in)."}
    return {
        "verdict": verdict, "confidence": ev.allowed_confidence[0],
        "summary": "OVERALL stand-in: the feeder is described with the charger connected.",
        "relative_summary": "RELATIVE stand-in: the verdict follows the changes from baseline shown in the relative facts.",
        "points": [{"kind": "reason", "section": "overall", "text": "With the charger, voltage stays between these values.",
                    "values": [{"name": "v_min_pu", "value": gr.with_charger.v_min_pu}, {"name": "v_max_pu", "value": gr.with_charger.v_max_pu}],
                    "in_summary": False},
                   {"kind": "context", "section": "relative", "text": "The feeder and losses changed from baseline.",
                    "values": [{"name": "delta_feeder_kw", "value": relative.delta_feeder_kw},
                               {"name": "delta_losses_kw", "value": relative.delta_losses_kw}],
                    "in_summary": True}],
        "limiting_factor": limiting,
        "required_statements": [{"statement_id": s.statement_id, "text": s.template} for s in ev.required_statements],
    }


def standin_agents(settings) -> Agents:
    """Free end-to-end agents: Agent 3's ProcedureStandIn through the REAL PowerMCP server (a fresh one per run),
    Agent 4's real runner with the scripted reviewer, Agent 5's real runner answering with auto_answer(), and
    Agent 6's real runner with a scripted reviewer that approves."""
    from agent1.agents import default_agents
    from agent3.runner import run_grid_agent
    from agent3.settings import load_settings as load_agent3_settings
    from agent3.testing.standin import ProcedureStandIn

    agents = default_agents(settings, llm4=ScriptedReviewer(), llm6=ScriptedResponseReviewer())

    async def agent3(request: GridRequest, *, run_id: str, run_dir: Path) -> GridResult:
        run = await run_grid_agent(request, load_agent3_settings(), llm=ProcedureStandIn(), run_id=run_id,
                                   run_dir=run_dir)
        return run.result

    async def agent5(request, *, runs_root: Path, attempt: int):
        return await run_interpreter(request, runs_root=runs_root, settings=load_agent5_settings(),
                                     llm=ScriptedInterpreter([auto_answer(request)], model_label="auto-standin"),
                                     attempt=attempt)

    agents.agent3, agents.agent5 = agent3, agent5
    return agents


def rules_for(case: str, reviewer: Optional[ScriptedReviewer] = None) -> RuleEvaluation:
    """The RuleEvaluation Agent 5 will see for a case (Agent 4 run with the same scripted reviewer)."""
    import tempfile
    gr, sp = gr_ok(case), StationProfile(**PROFILES[case])
    with tempfile.TemporaryDirectory() as t:
        cr = asyncio.run(run_result_checker(CheckRequest(run_id="x", grid_result=gr, station_profile=sp),
                                            runs_root=Path(t), settings=load_agent4_settings(),
                                            llm=reviewer or ScriptedReviewer()))
    return evaluate_rules(gr, cr, sp)
