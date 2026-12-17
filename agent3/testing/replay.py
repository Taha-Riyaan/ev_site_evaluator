"""Offline replay of recorded PowerMCP outputs (testing/fixtures/tool_outputs/kw<kW>/).

`ReplayServer(folder).tools()` gives fake LangChain-style tools that answer each call with
the recorded text for the same tool, the same element (element_class / element_name) and
the same model phase (unsolved, baseline solved, station added, with the station solved). So
the runner, the wrapper, the stand-in, the pointer checks and extraction can all run on
real tool output with no server and no LLM.

The recordings come from `python -m agent3.testing.dump_tool_outputs --case <name> --out ... --scrub`
(the IEEE 123-bus feeder; cases: dc600, dc2400, l2_35, l2_610). Each folder also holds plan.json:
the connection plan and the station model's text, which `station_model()` turns back into what the
runner's preflight hands run_loop (v0.4.1: the plan and a folder; prepare_station_model writes the station
model from the recorded baseline readings, which a regcontrols or pd_elements read in any phase answers with
the latest recording).
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL_OUTPUTS = HERE / "fixtures" / "tool_outputs"


def dump_folder(name: str) -> Path:
    return TOOL_OUTPUTS / name


def station_model(folder: Path, model_file: str | None = None):
    """The StationModel the runner's preflight would pass for this recording: the plan (without the station
    model's path, which prepare_station_model sets), the request's model file (default: the one the recording
    compiled first) and a folder for the station model, `_derived` inside the recording's own folder (local test
    data, kept out of git). Its hashes are None: the feeder's files aren't on this machine, so check (b) is
    skipped."""
    from agent3.connection import StationModel
    from agent3.models import ConnectionPlan
    saved = json.loads((Path(folder) / "plan.json").read_text(encoding="utf-8"))
    plan = ConnectionPlan.model_validate(saved["plan"]).model_copy(update={"station_master": None})
    if model_file is None:
        model_file = json.loads((Path(folder) / "index.json").read_text(encoding="utf-8"))[0]["args"]["dss_file"]
    derived = Path(folder) / "_derived"
    derived.mkdir(exist_ok=True)
    return StationModel(plan=plan, folder=derived, model_file=model_file, hashes=None)


def _key(args: dict) -> tuple:
    a = args or {}
    return (str(a.get("element_class", "")).lower(), str(a.get("element_name", "")).lower())


def _next_phase(phase: str, tool: str, text: str, args: dict | None = None) -> str:
    if tool == "compile_opendss_file":  # the station model (v0.4.0) holds the station: the 'added' phase
        return "added" if "__station_" in str((args or {}).get("dss_file", "")) else "unsolved"
    if tool in ("add_element", "edit_element"):
        return "added"
    if tool == "solve_snapshot":
        return "with" if phase == "added" else "base"
    return phase


FAILED_SOLVE = json.dumps({"success": True, "payload": {
    "converged": False, "control_iterations": 10, "max_control_iterations": 10,
    "control_iteration_limit_hit": True, "solution_available": False}}, indent=2)


class ReplayServer:
    """override: {(tool, phase): text} replaces a recorded output (phase: unsolved, base, added, with).
    fail_solves: solve_snapshot call numbers (1 = the first solve) that return a non-converged solve."""

    def __init__(self, folder: Path, override: dict | None = None, fail_solves: set | None = None):
        self.override = dict(override or {})
        self.fail_solves = set(fail_solves or ())
        self.n_solves = 0
        self.folder = Path(folder)
        self.index = json.loads((self.folder / "index.json").read_text(encoding="utf-8"))
        self.table: dict[tuple, str] = {}
        self.by_tool: dict[tuple, str] = {}
        phase = "unsolved"
        for e in self.index:
            text = next(self.folder.glob(f"{e['call']:03d}_*.txt")).read_text(encoding="utf-8")
            self.table[(e["tool"], _key(e["args"]), phase)] = text
            self.by_tool[(e["tool"], _key(e["args"]))] = text  # latest, as a fallback
            phase = _next_phase(phase, e["tool"], text, e["args"])
        self.phase = "unsolved"
        self.calls: list[tuple[str, dict]] = []

    def respond(self, tool: str, args: dict) -> str:
        self.calls.append((tool, args))
        if tool == "solve_snapshot":
            self.n_solves += 1
            if self.n_solves in self.fail_solves:
                return FAILED_SOLVE  # the model state is unchanged: no solution
        text = (self.override.get((tool, self.phase)) or self.table.get((tool, _key(args), self.phase))
                or self.by_tool.get((tool, _key(args))))
        if text is None:
            text = json.dumps({"success": False, "error": f"replay: no recorded output for {tool} {args}"})
        self.phase = _next_phase(self.phase, tool, text, args)
        return text

    def tools(self) -> list:
        names = sorted({e["tool"] for e in self.index} | {tool for tool, _ in self.override})
        return [ReplayTool(n, self) for n in names]

    def raw(self, call: int) -> str:
        """The recorded text of call number `call` in the dump."""
        return next(self.folder.glob(f"{call:03d}_*.txt")).read_text(encoding="utf-8")


class ReplayTool:
    def __init__(self, name: str, server: ReplayServer):
        self.name = name
        self.server = server

    async def ainvoke(self, call: dict) -> str:
        return self.server.respond(self.name, call.get("args", {}))
