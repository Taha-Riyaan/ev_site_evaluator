"""Offline replay of recorded PowerMCP outputs (testing/fixtures/tool_outputs/kw<kW>/).

`ReplayServer(folder).tools()` gives fake LangChain-style tools that answer each call with
the recorded text for the same tool, the same element (element_class / element_name) and
the same model phase (unsolved, baseline solved, charger added, with charger solved). So
the runner, the wrapper, the stand-in, the pointer checks and extraction can all run on
real tool output with no server and no LLM.

The recordings come from `python -m agent3.testing.dump_tool_outputs --kw <kW> --out ...`
(bus 60 of the IEEE 123-bus feeder, charger ev_charger_60).
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL_OUTPUTS = HERE / "fixtures" / "tool_outputs"


def dump_folder(kw: int) -> Path:
    return TOOL_OUTPUTS / f"kw{kw}"


def _key(args: dict) -> tuple:
    a = args or {}
    return (str(a.get("element_class", "")).lower(), str(a.get("element_name", "")).lower())


def _next_phase(phase: str, tool: str, text: str) -> str:
    if tool == "compile_opendss_file":
        return "unsolved"
    if tool == "add_element":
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
            phase = _next_phase(phase, e["tool"], text)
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
        self.phase = _next_phase(self.phase, tool, text)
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
