"""Rerun only Agents 4 and 5 on a saved GridResult. Agent 3 is never called.

    python -m agent1.recheck 20261109T111420Z_46a68d            # live: Agent 4 and Agent 5 LLM calls (cents)
    python -m agent1.recheck 20261109T111420Z_46a68d --standin  # free: scripted reviewer, code-built answer
    python -m agent1.recheck --grid-file fixtures/grid_results/ok_3000.json \
        --station-type dc_fast --ports 20 --kw-per-port 150         # a GridResult JSON file instead of a run

The source is either an earlier run, read from runs/<source run_id>/:
- agent3/transcript.jsonl (or its newest attempt_N/): the last 'result' entry, i.e. the GridResult
- agent4/transcript.jsonl: the station profile from its 'request' entry (or give --station-type/--ports/
  --kw-per-port/--simultaneity)
or a GridResult JSON file (--grid-file; '.json' may be left off), which needs the station profile options.
Writes a new run under runs/tests/recheck_<source>/<new run_id>/ (agent4/, agent5/, recheck.json), where
<source> is the run ID or file_<file name>, so test reruns stay apart from system runs. Prints Agent 4's check, Agent 5's answer, any number in Agent 5's
sentences that isn't a value from the data (even rounded), the tokens and cost per agent, and any warnings.
Agent 5 runs once (its own 3 attempts); there's no Orchestrator escalation here.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
import warnings
from pathlib import Path
from typing import Optional

from agent1.history import step_cost_detail, unique_notes
from agent1.models import HistoryEntry
from agent1.nodes import token_usage
from agent1.settings import Agent1Settings, load_settings
from agent3.models import GridResult
from agent3.runner import utc_stamp
from agent4.models import CheckRequest, CheckResult
from agent5.checks import _walk_numbers, input_numbers
from agent5.models import InterpretationResult, InterpretRequest
from rubric import build_relative_facts
from station import StationProfile


def _entries(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _newest_attempt(folder: Path) -> Path:
    attempts = sorted(folder.glob("attempt_*"), key=lambda p: int(p.name.split("_")[1]))
    return attempts[-1] if attempts else folder


def saved_grid_result(run_folder: Path) -> GridResult:
    transcript = _newest_attempt(run_folder / "agent3") / "transcript.jsonl"
    results = [e["data"] for e in _entries(transcript) if e["kind"] == "result"]
    if not results:
        raise SystemExit(f"no GridResult in {transcript}")
    return GridResult.model_validate(results[-1])


def saved_station_profile(run_folder: Path) -> Optional[StationProfile]:
    transcript = run_folder / "agent4" / "transcript.jsonl"
    if not transcript.is_file():
        return None
    for e in _entries(transcript):
        if e["kind"] == "request" and "station_profile" in e["data"]:
            return StationProfile.model_validate(e["data"]["station_profile"])
    return None


def prose_numbers_not_in_data(result: InterpretationResult, request: InterpretRequest) -> list[tuple[str, float]]:
    """Numbers in Agent 5's sentences that are not a value from the input, even rounded to the digits shown.
    Informational (a calculated number, e.g. a difference, shows up here); not one of Agent 5's checks."""
    known = input_numbers(request, build_relative_facts(request.grid_result))
    texts = [("summary", result.summary or "")]
    texts.append(("relative_summary", result.relative_summary))
    texts += [(f"points[{i}].text", p.text) for i, p in enumerate(result.points)]
    if result.limiting_factor:
        texts.append(("limiting_factor.description", result.limiting_factor.description))
    texts += [(f"statement {s.statement_id}", s.text) for s in result.required_statements]
    out = []
    for where, text in texts:
        found: set[float] = set()
        _walk_numbers(text, found)
        for x in sorted(found):
            digits = len(repr(x).split(".")[1]) if "." in repr(x) and not repr(x).endswith(".0") else 0
            if not any(round(v, digits) == x for v in known):
                out.append((where, x))
    return out


def _entry(agent: str, outcome: str, tokens: dict) -> HistoryEntry:
    from datetime import datetime, timezone
    t = datetime.now(timezone.utc)
    return HistoryEntry(step=1, agent=agent, attempt=1, started_at=t, ended_at=t, outcome=outcome, route="recheck",
                        **tokens)


def grid_file_path(path: str) -> Path:
    """The GridResult file: as given, else with '.json' added; relative paths from here, else the project root."""
    import config
    for candidate in (Path(path), Path(path + ".json")):
        for base in (Path.cwd(), config.ROOT):
            p = candidate if candidate.is_absolute() else base / candidate
            if p.is_file():
                return p
    raise SystemExit(f"GridResult file not found: {path}")


def load_source(settings: Agent1Settings, run_id: Optional[str] = None, grid_file: Optional[str] = None,
                profile: Optional[StationProfile] = None) -> tuple[str, GridResult, StationProfile]:
    """(source label, GridResult, station profile), from an earlier run or from a GridResult JSON file."""
    if (run_id is None) == (grid_file is None):
        raise SystemExit("give either a run ID or --grid-file, not both")
    if run_id is not None:
        source = Path(settings.runs_dir) / run_id
        grid, label = saved_grid_result(source), run_id
        profile = profile or saved_station_profile(source)
        if profile is None:
            raise SystemExit("no station profile in the source run: give --station-type, --ports and --kw-per-port")
    else:
        path = grid_file_path(grid_file)
        grid, label = GridResult.model_validate_json(path.read_text(encoding="utf-8")), f"file_{path.stem}"
        if profile is None:
            raise SystemExit("a GridResult file needs the station profile: give --station-type, --ports and --kw-per-port")
    if grid.status != "ok":
        raise SystemExit(f"{label}: Agent 3's result is '{grid.status}', so there's nothing to check")
    if profile.total_kw != grid.request.charger.kw:
        raise SystemExit(f"the station profile's total_kw ({profile.total_kw}) doesn't match the charger kW in the "
                         f"GridResult ({grid.request.charger.kw})")
    return label, grid, profile


async def recheck(source_run_id: Optional[str], settings: Agent1Settings, profile: Optional[StationProfile] = None,
                  standin: bool = False, grid_file: Optional[str] = None) -> dict:
    from agent4.runner import run_result_checker
    from agent4.settings import load_settings as load4
    from agent5.runner import run_interpreter
    from agent5.settings import load_settings as load5

    source_run_id, grid, profile = load_source(settings, source_run_id, grid_file, profile)

    llm4 = llm5 = None
    if standin:
        from agent4.testing.standin import ScriptedReviewer
        llm4 = ScriptedReviewer()
    root = Path(settings.runs_dir) / "tests" / f"recheck_{source_run_id}"
    run_id = utc_stamp() + "_" + uuid.uuid4().hex[:6]
    out: dict = {"source_run_id": source_run_id, "run_id": run_id, "folder": str(root / run_id),
                 "warnings": [], "steps": []}

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with token_usage() as usage4:
            check: CheckResult = await run_result_checker(
                CheckRequest(run_id=run_id, grid_result=grid, station_profile=profile),
                runs_root=root, settings=load4(), llm=llm4)
        out["check_result"] = check
        out["steps"].append(_entry("agent4", check.outcome, usage4.tokens))
        if check.outcome != "blocked":
            request = InterpretRequest(run_id=run_id, grid_result=grid, check_result=check, station_profile=profile)
            if standin:
                from agent1.testing.standins import auto_answer
                from agent5.testing.standin import ScriptedInterpreter
                llm5 = ScriptedInterpreter([auto_answer(request)], model_label="auto-standin")
            with token_usage() as usage5:
                result = await run_interpreter(request, runs_root=root, settings=load5(), llm=llm5)
            out["interpretation"] = result
            out["prose_numbers_not_in_data"] = prose_numbers_not_in_data(result, request) if result.status == "ok" else []
            out["steps"].append(_entry("agent5", result.status, usage5.tokens))
    out["warnings"] = sorted({f"{w.category.__name__}: {w.message}" for w in caught})
    return out


def render(out: dict, settings: Agent1Settings) -> str:
    lines = [f"Recheck of {out['source_run_id']} -> {out['run_id']}"]
    c: CheckResult = out["check_result"]
    lines.append(f"\nAgent 4: {c.outcome}   needs_review: {c.needs_review}")
    lines += [f"  {i.check_id} {i.outcome}: {i.detail}" for i in c.code_checks]
    if c.llm_review:
        lines += [f"  {a.question_id} {a.rating}: {a.reason}" for a in c.llm_review.answers]
        lines.append(f"  overall {c.llm_review.overall.rating}: {c.llm_review.overall.reason}")
    lines += [f"  warning {w.source}/{w.check_id}: {w.message}" for w in c.warnings]
    r: Optional[InterpretationResult] = out.get("interpretation")
    if r is not None:
        lines.append(f"\nAgent 5: {r.status}   attempts: {r.attempts}   model: {r.llm_model}")
        lines.append("  Rules fired: " + ("; ".join(f"{f.rule_id} (rules out {'/'.join(f.rules_out)}): {f.reason}"
                                                     for f in r.rules_applied) or "none"))
        lines.append(f"  Allowed: verdict {', '.join(r.allowed_verdicts)}; confidence {', '.join(r.allowed_confidence)}")
        if r.status == "ok":
            lines.append(f"  Verdict: {r.verdict}   Confidence: {r.confidence}")
            lf = r.limiting_factor
            lines.append("  Limiting factor: " + (f"{lf.element} ({lf.kind}, {lf.value}): {lf.description}" if lf else "none"))
            lines.append(f"  OVERALL: {r.summary}")
            if r.relative_summary:
                lines.append(f"  RELATIVE: {r.relative_summary}")
            for p in r.points:
                vals = ", ".join(f"{v.name}={v.value}" for v in p.values or [])
                lines.append(f"  - ({p.section}, {p.kind}{', ' + p.factor_id if p.factor_id else ''}) {p.text}"
                             + (f"  [{vals}]" if vals else ""))
            for s in r.required_statements:
                lines.append(f"  {s.statement_id}: {s.text}")
            calc = out.get("prose_numbers_not_in_data", [])
            lines.append("  Numbers in sentences not found in the data (even rounded): "
                         + (", ".join(f"{x} ({where})" for where, x in calc) if calc else "none"))
        else:
            lines.append(f"  failure: {r.failure.failure_type}")
            lines += [f"  attempt {i + 1}: {e}" for i, e in enumerate(r.failure.attempt_errors)]
    lines.append("\nTokens and cost:")
    total, unknown, notes = 0.0, False, []
    for e in out["steps"]:
        cost, step_notes = step_cost_detail(e, settings.llm_prices)
        unknown |= cost is None and e.input_tokens is not None
        total += cost or 0.0
        notes += step_notes
        lines.append(f"  {e.agent}: in {e.input_tokens if e.input_tokens is not None else '-'}, "
                     f"out {e.output_tokens if e.output_tokens is not None else '-'}, "
                     f"model {e.llm_model or '-'}, cost {'-' if cost is None else f'${cost:.4f}'}")
    lines.append(f"  Total: {'-' if unknown else f'${total:.4f}'}")
    lines += [f"  Cost note: {n}" for n in unique_notes(notes)]
    lines.append("\nWarnings: " + ("; ".join(out["warnings"]) if out["warnings"] else "none"))
    lines.append(f"\nRun folder: {out['folder']}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None, *, settings: Optional[Agent1Settings] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m agent1.recheck", description="Rerun Agents 4 and 5 on a saved GridResult.")
    ap.add_argument("run_id", nargs="?", help="the earlier run whose GridResult to reuse")
    ap.add_argument("--grid-file", help="a GridResult JSON file instead of a run (needs the station profile options)")
    ap.add_argument("--standin", action="store_true", help="free: scripted reviewer and a code-built answer")
    ap.add_argument("--station-type", choices=["dc_fast", "level2_commercial", "level2_home"])
    ap.add_argument("--ports", type=int)
    ap.add_argument("--kw-per-port", type=float)
    ap.add_argument("--simultaneity", type=float, default=1.0)
    a = ap.parse_args(argv)
    if (a.run_id is None) == (a.grid_file is None):
        ap.error("give either a run ID or --grid-file")
    settings = settings or load_settings()
    profile = None
    if a.station_type:
        profile = StationProfile(station_type=a.station_type, ports=a.ports, kw_per_port=a.kw_per_port,
                                 simultaneity=a.simultaneity)
    out = asyncio.run(recheck(a.run_id, settings, profile, a.standin, grid_file=a.grid_file))
    folder = Path(out["folder"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "recheck.json").write_text(json.dumps({
        "source_run_id": out["source_run_id"], "run_id": out["run_id"],
        "check_result": out["check_result"].model_dump(mode="json"),
        "interpretation": out["interpretation"].model_dump(mode="json") if out.get("interpretation") else None,
        "prose_numbers_not_in_data": out.get("prose_numbers_not_in_data", []),
        "steps": [e.model_dump(mode="json") for e in out["steps"]], "warnings": out["warnings"]}, indent=2),
        encoding="utf-8")
    print(render(out, settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
