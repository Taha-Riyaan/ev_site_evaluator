"""Evaluate one EV charging site from the command line: the whole pipeline (Agents 3-6) through the graph.

    # a bus; the feeder is --model-file, else FLOW_DEFAULT_MODEL_FILE
    python -m agent1.run --bus 60 --station-type dc_fast --ports 4 --kw-per-port 150 [--simultaneity 0.8]

    # the form as a JSON file (the EvaluationRequest fields)
    python -m agent1.run --form my_site.json

    # resume an interrupted run from its checkpoint (also in the middle of a sequence of stations)
    python -m agent1.run --resume 20261109T090000Z_1a2b3c

    # several stations in sequence (2 to AGENT1_MAX_STATIONS): a JSON list of {"bus", "station_profile"}, in step
    # order; one feeder for all (--model-file, else FLOW_DEFAULT_MODEL_FILE). Agents 3 and 4 per step, then Agents 5
    # and 6 once on the whole sequence (one verdict); prints the verdict, the step table and the original-vs-final
    # counts.
    python -m agent1.run --stations-file my_stations.json

    # load levels: 'standard' runs the whole pipeline three times, as modelled and with the
    # model's loads scaled by 0.7 and 0.4 (generated in the feeder's _derived folder); default 'as_modelled' (one run)
    python -m agent1.run --bus 60 --station-type dc_fast --ports 4 --kw-per-port 150 --load-levels standard
    # each level is its own run (<run_id>_L100, _L070, _L040) and is resumed by that ID

    --standin   free: Agent 3's scripted stand-in through the real PowerMCP server, Agent 4's scripted
                reviewer, a code-built Agent 5 answer and an Agent 6 stand-in that approves it. No LLM call, no
                API key. Tests the plumbing only.

Without --standin, the run calls real LLMs and costs money (about $3 for Agent 3, cents for Agents 4, 5 and 6),
once per load level.
Prints the final output in readable form, the step history with token use and cost, and the run folder; with
several load levels, one such block per level, then the summary line and the total cost.
Exit code: 0 completed, 2 stopped, 1 failed. With several levels: 0 if every level completed, 1 if any failed,
else 2.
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
from agent1.graph import LevelsOutcome, resume_evaluation, run_evaluation, run_evaluation_levels, wants_levels
from agent1.final_output import NOTICE_TEXT
from agent1.history import run_cost_detail, step_cost
from agent1.load_levels import level_name
from agent1.models import FinalOutput, HistoryEntry
from agent1.settings import Agent1Settings, load_settings

EXIT_CODES = {"completed": 0, "stopped": 2, "failed": 1}


def form_from_args(a: argparse.Namespace) -> dict:
    form = _form_without_levels(a)
    if a.load_levels is not None:
        form["load_levels"] = a.load_levels
    return form


def _form_without_levels(a: argparse.Namespace) -> dict:
    if a.form:
        return json.loads(Path(a.form).read_text(encoding="utf-8"))
    if a.stations_file:
        form = {"stations": json.loads(Path(a.stations_file).read_text(encoding="utf-8"))}
        if a.model_file:
            form["model_file"] = a.model_file
        return form
    profile = {"station_type": a.station_type, "ports": a.ports, "kw_per_port": a.kw_per_port}
    if a.simultaneity is not None:
        profile["simultaneity"] = a.simultaneity
    profile = {k: v for k, v in profile.items() if v is not None}  # missing fields: intake says what's wrong
    form = {"bus": a.bus, "station_profile": profile}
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
    if final.connection_summary:
        out.append(_wrap("Connection: " + final.connection_summary, ""))
    if final.notices:
        out.append("Notices: " + ", ".join(final.notices))
        out += [_wrap(f"- {NOTICE_TEXT[n]}") for n in final.notices if n not in ("needs_review",
                                                                                  "rule_assigned_verdict")]
    out += verdict_lines(final)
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
    total, notes = run_cost_detail(history, prices)
    out.append(f"  Total cost: {_usd(total)}")
    out += [f"  Cost note: {n}" for n in notes]
    out.append(f"\nRun folder: {Path(settings.runs_dir) / final.run_folder}")
    return "\n".join(out)


def verdict_lines(final: FinalOutput) -> list[str]:
    """The verdict block: Agent 5's reviewed answer, a rule-assigned verdict, or the stop and its message."""
    out: list[str] = []
    ir = final.interpretation
    if final.verdict_source == "agent5":
        out.append(f"\nVerdict: {ir.verdict.upper()}   Confidence: {ir.confidence}")
        out.append("\nOVERALL")
        out.append(_wrap(ir.summary))
        if ir.relative_summary:
            out.append("\nRELATIVE")
            out.append(_wrap(ir.relative_summary))
        if ir.limiting_factor:
            lf = ir.limiting_factor
            out.append(f"\nLimiting factor: {lf.element} ({lf.kind}, {lf.value}): {lf.description}")
        out.append("\nPoints:")
        for p in ir.points:
            mark = "*" if p.in_summary else "-"
            tag = f" [{p.factor_id}]" if p.factor_id else ""
            out.append(f"  {mark} ({p.section}, {p.kind}){tag} {p.text}")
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
    return out


def render_sequence(final: FinalOutput, history: list[HistoryEntry], steps: Optional[dict],
                    settings: Agent1Settings) -> str:
    """A sequence of stations: the status, each station's connection, the notices (the Level 2 warning names its
    steps), the verdict block as for one station (stage 2), the step table and the original-vs-final counts (or the
    stop), then the history with each entry's step."""
    out = [f"Run {final.run_id}: {final.run_status.upper()} (several stations in sequence)"]
    if final.connection_summary:
        out.append("Connections:")
        out += [_wrap(line) for line in final.connection_summary.splitlines()]
    rows = (steps or {}).get("steps", [])
    if final.notices:
        out.append("Notices: " + ", ".join(final.notices))
        for n in final.notices:
            if n in ("needs_review", "rule_assigned_verdict"):
                continue
            named = [str(r["step"]) for r in rows if n in r.get("notices", [])]
            where = f"(step {', '.join(named)}) " if named else ""
            out.append(_wrap(f"- {where}{NOTICE_TEXT[n]}"))
    if final.verdict_source is not None:   # stage 2: one verdict on the sequence, as for one station
        out += verdict_lines(final)
    if rows:
        out.append("\nSteps:")
        out.append(f"  {'step':>4}  {'bus':<10} {'type':<18} {'kW':>8}  {'agent 3':<8} {'agent 4':<22} "
                   f"{'new':>4} {'worse':>5} {'resolved':>8}  {'cost':>9}")
        for r in rows:
            out.append(f"  {r['step']:>4}  {r['bus']:<10} {r['station_type']:<18} {r['total_kw']:>8g}  "
                       f"{r['agent3_status']:<8} {r['agent4_outcome']:<22} {r['new']:>4} {r['made_worse']:>5} "
                       f"{r['resolved']:>8}  {_usd(r['cost_usd']):>9}")
    combined = (steps or {}).get("combined")
    if combined:
        out.append(f"\nOriginal feeder vs all stations: {combined['new']} new, {combined['made_worse']} made worse, "
                   f"{combined['resolved']} resolved, {combined['unchanged']} unchanged")
        for label, counts in combined["violation_counts"].items():
            out.append(f"  {label}: " + ", ".join(f"{kind} {n}" for kind, n in counts.items()))
    if steps:
        out.append(_wrap("Summary: " + steps["summary"], ""))
    if final.user_message:
        out.append(f"\nNo verdict ({final.stop_reason}).")
        out.append(_wrap(final.user_message, ""))
    if final.needs_review:
        out.append("\n!! The result checker flagged a step's numbers for review.")

    prices = settings.llm_prices
    out.append("\nHistory:")
    out.append(f"  {'#':>2} {'step':>4}  {'agent':<12} {'try':>3}  {'outcome':<26} {'in tok':>9} {'out tok':>8} "
               f"{'cost':>9}  route")
    for e in history:
        tin = "-" if e.input_tokens is None else str(e.input_tokens)
        tout = "-" if e.output_tokens is None else str(e.output_tokens)
        site = "-" if e.site_step is None else str(e.site_step)
        out.append(f"  {e.step:>2} {site:>4}  {e.agent:<12} {e.attempt:>3}  {e.outcome[:26]:<26} {tin:>9} {tout:>8} "
                   f"{_usd(step_cost(e, prices)):>9}  {e.route}")
    total, notes = run_cost_detail(history, prices)
    out.append(f"  Total cost: {_usd(total)}")
    out += [f"  Cost note: {n}" for n in notes]
    out.append(f"\nRun folder: {Path(settings.runs_dir) / final.run_folder}")
    if steps is not None:
        out.append(f"Steps file: {Path(settings.runs_dir) / final.run_id / 'steps.json'}")
    return "\n".join(out)


def render_state(state, settings: Agent1Settings) -> str:
    """A finished run in readable form: a sequence's own layout once it reached the up-front check, else render()."""
    if state.in_sequence:
        return render_sequence(state.final_output, state.history, state.steps_json, settings)
    return render(state.final_output, state.history, settings)


def render_levels(outcome: LevelsOutcome, settings: Agent1Settings) -> str:
    """Each level's normal block, then the summary line and the total cost (or the stop before any level ran)."""
    levels_file = Path(settings.runs_dir) / outcome.run_id / "levels.json"
    if outcome.stopped is not None:
        final, history = outcome.stopped
        return render(final, history, settings) + f"\nLevels file: {levels_file}"
    out = []
    for lr in outcome.levels:
        out.append(f"{'=' * 20} Load level: {level_name(lr.multiplier)} (run {lr.run_id}) {'=' * 20}")
        if lr.state is not None:
            out.append(render(lr.state.final_output, lr.state.history, settings))
        else:
            out.append(f"Run {lr.run_id}: FAILED\n" + _wrap(f"The run ended with an error: {lr.error}. It can be "
                                                            f"resumed with --resume {lr.run_id}."))
        out.append("")
    rec = outcome.record
    out.append(f"Load levels ({outcome.level_set}): {rec['summary']}")
    out.append(f"Total cost, all levels: {_usd(rec['total_cost_usd'])}")
    out += [f"  Cost note: {n}" for n in rec.get("total_cost_notes", [])]
    out.append(f"Levels file: {levels_file}")
    return "\n".join(out)


def levels_exit_code(outcome: LevelsOutcome) -> int:
    if outcome.stopped is not None:
        return EXIT_CODES[outcome.stopped[0].run_status]
    statuses = {row["run_status"] for row in outcome.record["levels"]}
    return 0 if statuses == {"completed"} else (1 if "failed" in statuses else 2)


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m agent1.run", description="Evaluate one EV charging site.")
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--bus", help="the bus to test, e.g. 60")
    where.add_argument("--form", metavar="FILE", help="the form as a JSON file")
    where.add_argument("--resume", metavar="RUN_ID", help="resume an interrupted run from its checkpoint")
    where.add_argument("--stations-file", metavar="FILE",
                       help="several stations in sequence: a JSON list of {\"bus\", \"station_profile\"}, in step "
                            "order (not with the station options)")
    ap.add_argument("--model-file", help="the feeder's master .dss (default FLOW_DEFAULT_MODEL_FILE)")
    ap.add_argument("--station-type", choices=["dc_fast", "level2_commercial"])
    ap.add_argument("--ports", type=int)
    ap.add_argument("--kw-per-port", type=float)
    ap.add_argument("--simultaneity", type=float, help="0 < x <= 1 (default 1.0, the worst case)")
    ap.add_argument("--load-levels", choices=["as_modelled", "standard"],
                    help="as_modelled (default): one study at the model's own load level; standard: also with the "
                         "model's loads scaled by 0.7 and 0.4 (three complete runs)")
    ap.add_argument("--run-id", help="use this run ID (default: a new one)")
    ap.add_argument("--standin", action="store_true", help="free: scripted stand-ins, no LLM call")
    a = ap.parse_args(argv)
    if a.stations_file:
        given = [f"--{n.replace('_', '-')}" for n in ("station_type", "ports", "kw_per_port", "simultaneity")
                 if getattr(a, n) is not None]
        if given:
            ap.error(f"--stations-file can't be combined with {', '.join(given)}: each station's profile is in the "
                     "file")
    return a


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
        form = form_from_args(a)
        if wants_levels(form):
            outcome = asyncio.run(run_evaluation_levels(form, settings=settings, agents=agents, run_id=a.run_id))
            print(render_levels(outcome, settings))
            return levels_exit_code(outcome)
        state = asyncio.run(run_evaluation(form, settings=settings, agents=agents, run_id=a.run_id))
    print(render_state(state, settings))
    return EXIT_CODES[state.final_output.run_status]


if __name__ == "__main__":
    sys.exit(main())
