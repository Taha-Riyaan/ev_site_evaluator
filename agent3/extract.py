"""Agent 3 wrapper (v0.3.0): from the LLM's pointers to the facts.

When `submit_result` arrives (already schema-valid as an AgentSubmission), the runner calls:

1. `check_pointers`: is every ID real, from the right tool, successful, taken in the right
   state and on the right model file (baseline: the request's model; with the station: the
   station model), and do the headline numbers and the station read-backs (each load, each new
   transformer) match the connection plan? Errors go back to the LLM, all in one message (they
   count against the attempt limit).
2. `extract`: code builds GridFacts from the pointed artifacts, with no rounding: both
   snapshots, the run facts (with the connection plan), the largest voltage drop and the code
   caveats. It also runs the station model's integrity checks (v0.4.0): (a) the station model is
   what code wrote, (b) the request's model files didn't change, (c) the model counts rose by
   exactly the station's elements, and the new buses carry their planned kV base. A note on a
   code caveat that isn't present goes back to the LLM; a parse error, an integrity failure or a
   V1-V8 failure here is a code or physics problem, so it ends the run as `unexpected_error` with
   partial results.

The parsers below are also used by the views (agent3/views.py) and the headers.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from pydantic import ValidationError

from agent3.artifacts import (
    BASELINE_SOLVED, WITH_CHARGER_SOLVED, ArtifactStore, payload, row_count, same_file,
)
from agent3.connection import StationModel, as_plans, count_problems, master_problems, model_hashes, new_buses_of
from agent3.models import (
    DEFAULT_PRIMARY_MAX_KV_LL, DEFAULT_SERVICE_MAX_KV_LL,
    AgentSubmission, ArtifactRef, Caveat, ConnectionPlan, GridFacts, GridRequest, LargestDropInput, Level, Limits,
    PlannedLoad, PlannedTransformer, RunFacts, SnapshotPointers,
)

SOLVE_DEFAULT_MAX_ITERATIONS = 15  # solve_snapshot's own default, used when no argument was passed
SOLVE_DEFAULT_MAX_CONTROL_ITER = 10  # likewise; used only if the solve doesn't report max_control_iterations

SNAPSHOT_TOOLS = {
    "solve": "solve_snapshot",
    "summary": "get_results_summary_records",
    "voltage_violations": "get_violation_voltage_ln_nodes_records",
    "loading": "get_current_loading_percent_records",
    "voltages": "get_voltage_mag_ln_nodes_records",
    "transformers": "get_transformers_records",
}
FEEDER_TOOLS = {
    "model_summary": "get_model_summary_records",
    "buses": "get_buses_records",
    "regcontrols": "get_regcontrols_records",
    "pd_elements": "get_pd_elements_records",
}
SNAPSHOT_STATE = {"baseline": BASELINE_SOLVED, "with_charger": WITH_CHARGER_SOLVED}
HEADLINE_KEYS = {"feeder_kw": "P feeder (kW)", "losses_kw": "P losses (kW)",
                 "v_min_pu": "min voltage (pu)", "v_max_pu": "max voltage (pu)"}
SUMMARY_KEYS = {"feeder_kw": "P feeder (kW)", "feeder_kvar": "Q feeder (kvar)",
                "losses_kw": "P losses (kW)", "losses_kvar": "Q losses (kvar)",
                "v_max_pu": "max voltage (pu)", "v_min_pu": "min voltage (pu)"}
KV_REL_TOL = 1e-6

_PHASE_COL = re.compile(r"^Terminal(\d+)\.([123])$")


# --------------------------------------------------------------------------
# Parsers (pure; payload in)
# --------------------------------------------------------------------------


def summary_values(p: dict) -> dict[str, float]:
    """The six results-summary values, each `[0]`, unrounded."""
    return {f: float(p[k][0]) for f, k in SUMMARY_KEYS.items()}


def bus_row(p: dict, bus: str) -> Optional[dict]:
    """The get_buses_records row for `bus` (case-insensitive), or None."""
    names = [str(n).lower() for n in p["name"]]
    if bus.lower() not in names:
        return None
    i = names.index(bus.lower())
    return {k: p[k][i] for k in p}


def capacitor_names(p: dict) -> list[str]:
    """Capacitors from get_pd_elements_records: names starting 'capacitor.', prefix removed."""
    return [n.split(".", 1)[1] for n in p["name"] if str(n).lower().startswith("capacitor.")]


def regulator_names(p: Optional[dict]) -> list[str]:
    """Regulator transformers: the `transformer` column of get_regcontrols_records.
    A model with no regulators: the tool sends no payload (just {"success": true}, or payload null) -> []."""
    if p is None or (isinstance(p, dict) and set(p) == {"success"}):
        return []
    return list(p["transformer"])


def voltage_violation_values(p: dict, lim: Limits) -> list[tuple[str, str, float]]:
    """(node '<bus>.<k>', kind, value) for every node value actually outside the limits.

    The tool lists a whole bus if any node violates, so each bus row is expanded to its
    node1..3 values (null = no such node) and only the out-of-limit values are kept."""
    out = []
    for kind in ("undervoltage", "overvoltage"):
        t = (p.get("records") or {}).get(kind) or {}
        for i, bus in enumerate(t.get("index", []) or []):
            for col, values in t.items():
                if not col.startswith("node"):
                    continue
                v = values[i]
                if v is None:
                    continue
                v = float(v)
                if (kind == "undervoltage" and v < lim.v_min_pu) or (kind == "overvoltage" and v > lim.v_max_pu):
                    out.append((f"{bus}.{col[4:]}", kind, v))
    return out


LEVEL_REL_TOL = 1e-9  # kv_base x sqrt(3) is rounded: a bus exactly on a boundary kV must not flip level


def bus_kv_base_map(p: Optional[dict]) -> dict[str, Optional[float]]:
    """get_buses_records -> {bus name (lower case): kv_base (line-to-neutral), or None if missing/not a number}."""
    out: dict[str, Optional[float]] = {}
    if not p:
        return out
    for name, kv in zip(p.get("name", []) or [], p.get("kv_base", []) or []):
        try:
            out[str(name).lower()] = float(kv)
        except (TypeError, ValueError):
            out[str(name).lower()] = None
    return out


def classify_level(kv_base_ln: Optional[float], service_max_kv_ll: float = DEFAULT_SERVICE_MAX_KV_LL,
                   primary_max_kv_ll: float = DEFAULT_PRIMARY_MAX_KV_LL) -> Level:
    """Voltage level of a bus from its kv_base (line-to-neutral), by ANSI C84.1 system-voltage class.

    line-to-line kV = kv_base x sqrt(3). <= service_max: 'service' (low voltage); above it and below
    primary_max: 'primary' (medium voltage); >= primary_max: 'not_assessed' (high voltage and above).
    kv_base missing, not finite or <= 0: 'unknown'."""
    if kv_base_ln is None or not math.isfinite(kv_base_ln) or kv_base_ln <= 0:
        return "unknown"
    kv_ll = kv_base_ln * math.sqrt(3)
    if kv_ll <= service_max_kv_ll * (1 + LEVEL_REL_TOL):
        return "service"
    if kv_ll >= primary_max_kv_ll * (1 - LEVEL_REL_TOL):
        return "not_assessed"
    return "primary"


def node_level(node: str, kv_by_bus: dict[str, Optional[float]], service_max_kv_ll: float = DEFAULT_SERVICE_MAX_KV_LL,
               primary_max_kv_ll: float = DEFAULT_PRIMARY_MAX_KV_LL) -> Level:
    """Level of a '<bus>.<k>' node; a bus missing from the buses table is 'unknown'."""
    bus = node.rsplit(".", 1)[0].lower()
    return classify_level(kv_by_bus.get(bus), service_max_kv_ll, primary_max_kv_ll)


def element_loadings(records: dict, terminal1_only: frozenset = frozenset()) -> dict[str, float]:
    """Element -> highest % across the PHASE columns (Terminal<t>.1/.2/.3, every terminal, never .0),
    nulls ignored. Elements named in terminal1_only (lower case) use Terminal1 only."""
    cols = [(c, int(m.group(1))) for c in records if (m := _PHASE_COL.match(c))]
    out = {}
    for i, el in enumerate(records.get("index", []) or []):
        t1 = str(el).lower() in terminal1_only
        vals = [records[c][i] for c, term in cols if (not t1 or term == 1) and records[c][i] is not None]
        if vals:
            out[el] = max(float(v) for v in vals)
    return out


def thermal_violation_values(records: dict, lim: Limits, terminal1_only: frozenset = frozenset()) -> dict[str, float]:
    """Elements strictly over thermal_limit_pct, with that highest phase value."""
    return {el: v for el, v in element_loadings(records, terminal1_only).items() if v > lim.thermal_limit_pct}


def parse_bracket_list(s: Any) -> Optional[list[str]]:
    """'[4.16, 0.48, ]' -> ['4.16', '0.48']; a list stays a list; anything else None."""
    if isinstance(s, list):
        return [str(x) for x in s]
    if not isinstance(s, str):
        return None
    t = s.strip()
    if not (t.startswith("[") and t.endswith("]")):
        return None
    return [x.strip() for x in t[1:-1].replace(",", " ").split() if x.strip()]


def parse_kvs(s: Any) -> Optional[list[float]]:
    """Winding kVs, or None if missing or not parseable."""
    items = parse_bracket_list(s)
    if not items:
        return None
    try:
        vals = [float(x) for x in items]
    except ValueError:
        return None
    return vals if all(math.isfinite(v) for v in vals) else None


def parse_states(s: Any) -> list[int]:
    """Capacitor 'states' text, e.g. '[ 1]' -> [1]."""
    items = parse_bracket_list(s)
    if items is None:
        raise ValueError(f"capacitor states {s!r} are not a bracketed list")
    return [int(float(x)) for x in items]


def ln_node_values(p: dict) -> dict[str, float]:
    """LN voltage table -> {'<bus>.<k>': value}, nulls skipped."""
    out = {}
    for bus, nodes in p.items():
        for col, v in nodes.items():
            if v is not None and col.startswith("node"):
                out[f"{bus}.{col[4:]}"] = float(v)
    return out


def bus_voltages(p: dict, bus: str) -> Optional[dict[str, float]]:
    """{'1': v, '2': v, '3': v} for the charger bus (case-insensitive), or None if not in the table."""
    key = next((k for k in p if str(k).lower() == bus.lower()), None)
    if key is None:
        return None
    return {col[4:]: float(v) for col, v in p[key].items() if col.startswith("node") and v is not None}


def transformer_table(p: dict) -> dict[str, dict]:
    """get_transformers_records -> {name (lower): row}."""
    names = p.get("name", []) or []
    return {str(n).lower(): {k: (p[k][i] if isinstance(p[k], list) and i < len(p[k]) else None) for k in p}
            for i, n in enumerate(names)}


def untrusted_transformers(loading_records: dict, transformers: dict) -> list[str]:
    """The kvs condition: transformers in the loading table with no parseable `kvs` (lower-case element names)."""
    table = transformer_table(transformers)
    out = []
    for el in loading_records.get("index", []) or []:
        e = str(el).lower()
        if not e.startswith("transformer."):
            continue
        row = table.get(e.split(".", 1)[1])
        if row is None or parse_kvs(row.get("kvs")) is None:
            out.append(e)
    return out


def regulators_at_limit(transformers: dict, regs: list[str]) -> list[tuple[str, float, str, float]]:
    """(name, tap, 'maxtap'/'mintap', limit) for each regulator whose tap sits at a limit."""
    table = transformer_table(transformers)
    out = []
    for r in regs:
        row = table.get(str(r).lower())
        if row is None:
            continue
        try:
            tap = float(row["tap"])
            for lim_name in ("maxtap", "mintap"):
                if row.get(lim_name) is not None and tap == float(row[lim_name]):
                    out.append((row["name"], tap, lim_name, float(row[lim_name])))
        except (TypeError, ValueError, KeyError):
            continue
    return out


# --------------------------------------------------------------------------
# Code caveats
# --------------------------------------------------------------------------


def _cv(code: str, detail: str) -> Caveat:
    return Caveat(code=code, detail=detail, source="code")


def placeholder_caveat(art: dict) -> Optional[Caveat]:
    p = payload(art)
    lo, hi = p.get("line min norm amps"), p.get("line max norm amps")
    if lo is not None and lo == hi:
        return _cv("placeholder_line_ratings",
                   f"All lines share one normal rating: line min norm amps = line max norm amps = {hi} ({art['id']}), "
                   "so thermal results may not be meaningful.")
    return None


def tap_limit_caveats(art: dict, regs: list[str], snapshot: str) -> list[Caveat]:
    return [_cv("regulator_at_tap_limit", f"Regulator {name} is at its {which} ({tap} = {which} {lim}) "
                f"in the {snapshot} ({art['id']}).")
            for name, tap, which, lim in regulators_at_limit(payload(art), regs)]


def controls_caveat(art: dict, snapshot: str) -> Optional[Caveat]:
    p = payload(art)
    if isinstance(p, dict) and p.get("control_iteration_limit_hit") is True:
        return _cv("controls_not_settled",
                   f"The {snapshot} solve {art['id']} converged but hit the control-iteration limit "
                   f"({p.get('control_iterations')} of {p.get('max_control_iterations')}).")
    return None


def _snapshot_word(state: str) -> str:
    return "with-charger run" if state.startswith("with charger") else "baseline"


def call_caveats(art: dict, store: ArtifactStore) -> list[Caveat]:
    """The code caveats a single call reveals, for its header. Never raises."""
    if not art["ok"]:
        return []
    try:
        if art["tool"] == "get_model_summary_records":
            c = placeholder_caveat(art)
            return [c] if c else []
        if art["tool"] == "get_transformers_records":
            rc = store.latest("get_regcontrols_records")
            return tap_limit_caveats(art, regulator_names(payload(rc)), _snapshot_word(art["state"])) if rc else []
        if art["tool"] == "solve_snapshot":
            c = controls_caveat(art, _snapshot_word(art["state"]))
            return [c] if c else []
    except Exception:
        return []
    return []


# --------------------------------------------------------------------------
# 5A: pointer checks (errors go back to the LLM)
# --------------------------------------------------------------------------


def _rel_close(a: float, b: float, tol: float = KV_REL_TOL) -> bool:
    return abs(a - b) <= tol * max(abs(a), abs(b), 1e-12)


def _station_compile(a: dict, store: ArtifactStore) -> bool:
    return a["tool"] == "compile_opendss_file" and same_file(a["args"].get("dss_file"), store.station_master)


def _last_charger_change(store: ArtifactStore) -> Optional[dict]:
    """The last successful change that put the station (or a fix to it) in the model: compiling the station model,
    edit_element, or add_element of a load or transformer."""
    found = [a for a in store.artifacts.values() if a["ok"] and (
        a["tool"] == "edit_element" or _station_compile(a, store) or
        (a["tool"] == "add_element" and str(a["args"].get("element_class", "")).lower() in ("load", "transformer")))]
    return max(found, key=lambda a: a["call_no"]) if found else None


def _last_station_compile(store: ArtifactStore) -> Optional[dict]:
    found = [a for a in store.artifacts.values() if a["ok"] and _station_compile(a, store)]
    return max(found, key=lambda a: a["call_no"]) if found else None


KV_READBACK_REL_TOL = 1e-3  # the transformers table prints winding kVs with about 4 significant digits ('4.16')


def _first(v: Any) -> Any:
    return v[0] if isinstance(v, list) and v else v


def _same_number(a: Any, b: float) -> bool:
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return False


def limit_mismatches(a: dict, lim: Limits) -> list[str]:
    """A voltage-violation or loading reading must use the study's limits, passed explicitly
    (rule 4). Both the call's arguments and the limits the tool reports back are checked."""
    out = []
    args = a["args"]
    try:
        p = payload(a)
    except Exception:
        p = {}
    p = p if isinstance(p, dict) else {}
    if a["tool"] == "get_violation_voltage_ln_nodes_records":
        for key, want in (("v_min_pu", lim.v_min_pu), ("v_max_pu", lim.v_max_pu)):
            if key not in args:
                out.append(f"{a['id']} was called without {key}; pass {key}={want} explicitly and point to that call")
            elif not _same_number(args[key], want):
                out.append(f"{a['id']} used {key}={args[key]!r}, but the study's limit is {want!r}; "
                           "call the tool again with the study's limits and point to that call")
            elif key in p and not _same_number(p[key], want):
                out.append(f"{a['id']} reports {key}={p[key]!r}, but the study's limit is {want!r}")
    elif a["tool"] == "get_current_loading_percent_records":
        want = lim.current_limit_type
        if "current_limit_type" not in args:
            out.append(f"{a['id']} was called without current_limit_type; pass current_limit_type='{want}' "
                       "explicitly and point to that call")
        elif str(args["current_limit_type"]) != want:
            out.append(f"{a['id']} used current_limit_type={args['current_limit_type']!r}, but the study uses "
                       f"'{want}'; call the tool again with '{want}' and point to that call")
        elif "current_limit_type" in p and str(p["current_limit_type"]) != want:
            out.append(f"{a['id']} reports current_limit_type={p['current_limit_type']!r}, but the study uses '{want}'")
    return out


def check_pointers(sub: AgentSubmission, store: ArtifactStore, req: GridRequest, max_control_iter: int,
                   station: Optional[StationModel] = None) -> list[str]:
    """Every problem with the pointers, as messages for the LLM. Empty list = all good.
    `max_control_iter` is the configured solver setting (AGENT3_MAX_CONTROL_ITER): every solve pointed to
    must have been called with exactly that value. `station` (v0.4.0): the connection plan and the station
    model; the with-station pointers are checked against it."""
    errs: list[str] = []
    plan = station.plan if station is not None else None
    baseline_file = station.baseline_model if station is not None and station.baseline_model else req.model_file

    def art(where: str, art_id: str, tool: str, cls: Optional[str] = None) -> Optional[dict]:
        a = store.get(art_id)
        if a is None:
            errs.append(f"{where}: {art_id!r} is not an artifact ID of this run (IDs come from the tool-result headers)")
            return None
        if a["tool"] != tool:
            errs.append(f"{where}: {art_id} is {a['tool']}, not {tool}")
            return None
        if cls is not None and str(a["args"].get("element_class", "")).lower() != cls:
            errs.append(f"{where}: {art_id} is get_element_data for class "
                        f"{a['args'].get('element_class')!r}, not {cls!r}")
            return None
        if not a["ok"]:
            errs.append(f"{where}: {art_id} failed (success false); point to a successful call")
            return None
        return a

    feeder = {}
    if sub.feeder is not None:
        for slot, tool in FEEDER_TOOLS.items():
            art_id = getattr(sub.feeder, slot)
            if art_id is not None:
                feeder[slot] = art(f"feeder.{slot}", art_id, tool)

    caps_expected = None
    if feeder.get("pd_elements") is not None:
        try:
            caps_expected = capacitor_names(payload(feeder["pd_elements"]))
        except Exception:
            caps_expected = None  # a parse problem is code's, not the LLM's: extraction reports it

    for which in ("baseline", "with_charger"):
        sp: Optional[SnapshotPointers] = getattr(sub, which)
        if sp is None:
            continue
        if sub.feeder is None or sub.feeder.regcontrols is None or sub.feeder.pd_elements is None:
            errs.append(f"{which}: also give feeder.regcontrols and feeder.pd_elements (code needs the "
                        "regulator and capacitor names to read the snapshot)")
        want = SNAPSHOT_STATE[which]
        solve = art(f"{which}.solve", sp.solve, "solve_snapshot")
        if solve is not None:
            given = solve["args"].get("max_control_iter")
            if given is None:
                errs.append(f"{which}.solve: {solve['id']} was called without max_control_iter; every solve_snapshot "
                            f"must pass max_control_iter={max_control_iter}. Solve again with it and point to that call")
                solve = None
            elif not _same_number(given, max_control_iter):
                errs.append(f"{which}.solve: {solve['id']} used max_control_iter={given!r}, but the setting is "
                            f"{max_control_iter}; solve again with max_control_iter={max_control_iter} and point to that call")
                solve = None
        if solve is not None and solve["state"] != want:
            errs.append(f"{which}.solve: {sp.solve} gave the state '{store.labels.get(sp.solve, solve['state'])}', "
                        f"not '{want}'; point to the converged {which.replace('_', ' ')} solve")
            solve = None
        # check (d): the baseline is solved on the baseline model (the request's model file, or in a sequence the
        # combined model of the earlier stations: v0.5.0), the with-station run on the station model
        if solve is not None and which == "baseline" and not same_file(solve.get("model_file"), baseline_file):
            what = "baseline model" if baseline_file != req.model_file else "request's model file"  # one station: as v0.4.0
            errs.append(f"baseline.solve: {solve['id']} was solved on the model {solve.get('model_file')!r}, not the "
                        f"{what} {baseline_file!r}; compile that file, solve, and record the baseline")
            solve = None
        if (solve is not None and which == "with_charger" and store.station_master is not None
                and not same_file(solve.get("model_file"), store.station_master)):
            errs.append(f"with_charger.solve: {solve['id']} was solved on the model {solve.get('model_file')!r}, not "
                        f"the station model {store.station_master!r}; compile the station model, solve, and record "
                        "the run with the station")
            solve = None
        if solve is not None and which == "with_charger":
            last = _last_charger_change(store)
            if last is not None and solve["call_no"] < last["call_no"]:
                errs.append(f"with_charger.solve: {solve['id']} came before the last change to the charger "
                            f"({last['id']}); solve again and record the readings after that solve")
        for slot in ("summary", "voltage_violations", "loading", "voltages", "transformers"):
            a = art(f"{which}.{slot}", getattr(sp, slot), SNAPSHOT_TOOLS[slot])
            if a is not None and solve is not None and (a["state"] != want or a["solve_no"] != solve["solve_no"]):
                errs.append(f"{which}.{slot}: {a['id']} was read in the state '{store.labels.get(a['id'], a['state'])}', "
                            f"but {which}.solve {solve['id']} is solve #{solve['solve_no']} ('{want}'); "
                            "point to a reading taken after that solve")
            if a is not None and slot in ("voltage_violations", "loading"):
                errs += [f"{which}.{slot}: {m}" for m in limit_mismatches(a, req.limits)]
        seen: dict[str, list[str]] = {}
        for i, cap_id in enumerate(sp.capacitors):
            a = art(f"{which}.capacitors[{i}]", cap_id, "get_element_data", "capacitor")
            if a is None:
                continue
            if solve is not None and (a["state"] != want or a["solve_no"] != solve["solve_no"]):
                errs.append(f"{which}.capacitors[{i}]: {a['id']} was read in the state "
                            f"'{store.labels.get(a['id'], a['state'])}', but {which}.solve {solve['id']} is "
                            f"solve #{solve['solve_no']} ('{want}'); point to a reading taken after that solve")
            seen.setdefault(str(a["args"].get("element_name", "")).lower(), []).append(a["id"])
        if caps_expected is not None:
            expected = {c.lower(): c for c in caps_expected}
            missing = [c for k, c in expected.items() if k not in seen]
            if missing:
                errs.append(f"{which}.capacitors: no pointer for {missing}; give exactly one "
                            "get_element_data(capacitor) per capacitor from the pd_elements view")
            dups = {k: ids for k, ids in seen.items() if len(ids) > 1}
            if dups:
                errs.append(f"{which}.capacitors: more than one pointer for {sorted(dups)} ({dups}); give exactly one each")
            extra = sorted(k for k in seen if k not in expected)
            if extra:
                errs.append(f"{which}.capacitors: {extra} are not capacitors of this feeder (pd_elements view)")
        summ_art = store.get(sp.summary)
        if summ_art is not None and summ_art["tool"] == SNAPSHOT_TOOLS["summary"] and summ_art["ok"]:
            try:
                p = payload(summ_art)
                for f, key in HEADLINE_KEYS.items():
                    got, exp = getattr(sp.headline, f), float(p[key][0])
                    if got != exp:
                        errs.append(f"{which}.headline.{f} is {got!r} but {summ_art['id']} says {exp!r}; "
                                    "copy it exactly")
            except Exception:
                pass  # a summary code can't parse is reported by extraction

    if sub.station is not None:
        if station is None:
            errs.append("station: this run has no station model (internal: no connection plan was passed)")
        else:
            errs += _station_pointer_errors(sub, store, station, art)
            if sub.with_charger is not None:
                tr = store.get(sub.with_charger.transformers)
                if tr is not None and tr["tool"] == SNAPSHOT_TOOLS["transformers"] and tr["ok"]:
                    errs += _transformer_mismatches(tr, station.all_plans)  # v0.5.0: every station's
    return errs


def _station_pointer_errors(sub: AgentSubmission, store: ArtifactStore, station: StationModel, art) -> list[str]:
    """station.model_summary, station.buses and station.loads: taken on the station model, after its last compile
    (and the loads after the last edit), one read-back per planned load, each matching the plan."""
    errs: list[str] = []
    sp = sub.station
    plan = station.plan
    compiled = _last_station_compile(store)
    last = _last_charger_change(store)
    if compiled is None:
        return [f"station: the station model {station.master_path!r} was never compiled successfully; compile it "
                "with compile_opendss_file(dss_file=<station model>, force_recompile=true)"]

    def after_compile(where: str, a: dict) -> bool:
        if not same_file(a.get("model_file"), store.station_master) or a["call_no"] < compiled["call_no"]:
            errs.append(f"{where}: {a['id']} was read before the last compile of the station model "
                        f"({compiled['id']}); read it again after that compile and point to that")
            return False
        return True

    for slot, tool in (("model_summary", "get_model_summary_records"), ("buses", "get_buses_records")):
        a = art(f"station.{slot}", getattr(sp, slot), tool)
        if a is not None:
            after_compile(f"station.{slot}", a)

    planned = {ld.name.lower(): ld for ld in plan.loads}
    seen: dict[str, list[str]] = {}
    for i, art_id in enumerate(sp.loads):
        a = art(f"station.loads[{i}]", art_id, "get_element_data", "load")
        if a is None:
            continue
        name = str(a["args"].get("element_name", "")).lower()
        seen.setdefault(name, []).append(a["id"])
        if name not in planned:
            errs.append(f"station.loads[{i}]: {a['id']} reads load {a['args'].get('element_name')!r}, which isn't one "
                        f"of the station's loads {[ld.name for ld in plan.loads]}")
            continue
        if not after_compile(f"station.loads[{i}]", a):
            continue
        if last is not None and a["call_no"] < last["call_no"]:
            errs.append(f"station.loads[{i}]: {a['id']} was read before the last change to the station ({last['id']}); "
                        "read the load again with get_element_data and point to that")
            continue
        errs += _load_mismatches(a, planned[name])
    missing = [ld.name for k, ld in planned.items() if k not in seen]
    if missing:
        errs.append(f"station.loads: no pointer for {missing}; give exactly one get_element_data(load) per station load")
    dups = {k: ids for k, ids in seen.items() if len(ids) > 1}
    if dups:
        errs.append(f"station.loads: more than one pointer for {sorted(dups)} ({dups}); give exactly one each")
    return errs


def _num_close(raw: Any, want: float, tol: float = KV_REL_TOL) -> bool:
    try:
        return _rel_close(float(raw), float(want), tol)
    except (TypeError, ValueError):
        return False


def _load_mismatches(a: dict, ld: PlannedLoad) -> list[str]:
    """One station load read back against the plan. Messages name what to fix."""
    try:
        p = payload(a)
    except Exception:
        return []
    out = []
    pre = f"station load {ld.name}: {a['id']} says"
    fix = "fix the load with edit_element"
    bus1 = str(_first(p.get("bus1", "")))
    if bus1.lower() != ld.bus1.lower():
        out.append(f"{pre} bus1 {bus1!r}, but the plan is {ld.bus1!r}; {fix}")
    for prop, want in (("phases", ld.phases), ("kv", ld.kv), ("kw", ld.kw), ("pf", ld.pf)):
        raw = _first(p.get(prop))
        if not _num_close(raw, want):
            out.append(f"{pre} {prop} {raw!r}, but the plan is {want!r}; {fix}")
    raw = _first(p.get("model"))
    try:
        ok = int(float(raw)) == ld.model
    except (TypeError, ValueError):
        ok = False
    if not ok:
        out.append(f"{pre} model {raw!r}, but it must be {ld.model} (constant power); {fix}")
    raw = _first(p.get("conn"))  # not set: the OpenDSS default, wye (a 1-phase wye load on .a.b sits across a-b)
    if str(raw).lower() != "wye":
        out.append(f"{pre} conn {raw!r}, but it must be 'wye' (the OpenDSS default); {fix}")
    raw = _first(p.get("status"))   # read back as ['fixed'] (an existing load reads ['variable'])
    if str(raw).lower() != "fixed":
        out.append(f"{pre} status {raw!r}, but it must be 'fixed' (not scaled by the load multiplier); {fix}")
    return out


def _bus_nodes(text: str) -> tuple[str, str]:
    name, _, nodes = str(text).partition(".")
    return name.lower(), nodes


def _transformer_mismatches(tr_art: dict, plans) -> list[str]:
    """Each new transformer read back from the with-station transformers table (its row) against the plan.
    The transformer can only be read after a solve (get_element_data on a new transformer before a solve stops
    the PowerMCP server), so the with-station table is its read-back. `plans`: one plan, or (v0.5.0) every
    station of the with-station model, the earlier ones included."""
    if plans is None:
        return []
    transformers = [t for p in as_plans(plans) for t in p.transformers]
    if not transformers:
        return []
    try:
        table = transformer_table(payload(tr_art))
    except Exception:
        return []  # a table code can't parse is reported by extraction
    out = []
    for t in transformers:
        pre = f"station transformer {t.name}: {tr_art['id']} says"
        fix = "fix the transformer with edit_element, solve again, and record the run with the station again"
        row = table.get(t.name.lower())
        if row is None:
            out.append(f"station transformer {t.name}: not in the with-station transformers table {tr_art['id']}; "
                       "compile the station model and record the run with the station again")
            continue
        for prop, want in (("phases", t.phases), ("windings", t.windings), ("xhl", t.xhl_pct)):
            if not _num_close(row.get(prop), want):
                out.append(f"{pre} {prop} {row.get(prop)!r}, but the plan is {want!r}; {fix}")
        buses = [_bus_nodes(b) for b in (parse_bracket_list(row.get("buses")) or [])]
        want_buses = [(t.hv_bus.lower(), "1.2.3"), (t.lv_bus.lower(), "1.2.3")]
        if buses != want_buses:
            out.append(f"{pre} buses {row.get('buses')!r}, but the plan is "
                       f"[{t.hv_bus}.1.2.3, {t.lv_bus}.1.2.3]; {fix}")
        kvs = parse_kvs(row.get("kvs"))
        if kvs is None or len(kvs) != 2 or not all(
                _rel_close(g, w, KV_READBACK_REL_TOL) for g, w in zip(kvs, (t.kv_hv_ll, t.kv_lv_ll))):
            out.append(f"{pre} kvs {row.get('kvs')!r}, but the plan is [{t.kv_hv_ll!r}, {t.kv_lv_ll!r}]; {fix}")
        kvas = parse_kvs(row.get("kvas"))
        if kvas is None or len(kvas) != 2 or not all(_rel_close(g, t.kva) for g in kvas):
            out.append(f"{pre} kvas {row.get('kvas')!r}, but the plan is [{t.kva!r}, {t.kva!r}]; {fix}")
    return out


# --------------------------------------------------------------------------
# 5B: extraction
# --------------------------------------------------------------------------


@dataclass
class Extraction:
    """What extract() produced. Exactly one of: facts (success), note_errors (back to the LLM),
    or problem (unexpected_error, with `partial` as the partial facts)."""

    facts: Optional[GridFacts] = None
    note_errors: list[str] = field(default_factory=list)
    problem: Optional[str] = None
    partial: Optional[GridFacts] = None
    refs: list[ArtifactRef] = field(default_factory=list)


def _snapshot(sp: SnapshotPointers, store: ArtifactStore, req: GridRequest, regs: list[str],
              caps: list[str], which: str, kv_by_bus: dict[str, Optional[float]],
              service_max_kv_ll: float, primary_max_kv_ll: float,
              plan: Optional[ConnectionPlan] = None) -> tuple[dict, list[str]]:
    """One Snapshot (as a dict) from its pointers, plus the transformers whose secondary isn't trusted.

    Each voltage-violation node gets the level of its bus (from kv_by_bus); nodes at 'not_assessed' buses go
    to voltage_not_assessed, the rest to voltage_violations. With a plan, the building bus's voltages too: required
    with the station, and in the baseline unless the building bus is new."""
    lim = req.limits
    summ = summary_values(payload(store.get(sp.summary)))
    loading = payload(store.get(sp.loading))["records"]
    transformers = payload(store.get(sp.transformers))
    untrusted = untrusted_transformers(loading, transformers)
    volt = voltage_violation_values(payload(store.get(sp.voltage_violations)), lim)
    therm = thermal_violation_values(loading, lim, frozenset(untrusted))
    ln = payload(store.get(sp.voltages))
    v_bus = bus_voltages(ln, req.bus)
    if v_bus is None:
        raise ValueError(f"{which}: bus {req.bus} is not in the LN voltage table {sp.voltages}")
    v_building = None
    if plan is not None:
        v_building = bus_voltages(ln, plan.building_bus)
        needed = which == "with_charger" or plan.building_bus not in plan.new_buses
        if v_building is None and needed:
            raise ValueError(f"{which}: building bus {plan.building_bus} is not in the LN voltage table {sp.voltages}")
    table = transformer_table(transformers)
    taps = {}
    for r in regs:
        row = table.get(str(r).lower())
        if row is None:
            raise ValueError(f"{which}: regulator transformer {r} is not in {sp.transformers}")
        taps[row["name"]] = float(row["tap"])
    by_name = {}
    for cap_id in sp.capacitors:
        a = store.get(cap_id)
        by_name[str(a["args"].get("element_name", "")).lower()] = a
    cap_states = {c: parse_states(_first(payload(by_name[c.lower()])["states"])) for c in caps}
    leveled = [{"node": n, "kind": k, "value_pu": v,
                "level": node_level(n, kv_by_bus, service_max_kv_ll, primary_max_kv_ll)} for n, k, v in volt]
    snap = dict(summ, charger_bus_v_pu=v_bus, building_bus_v_pu=v_building,
                voltage_violations=[x for x in leveled if x["level"] != "not_assessed"],
                voltage_not_assessed=[x for x in leveled if x["level"] == "not_assessed"],
                thermal_violations=[{"element": e, "loading_pct": v} for e, v in therm.items()],
                regulator_taps=taps, capacitor_states=cap_states)
    return snap, untrusted


def largest_drop(ln0: dict, ln1: dict) -> Optional[LargestDropInput]:
    """Over the nodes in both LN tables: the most negative with - baseline; ties by node name."""
    v0, v1 = ln_node_values(ln0), ln_node_values(ln1)
    common = [n for n in v0 if n in v1]
    if not common:
        return None
    node = min(common, key=lambda n: (v1[n] - v0[n], n))
    return LargestDropInput(node=node, baseline_pu=v0[node], with_charger_pu=v1[node])


def _refs(sub: AgentSubmission, store: ArtifactStore) -> list[ArtifactRef]:
    slots: list[tuple[str, str]] = []
    if sub.feeder is not None:
        slots += [(f"feeder.{s}", getattr(sub.feeder, s)) for s in FEEDER_TOOLS if getattr(sub.feeder, s)]
    for which in ("baseline", "with_charger"):
        sp = getattr(sub, which)
        if sp is not None:
            slots += [(f"{which}.{s}", getattr(sp, s)) for s in SNAPSHOT_TOOLS]
            slots += [(f"{which}.capacitors[{i}]", c) for i, c in enumerate(sp.capacitors)]
    if sub.station is not None:
        slots += [("station.model_summary", sub.station.model_summary), ("station.buses", sub.station.buses)]
        slots += [(f"station.loads[{i}]", x) for i, x in enumerate(sub.station.loads)]
    out, seen = [], set()
    for slot, art_id in slots:
        a = store.get(art_id)
        if a is None or art_id in seen:
            continue
        seen.add(art_id)
        args = ", ".join(f"{k}={v}" for k, v in a["args"].items() if k in ("element_class", "element_name"))
        out.append(ArtifactRef(path=store.rel_path(a), kind="json",
                               description=f"{slot}: {a['tool']}({args}), state '{store.labels.get(a['id'], a['state'])}'",
                               rows=row_count(a)))
    return out


def _one_line(s: str, n: int = 600) -> str:
    return " ".join(str(s).split())[:n]


def station_integrity(sub: AgentSubmission, store: ArtifactStore, station: StationModel) -> list[str]:
    """The station model's free code checks (v0.4.0), run at extraction. Any problem is code's or the model's,
    not the LLM's, so it ends the run (unexpected_error):
    (a) the station model is exactly what code wrote, holding only the allowed lines;
    (b) the request's model files are unchanged since the preflight (SHA-256);
    (c) the model summary's counts with the station = the original's + exactly the station's elements;
    and the new buses carry their planned kV base, so OpenDSS reports true per-unit values at them.

    v0.5.0, a step of a sequence (`station.prior_plans`): (a) also holds for the baseline model (a Redirect to the
    original feeder plus exactly the earlier stations' elements); (c) compares both models with the original
    feeder's summary, read in the preflight: baseline = original + the earlier stations' elements, with the
    station = original + every station's elements; and every new bus, in both models, carries its planned kV base.
    (d), the baseline solved on the baseline model, is a pointer check (check_pointers)."""
    plan = station.plan
    out: list[str] = []
    if station.master_path and station.master_text:  # empty text: an offline replay with no station model on disk
        out += [f"(a) {m}" for m in master_problems(station.master_path, station.master_text, station.all_plans,
                                                    station.model_file)]
    if station.baseline_model and station.baseline_text:
        out += [f"(a) {m}" for m in master_problems(station.baseline_model, station.baseline_text,
                                                    station.prior_plans, station.model_file, "the baseline model")]
    if station.hashes is not None:
        now = model_hashes(station.hashes)
        changed = [f for f, h in station.hashes.items() if now.get(f) != h]
        if changed:
            out.append(f"(b) the model's files changed during the run: {changed}")
    if sub.station is not None and sub.feeder is not None and sub.feeder.model_summary:
        try:
            baseline_summary = payload(store.get(sub.feeder.model_summary))
            station_summary = payload(store.get(sub.station.model_summary))
            if station.prior_plans:
                if station.original_summary is None:
                    out.append("(c) the original feeder's model summary wasn't read in the preflight")
                else:
                    out += [f"(c) {m}" for m in count_problems(station.original_summary, baseline_summary,
                                                               station.prior_plans, "in the baseline model")]
                    out += [f"(c) {m}" for m in count_problems(station.original_summary, station_summary,
                                                               station.all_plans)]
            else:
                out += [f"(c) {m}" for m in count_problems(baseline_summary, station_summary, plan)]
        except Exception as e:
            out.append(f"(c) the model summaries couldn't be read: {type(e).__name__}: {e}")

    def kv_problems(buses_id: str, new_buses: dict[str, float], whose: str) -> list[str]:
        try:
            kv_map = bus_kv_base_map(payload(store.get(buses_id)))
        except Exception as e:
            return [f"{whose} buses table couldn't be read: {type(e).__name__}: {e}"]
        problems = []
        for bus, kv_ll in new_buses.items():
            got = kv_map.get(bus.lower())
            if got is None or not _rel_close(got * math.sqrt(3), kv_ll):
                problems.append(f"new bus {bus}: kv_base {got!r} in {buses_id}, but the plan's "
                                f"{kv_ll!r} kV line-to-line needs {kv_ll / math.sqrt(3)!r}: its per-unit values "
                                "wouldn't be true")
        return problems

    all_new = new_buses_of(station.all_plans)
    if sub.station is not None and all_new:
        out += kv_problems(sub.station.buses, all_new, "the station's")   # one station: as in v0.4.0
    earlier_new = new_buses_of(station.prior_plans)
    if sub.feeder is not None and sub.feeder.buses and earlier_new:
        out += kv_problems(sub.feeder.buses, earlier_new, "the baseline model's")
    return out


def _tx_caveat(t: PlannedTransformer, conns: Optional[str], art_id: str) -> Caveat:
    role = ("pad-mounted, from the feeder bus to a new building bus" if t.role == "feeder_to_building"
            else "in-building dry-type, from the low-voltage bus to a new 208 V bus")
    return _cv("assumed_service_transformer",
               f"The station connects through transformer {t.name}, added by the study with assumed specs "
               f"({role}): {t.kva!r} kVA, {t.kv_hv_ll!r} kV to {t.kv_lv_ll!r} kV line-to-line, {t.xhl_pct!r}% "
               f"impedance (XHL; resistance at the OpenDSS default), winding connection {conns or 'unknown'} "
               f"(OpenDSS default, read back in {art_id}). Size: {t.size_basis}. Impedance: {t.impedance_basis}.")


def extract(sub: AgentSubmission, store: ArtifactStore, req: GridRequest, procedure_version: str,
            service_max_kv_ll: float = DEFAULT_SERVICE_MAX_KV_LL,
            primary_max_kv_ll: float = DEFAULT_PRIMARY_MAX_KV_LL,
            station: Optional[StationModel] = None) -> Extraction:
    """Build GridFacts from the pointed artifacts (call after check_pointers found nothing).

    The two kV boundaries (line-to-line) classify each voltage-violation node's bus into a level
    (AGENT3_SERVICE_MAX_KV_LL, AGENT3_PRIMARY_MAX_KV_LL; the runner passes the settings). `station`: the
    connection plan and the station model (v0.4.0)."""
    out = Extraction(refs=_refs(sub, store))
    lim = req.limits
    problems: list[str] = []
    get = store.get
    plan = station.plan if station is not None else None

    # --- feeder look-ups and run facts ---
    regs: list[str] = []
    caps: list[str] = []
    kv_by_bus: dict[str, Optional[float]] = {}
    rf: dict[str, Any] = dict(procedure_version=procedure_version, control_mode="Static",
                              recovery_actions=[r.model_dump() for r in sub.recovery_actions])
    code_cavs: list[Caveat] = []
    try:
        f = sub.feeder
        if f is not None and f.model_summary:
            c = placeholder_caveat(get(f.model_summary))
            if c:
                code_cavs.append(c)
        if f is not None and f.regcontrols:
            regs = regulator_names(payload(get(f.regcontrols)))
        if f is not None and f.pd_elements:
            caps = capacitor_names(payload(get(f.pd_elements)))
        if f is not None and f.buses:
            kv_by_bus = bus_kv_base_map(payload(get(f.buses)))
            row = bus_row(payload(get(f.buses)), req.bus)
            if row is not None:
                rf.update(bus_nodes=[int(n) for n in row["nodes"]], bus_kv_base_ln=float(row["kv_base"]))
        if sub.station is not None:
            # the station model's buses table also holds the new buses, with their kV bases
            kv_by_bus.update(bus_kv_base_map(payload(get(sub.station.buses))))
        if plan is not None:
            rf.update(connection=plan.model_dump(), charger_kv_ll=plan.loads[0].kv, charger_name=plan.loads[0].name)
            if sub.station is not None:
                rf["charger_confirmed_in_model"] = True  # check_pointers passed: every element read back, matching
    except Exception as e:
        problems.append(f"feeder look-ups: {type(e).__name__}: {e}")
    if station is not None and sub.status == "ok":
        problems += station_integrity(sub, store, station)

    # --- snapshots ---
    snaps: dict[str, dict] = {}
    untrusted: dict[str, list[str]] = {}
    for which, prefix in (("baseline", "baseline"), ("with_charger", "charger")):
        sp = getattr(sub, which)
        if sp is None:
            continue
        try:
            solve = get(sp.solve)
            sp_payload = payload(solve)
            rf[f"{prefix}_converged"] = bool(sp_payload["converged"])
            rf[f"{prefix}_max_iterations"] = int(solve["args"].get("max_iterations", SOLVE_DEFAULT_MAX_ITERATIONS))
            mci = sp_payload.get("max_control_iterations")  # the limit the solve itself reports
            if mci is None:
                mci = solve["args"].get("max_control_iter", SOLVE_DEFAULT_MAX_CONTROL_ITER)
            rf[f"{prefix}_max_control_iter"] = int(mci)
            word = "baseline" if which == "baseline" else "with-charger run"
            c = controls_caveat(solve, word)
            if c:
                code_cavs.append(c)
            code_cavs += tap_limit_caveats(get(sp.transformers), regs, word)
            snaps[which], untrusted[which] = _snapshot(sp, store, req, regs, caps, which, kv_by_bus,
                                                       service_max_kv_ll, primary_max_kv_ll, plan)
        except Exception as e:
            problems.append(f"{which}: {type(e).__name__}: {e}")

    # --- losses_decreased, the always-caveats, the kvs condition ---
    b, c = snaps.get("baseline"), snaps.get("with_charger")
    if b is not None and c is not None and c["losses_kw"] <= b["losses_kw"]:
        changed = [f"{r} tap {b['regulator_taps'][r]} -> {c['regulator_taps'][r]}" for r in b["regulator_taps"]
                   if r in c["regulator_taps"] and b["regulator_taps"][r] != c["regulator_taps"][r]]
        changed += [f"{k} {b['capacitor_states'][k]} -> {c['capacitor_states'][k]}" for k in b["capacitor_states"]
                    if k in c["capacitor_states"] and b["capacitor_states"][k] != c["capacitor_states"][k]]
        if changed:
            code_cavs.append(_cv("losses_decreased",
                                 f"Losses fell or stayed the same with the charger ({b['losses_kw']!r} kW baseline, "
                                 f"{c['losses_kw']!r} kW with the charger) while controls changed: {'; '.join(changed)}."))
    if plan is not None:
        tr_art = get(sub.with_charger.transformers) if sub.with_charger is not None else None
        tr_table: dict = {}
        if tr_art is not None and tr_art["ok"]:
            try:
                tr_table = transformer_table(payload(tr_art))
            except Exception:
                tr_table = {}
        for t in plan.transformers:
            conns = (tr_table.get(t.name.lower()) or {}).get("conns")
            code_cavs.append(_tx_caveat(t, conns, tr_art["id"] if tr_art else "no reading"))
        if plan.names_changed:
            code_cavs.append(_cv("charger_name_changed", "Planned names were taken in the model, so a suffix was "
                                                         f"added: {'; '.join(plan.names_changed)}."))
    if req.charger.power_factor == 1.0:
        code_cavs.append(_cv("assumed_power_factor",
                             f"Charger power factor assumed {req.charger.power_factor}."))
    names: dict[str, list[str]] = {}
    for which, els in untrusted.items():
        for e in els:
            names.setdefault(e, []).append(which.replace("_", " "))
    for e, whiches in names.items():
        code_cavs.append(_cv("other", f"Secondary loading not trusted: no winding kV (kvs) for {e} in the "
                                      f"{' and '.join(whiches)} transformers table, so only its Terminal1 loading is used."))

    # --- voltage violations at buses whose level is unknown (kv_base missing or 0) ---
    unknown = {w: sum(1 for v in s["voltage_violations"] if v["level"] == "unknown") for w, s in snaps.items()}
    if any(unknown.values()):
        parts = ", ".join(f"{n} in the {w.replace('_', ' ')} snapshot" for w, n in unknown.items() if n)
        code_cavs.append(_cv("other", f"{sum(unknown.values())} voltage violation node value(s) are at buses whose "
                                      f"voltage level is unknown (kv_base missing or 0): {parts}. They are assessed "
                                      "against the study's limits, but their level could not be determined."))

    # --- largest voltage drop ---
    drop = None
    if sub.with_charger is not None and sub.baseline is not None:
        try:
            drop = largest_drop(payload(get(sub.baseline.voltages)), payload(get(sub.with_charger.voltages)))
        except Exception as e:
            problems.append(f"largest_voltage_drop: {type(e).__name__}: {e}")
    if sub.status == "ok" and drop is None and not problems:
        code_cavs.append(_cv("value_unavailable",
                             "largest_voltage_drop: the baseline and with-charger LN voltage tables share no nodes."))

    # --- caveats: code first, then the LLM's; notes attach to code caveats ---
    present = {cv.code for cv in code_cavs}
    for n in sub.caveat_notes:
        if n.code not in present:
            out.note_errors.append(f"caveat_notes: there is no code caveat '{n.code}' in this result "
                                   f"(code caveats: {sorted(present)}); remove the note or fix its code")
    if out.note_errors and not problems:
        return out
    notes: dict[str, list[str]] = {}
    for n in sub.caveat_notes:
        notes.setdefault(n.code, []).append(n.llm_note)
    for cv in code_cavs:
        if cv.code in notes:
            cv.llm_note = " | ".join(notes[cv.code])
    caveats = [cv.model_dump() for cv in code_cavs] + [{"code": x.code, "detail": x.detail, "source": "llm"}
                                                        for x in sub.caveats]

    facts = dict(status=sub.status, failed_stage=sub.failed_stage, reason=sub.reason, caveats=caveats,
                 baseline=snaps.get("baseline"), with_charger=snaps.get("with_charger"),
                 largest_voltage_drop=drop.model_dump() if drop else None)
    try:
        run_facts = RunFacts.model_validate(rf)
    except ValidationError as e:
        problems.append(f"run facts: {_one_line(e)}")
        run_facts = RunFacts(procedure_version=procedure_version)

    if not problems:
        try:
            out.facts = GridFacts.model_validate({**facts, "run_facts": run_facts.model_dump()},
                                                 context={"limits": lim})
            return out
        except ValidationError as e:
            problems.append(f"code-built facts failed validation: {_one_line(e)}")

    # --- failure: unexpected_error, keeping whatever partial facts still validate ---
    out.problem = _one_line("extraction: " + "; ".join(problems))
    base = {**facts, "status": "unexpected_error", "failed_stage": "submission", "reason": out.problem,
            "run_facts": run_facts.model_dump(), "largest_voltage_drop": None}
    for keep in (("baseline", "with_charger"), ("baseline",), ()):
        trial = {**base, **{k: (base[k] if k in keep else None) for k in ("baseline", "with_charger")}}
        try:
            out.partial = GridFacts.model_validate(trial, context={"limits": lim})
            break
        except ValidationError:
            continue
    return out
