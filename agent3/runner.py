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
  failure; a call that still fails stops the run. Code then checks the folder the station model
  will go in (the `_derived` folder next to the model). The LLM's procedure reloads the model itself
  (its step 1).
- v0.4.1: a local `prepare_station_model` tool (no arguments). Once the LLM has solved the baseline,
  code reads the baseline's settled regulator taps (at each RegControl's tap winding) and capacitor
  states from PowerMCP, in the run's session (logged and listed like the preflight's calls, outside the
  tool-call budget), and writes the station model: the Redirect, those control states, the station's
  elements. It returns the path; the LLM compiles it (its step 5), so the with-station solve starts from
  the baseline's settled controls.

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
from agent3.artifacts import (
    BASELINE_SOLVED, PREPARE_TOOL, READ_TOOL, ArtifactError, ArtifactStore, parse_result, read_artifact,
    read_tool_spec, same_file,
)
from agent3.connection import (
    BaselineControls, Stop, StationModel, StationModelError, model_hashes, plan_connection, station_folder,
    write_station_master,
)
from agent3.extract import (
    bus_row, call_caveats, capacitor_names, check_pointers, extract, parse_states, regulator_windings,
    tap_at_winding, transformer_table,
)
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

PREFLIGHT_TRIES = 2            # each code call (preflight, prepare_station_model): the call, plus one retry if it fails
PREFLIGHT_CALL = 0             # ToolCallRecord.n of a code call: code's, outside the LLM's tool-call budget


async def _code_call(tools_by_name: dict, log, records: list[ToolCallRecord], kind: str, note: str, name: str,
                     null_ok: frozenset = frozenset(), **args) -> tuple[bool, Any, str]:
    """One PowerMCP call made by code (not the LLM): (ok, the result's payload, the last result text), retried once
    if it fails. Each try is logged as `kind` and listed in `records` (n = PREFLIGHT_CALL, note `note, try k`).
    Every result but a compile's must be a JSON object; `null_ok` tools may also return a null payload (a model
    with none of those elements)."""
    for attempt in range(1, PREFLIGHT_TRIES + 1):
        try:
            out = await tools_by_name[name].ainvoke(
                {"args": args, "name": name, "id": f"{kind}_{name}_{attempt}", "type": "tool_call"})
            text = _content_text(getattr(out, "content", out))
            ok, obj = parse_result(text)
            data = obj.get("payload") if isinstance(obj, dict) and "payload" in obj else obj
            if name != "compile_opendss_file" and not isinstance(data, dict) and not (
                    name in null_ok and ok and data is None):
                ok = False  # the summary and the tables must be JSON objects
        except Exception as e:  # tool transport errors etc.
            text, ok, data = f"Tool error: {type(e).__name__}: {e}", False, None
        records.append(ToolCallRecord(PREFLIGHT_CALL, name, args, ok, len(text), note=f"{note}, try {attempt}"))
        log(kind, {"name": name, "args": args, "try": attempt, "ok": ok, "result_chars": len(text),
                   **({} if ok else {"error": text[:300]})})
        if ok:
            return True, data, text
    return False, None, text


def _failed(name: str, text: str) -> str:
    return f"{name} failed {PREFLIGHT_TRIES} times: " + " ".join(text.split())[:300]


async def bus_preflight(request: GridRequest, tools_by_name: dict, log, service_max_kv_ll: float = 1.0
                        ) -> tuple[Optional[tuple[str, str, str]], list[ToolCallRecord], Optional[ConnectionPlan]]:
    """Load the model, check the bus and build the connection plan, in code. Returns ((status, failed_stage,
    reason) or None, the calls made, the plan or None). Same bus rule as the extraction (`bus_row`:
    case-insensitive name)."""
    records: list[ToolCallRecord] = []
    null_ok = frozenset({"get_transformers_records", "get_loads_records"})  # a model with none: the payload is null

    async def call(name: str, **args) -> tuple[bool, Any, str]:
        return await _code_call(tools_by_name, log, records, "preflight_tool", "preflight", name, null_ok, **args)

    ok, _, text = await call("compile_opendss_file", dss_file=request.model_file, force_recompile=True)
    if not ok:
        return ("compile_failed", "compile", _failed("compile_opendss_file", text)), records, None
    ok, summary, text = await call("get_model_summary_records")
    if not ok:
        return ("compile_failed", "compile", _failed("get_model_summary_records", text)), records, None
    if not summary.get("buses"):
        return ("model_not_found", "compile", "model summary shows 0 buses: the model file was not found or is "
                                              "empty"), records, None
    ok, buses, text = await call("get_buses_records")
    if not ok:
        return ("unexpected_error", "bus_check", _failed("get_buses_records", text)), records, None
    try:
        row = bus_row(buses, request.bus)
        if row is not None:
            [int(n) for n in row["nodes"]]
    except (KeyError, TypeError, ValueError) as e:
        return ("unexpected_error", "bus_check", f"get_buses_records couldn't be read: {type(e).__name__}: {e}"), \
            records, None
    if row is None:
        return ("bus_not_found", "bus_check",
                f"bus '{request.bus}' not found among {len(buses['name'])} buses"), records, None
    # the connection plan (v0.4.0): the feeder's transformers (existing ones a station may use) and loads (names)
    ok, transformers, text = await call("get_transformers_records")
    if not ok:
        return ("unexpected_error", "bus_check", _failed("get_transformers_records", text)), records, None
    ok, loads, text = await call("get_loads_records")
    if not ok:
        return ("unexpected_error", "bus_check", _failed("get_loads_records", text)), records, None
    try:
        outcome = plan_connection(request, buses, transformers, (loads or {}).get("name") or [], service_max_kv_ll)
    except Exception as e:  # a table code can't read
        return ("unexpected_error", "bus_check", f"the connection plan couldn't be built: {type(e).__name__}: "
                                                 f"{' '.join(str(e).split())[:300]}"), records, None
    if isinstance(outcome, Stop):
        return outcome.as_tuple(), records, None
    return None, records, outcome


# --------------------------------------------------------------------------
# prepare_station_model (v0.4.1): code writes the station model from the solved baseline
# --------------------------------------------------------------------------


def prepare_tool_spec() -> dict:
    return {
        "type": "function",
        "function": {
            "name": PREPARE_TOOL,
            "description": (
                "Call once the baseline is solved and recorded (step 5), before compiling or changing anything. "
                "Code reads the baseline's settled regulator taps and capacitor states and writes the station "
                "model: the feeder, those control states, and the station's elements. Returns the station model's "
                "path; compile it next. No arguments."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    }


def baseline_controls(regcontrols: Optional[dict], pd_elements: dict, transformers: Optional[dict],
                      capacitor_data: dict[str, dict]) -> BaselineControls:
    """The control states to copy, from code's reads of the solved baseline: each regulator transformer's tap at
    its RegControl's tap winding (transformers table), and each capacitor's states (`capacitor_data`: capacitor ->
    its get_element_data payload), in the tables' order. Raises ValueError/KeyError/TypeError on a table it can't
    read."""
    table = transformer_table(transformers or {})
    regulators = []
    for r, w in regulator_windings(regcontrols).items():
        row = table.get(r.lower())
        if row is None:
            raise ValueError(f"regulator transformer {r} is not in the transformers table")
        regulators.append((row["name"], w, float(tap_at_winding(row, w))))
    capacitors = []
    for c in capacitor_names(pd_elements):
        states = capacitor_data[c]["states"]
        capacitors.append((c, tuple(parse_states(states[0] if isinstance(states, list) else states))))
    return BaselineControls(regulators=tuple(regulators), capacitors=tuple(capacitors))


async def prepare_station_model(request: GridRequest, store: ArtifactStore, station: Optional[StationModel],
                                tools_by_name: dict, log, records: list[ToolCallRecord], call_no: int
                                ) -> tuple[bool, str]:
    """The tool: (ok, the text for the LLM). Only when the loaded circuit is the solved baseline of the request's
    model file (nothing compiled or changed since that solve). Code reads the regulators, the capacitors and the
    transformers table, and each capacitor's states, in the run's session (retried once, logged and listed like
    the preflight's calls), writes the station model, and from then on the store treats compiling it as adding
    the station."""
    err = f"{PREPARE_TOOL} error: "
    if station is None or station.folder is None:
        return False, err + "this run has no connection plan or station-model folder (internal)"
    m = store.model
    if m.state != BASELINE_SOLVED or not same_file(m.model_file, request.model_file):
        on = "" if m.model_file is None or same_file(m.model_file, request.model_file) else \
            f" on the model {m.model_file!r}"
        return False, (err + f"the loaded circuit is '{m.label()}'{on}, not the solved baseline of the request's "
                       "model file. Compile the request's model file and solve the baseline first, then call "
                       f"{PREPARE_TOOL} before compiling or changing anything else.")
    note = f"{PREPARE_TOOL} (call #{call_no})"
    null_ok = frozenset({"get_regcontrols_records", "get_transformers_records"})  # a model with none: null

    async def call(name: str, **args) -> tuple[bool, Any, str]:
        return await _code_call(tools_by_name, log, records, "prepare_tool", note, name, null_ok, **args)

    tables = {}
    for name in ("get_regcontrols_records", "get_pd_elements_records", "get_transformers_records"):
        ok, tables[name], text = await call(name)
        if not ok:
            return False, err + _failed(name, text)
    try:
        caps = capacitor_names(tables["get_pd_elements_records"])
    except (KeyError, TypeError) as e:
        return False, err + f"the power-delivery elements couldn't be read: {type(e).__name__}: {e}"
    cap_data = {}
    for c in caps:
        ok, cap_data[c], text = await call("get_element_data", element_class="capacitor", element_name=c)
        if not ok:
            return False, err + _failed(f"get_element_data(capacitor, {c})", text)
    try:
        controls = baseline_controls(tables["get_regcontrols_records"], tables["get_pd_elements_records"],
                                     tables["get_transformers_records"], cap_data)
        path, text = write_station_master(request.model_file, station.plan, station.folder, controls)
    except StationModelError as e:
        return False, err + f"the station model couldn't be written: {e}"
    except (KeyError, TypeError, ValueError) as e:
        return False, err + f"the baseline's control states couldn't be read: {type(e).__name__}: {e}"
    station.plan = station.plan.model_copy(update={"station_master": str(path)})
    station.master_text = text
    store.set_station_master(str(path))
    log("station_model", {"path": str(path), "regulators": [list(r) for r in controls.regulators],
                          "capacitors": [[c, list(s)] for c, s in controls.capacitors]})
    return True, (f"Station model written by code: {path}\n"
                  f"It holds the feeder, the baseline's settled control states ({len(controls.regulators)} regulator "
                  f"tap(s), {len(controls.capacitors)} capacitor(s)) and the station's elements. Next (step 5): "
                  f"compile_opendss_file(dss_file=<this path>, force_recompile=true).")


def _first_message(request: GridRequest, max_tool_calls: int, max_control_iter: Optional[int] = None,
                   plan: Optional[ConnectionPlan] = None) -> str:
    solver = ("" if max_control_iter is None else
              f"Solver setting for this run: max_control_iter={max_control_iter} on every solve_snapshot call.\n\n")
    station = ""
    if plan is not None:  # the station model's path comes later, from prepare_station_model
        station = ("Connection plan (built by code; the station model prepare_station_model writes holds exactly "
                   "these elements):\n" + plan.model_dump_json(indent=2, exclude={"station_master"}) + "\n\n")
    return (
        "Run the EV charger grid study for this GridRequest, following your procedure exactly. "
        "Finish by calling submit_result.\n\n"
        f"Tool-call budget for this run: {max_tool_calls} calls in total, including submit_result.\n\n"
        + solver + station +
        # load_level is for tracing only: Agent 3 doesn't act on it, so its LLM doesn't see it
        "GridRequest:\n" + request.model_dump_json(indent=2, exclude={"load_level"})
    )


# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------


async def run_loop(request: GridRequest, llm, tools: list, settings: Agent3Settings, log,
                   run_dir: Optional[Path] = None, ref_base: Optional[Path] = None,
                   station: Optional[StationModel] = None) -> AgentRun:
    """Plain loop: model -> tools -> model, with the submit/attempt/reminder/cap rules.

    `station` (v0.4.0): the connection plan the preflight built and the station model's folder; the first message
    states the plan, `prepare_station_model` writes the station model (v0.4.1), and the pointer checks and the
    extraction check against them.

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
                                          prepare_tool_spec(), submit_tool_spec()])
    plan = station.plan if station is not None else None   # the elements; its station_master is set by the tool
    messages = [SystemMessage(content=skill_text), HumanMessage(content=_first_message(
        request, settings.max_tool_calls, settings.max_control_iter, plan))]
    store = ArtifactStore(run_dir=run_dir, ref_base=ref_base)
    run = AgentRun(result=None, store=store)  # type: ignore[arg-type]
    n_calls = n_submits = failed_submits = 0

    def cur_plan() -> Optional[ConnectionPlan]:
        """The plan as it stands: with the station model's path once prepare_station_model has written it."""
        return station.plan if station is not None else None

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
                                   settings, n_calls, n_submits, llm_call_failed=True, version=version,
                                   plan=cur_plan()))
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
                                   settings, n_calls, n_submits, version=version, plan=cur_plan()))

        for tc in ai.tool_calls:
            n_calls += 1
            if n_calls > settings.max_tool_calls:
                return finish(_failure(request, "step_limit_reached", "agent_loop",
                                       f"tool-call cap of {settings.max_tool_calls} reached",
                                       settings, n_calls - 1, n_submits, version=version, plan=cur_plan()))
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
                                               settings, n_calls, n_submits, version=version, plan=cur_plan()))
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
                                               plan=cur_plan()))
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

            # ---------------- prepare_station_model: local, code writes the station model ----------------
            if tc["name"] == PREPARE_TOOL:
                reads: list[ToolCallRecord] = []
                ok, text = await prepare_station_model(request, store, station, tools_by_name, log, reads, n_calls)
                reply(tc, PREPARE_TOOL, text)
                run.tool_calls.append(ToolCallRecord(n_calls, PREPARE_TOOL, args, ok, len(text), sent_chars=len(text)))
                run.tool_calls += reads
                log("tool", {"n": n_calls, "name": PREPARE_TOOL, "args": args, "ok": ok, "sent_chars": len(text),
                             **({} if ok else {"error": text[:300]})})
                continue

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
                              station_transformers=tuple(t.name for t in plan.transformers) if plan else ())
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
            stop, preflight_calls, plan = await bus_preflight(request, {t.name: t for t in tools}, log,
                                                              settings.service_max_kv_ll)
            if stop is not None:
                status, stage, reason = stop
                log("preflight", reason)
                return AgentRun(_failure(request, status, stage, reason, settings), tool_calls=preflight_calls,
                                run_dir=run_dir)
            try:  # the folder the station model will go in: the _derived folder next to the model
                folder = station_folder(request.model_file, settings.allowed_roots)
            except StationModelError as e:
                log("preflight", str(e))
                return AgentRun(_failure(request, "unexpected_error", "charger_add", f"the station model couldn't be "
                                         f"written: {e}", settings, plan=plan), tool_calls=preflight_calls,
                                run_dir=run_dir)
            station = StationModel(plan=plan, folder=folder, model_file=request.model_file, hashes=hashes)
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
