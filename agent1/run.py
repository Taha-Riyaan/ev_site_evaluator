"""Evaluate one EV charging site from the command line: the whole pipeline (Agents 2-5) through the graph.

    # demo mode (a named demo location; needs AGENT2_IEEE123_MODEL_FILE)
    python -m agent1.run --demo demo_site_a --station-type dc_fast --ports 4 --kw-per-port 150

    # developer mode (a bus; the feeder is --model-file, else FLOW_DEFAULT_MODEL_FILE)
    python -m agent1.run --bus 60 --station-type dc_fast --ports 4 --kw-per-port 150 [--simultaneity 0.8]

    # the form as a JSON file (the EvaluationRequest fields)
    python -m agent1.run --form my_site.json

    # resume an interrupted run from its checkpoint
    python -m agent1.run --resume 20261109T090000Z_1a2b3c

    --standin   free: Agent 3's scripted stand-in through the real PowerMCP server, Agent 4's scripted
                reviewer, and a code-built Agent 5 answer. No LLM call, no API key. Tests the plumbing only.

Without --standin, the run calls real LLMs and costs money (about $3 for Agent 3, cents for Agents 4 and 5).
Prints the final output in readable form, the step history with token use and cost, and the run folder.
Exit code: 0 completed, 2 stopped, 1 failed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import textwrap
from pathlib import Path
from typing import Optional

from agent1.agents import Agents
from agent1.graph import resume_evaluation, run_evaluation
from agent1.history import run_cost, step_cost
from agent1.models import FinalOutput, HistoryEntry
from agent1.settings import Agent1Settings, load_settings

EXIT_CODES = {"completed": 0, "stopped": 2, "failed": 1}


def form_from_args(a: argparse.Namespace) -> dict:
    if a.form:
        return json.loads(Path(a.form).read_text(encoding="utf-8"))
    profile = {"station_type": a.station_type, "ports": a.ports, "kw_per_port": a.kw_per_port}
    if a.simultaneity is not None:
        profile["simultaneity"] = a.simultaneity
    profile = {k: v for k, v in profile.items() if v is not None}  # missing fields: intake says what's wrong
    if a.demo is not None:
        return {"mode": "demo", "demo_location": a.demo, "station_profile": profile}
    form = {"mode": "developer", "bus": a.bus, "station_profile": profile}
    if a.model_file:
        form["model_file"] = a.model_file
    return form


def _wrap(text: str, indent: str = "  ") -> str:
    return textwrap.fill(text, width=100, initial_indent=indent, subsequent_indent=indent)


def _usd(x: Optional[float]) -> str:
    return "-" if x is None else f"${x:.4f}"


def render(final: FinalOutput, history: list[HistoryEntry], settings: Agent1Settings) -> str:
    """The final output in readable form, then the history with tokens and cost."""
    out = [f"Run {final.run_id}: {final.run_status.upper()}"]
    if final.notices:
        out.append("Notices: " + ", ".join(final.notices))
    ir = final.interpretation
    if final.verdict_source == "agent5":
        out.append(f"\nVerdict: {ir.verdict.upper()}   Confidence: {ir.confidence}")
        out.append(_wrap(ir.summary))
        if ir.limiting_factor:
            lf = ir.limiting_factor
            out.append(f"\nLimiting factor: {lf.element} ({lf.kind}, {lf.value}): {lf.description}")
        out.append("\nPoints:")
        for p in ir.points:
            mark = "*" if p.in_summary else "-"
            tag = f" [{p.factor_id}]" if p.factor_id else ""
            out.append(f"  {mark} ({p.kind}){tag} {p.text}")
        out.append("\nStatements:")
        for s in ir.required_statements:
            out.append(f"  {s.statement_id}:")
            out.append(_wrap(s.text, "    "))
        if ir.rules_applied:
            out.append("\nRules applied: " + "; ".join(f"{f.rule_id} rules out {'/'.join(f.rules_out)}"
                                                      for f in ir.rules_applied))
    elif final.verdict_source == "rule_assigned":
        out.append(f"\nVerdict: {final.assigned_verdict.upper()} (rule-assigned)   "
                   f"Confidence: {final.assigned_confidence}")
        out.append(_wrap("The interpreter could not give a checked answer, so the verdict comes from the rules: "
                         + final.assigned_reason))
    else:
        out.append(f"\nNo verdict ({final.stop_reason}).")
        out.append(_wrap(final.user_message))
    if final.needs_review:
        out.append("\n!! The result checker flagged these numbers for review.")

    prices = settings.llm_prices
    out.append("\nSteps:")
    out.append(f"  {'#':>2}  {'agent':<12} {'try':>3}  {'outcome':<26} {'in tok':>9} {'out tok':>8} {'cost':>9}  route")
    for e in history:
        tin = "-" if e.input_tokens is None else str(e.input_tokens)
        tout = "-" if e.output_tokens is None else str(e.output_tokens)
        out.append(f"  {e.step:>2}  {e.agent:<12} {e.attempt:>3}  {e.outcome[:26]:<26} {tin:>9} {tout:>8} "
                   f"{_usd(step_cost(e, prices)):>9}  {e.route}")
    total = run_cost(history, prices)
    out.append(f"  Total cost: {_usd(total)}" + ("" if total is not None or not any(
        e.input_tokens for e in history) else "  (a model is missing from FLOW_LLM_PRICES)"))
    out.append(f"\nRun folder: {Path(settings.runs_dir) / final.run_folder}")
    return "\n".join(out)


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m agent1.run", description="Evaluate one EV charging site.")
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--demo", metavar="NAME", help="demo mode: a demo location, e.g. demo_site_a")
    where.add_argument("--bus", help="developer mode: the bus to test, e.g. 60")
    where.add_argument("--form", metavar="FILE", help="the form as a JSON file")
    where.add_argument("--resume", metavar="RUN_ID", help="resume an interrupted run from its checkpoint")
    ap.add_argument("--model-file", help="developer mode: the feeder's master .dss (default FLOW_DEFAULT_MODEL_FILE)")
    ap.add_argument("--station-type", choices=["dc_fast", "level2_commercial", "level2_home"])
    ap.add_argument("--ports", type=int)
    ap.add_argument("--kw-per-port", type=float)
    ap.add_argument("--simultaneity", type=float, help="0 < x <= 1 (default 1.0, the worst case)")
    ap.add_argument("--run-id", help="use this run ID (default: a new one)")
    ap.add_argument("--standin", action="store_true", help="free: scripted stand-ins, no LLM call")
    return ap.parse_args(argv)


def main(argv: Optional[list[str]] = None, *, agents: Optional[Agents] = None,
         settings: Optional[Agent1Settings] = None) -> int:
    a = parse_args(argv)
    settings = settings or load_settings()
    if agents is None and a.standin:
        from agent1.testing.standins import standin_agents
        agents = standin_agents(settings)
    if a.resume:
        state = asyncio.run(resume_evaluation(a.resume, settings=settings, agents=agents))
    else:
        state = asyncio.run(run_evaluation(form_from_args(a), settings=settings, agents=agents, run_id=a.run_id))
    print(render(state.final_output, state.history, settings))
    return EXIT_CODES[state.final_output.run_status]


if __name__ == "__main__":
    sys.exit(main())
