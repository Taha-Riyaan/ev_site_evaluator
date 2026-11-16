"""Agent 3 wrapper (v0.3.0): what the LLM sees of a tool result.

Pure functions: an artifact (agent3/artifacts.py) plus a small context in, short text out.
The full result is always on disk; the LLM can look further with `read_artifact`.

- A failed call (success false, or any error): the full text, always.
- The six named tools: always their view (below).
- Any other tool: the full text up to AGENT3_VIEW_THRESHOLD_CHARS, otherwise the generic view.

Every message starts with the header (`header`), then any code caveats the call revealed.
Numbers are printed with repr(), so they read exactly as the tool returned them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Optional

from agent3.artifacts import payload, rows_of
from agent3.extract import (
    bus_kv_base_map, bus_row, capacitor_names, element_loadings, ln_node_values, node_level, regulator_names,
    transformer_table, voltage_violation_values,
)
from agent3.models import DEFAULT_PRIMARY_MAX_KV_LL, DEFAULT_SERVICE_MAX_KV_LL, LEVELS_ASSESSED, Caveat, Limits

GENERIC_FIRST_ROWS = 5
READ_HINT = "use read_artifact(id, filter) for specific rows"


@dataclass
class ViewContext:
    bus: str
    limits: Limits
    worst_n: int = 10
    threshold_chars: int = 8000
    regcontrols: Optional[dict] = None   # the latest successful get_regcontrols_records artifact
    buses: Optional[dict] = None         # the latest successful get_buses_records artifact (for voltage levels)
    service_max_kv_ll: float = DEFAULT_SERVICE_MAX_KV_LL   # AGENT3_SERVICE_MAX_KV_LL
    primary_max_kv_ll: float = DEFAULT_PRIMARY_MAX_KV_LL   # AGENT3_PRIMARY_MAX_KV_LL


def header(art: dict, state_label: str, caveats: list[Caveat] = ()) -> str:
    lines = [f"[{art['id']} · {art['tool']} · state: {state_label}]"]
    lines += [f"code caveat: {c.code}: {c.detail}" for c in caveats]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# The named views
# --------------------------------------------------------------------------


def view_buses(art: dict, ctx: ViewContext) -> str:
    p = payload(art)
    n = len(p["name"])
    row = bus_row(p, ctx.bus)
    if row is None:
        return f"bus {ctx.bus} not found among {n} buses"
    return f"{n} buses. Bus {ctx.bus}: name={row['name']}, nodes={row['nodes']}, kv_base={row['kv_base']!r}"


def view_pd_elements(art: dict, ctx: ViewContext) -> str:
    p = payload(art)
    caps = capacitor_names(p)
    return f"{len(p['name'])} power-delivery elements. Capacitors ({len(caps)}): {', '.join(caps) if caps else 'none'}"


def view_transformers(art: dict, ctx: ViewContext) -> str:
    if ctx.regcontrols is None:
        return view_generic(art, ctx)
    p = payload(art)
    table = transformer_table(p)
    regs = regulator_names(payload(ctx.regcontrols))
    lines = [f"{len(table)} transformers. Regulator transformers ({len(regs)}, from {ctx.regcontrols['id']}):"]
    for r in regs:
        row = table.get(str(r).lower())
        if row is None:
            lines.append(f"{r}: not in this table")
            continue
        lines.append(f"{row['name']}: tap={row.get('tap')}, mintap={row.get('mintap')}, "
                     f"maxtap={row.get('maxtap')}, kvs={row.get('kvs')}")
    return "\n".join(lines)


def _worst(items: list[tuple[str, float]], n: int, highest_first: bool) -> str:
    items = sorted(items, key=lambda t: ((-t[1] if highest_first else t[1]), t[0]))[:n]
    return ", ".join(f"{k}={v!r}" for k, v in items) if items else "none"


def view_voltage_violations(art: dict, ctx: ViewContext) -> str:
    p = payload(art)
    lim = ctx.limits
    vals = voltage_violation_values(p, lim)
    kv_by_bus = bus_kv_base_map(payload(ctx.buses)) if ctx.buses is not None else {}
    levelled = [(n, k, v, node_level(n, kv_by_bus, ctx.service_max_kv_ll, ctx.primary_max_kv_ll)) for n, k, v in vals]
    assessed = [t for t in levelled if t[3] != "not_assessed"]
    not_assessed = [t for t in levelled if t[3] == "not_assessed"]
    lines = [f"Study limits {lim.v_min_pu}-{lim.v_max_pu} pu (LN). Counted per node value (the tool lists "
             "whole buses; only the node values outside the limits count).",
             f"Levels by the bus's line-to-line kV (kv_base x sqrt(3), from the buses table): service <= "
             f"{ctx.service_max_kv_ll}, primary > {ctx.service_max_kv_ll} and < {ctx.primary_max_kv_ll}, "
             f"not assessed >= {ctx.primary_max_kv_ll}."]
    for kind, word, bound, highest_first in (("undervoltage", "below", lim.v_min_pu, False),
                                             ("overvoltage", "above", lim.v_max_pu, True)):
        items = [(n, v, lv) for n, k, v, lv in assessed if k == kind]
        by_level = {lv: [(n, v) for n, v, l2 in items if l2 == lv] for lv in LEVELS_ASSESSED}
        split = ", ".join(f"{lv} {len(x)}" for lv, x in by_level.items() if x)
        lines.append(f"{kind.capitalize()}: {len(items)} node values {word} {bound}" + (f" ({split})." if items else "."))
        for lv, x in by_level.items():
            if x:
                lines.append(f"  {kind.capitalize()}, {lv}: worst {ctx.worst_n}: {_worst(x, ctx.worst_n, highest_first)}")
    lines.append(f"Not assessed (>= {ctx.primary_max_kv_ll} kV line-to-line, outside a distribution study): "
                 f"{len(not_assessed)} node values.")
    if ctx.buses is None and vals:
        lines.append("note: no buses table yet, so every node's level is unknown")
    used = (p.get("v_min_pu"), p.get("v_max_pu"))
    if None not in used and used != (lim.v_min_pu, lim.v_max_pu):
        lines.append(f"note: this call used v_min_pu={used[0]}, v_max_pu={used[1]}, not the study limits")
    return "\n".join(lines)


def view_loading(art: dict, ctx: ViewContext) -> str:
    p = payload(art)
    loads = element_loadings(p["records"])
    lim = ctx.limits.thermal_limit_pct
    over = [(e, v) for e, v in loads.items() if v > lim]
    lines = [f"{len(loads)} elements. {len(over)} over {lim}% (highest phase value across terminals; "
             f"current_limit_type={p.get('current_limit_type')}).",
             f"Worst {ctx.worst_n}: {_worst(over, ctx.worst_n, highest_first=True)}"]
    if p.get("current_limit_type") not in (None, ctx.limits.current_limit_type):
        lines.append(f"note: this call used current_limit_type={p.get('current_limit_type')}, "
                     f"not the study's {ctx.limits.current_limit_type}")
    return "\n".join(lines)


def view_voltages(art: dict, ctx: ViewContext) -> str:
    p = payload(art)
    vals = ln_node_values(p)
    key = next((k for k in p if str(k).lower() == ctx.bus.lower()), None)
    if key is None:
        bus = f"Bus {ctx.bus}: not in this table."
    else:
        bus = f"Bus {ctx.bus}: " + ", ".join(f"{key}.{c[4:]}={v!r}" for c, v in p[key].items() if v is not None) + "."
    if not vals:
        return f"LN voltages: 0 nodes. {bus}"
    lo = min(vals, key=lambda n: (vals[n], n))
    hi = min(vals, key=lambda n: (-vals[n], n))
    return (f"LN voltages (pu): {len(vals)} nodes on {len(p)} buses. {bus}\n"
            f"Feeder minimum {lo}={vals[lo]!r}; maximum {hi}={vals[hi]!r}.")


def view_generic(art: dict, ctx: ViewContext) -> str:
    rows = rows_of(payload(art))
    cols: list[str] = []
    for r in rows:
        cols += [k for k in r if k not in cols]
    first = "\n".join(json.dumps(r, default=str) for r in rows[:GENERIC_FIRST_ROWS])
    return (f"{len(rows)} rows. Columns: {', '.join(cols)}\n"
            f"First {min(len(rows), GENERIC_FIRST_ROWS)} rows:\n{first}\n{READ_HINT}")


NAMED_VIEWS: dict[str, Callable[[dict, ViewContext], str]] = {
    "get_buses_records": view_buses,
    "get_pd_elements_records": view_pd_elements,
    "get_transformers_records": view_transformers,
    "get_violation_voltage_ln_nodes_records": view_voltage_violations,
    "get_current_loading_percent_records": view_loading,
    "get_voltage_mag_ln_nodes_records": view_voltages,
}


def body(art: dict, ctx: ViewContext) -> str:
    """What follows the header."""
    if not art["ok"]:
        return art["result_text"]
    fn = NAMED_VIEWS.get(art["tool"])
    if fn is None and art["result_chars"] <= ctx.threshold_chars:
        return art["result_text"]
    for render in ([fn] if fn else []) + [view_generic]:
        try:
            return render(art, ctx)
        except Exception:
            continue
    return art["result_text"]  # not a table we can summarise: the full text


def message(art: dict, state_label: str, caveats: list[Caveat], ctx: ViewContext) -> str:
    return header(art, state_label, caveats) + "\n" + body(art, ctx)
