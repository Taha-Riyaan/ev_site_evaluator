"""Agent 3 runner: the plain Python loop around the LLM and the PowerMCP OpenDSS tools.

How it works:
- SKILL.md is the system prompt; the GridRequest is the first message.
- Provider-neutral LLM via LangChain `init_chat_model` (model string from config).
- PowerMCP via `langchain-mcp-adapters` with ONE stateful session per run (the
  adapter is stateless by default, which would lose the loaded circuit between calls).
- The wrapper (v0.3.0): every tool result is saved as an artifact
  (`agent3/artifacts.py`); the LLM gets a header (ID, tool, model state) plus a view
  or the full text (`agent3/views.py`). A local `read_artifact` tool, bound next to
  the MCP tools, does targeted look-ups in the saved results.
- The run ends when the LLM calls `submit_result` with POINTERS to artifacts
  (`AgentSubmission`). Schema errors, pointer-check errors and notes on absent code
  caveats go back to the LLM. Then code extracts every value from the pointed
  artifacts into `GridFacts` (`agent3/extract.py`), and, for `ok`, computes the
  comparison (`agent3/compare.py`). A failure at that stage is a code or physics
  problem: `unexpected_error` (stage `submission`) with partial results.
- One shared attempt counter (3) for failed submissions.
- One reminder if the LLM stops without submitting, then a failure result.
- Hard cap of `max_tool_calls` (default 70) tool calls (submit_result included), stated to the LLM in the first message → `step_limit_reached`.
- Preflight before any LLM call: the model file and the files it redirects to
  exist and sit under the allowed roots (and are fingerprinted, SHA-256); the server
  command exists; the expected tools loaded; then the bus check and the connection
  plan (`bus_preflight`), in code, in the run's session: compile, model summary
  (0 buses -> model_not_found), buses table (bus missing -> bus_not_found), the
  transformers and loads tables, then the connection rule (agent3/connection.py:
  phase_mismatch, bus_level_not_supported, multiple_service_transformers,
  station_too_large, or a ConnectionPlan). Each of those calls is retried once on
  failure; a call that still fails stops the run. Code then writes the station model
  (a derived master in the `_derived` folder next to the model). The LLM's procedure reloads the
  model itself (its step 1), and later compiles the station model (its step 5).
- v0.5.0, a step of a sequence (`request.prior_stations`): code writes the baseline model (the combined
  model of the earlier stations) and the with-station model (all the stations so far); the preflight first
  reads the original feeder's model summary (for check c), then checks the bus and re-plans this station on the
  baseline model, using the earlier plans unchanged; the re-plan must equal `request.planned_connection`
  (else unexpected_error, stage bus_check). `plan_sequence` is the up-front check: every station's plan, in
  order, on the original feeder, before any study.

Not in this version: enforcing the don't-change-the-grid rule in code. Tool calls are
logged, so tests (the checklist's K10) can check them.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from config import FILTER_SCRIPT
from agent3.settings import Agent3Settings, load_settings
from agent3.models import PROCEDURE_VERSION, AgentSubmission, ConnectionPlan, GridRequest, GridResult, RunFacts
from agent3.compare import build_comparison
from agent3 import views
from agent3.artifacts import READ_TOOL, ArtifactError, ArtifactStore, parse_result, read_artifact, read_tool_spec
from agent3.connection import (
    Stop, StationModel, StationModelError, model_hashes, plan_connection, write_station_master,
)
from agent3.extract import bus_row, call_caveats, check_pointers, extract
from agent3.views import ViewContext

SUBMIT_TOOL = "submit_result"

# Tools SKILL.md and the bus preflight rely on. Preflight fails if any are missing from the server.
REQUIRED_TOOLS = {
    "compile_opendss_file", "get_model_summary_records", "get_buses_records",
    "get_regcontrols_records", "get_pd_elements_records", "solve_snapshot",
    "get_results_summary_records", "get_violation_voltage_ln_nodes_records",
    "get_current_loading_percent_records",
    "get_voltage_mag_ln_nodes_records", "get_transformers_records", "get_element_data",
    "get_loads_records", "edit_element",
}

REMINDER = (
    "You stopped without calling submit_result. The run only ends when you call "
    "submit_result with the full result (or a failure status). Call it now."
)


# --------------------------------------------------------------------------
# Run record (what tests and logs look at)
# --------------------------------------------------------------------------


@dataclass
class ToolCallRecord:
    n: int
    name: str
    args: dict
    ok: bool
    result_chars: int
    note: str = ""
    artifact: Optional[str] = None   # the artifact ID (MCP tools only)
    sent_chars: int = 0              # what the LLM received (header + view or full text)


@dataclass
class AgentRun:
    result: GridResult
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    run_dir: Optional[Path] = None
    reminded: bool = False
    store: Optional[ArtifactStore] = None


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _inline_refs(schema: dict) -> dict:
    """Inline $defs/$ref so the tool schema is plain JSON Schema for any provider."""
    schema = copy.deepcopy(schema)
    defs = schema.pop("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                target = copy.deepcopy(defs[node["$ref"].split("/")[-1]])
                rest = {k: v for k, v in node.items() if k != "$ref"}
                return walk({**target, **rest})
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def submit_tool_spec() -> dict:
    return {
        "type": "function",
        "function": {
            "name": SUBMIT_TOOL,
            "description": (
                "Finish the run. Call once with pointers (artifact IDs from the tool-result headers) and the "
                "8 headline numbers, or with a failure status, failed_stage and reason. Code checks the pointers "
                "and extracts every value. If it returns errors, fix exactly those and call again."
            ),
            "parameters": _inline_refs(AgentSubmission.model_json_schema()),
        },
    }


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and "text" in block:
                parts.append(block["text"])
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return str(content)


def _redirected_files(master: Path) -> list[Path]:
    """Files a .dss master pulls in with Redirect/Compile (one level, comments ignored)."""
    found = []
    try:
        text = master.read_text(errors="ignore")
    except OSError:
        return found
    for line in text.splitlines():
        line = line.split("!")[0].split("//")[0].strip()
        m = re.match(r"(?i)^(redirect|compile)\s+\(?\s*\"?([^\")]+)\"?\s*\)?", line)
        if m:
            found.append((master.parent / m.group(2).strip()).resolve())
    return found


def _under_roots(path: Path, roots: list[str]) -> bool:
    if not roots:
        return True  # server decides; with no roots it confines to its start directory
    for r in roots:
        try:
            path.resolve().relative_to(Path(r).resolve())
            return True
        except ValueError:
            continue
    return False


def preflight_model(request: GridRequest, settings: Agent3Settings) -> Optional[str]:
    """Return a reason string if the model can't be run, else None. No LLM involved."""
    master = Path(request.model_file)
    if not master.is_file():
        return f"model file not found: {master}"
    if not _under_roots(master, settings.allowed_roots):
        return f"model file is outside the allowed roots {settings.allowed_roots}: {master}"
    missing = [str(p) for p in _redirected_files(master) if not p.is_file()]
    if missing:
        return "files referenced by the model are missing: " + ", ".join(missing)
    return None


def server_command_problem(settings: Agent3Settings) -> Optional[str]:
    """Check the PowerMCP server command and script exist before launching anything."""
    import shutil
    cmd = settings.mcp_command
    if not (shutil.which(cmd) or Path(cmd).is_file()):
        return f"MCP server command not found: {cmd!r}. Check FLOW_MCP_COMMAND in .env."
    for a in settings.mcp_args:
        if a.lower().endswith(".py") and not Path(a).is_file():
            return f"MCP server script not found: {a!r}. Check FLOW_MCP_ARGS in .env."
    return None


def skill_version(skill_text: str) -> str:
    """`metadata.version` from SKILL.md's front matter; the models' constant if it can't be read."""
    text = skill_text.replace("\r\n", "\n")
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    found = re.search(r"^\s+version:\s*[\"']?([^\"'\n]+?)[\"']?\s*$", m.group(1), re.M) if m else None
    return found.group(1) if found else PROCEDURE_VERSION


def _failure(request, status, stage, reason, settings, n_calls=0, n_submits=0, llm_call_failed=False,
             version: str = PROCEDURE_VERSION, artifacts=(), plan: Optional[ConnectionPlan] = None) -> GridResult:
    return GridResult(
        status=status, failed_stage=stage, reason=reason,
        run_facts=RunFacts(procedure_version=version, connection=plan),
        request=request, tool_calls_used=n_calls, submission_attempts=n_submits,
        llm_model=settings.llm_model, llm_call_failed=llm_call_failed, artifacts=list(artifacts),
    )


# --------------------------------------------------------------------------
# The bus check: code, in the run's session, before any LLM call
# --------------------------------------------------------------------------

PREFLIGHT_TRIES = 2            # each bus-preflight call: the call, plus one retry if it fails
PREFLIGHT_CALL = 0             # ToolCallRecord.n of a preflight call: code's, outside the LLM's tool-call budget


StopTuple = tuple[str, str, str]   # (status, failed_stage, reason)


def _preflight_caller(tools_by_name: dict, log, records: list[ToolCallRecord]):
    """The preflight's tool call: (ok, the result's payload, the last result text), retried once if it fails.
    Every try is recorded in `records` (outside the LLM's tool-call budget) and logged."""
    null_ok = {"get_transformers_records", "get_loads_records"}  # a model with none: the payload is null

    async def call(name: str, **args) -> tuple[bool, Any, str]:
        for attempt in range(1, PREFLIGHT_TRIES + 1):
            try:
                out = await tools_by_name[name].ainvoke(
                    {"args": args, "name": name, "id": f"preflight_{name}_{attempt}", "type": "tool_call"})
                text = _content_text(getattr(out, "content", out))
                ok, obj = parse_result(text)
                data = obj.get("payload") if isinstance(obj, dict) and "payload" in obj else obj
                if name != "compile_opendss_file" and not isinstance(data, dict) and not (
                        name in null_ok and ok and data is None):
                    ok = False  # the summary and the tables must be JSON objects
            except Exception as e:  # tool transport errors etc.
                text, ok, data = f"Tool error: {type(e).__name__}: {e}", False, None
            records.append(ToolCallRecord(PREFLIGHT_CALL, name, args, ok, len(text), note=f"preflight, try {attempt}"))
            log("preflight_tool", {"name": name, "args": args, "try": attempt, "ok": ok, "result_chars": len(text),
                                   **({} if ok else {"error": text[:300]})})
            if ok:
                return True, data, text
        return False, None, text

    return call


def _failed(name: str, text: str) -> str:
    return f"{name} failed {PREFLIGHT_TRIES} times: " + " ".join(text.split())[:300]


async def _compile_and_summary(call, model_file: str) -> tuple[Optional[StopTuple], Optional[dict]]:
    """Compile a model and read its summary: (stop or None, the summary)."""
    ok, _, text = await call("compile_opendss_file", dss_file=model_file, force_recompile=True)
    if not ok:
        return ("compile_failed", "compile", _failed("compile_opendss_file", text)), None
    ok, summary, text = await call("get_model_summary_records")
    if not ok:
        return ("compile_failed", "compile", _failed("get_model_summary_records", text)), None
    if not summary.get("buses"):
        return ("model_not_found", "compile", "model summary shows 0 buses: the model file was not found or is "
                                              "empty"), None
    return None, summary


def _bus_check(request: GridRequest, buses: dict) -> Optional[StopTuple]:
    """The bus check on the buses table. Same bus rule as the extraction (`bus_row`: case-insensitive name)."""
    try:
        row = bus_row(buses, request.bus)
        if row is not None:
            [int(n) for n in row["nodes"]]
    except (KeyError, TypeError, ValueError) as e:
        return "unexpected_error", "bus_check", f"get_buses_records couldn't be read: {type(e).__name__}: {e}"
    if row is None:
        return "bus_not_found", "bus_check", f"bus '{request.bus}' not found among {len(buses['name'])} buses"
    return None


async def _plan_tables(call) -> tuple[Optional[StopTuple], Any, Any]:
    """The connection plan's tables (v0.4.0): the feeder's transformers (existing ones a station may use) and
    loads (names). (stop or None, transformers, loads)."""
    ok, transformers, text = await call("get_transformers_records")
    if not ok:
        return ("unexpected_error", "bus_check", _failed("get_transformers_records", text)), None, None
    ok, loads, text = await call("get_loads_records")
    if not ok:
        return ("unexpected_error", "bus_check", _failed("get_loads_records", text)), None, None
    return None, transformers, loads


def _plan(request: GridRequest, buses: dict, transformers: Any, loads: Any, service_max_kv_ll: float,
          prior_plans=()) -> tuple[Optional[StopTuple], Optional[ConnectionPlan]]:
    try:
        outcome = plan_connection(request, buses, transformers, (loads or {}).get("name") or [], service_max_kv_ll,
                                  prior_plans=prior_plans)
    except Exception as e:  # a table code can't read
        return ("unexpected_error", "bus_check", f"the connection plan couldn't be built: {type(e).__name__}: "
                                                 f"{' '.join(str(e).split())[:300]}"), None
    if isinstance(outcome, Stop):
        return outcome.as_tuple(), None
    return None, outcome


async def bus_preflight(request: GridRequest, tools_by_name: dict, log, service_max_kv_ll: float = 1.0, *,
                        model_file: Optional[str] = None, prior_plans=()
                        ) -> tuple[Optional[StopTuple], list[ToolCallRecord], Optional[ConnectionPlan]]:
    """Load the model, check the bus and build the connection plan, in code. Returns ((status, failed_stage,
    reason) or None, the calls made, the plan or None). Same bus rule as the extraction (`bus_row`:
    case-insensitive name).

    v0.5.0: `model_file` is the model to check against (a sequence step's baseline model: the original feeder
    plus the earlier stations; default the request's model file), and `prior_plans` the earlier stations' plans,
    used unchanged by the connection rule."""
    records: list[ToolCallRecord] = []
    call = _preflight_caller(tools_by_name, log, records)
    stop, _ = await _compile_and_summary(call, model_file or request.model_file)
    if stop is not None:
        return stop, records, None
    ok, buses, text = await call("get_buses_records")
    if not ok:
        return ("unexpected_error", "bus_check", _failed("get_buses_records", text)), records, None
    stop = _bus_check(request, buses)
    if stop is not None:
        return stop, records, None
    stop, transformers, loads = await _plan_tables(call)
    if stop is not None:
        return stop, records, None
    stop, plan = _plan(request, buses, transformers, loads, service_max_kv_ll, prior_plans)
    return stop, records, plan


BASELINE_HEAD = "Baseline model for this run (compile it in step 1): "
EARLIER_HEAD = ("Earlier stations (already in the baseline model: part of the feeder for this study, not the new "
                "station; don't confirm or change them):\n")


def earlier_station_line(k: int, prior) -> str:
    """One line per earlier station for the first message: bus, building bus, transformer and loads."""
    p = prior.connection
    tx = ", ".join(f"{t.name} ({t.kva:g} kVA)" for t in p.transformers) or (
        f"existing {p.existing_transformer}" if p.existing_transformer else "none (connected directly)")
    loads = ", ".join(ld.name for ld in p.loads)
    return f"- Station {k}: bus {prior.bus}, building bus {p.building_bus}, transformer {tx}, loads {loads}"


def _first_message(request: GridRequest, max_tool_calls: int, max_control_iter: Optional[int] = None,
                   plan: Optional[ConnectionPlan] = None, baseline_model: Optional[str] = None) -> str:
    """v0.5.0: with a plan, both model paths (the baseline model: the request's model file, or in a sequence the
    combined model of the earlier stations; and the station model), and the earlier stations, one line each."""
    solver = ("" if max_control_iter is None else
              f"Solver setting for this run: max_control_iter={max_control_iter} on every solve_snapshot call.\n\n")
    station = ""
    if plan is not None:
        earlier = ""
        if request.prior_stations:
            earlier = EARLIER_HEAD + "\n".join(earlier_station_line(k, p) for k, p in
                                                enumerate(request.prior_stations, start=1)) + "\n\n"
        station = (f"{BASELINE_HEAD}{baseline_model or request.model_file}\n\n" + earlier +
                   f"Station model for this run (written by code; compile it in step 5): {plan.station_master}\n\n"
                   "Connection plan (built by code; the station model holds exactly these elements):\n"
                   + plan.model_dump_json(indent=2) + "\n\n")
    return (
        "Run the EV charger grid study for this GridRequest, following your procedure exactly. "
        "Finish by calling submit_result.\n\n"
        f"Tool-call budget for this run: {max_tool_calls} calls in total, including submit_result.\n\n"
        + solver + station +
        # load_level is for tracing only: Agent 3 doesn't act on it, so its LLM doesn't see it. The earlier stations
        # are listed above, and the planned connection is the plan above, so neither is repeated here
        "GridRequest:\n" + request.model_dump_json(indent=2, exclude={"load_level", "prior_stations",
                                                                      "planned_connection"})
    )


# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------


async def run_loop(request: GridRequest, llm, tools: list, settings: Agent3Settings, log,
                   run_dir: Optional[Path] = None, ref_base: Optional[Path] = None,
                   station: Optional[StationModel] = None) -> AgentRun:
    """Plain loop: model -> tools -> model, with the submit/attempt/reminder/cap rules.

    `station` (v0.4.0): the connection plan and the station model the preflight built; the first message states
    them, and the pointer checks and the extraction check against them.

    `llm` is any LangChain chat model (or a test stand-in) with .bind_tools().ainvoke().
    `tools` are LangChain tools (the PowerMCP tools from the session).
    Every tool result is saved as an artifact under `run_dir`/artifacts/ (nothing is written
    when run_dir is None); `ref_base` is the folder ArtifactRef paths are relative to.
    """
    from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

    tools_by_name = {t.name: t for t in tools}
    model_label = getattr(llm, "model_label", settings.llm_model)  # stand-ins identify themselves
    settings = settings.model_copy(update={"llm_model": model_label})
    skill_text = settings.skill_path.read_text(encoding="utf-8")
    version = skill_version(skill_text)
    model = llm.bind_tools(list(tools) + [read_tool_spec(settings.read_default_rows, settings.read_max_rows),
                                          submit_tool_spec()])
    plan = station.plan if station is not None else None
    messages = [SystemMessage(content=skill_text), HumanMessage(content=_first_message(
        request, settings.max_tool_calls, settings.max_control_iter, plan,
        station.baseline_model if station is not None else None))]
    store = ArtifactStore(run_dir=run_dir, ref_base=ref_base, station_master=station.master_path if station else None)
    run = AgentRun(result=None, store=store)  # type: ignore[arg-type]
    n_calls = n_submits = failed_submits = 0

    def finish(result: GridResult) -> AgentRun:
        run.result = result
        log("result", result.model_dump(mode="json"))
        return run

    def reply(tc: dict, name: str, text: str) -> None:
        messages.append(ToolMessage(content=text, tool_call_id=tc["id"], name=name))

    while True:
        try:
            ai = await model.ainvoke(messages)
        except Exception as e:  # bad key, no credits, network, rate limit...
            log("llm_error", repr(e))
            return finish(_failure(request, "unexpected_error", "agent_loop",
                                   f"LLM call failed: {type(e).__name__}: {str(e)[:300]}",
                                   settings, n_calls, n_submits, llm_call_failed=True, version=version, plan=plan))
        messages.append(ai)
        log("ai", {"text": _content_text(ai.content)[:2000], "tool_calls": ai.tool_calls})

        if not ai.tool_calls:
            if not run.reminded:
                run.reminded = True
                messages.append(HumanMessage(content=REMINDER))
                log("reminder", REMINDER)
                continue
            return finish(_failure(request, "unexpected_error", "agent_loop",
                                   "agent stopped without calling submit_result after one reminder",
                                   settings, n_calls, n_submits, version=version, plan=plan))

        for tc in ai.tool_calls:
            n_calls += 1
            if n_calls > settings.max_tool_calls:
                return finish(_failure(request, "step_limit_reached", "agent_loop",
                                       f"tool-call cap of {settings.max_tool_calls} reached",
                                       settings, n_calls - 1, n_submits, version=version, plan=plan))
            args = tc.get("args", {}) or {}

            # ---------------- submit_result: schema, pointer checks, extraction ----------------
            if tc["name"] == SUBMIT_TOOL:
                n_submits += 1
                errors, kind, sub, ext = None, "", None, None
                try:
                    sub = AgentSubmission.model_validate(args)
                except ValidationError as e:
                    errors = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
                    kind = "schema"
                if sub is not None:
                    pointer_errors = check_pointers(sub, store, request, settings.max_control_iter, station)
                    if pointer_errors:
                        errors, kind = "; ".join(pointer_errors), "pointers"
                    else:
                        ext = extract(sub, store, request, version, settings.service_max_kv_ll,
                                      settings.primary_max_kv_ll, station=station)
                        if ext.note_errors and ext.problem is None:
                            errors, kind = "; ".join(ext.note_errors), "caveat_notes"
                if errors is not None:
                    failed_submits += 1
                    run.tool_calls.append(ToolCallRecord(n_calls, SUBMIT_TOOL, {}, False, 0, f"invalid ({kind})"))
                    log("submit_invalid", {"kind": kind, "errors": errors})
                    if failed_submits >= settings.max_attempts:
                        return finish(_failure(request, "unexpected_error", "submission",
                                               f"submission failed validation {failed_submits} times; last errors: {errors[:500]}",
                                               settings, n_calls, n_submits, version=version, plan=plan))
                    reply(tc, SUBMIT_TOOL, f"Submission rejected ({failed_submits}/{settings.max_attempts}). "
                                           f"Fix exactly these and call submit_result again: {errors}")
                    continue
                runner_fields = dict(request=request, tool_calls_used=n_calls, submission_attempts=n_submits,
                                     llm_model=settings.llm_model, artifacts=ext.refs)
                log("submission", {"pointers": sub.model_dump(mode="json"),
                                   "artifacts": [r.model_dump() for r in ext.refs]})
                if ext.problem is not None:  # a code or physics problem, not an LLM slip
                    log("extraction_error", ext.problem)
                    run.tool_calls.append(ToolCallRecord(n_calls, SUBMIT_TOOL, {}, True, 0, "extraction_error"))
                    if ext.partial is None:
                        return finish(_failure(request, "unexpected_error", "submission", ext.problem,
                                               settings, n_calls, n_submits, version=version, artifacts=ext.refs,
                                               plan=plan))
                    return finish(GridResult(**ext.partial.model_dump(), **runner_fields))
                facts = ext.facts
                run.tool_calls.append(ToolCallRecord(n_calls, SUBMIT_TOOL, {}, True, 0, "accepted"))
                comparison = None
                if facts.status == "ok":
                    try:
                        comparison = build_comparison(facts.baseline, facts.with_charger,
                                                      facts.largest_voltage_drop, request.limits)
                    except Exception as e:  # the validators should have caught anything that lands here
                        reason = " ".join(f"comparison failed: {type(e).__name__}: {e}".split())
                        log("comparison_error", reason)
                        partial = {**facts.model_dump(), "status": "unexpected_error",
                                   "failed_stage": "submission", "reason": reason}
                        return finish(GridResult(**partial, **runner_fields))
                return finish(GridResult(**facts.model_dump(), comparison=comparison, **runner_fields))

            # ---------------- read_artifact: local, not saved as an artifact ----------------
            if tc["name"] == READ_TOOL:
                try:
                    text, n_rows = read_artifact(store, args.get("id"), args.get("filter", "") or "",
                                                 args.get("offset", 0), args.get("limit"),
                                                 settings.read_default_rows, settings.read_max_rows)
                    ok = True
                except ArtifactError as e:
                    text, n_rows, ok = f"read_artifact error: {e}", 0, False
                reply(tc, READ_TOOL, text)
                run.tool_calls.append(ToolCallRecord(n_calls, READ_TOOL, args, ok, len(text), sent_chars=len(text)))
                log("tool", {"n": n_calls, "name": READ_TOOL, "args": args, "ok": ok,
                             "filter": args.get("filter", ""), "rows": n_rows, "sent_chars": len(text)})
                continue

            # ---------------- PowerMCP tools: artifact, then header + view ----------------
            tool = tools_by_name.get(tc["name"])
            failed_call = tool is None
            if tool is None:
                text = f"Unknown tool '{tc['name']}'."
            else:
                try:
                    out = await tool.ainvoke({**tc, "type": "tool_call"})
                    text = _content_text(getattr(out, "content", out))
                except Exception as e:  # tool transport errors etc.
                    text, failed_call = f"Tool error: {e}", True
            art = store.record(n_calls, tc["name"], args, text, force_failed=failed_call)
            ctx = ViewContext(bus=request.bus, limits=request.limits, worst_n=settings.view_worst_n,
                              threshold_chars=settings.view_threshold_chars,
                              regcontrols=store.latest("get_regcontrols_records"),
                              buses=store.latest("get_buses_records"),
                              service_max_kv_ll=settings.service_max_kv_ll,
                              primary_max_kv_ll=settings.primary_max_kv_ll,
                              building_bus=plan.building_bus if plan else None,
                              # every station's transformers (v0.5.0: the earlier ones too, all confirmed in step 8)
                              station_transformers=tuple(t.name for p in station.all_plans
                                                         for t in p.transformers) if plan else ())
            sent = views.message(art, store.labels[art["id"]], call_caveats(art, store), ctx)
            reply(tc, tc["name"], sent)
            run.tool_calls.append(ToolCallRecord(n_calls, tc["name"], args, art["ok"], len(text),
                                                 artifact=art["id"], sent_chars=len(sent)))
            log("tool", {"n": n_calls, "name": tc["name"], "args": args, "ok": art["ok"], "artifact": art["id"],
                         "state": store.labels[art["id"]], "result_chars": len(text), "sent_chars": len(sent)})


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def utc_stamp() -> str:
    """Sortable, Windows-safe UTC time, e.g. 20261109T034149Z."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


PROMPT_CACHE = {"type": "ephemeral"}  # Anthropic's automatic caching, default 5-minute TTL


def with_prompt_cache(llm, settings: Agent3Settings):
    """Turn on Anthropic's automatic prompt caching for a model the runner created.

    Each turn resends the same tools and system prompt plus a growing history, so a top-level `cache_control`
    in the request lets Anthropic move the cache breakpoint forward every turn. Only for `ChatAnthropic` on the
    direct API (`_llm_type == "anthropic-chat"`): other routes don't accept the top-level field, and other
    providers cache automatically. Any other model, or AGENT3_PROMPT_CACHE=false, returns `llm` unchanged."""
    if not settings.prompt_cache:
        return llm
    try:
        from langchain_anthropic import ChatAnthropic
    except ImportError:  # no Anthropic package installed: the model can't be Anthropic's
        return llm
    if not isinstance(llm, ChatAnthropic) or getattr(llm, "_llm_type", None) != "anthropic-chat":
        return llm
    return llm.model_copy(update={"model_kwargs": {**llm.model_kwargs, "cache_control": dict(PROMPT_CACHE)}})


async def run_grid_agent(request: GridRequest, settings: Optional[Agent3Settings] = None, llm=None,
                         run_id: Optional[str] = None, runs_root: Optional[Path] = None,
                         run_dir: Optional[Path] = None) -> AgentRun:
    """Run Agent 3 for one request. Starts its own PowerMCP OpenDSS server and session.

    `run_id` is the system run's ID (the orchestrator passes it); one is generated if not given.
    Logs go to <runs_root>/<run_id>/agent3/, where runs_root defaults to settings.runs_dir.
    The checklist passes its own session folder, so test runs stay apart from system runs.
    `run_dir`, if given, is the exact folder to log to instead (the orchestrator passes
    runs/<run_id>/agent3/attempt_N/ for a rerun, so nothing is overwritten).
    """
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_mcp_adapters.tools import load_mcp_tools

    settings = settings or load_settings()
    run_id = run_id or utc_stamp() + "_" + uuid.uuid4().hex[:6]
    run_dir = Path(run_dir) if run_dir is not None else Path(runs_root or settings.runs_dir) / run_id / "agent3"
    run_dir.mkdir(parents=True, exist_ok=True)
    log_file = (run_dir / "transcript.jsonl").open("a", encoding="utf-8")

    def log(kind: str, data: Any) -> None:
        log_file.write(json.dumps({"kind": kind, "data": data}, default=str) + "\n")
        log_file.flush()

    log("request", request.model_dump(mode="json"))
    try:
        reason = preflight_model(request, settings)
        if reason:
            log("preflight", reason)
            return AgentRun(_failure(request, "model_not_found", "compile", reason, settings), run_dir=run_dir)
        # check (b)'s fingerprint, taken before any compile: the model file and the files it redirects to
        hashes = model_hashes([Path(request.model_file), *_redirected_files(Path(request.model_file))])

        bad = server_command_problem(settings)
        if bad:
            log("preflight", bad)
            return AgentRun(_failure(request, "unexpected_error", "agent_loop", bad, settings), run_dir=run_dir)

        # v0.5.0: a sequence step's baseline is the combined model of the earlier stations, written by code
        prior_plans = [p.connection.model_copy(update={"station_master": None}) for p in request.prior_stations]
        baseline_model, baseline_text = None, ""
        if prior_plans:
            try:
                path, baseline_text = write_station_master(request.model_file, prior_plans, settings.allowed_roots)
            except StationModelError as e:
                log("preflight", str(e))
                return AgentRun(_failure(request, "unexpected_error", "compile", f"the baseline model (the earlier "
                                         f"stations) couldn't be written: {e}", settings), run_dir=run_dir)
            baseline_model = str(path)
            log("baseline_model", {"path": baseline_model, "stations": len(prior_plans)})

        command, args = settings.mcp_command, list(settings.mcp_args)
        if settings.filter_server_stdout:  # OpenDSS prints plain text on the MCP channel
            command, args = sys.executable, [str(FILTER_SCRIPT), command, *args]
        client = MultiServerMCPClient({
            "opendss": {"transport": "stdio", "command": command, "args": args, "env": settings.server_env()}
        })
        async with client.session("opendss") as session:  # ONE stateful session for the whole run
            tools = await load_mcp_tools(session)
            missing = REQUIRED_TOOLS - {t.name for t in tools}
            if missing:
                reason = f"PowerMCP server is missing tools: {sorted(missing)}"
                log("preflight", reason)
                return AgentRun(_failure(request, "unexpected_error", "agent_loop", reason, settings), run_dir=run_dir)
            tools_by_name = {t.name: t for t in tools}
            original_calls: list[ToolCallRecord] = []
            original_summary = None
            if prior_plans:  # check (c) needs the original feeder's counts: compile it and read its summary
                stop, original_summary = await _compile_and_summary(
                    _preflight_caller(tools_by_name, log, original_calls), request.model_file)
                if stop is not None:
                    status, stage, reason = stop
                    log("preflight", reason)
                    return AgentRun(_failure(request, status, stage, reason, settings), tool_calls=original_calls,
                                    run_dir=run_dir)
            stop, preflight_calls, plan = await bus_preflight(request, tools_by_name, log, settings.service_max_kv_ll,
                                                              model_file=baseline_model, prior_plans=prior_plans)
            preflight_calls = original_calls + preflight_calls
            if stop is not None:
                status, stage, reason = stop
                log("preflight", reason)
                return AgentRun(_failure(request, status, stage, reason, settings), tool_calls=preflight_calls,
                                run_dir=run_dir)
            if request.planned_connection is not None:  # v0.5.0: the re-plan must equal the up-front check's plan
                differs = plan_differences(plan, request.planned_connection)
                if differs:
                    reason = ("the connection re-planned on the baseline model differs from the up-front check's "
                              f"plan (a code bug): {'; '.join(differs)}"[:600])
                    log("preflight", reason)
                    log("connection_plan", plan.model_dump(mode="json"))
                    return AgentRun(_failure(request, "unexpected_error", "bus_check", reason, settings),
                                    tool_calls=preflight_calls, run_dir=run_dir)
            try:  # the station model: a derived master in the _derived folder next to the model (v0.5.0: combined)
                path, text = write_station_master(request.model_file, [*prior_plans, plan], settings.allowed_roots)
            except StationModelError as e:
                log("preflight", str(e))
                return AgentRun(_failure(request, "unexpected_error", "charger_add", f"the station model couldn't be "
                                         f"written: {e}", settings, plan=plan), tool_calls=preflight_calls,
                                run_dir=run_dir)
            plan = plan.model_copy(update={"station_master": str(path)})
            station = StationModel(plan=plan, master_text=text, model_file=request.model_file, hashes=hashes,
                                   prior_plans=prior_plans, baseline_model=baseline_model,
                                   baseline_text=baseline_text, original_summary=original_summary)
            log("connection_plan", plan.model_dump(mode="json"))
            if llm is None:
                from langchain.chat_models import init_chat_model
                llm = with_prompt_cache(init_chat_model(settings.llm_model, max_tokens=settings.llm_max_tokens),
                                        settings)
            ref_base = next((p for p in run_dir.parents if p.name == run_id), run_dir)  # runs/<run_id>/
            run = await run_loop(request, llm, tools, settings, log, run_dir=run_dir, ref_base=ref_base,
                                 station=station)
            run.tool_calls = preflight_calls + run.tool_calls
            run.run_dir = run_dir
            return run
    finally:
        log_file.close()


def run_sync(request: GridRequest, settings: Optional[Agent3Settings] = None, llm=None) -> AgentRun:
    return asyncio.run(run_grid_agent(request, settings, llm))


# --------------------------------------------------------------------------
# v0.5.0: the up-front check of a sequence (code only, no LLM)
# --------------------------------------------------------------------------


def plan_differences(got: ConnectionPlan, want: ConnectionPlan) -> list[str]:
    """The fields where two connection plans differ (the station model's path is not compared)."""
    a, b = got.model_dump(exclude={"station_master"}), want.model_dump(exclude={"station_master"})
    return [f"{k}: {a.get(k)!r} vs {b.get(k)!r}"[:200] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]


@dataclass
class SequencePlan:
    """The up-front check's answer: every station's plan, in order, or the first stop and its station (1-based)."""

    plans: list[ConnectionPlan] = field(default_factory=list)
    stop: Optional[StopTuple] = None
    failed_index: Optional[int] = None
    tool_calls: list[ToolCallRecord] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.stop is None


async def plan_sequence(requests: list[GridRequest], settings: Optional[Agent3Settings] = None,
                        run_dir: Optional[Path] = None) -> SequencePlan:
    """Plan every station's connection, in order, on the original feeder, in ONE PowerMCP session and before any
    study (v0.5.0). Code only: the same checks as Agent 3's preflight (the model file, the server, the compile,
    then per station the bus check and the connection rule), with each station's names taking account of the
    earlier stations' planned names, and the earlier stations' transformers excluded from the existing-transformer
    rule. Every request uses the first request's model file. Returns the plans, or the first stop with the
    station's number. Logs to `run_dir`/transcript.jsonl and writes the plans to `run_dir`/plans.json."""
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_mcp_adapters.tools import load_mcp_tools

    settings = settings or load_settings()
    out = SequencePlan()
    log_file = None
    if run_dir is not None:
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        log_file = (run_dir / "transcript.jsonl").open("a", encoding="utf-8")

    def log(kind: str, data: Any) -> None:
        if log_file is not None:
            log_file.write(json.dumps({"kind": kind, "data": data}, default=str) + "\n")
            log_file.flush()

    def stop_at(index: int, stop: StopTuple) -> SequencePlan:
        out.stop, out.failed_index = stop, index
        log("stop", {"station": index, "status": stop[0], "stage": stop[1], "reason": stop[2]})
        return out

    try:
        log("request", [r.model_dump(mode="json") for r in requests])
        first = requests[0]
        reason = preflight_model(first, settings)
        if reason:
            return stop_at(1, ("model_not_found", "compile", reason))
        bad = server_command_problem(settings)
        if bad:
            return stop_at(1, ("unexpected_error", "agent_loop", bad))
        command, args = settings.mcp_command, list(settings.mcp_args)
        if settings.filter_server_stdout:
            command, args = sys.executable, [str(FILTER_SCRIPT), command, *args]
        client = MultiServerMCPClient({
            "opendss": {"transport": "stdio", "command": command, "args": args, "env": settings.server_env()}
        })
        async with client.session("opendss") as session:
            tools = await load_mcp_tools(session)
            missing = REQUIRED_TOOLS - {t.name for t in tools}
            if missing:
                return stop_at(1, ("unexpected_error", "agent_loop", f"PowerMCP server is missing tools: "
                                                                     f"{sorted(missing)}"))
            call = _preflight_caller({t.name: t for t in tools}, log, out.tool_calls)
            stop, _ = await _compile_and_summary(call, first.model_file)
            if stop is not None:
                return stop_at(1, stop)
            ok, buses, text = await call("get_buses_records")
            if not ok:
                return stop_at(1, ("unexpected_error", "bus_check", _failed("get_buses_records", text)))
            tables = None
            for k, request in enumerate(requests, start=1):
                stop = _bus_check(request, buses)
                if stop is not None:
                    return stop_at(k, stop)
                if tables is None:
                    stop, transformers, loads = await _plan_tables(call)
                    if stop is not None:
                        return stop_at(k, stop)
                    tables = (transformers, loads)
                stop, plan = _plan(request, buses, *tables, settings.service_max_kv_ll, prior_plans=out.plans)
                if stop is not None:
                    return stop_at(k, stop)
                out.plans.append(plan)
        log("plans", [p.model_dump(mode="json") for p in out.plans])
        if run_dir is not None:
            (run_dir / "plans.json").write_text(json.dumps([p.model_dump(mode="json") for p in out.plans], indent=2),
                                                encoding="utf-8")
        return out
    finally:
        if log_file is not None:
            log_file.close()
