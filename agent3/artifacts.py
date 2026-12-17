"""Agent 3 wrapper (v0.3.0): tool-result artifacts, the model-state machine and `read_artifact`.

Every tool result except `submit_result`, `read_artifact` and `prepare_station_model` (the runner's own tools)
is saved, unchanged, as
<run_dir>/artifacts/A<NNN>_<tool>.json (NNN = the run's call number). The LLM gets a
short header and a view (agent3/views.py) instead of the full text; code later
extracts the facts from the artifacts the LLM points to (agent3/extract.py).

The state machine follows what the model is in, so code can check that every reading
was taken in the right state (baseline vs with charger) and from the right solve:

    start                                          -> not loaded
    compile_opendss_file succeeds, any other file  -> loaded, not solved (charger flag cleared)
    compile_opendss_file succeeds, station model   -> charger added, not solved (v0.4.0: the station is in it)
    solve_snapshot converged, no charger added     -> baseline, solved (solve #k)
    solve_snapshot converged after a charger add   -> with charger, solved (solve #k)
    solve_snapshot not converged, or call failed   -> <baseline / with charger>, solve failed
    add_element(load/transformer) or edit_element  -> charger added, not solved
    any other call                                 -> no change

"Charger" in the states means the whole station (its transformer(s) and loads). Each artifact records
the state the model is in once the call has run (for a solve, the state that solve produced; for a
reading, the state it was read in), and the model file of the last successful compile (`model_file`).
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

NOT_LOADED = "not loaded"
LOADED = "loaded, not solved"
CHARGER_ADDED = "charger added, not solved"
BASELINE_SOLVED = "baseline, solved"
WITH_CHARGER_SOLVED = "with charger, solved"
BASELINE_FAILED = "baseline, solve failed"
WITH_CHARGER_FAILED = "with charger, solve failed"

READ_TOOL = "read_artifact"
PREPARE_TOOL = "prepare_station_model"  # v0.4.1: the runner's own tool; code writes the station model
NOT_SAVED = {"submit_result", READ_TOOL, PREPARE_TOOL}


class ArtifactError(ValueError):
    """A problem the LLM caused (unknown ID, bad filter...). Its text goes back to the LLM."""


# --------------------------------------------------------------------------
# Parsing a raw tool result
# --------------------------------------------------------------------------


def _text_ok(text: str) -> bool:
    """The pre-wrapper check, used when the result isn't JSON."""
    return '"success": false' not in text[:200]


def parse_result(text: str) -> tuple[bool, Any]:
    """(ok, parsed JSON or None). ok is the `success` flag; the text check if there isn't one."""
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return _text_ok(text), None
    if isinstance(obj, dict) and isinstance(obj.get("success"), bool):
        return obj["success"], obj
    return _text_ok(text), obj


def payload(art: dict) -> Any:
    """The artifact's data: the `payload` of the {success, payload} envelope. Raises if not JSON."""
    try:
        obj = json.loads(art["result_text"])
    except (TypeError, ValueError):
        raise ArtifactError(f"{art['id']} ({art['tool']}) is plain text, not a JSON table") from None
    if isinstance(obj, dict) and "payload" in obj:
        return obj["payload"]
    return obj


# --------------------------------------------------------------------------
# The state machine
# --------------------------------------------------------------------------


def same_file(a, b) -> bool:
    """Two paths name the same file (case-insensitive on Windows, relative paths resolved)."""
    if a is None or b is None:
        return False
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


@dataclass
class ModelState:
    station_master: Optional[str] = None  # the station model's path (v0.4.0): compiling it adds the station
    state: str = NOT_LOADED
    charger: bool = False                 # a charger was added since the last compile
    solves: int = 0                       # solve_snapshot calls so far in this run
    solve_no: Optional[int] = None        # the solve the current state comes from
    solve_detail: str = ""                # "converged", "not converged" or "call failed"
    model_file: Optional[str] = None      # dss_file of the last successful compile

    def update(self, tool: str, args: dict, ok: bool, obj: Any) -> None:
        if tool == "compile_opendss_file":
            if ok:
                self.model_file = str((args or {}).get("dss_file", ""))
                station = same_file(self.model_file, self.station_master)
                self.state, self.charger = (CHARGER_ADDED, True) if station else (LOADED, False)
                self.solve_no, self.solve_detail = None, ""
        elif tool == "solve_snapshot":
            self.solves += 1
            self.solve_no = self.solves
            p = obj.get("payload") if isinstance(obj, dict) else None
            converged = ok and isinstance(p, dict) and p.get("converged") is True
            phase = "with charger" if self.charger else "baseline"
            self.state = f"{phase}, solved" if converged else f"{phase}, solve failed"
            self.solve_detail = "converged" if converged else ("not converged" if ok else "call failed")
        elif ok and (tool == "edit_element" or
                     (tool == "add_element" and
                      str((args or {}).get("element_class", "")).lower() in ("load", "transformer"))):
            self.charger, self.state, self.solve_no, self.solve_detail = True, CHARGER_ADDED, None, ""

    def label(self) -> str:
        """e.g. 'baseline, solved (solve #1, converged)'."""
        if self.solve_no is not None and self.state in (BASELINE_SOLVED, WITH_CHARGER_SOLVED,
                                                        BASELINE_FAILED, WITH_CHARGER_FAILED):
            return f"{self.state} (solve #{self.solve_no}, {self.solve_detail})"
        return self.state


# --------------------------------------------------------------------------
# The store
# --------------------------------------------------------------------------


def artifact_id(call_no: int) -> str:
    return f"A{call_no:03d}"


@dataclass
class ArtifactStore:
    """The artifacts of one run. With run_dir None (offline tests) nothing is written to disk.

    ref_base is the folder ArtifactRef paths are relative to (the run folder runs/<run_id>/);
    it defaults to run_dir.
    """

    run_dir: Optional[Path] = None
    ref_base: Optional[Path] = None
    station_master: Optional[str] = None   # compiling this file adds the station (v0.4.1: set by set_station_master)
    artifacts: dict[str, dict] = field(default_factory=dict)
    model: ModelState = field(default_factory=ModelState)
    labels: dict[str, str] = field(default_factory=dict)   # id -> state label at the time (for headers)

    def __post_init__(self):
        self.model.station_master = self.station_master

    def set_station_master(self, path: str) -> None:
        """v0.4.1: the station model is written by prepare_station_model during the run; from then on, compiling
        this file adds the station."""
        self.station_master = self.model.station_master = path

    def file_name(self, art: dict) -> str:
        return f"{art['id']}_{art['tool']}.json"

    def rel_path(self, art_or_id) -> str:
        art = self.artifacts[art_or_id] if isinstance(art_or_id, str) else art_or_id
        name = f"artifacts/{self.file_name(art)}"
        if self.run_dir is None:
            return name
        full = Path(self.run_dir) / name
        base = Path(self.ref_base or self.run_dir)
        try:
            return full.relative_to(base).as_posix()
        except ValueError:
            return name

    def record(self, call_no: int, tool: str, args: dict, text: str, force_failed: bool = False) -> dict:
        """Save one tool result and move the state machine. Returns the artifact.

        force_failed: the call itself failed (unknown tool, transport error), whatever the text says."""
        ok, obj = parse_result(text)
        ok = ok and not force_failed
        self.model.update(tool, args or {}, ok, obj)
        m = self.model
        in_solve_state = m.state in (BASELINE_SOLVED, WITH_CHARGER_SOLVED, BASELINE_FAILED, WITH_CHARGER_FAILED)
        art = {
            "id": artifact_id(call_no), "call_no": call_no, "tool": tool, "args": args or {},
            "ok": ok, "state": m.state, "solve_no": m.solve_no if in_solve_state else None,
            "model_file": m.model_file, "result_chars": len(text), "result_text": text,
        }
        self.artifacts[art["id"]] = art
        self.labels[art["id"]] = m.label()
        if self.run_dir is not None:
            folder = Path(self.run_dir) / "artifacts"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / self.file_name(art)).write_text(json.dumps(art, indent=1), encoding="utf-8")
        return art

    def get(self, art_id: str) -> Optional[dict]:
        return self.artifacts.get(art_id) if isinstance(art_id, str) else None

    def latest(self, tool: str, ok: bool = True) -> Optional[dict]:
        found = [a for a in self.artifacts.values() if a["tool"] == tool and (a["ok"] or not ok)]
        return max(found, key=lambda a: a["call_no"]) if found else None


# --------------------------------------------------------------------------
# Rows: one table shape for read_artifact, the generic view and ArtifactRef.rows
# --------------------------------------------------------------------------


def _records_rows(t: dict) -> list[dict]:
    idx = t.get("index", []) or []
    cols = [k for k in t if k != "index"]
    return [{"index": e, **{c: (t[c][i] if i < len(t[c] or []) else None) for c in cols}} for i, e in enumerate(idx)]


def rows_of(p: Any) -> list[dict]:
    """Column tables: one row per index. `records` tables: one row per `index` (the voltage-violation
    table, keyed by kind, gets a `kind` column). The LN voltage table: one row per {bus, node, value}.
    A plain dict: one row (single-item lists unwrapped)."""
    if isinstance(p, dict) and isinstance(p.get("records"), dict):
        rec = p["records"]
        if rec and all(isinstance(v, dict) for v in rec.values()):
            return [{"kind": kind, **r} for kind, t in rec.items() for r in _records_rows(t)]
        return _records_rows(rec)
    if isinstance(p, dict) and p and all(isinstance(v, dict) for v in p.values()):
        out = []
        for bus, nodes in p.items():
            for k, v in nodes.items():
                if v is None:
                    continue
                node = int(k[4:]) if k.startswith("node") and k[4:].isdigit() else k
                out.append({"bus": bus, "node": node, "value": v})
        return out
    if isinstance(p, dict) and p and all(isinstance(v, list) for v in p.values()) \
            and len({len(v) for v in p.values()}) == 1:
        n = len(next(iter(p.values())))
        return [{k: p[k][i] for k in p} for i in range(n)]
    if isinstance(p, dict):
        return [{k: (v[0] if isinstance(v, list) and len(v) == 1 else v) for k, v in p.items()}]
    if isinstance(p, list):
        return [r if isinstance(r, dict) else {"value": r} for r in p]
    return [{"value": p}]


def table_rows(art: dict) -> list[dict]:
    return rows_of(payload(art))


def row_count(art: dict) -> Optional[int]:
    try:
        return len(table_rows(art))
    except Exception:
        return None


# --------------------------------------------------------------------------
# read_artifact
# --------------------------------------------------------------------------

_CLAUSE = re.compile(r"^\s*(.+?)\s*(==|<=|>=|!=|=|<|>)\s*(.+?)\s*$")
_CONTAINS = re.compile(r"^\s*(.+?)\s+contains\s+(.+?)\s*$", re.IGNORECASE)


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    return s


def parse_filter(text: str) -> list[tuple[str, str, str]]:
    """'field op value' clauses joined with AND. op: = != < <= > >= contains."""
    if not text or not str(text).strip():
        return []
    out = []
    for clause in re.split(r"\s+AND\s+", str(text).strip()):
        m = _CONTAINS.match(clause)
        if m:
            out.append((_unquote(m.group(1)), "contains", _unquote(m.group(2))))
            continue
        m = _CLAUSE.match(clause)
        if not m:
            raise ArtifactError(f"bad filter clause {clause!r}: use 'field op value' with op one of "
                                "= != < <= > >= contains, joined with ' AND '")
        op = "=" if m.group(2) == "==" else m.group(2)
        out.append((_unquote(m.group(1)), op, _unquote(m.group(3))))
    return out


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    if isinstance(v, str):
        try:
            x = float(v.strip())
        except ValueError:
            return None
        return x if math.isfinite(x) else None
    return None


def _matches(value: Any, op: str, target: str) -> bool:
    if value is None:
        return False
    if op == "contains":
        return target.lower() in str(value).lower()
    a, b = _num(value), _num(target)
    if a is None or b is None:
        a, b = str(value).lower(), target.lower()
    return {"=": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def _field(rows: list[dict], name: str) -> str:
    keys: list[str] = []
    for r in rows:
        keys += [k for k in r if k not in keys]
    if name in keys:
        return name
    folded = [k for k in keys if k.lower() == name.lower()]
    if folded:
        return folded[0]
    shown = ", ".join(keys[:25]) + (" ..." if len(keys) > 25 else "")
    raise ArtifactError(f"bad filter: unknown field {name!r}; fields are: {shown}")


def read_artifact(store: ArtifactStore, art_id: Any, filter: str = "", offset: Any = 0, limit: Any = None,
                  default_rows: int = 20, max_rows: int = 100) -> tuple[str, int]:
    """Returns (JSON text, number of rows returned). Raises ArtifactError (its text goes to the LLM)."""
    art = store.get(art_id)
    if art is None:
        raise ArtifactError(f"no artifact {art_id!r} in this run. IDs come from the tool-result headers, "
                            "e.g. 'A015'.")
    try:
        offset = int(offset or 0)
        limit = default_rows if limit is None else int(limit)
    except (TypeError, ValueError):
        raise ArtifactError("offset and limit must be whole numbers") from None
    if offset < 0 or limit < 1:
        raise ArtifactError(f"offset must be >= 0 and limit >= 1 (got offset {offset}, limit {limit})")
    limit = min(limit, max_rows)
    rows = table_rows(art)
    clauses = parse_filter(filter)
    if rows:
        clauses = [(_field(rows, f), op, v) for f, op, v in clauses]
    hits = [r for r in rows if all(_matches(r.get(f), op, v) for f, op, v in clauses)]
    page = hits[offset:offset + limit]
    return json.dumps({"id": art["id"], "total_matches": len(hits), "offset": offset, "rows": page},
                      default=str), len(page)


def read_tool_spec(default_rows: int, max_rows: int) -> dict:
    return {
        "type": "function",
        "function": {
            "name": READ_TOOL,
            "description": (
                "Targeted look-up in a saved tool result (an artifact), for when a view doesn't show what you need. "
                "Returns JSON {id, total_matches, offset, rows}. Rows: column tables give one row per entry; "
                "records tables one row per `index`; the LN voltage table one row per {bus, node, value}. "
                "filter: clauses 'field op value' joined with ' AND ', op one of = != < <= > >= contains "
                "(numbers compare numerically), e.g. \"value < 0.96 AND bus contains 8\". Counts as a tool call."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Artifact ID from a header, e.g. 'A015'."},
                    "filter": {"type": "string", "description": "Optional filter. Empty = all rows.", "default": ""},
                    "offset": {"type": "integer", "description": "Rows to skip (paging).", "default": 0},
                    "limit": {"type": "integer", "description": f"Rows to return (default {default_rows}, "
                              f"max {max_rows}).", "default": default_rows},
                },
                "required": ["id"],
            },
        },
    }
