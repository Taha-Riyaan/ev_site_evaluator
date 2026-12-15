"""Scripted stand-ins for the LLM, so the runner can be tested without an API key.

- ProcedureStandIn follows SKILL.md (v0.4.0: the station model and the connection plan from the
  first message; v0.5.0: the baseline model too) step by step through the REAL PowerMCP tools
  (via the runner's stateful MCP session), or through recorded outputs (testing/replay.py).
  It reads what an LLM would read: the artifact ID from each header and the views, and
  submits pointers plus the 8 headline numbers. It tests the plumbing end to end: server
  launch, one session keeping the circuit loaded, the wrapper (artifacts, headers, views),
  the pointer checks, extraction and the result. It is NOT a test of how well an LLM follows
  the procedure. Only a live run tests that.
- NeverSubmits, AlwaysInvalid, InvalidThenValid and Looper exercise the loop rules.
"""

from __future__ import annotations

import itertools
import json
import re
from typing import Generator

from langchain_core.messages import AIMessage, ToolMessage

from agent3.models import Limits

_ids = itertools.count(1)
_HEADER = re.compile(r"^\[(A\d+) · (\S+) · state: (.*)\]$")
_MAX_CONTROL_ITER = re.compile(r"max_control_iter=(\d+)")
_PLAN_HEAD = "Connection plan (built by code; the station model holds exactly these elements):\n"
_BASELINE = re.compile(r"^Baseline model for this run \(compile it in step 1\): (.+)$", re.M)  # v0.5.0


def _call(name: str, **args) -> dict:
    return {"name": name, "args": args, "id": f"call_{next(_ids)}", "type": "tool_call"}


def _text(msg) -> str:
    content = msg.content
    if isinstance(content, list):
        content = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return content


def parse_message(msg: ToolMessage) -> dict:
    """A tool message as the stand-in reads it: {id, tool, state, caveats, body, payload}.

    The header gives the artifact ID; code-caveat lines follow it; the rest is the view or the
    full text (parsed as JSON when it is JSON). A message without a header (read_artifact,
    submit_result) comes back with id None."""
    text = _text(msg)
    lines = text.split("\n")
    m = _HEADER.match(lines[0]) if lines else None
    out = {"id": None, "tool": None, "state": None, "caveats": [], "body": text, "payload": None}
    if m:
        out.update(id=m.group(1), tool=m.group(2), state=m.group(3))
        i = 1
        while i < len(lines) and lines[i].startswith("code caveat: "):
            out["caveats"].append(lines[i][len("code caveat: "):])
            i += 1
        out["body"] = "\n".join(lines[i:])
    try:
        data = json.loads(out["body"])
        out["payload"] = data.get("payload", data) if isinstance(data, dict) else data
    except (TypeError, ValueError):
        pass
    return out


class _GeneratorStandIn:
    """Drives a generator that yields tool calls and receives the parsed tool messages."""

    model_label = "scripted-standin"

    def __init__(self):
        self.gen = None
        self.tools = []
        self.max_control_iter = None  # from the first message; None: not stated, solve_snapshot's default
        self.plan = None              # the connection plan from the first message (v0.4.0)
        self.baseline_model = None    # the baseline model from the first message (v0.5.0)

    def bind_tools(self, tools):
        self.tools = tools
        return self

    def script(self, request) -> Generator:  # override
        raise NotImplementedError

    async def ainvoke(self, messages):
        if self.gen is None:
            from agent3.models import GridRequest
            m = _MAX_CONTROL_ITER.search(messages[1].content)  # the solver setting, read as an LLM would
            self.max_control_iter = int(m.group(1)) if m else None
            first = messages[1].content
            b = _BASELINE.search(first)  # v0.5.0: the baseline model (the combined model in a sequence)
            self.baseline_model = b.group(1).strip() if b else None
            if _PLAN_HEAD in first:  # v0.4.0: the connection plan, as an LLM reads it
                self.plan = json.loads(first.split(_PLAN_HEAD, 1)[1].split("\n\nGridRequest:\n", 1)[0])
            req_json = first.split("GridRequest:\n", 1)[1]
            self.gen = self.script(GridRequest.model_validate_json(req_json))
            call = next(self.gen)
        else:
            last = messages[-1]
            sent = parse_message(last) if isinstance(last, ToolMessage) else {"_human": last.content}
            try:
                call = self.gen.send(sent)
            except StopIteration:
                return AIMessage(content="I am done.")
        if call is None:
            return AIMessage(content="I am done.")
        return AIMessage(content="", tool_calls=[call])


class ProcedureStandIn(_GeneratorStandIn):
    def script(self, req):
        lim: Limits = req.limits
        feeder: dict = {}
        caveats: list = []
        recovery: list = []

        def fail(status, stage, reason, **extra):
            return _call("submit_result", status=status, failed_stage=stage, reason=reason,
                         feeder=feeder or None, caveats=caveats, recovery_actions=recovery, **extra)

        # 1. Load the baseline model (v0.5.0: its path is in the first message; the request's model file if not)
        yield _call("compile_opendss_file", dss_file=self.baseline_model or req.model_file, force_recompile=True)
        summ = yield _call("get_model_summary_records")
        feeder["model_summary"] = summ["id"]
        if not (summ["payload"] or {}).get("buses"):
            yield fail("model_not_found", "compile", "model summary shows 0 buses")
            return

        # 2. Read the bus (code's preflight already checked it and built the connection plan)
        buses = yield _call("get_buses_records")
        feeder["buses"] = buses["id"]
        feeder["regcontrols"] = (yield _call("get_regcontrols_records"))["id"]
        pd = yield _call("get_pd_elements_records")
        feeder["pd_elements"] = pd["id"]
        listed = re.search(r"Capacitors \(\d+\): (.*)$", pd["body"]).group(1)
        caps = [] if listed == "none" else [c.strip() for c in listed.split(",")]

        # 3-4. Baseline
        s = yield from self._solve("baseline", recovery)
        if not (s["payload"] or {}).get("converged"):
            yield fail("base_not_converged", "baseline", "baseline solve did not converge")
            return
        b0 = yield from self._record(s["id"], caps, lim)

        # 5. Load the station model (its path and the plan are in the first message)
        plan = self.plan or {}
        comp = yield _call("compile_opendss_file", dss_file=plan.get("station_master"), force_recompile=True)
        try:
            compiled = json.loads(comp["body"]).get("success") is True
        except (TypeError, ValueError, AttributeError):
            compiled = False
        if not compiled:
            yield fail("charger_add_failed", "charger_add", "the station model did not compile", baseline=b0)
            return
        station = {"model_summary": (yield _call("get_model_summary_records"))["id"],
                   "buses": (yield _call("get_buses_records"))["id"], "loads": []}

        # 6. Confirm the station's loads
        for ld in plan.get("loads", []):
            station["loads"].append((yield _call("get_element_data", element_class="load",
                                                 element_name=ld["name"]))["id"])

        # 7-8. With the station
        s = yield from self._solve("charger_run", recovery)
        if not (s["payload"] or {}).get("converged"):
            yield fail("charger_not_converged", "charger_run", "with-charger solve did not converge", baseline=b0)
            return
        b1 = yield from self._record(s["id"], caps, lim)

        # 9. Submit: pointers and headline numbers; code does the rest
        yield _call("submit_result", status="ok", feeder=feeder, baseline=b0, with_charger=b1,
                    station=station, caveats=caveats, recovery_actions=recovery)

    def _solve(self, stage, recovery):
        """solve_snapshot with SKILL.md's retry rule: defaults, then max_iterations 50, then 100; every call
        with the max_control_iter stated in the first message."""
        mci = {} if self.max_control_iter is None else {"max_control_iter": self.max_control_iter}
        s = yield _call("solve_snapshot", **mci)
        for attempt, max_it in enumerate((50, 100), start=1):
            if (s["payload"] or {}).get("converged"):
                break
            s = yield _call("solve_snapshot", max_iterations=max_it, **mci)
            shown = ", ".join(f"{k}={v}" for k, v in {"max_iterations": max_it, **mci}.items())
            recovery.append({"stage": stage, "problem": f"{stage} solve did not converge",
                             "action": f"solve_snapshot({shown})", "attempt": attempt,
                             "succeeded": bool((s["payload"] or {}).get("converged"))})
        return s

    def _record(self, solve_id, caps, lim):
        summary = yield _call("get_results_summary_records")
        p = summary["payload"]
        vv = yield _call("get_violation_voltage_ln_nodes_records", v_min_pu=lim.v_min_pu, v_max_pu=lim.v_max_pu)
        lp = yield _call("get_current_loading_percent_records", current_limit_type="norm_amps")
        ln = yield _call("get_voltage_mag_ln_nodes_records")
        tr = yield _call("get_transformers_records")
        cap_ids = []
        for c in caps:
            cap_ids.append((yield _call("get_element_data", element_class="capacitor", element_name=c))["id"])
        return {"solve": solve_id, "summary": summary["id"], "voltage_violations": vv["id"], "loading": lp["id"],
                "voltages": ln["id"], "transformers": tr["id"], "capacitors": cap_ids,
                "headline": {"feeder_kw": p["P feeder (kW)"][0], "losses_kw": p["P losses (kW)"][0],
                             "v_min_pu": p["min voltage (pu)"][0], "v_max_pu": p["max voltage (pu)"][0]}}


class NeverSubmits:
    model_label = "scripted-standin"
    """Answers in text only: should get one reminder, then a failure result."""
    def __init__(self): self.calls = 0
    def bind_tools(self, tools): return self
    async def ainvoke(self, messages):
        self.calls += 1
        return AIMessage(content="The feeder looks fine to me.")


class AlwaysInvalid:
    model_label = "scripted-standin"
    """Submits a broken result every time ('ok' with no pointers): should fail after the attempt limit."""
    def __init__(self): self.calls = 0
    def bind_tools(self, tools): return self
    async def ainvoke(self, messages):
        self.calls += 1
        return AIMessage(content="", tool_calls=[_call("submit_result", status="ok")])


class InvalidThenValid:
    model_label = "scripted-standin"
    """First submission invalid (no failed_stage), second a valid failure report: accepted on attempt 2."""
    def __init__(self): self.calls = 0
    def bind_tools(self, tools): return self
    async def ainvoke(self, messages):
        self.calls += 1
        if self.calls == 1:
            return AIMessage(content="", tool_calls=[_call("submit_result", status="compile_failed")])
        return AIMessage(content="", tool_calls=[_call("submit_result", status="compile_failed", failed_stage="compile",
                                                       reason="the model didn't compile")])


class Looper:
    model_label = "scripted-standin"
    """Keeps calling a harmless tool forever: should hit the tool-call cap."""
    def __init__(self): self.calls = 0
    def bind_tools(self, tools): return self
    async def ainvoke(self, messages):
        self.calls += 1
        return AIMessage(content="", tool_calls=[_call("get_model_summary_records")])
