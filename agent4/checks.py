"""Agent 4, Layer 1: the code checks (contract §6). Pure functions: no I/O, no LLM.

Each check returns one CheckItem (pass / warn / fail / skipped) with a one-line detail and the
exact numbers it used. No rounding: values are compared and printed exactly as Agent 3 reported them.

Not re-checked here (Agent 3's validators already guarantee them, contract §5): signs, the
charger bus inside min/max, the swap check, losses, required run facts, and that every listed
violation is outside its limit. C03 moved to Agent 3; C06 is deferred.

Since Agent 3 v0.4.0 the station connects through a transformer to a building bus, with one or more
loads. "Charger bus" here is still the chosen bus (the form's bus, the transformer's high side); C04
and C10 also cover the building bus when Agent 3 reports it (`building_bus_v_pu`,
`comparison.building_bus_delta_v_pu`). No check compares the feeder kW change with the station's kW,
so the transformer's losses need no allowance.
"""

from __future__ import annotations

import math
from typing import Optional

from agent3.models import GridResult, Limits, Snapshot
from agent4.models import CheckItem
from agent4.settings import Agent4Settings

SNAPSHOTS = ("baseline", "with_charger")


def _present(gr: GridResult) -> list[tuple[str, Snapshot]]:
    return [(name, getattr(gr, name)) for name in SNAPSHOTS if getattr(gr, name) is not None]


def _node(gr: GridResult, node: str) -> str:
    """Charger-bus node key '1' -> '<bus>.1', e.g. '60.1'."""
    return f"{gr.request.bus}.{node}"


def _building_node(gr: GridResult, node: str) -> str:
    """Building-bus node key '1' -> '<building bus>.1', e.g. 'ev_bldg_60.1' (Agent 3 v0.4.0)."""
    plan = gr.run_facts.connection
    return f"{plan.building_bus if plan is not None else 'building_bus'}.{node}"


# --------------------------------------------------------------------------
# C01 / C02: both snapshots exist
# --------------------------------------------------------------------------


def _exists(check_id: str, gr: GridResult, name: str) -> CheckItem:
    if getattr(gr, name) is not None:
        return CheckItem(check_id=check_id, outcome="pass", detail=f"{name} snapshot present", values={})
    return CheckItem(check_id=check_id, outcome="fail", detail=f"{name} snapshot missing", values={})


def c01_baseline_exists(gr: GridResult) -> CheckItem:
    return _exists("C01", gr, "baseline")


def c02_with_charger_exists(gr: GridResult) -> CheckItem:
    return _exists("C02", gr, "with_charger")


# --------------------------------------------------------------------------
# C04: voltages possible (fail) and tolerable (warn)
# --------------------------------------------------------------------------


def c04_voltages_possible(gr: GridResult, sanity_v_min_pu: float, sanity_v_max_pu: float) -> CheckItem:
    """Over every pu value in both snapshots: v_min_pu, v_max_pu, each charger-bus node and each building-bus node.

    fail: any value isn't finite or is <= 0. Otherwise warn: any value outside the sanity range.
    """
    values: dict[str, float] = {}
    for name, s in _present(gr):
        values[f"{name}.v_min_pu"] = s.v_min_pu
        values[f"{name}.v_max_pu"] = s.v_max_pu
        for node, v in s.charger_bus_v_pu.items():
            values[f"{name}.charger_bus_v_pu.{_node(gr, node)}"] = v
        for node, v in (s.building_bus_v_pu or {}).items():
            values[f"{name}.building_bus_v_pu.{_building_node(gr, node)}"] = v
    if not values:
        return CheckItem(check_id="C04", outcome="skipped", detail="no snapshot to check", values={})

    impossible = [k for k, v in values.items() if not math.isfinite(v) or v <= 0]
    outside = [k for k, v in values.items()
               if k not in impossible and not sanity_v_min_pu <= v <= sanity_v_max_pu]
    used = {**values, "sanity_v_min_pu": sanity_v_min_pu, "sanity_v_max_pu": sanity_v_max_pu}

    if impossible:
        listed = ", ".join(f"{k} = {values[k]}" for k in impossible)
        return CheckItem(check_id="C04", outcome="fail",
                         detail=f"impossible voltage (not finite, or <= 0): {listed}", values=used)
    if outside:
        listed = ", ".join(f"{k} = {values[k]}" for k in outside)
        return CheckItem(check_id="C04", outcome="warn",
                         detail=f"outside the sanity range {sanity_v_min_pu}..{sanity_v_max_pu} pu "
                                f"(physical plausibility range, placeholder, no source): {listed}", values=used)
    lo, hi = min(values.values()), max(values.values())
    return CheckItem(check_id="C04", outcome="pass",
                     detail=f"all {len(values)} values finite, > 0 and within {sanity_v_min_pu}..{sanity_v_max_pu} pu "
                            f"(lowest {lo}, highest {hi})", values=used)


# --------------------------------------------------------------------------
# C09: the summary min/max agree with the violation lists
# --------------------------------------------------------------------------


def c09_limits_match_lists(gr: GridResult, limits: Optional[Limits] = None) -> CheckItem:
    """In each snapshot: v_max_pu > v_max iff an overvoltage is listed, and v_min_pu < v_min iff
    an undervoltage is listed. A value exactly at a limit isn't a violation.

    "Listed" counts voltage_violations (the assessed levels) PLUS voltage_not_assessed: the feeder's
    summary min and max cover every node, including the ones at levels that are not assessed."""
    lim = limits or gr.request.limits
    values: dict[str, float] = {"v_min": lim.v_min_pu, "v_max": lim.v_max_pu}
    problems, fine = [], []
    for name, s in _present(gr):
        listed_all = list(s.voltage_violations) + list(s.voltage_not_assessed)
        n_over = sum(1 for v in listed_all if v.kind == "overvoltage")
        n_under = sum(1 for v in listed_all if v.kind == "undervoltage")
        values.update({f"{name}.v_max_pu": s.v_max_pu, f"{name}.v_min_pu": s.v_min_pu,
                       f"{name}.overvoltages_listed": n_over, f"{name}.undervoltages_listed": n_under})
        over, under = s.v_max_pu > lim.v_max_pu, s.v_min_pu < lim.v_min_pu
        if over and not n_over:
            problems.append(f"{name} max V {s.v_max_pu} > {lim.v_max_pu} but no overvoltage listed")
        if n_over and not over:
            problems.append(f"{name} lists {n_over} overvoltage(s) but max V {s.v_max_pu} <= {lim.v_max_pu}")
        if under and not n_under:
            problems.append(f"{name} min V {s.v_min_pu} < {lim.v_min_pu} but no undervoltage listed")
        if n_under and not under:
            problems.append(f"{name} lists {n_under} undervoltage(s) but min V {s.v_min_pu} >= {lim.v_min_pu}")
        extra = f" ({len(s.voltage_not_assessed)} at not-assessed levels)" if s.voltage_not_assessed else ""
        fine.append(f"{name} min {s.v_min_pu} / max {s.v_max_pu} with {n_under} under- and {n_over} overvoltages listed{extra}")
    if len(values) == 2:
        return CheckItem(check_id="C09", outcome="skipped", detail="no snapshot to check", values={})
    if problems:
        return CheckItem(check_id="C09", outcome="fail", detail="; ".join(problems), values=values)
    return CheckItem(check_id="C09", outcome="pass",
                     detail=f"limits {lim.v_min_pu}..{lim.v_max_pu} agree with the lists: " + "; ".join(fine),
                     values=values)


# --------------------------------------------------------------------------
# C10: the charger-bus voltage didn't rise (only when no control changed)
# --------------------------------------------------------------------------


def c10_charger_bus_no_rise(gr: GridResult, v_rise_tolerance_pu: float) -> CheckItem:
    """Skipped when a regulator tap or capacitor changed (a rise is then legitimate). Otherwise
    warn if any charger-bus node rose by more than the tolerance (comparison.charger_bus_delta_v_pu), or any
    building-bus node did (comparison.building_bus_delta_v_pu: present when the building bus existed before)."""
    c = gr.comparison
    if c is None:
        return CheckItem(check_id="C10", outcome="skipped", detail="no comparison (Agent 3 status is not ok)", values={})
    if c.tap_changes or c.capacitor_changes:
        what = []
        if c.tap_changes:
            what.append(f"{len(c.tap_changes)} regulator tap change(s) ({', '.join(c.tap_changes)})")
        if c.capacitor_changes:
            what.append(f"{len(c.capacitor_changes)} capacitor change(s) ({', '.join(c.capacitor_changes)})")
        return CheckItem(check_id="C10", outcome="skipped",
                         detail=f"skipped: {' and '.join(what)}, so a charger-bus rise would be legitimate",
                         values={"tap_changes": len(c.tap_changes), "capacitor_changes": len(c.capacitor_changes)})
    deltas = {_node(gr, n): d for n, d in c.charger_bus_delta_v_pu.items()}
    deltas.update({_building_node(gr, n): d for n, d in c.building_bus_delta_v_pu.items()})
    values = {f"delta_v_pu.{k}": d for k, d in deltas.items()}
    values["v_rise_tolerance_pu"] = v_rise_tolerance_pu
    rises = {k: d for k, d in deltas.items() if d > v_rise_tolerance_pu}
    if rises:
        listed = ", ".join(f"{k} {d:+}" for k, d in rises.items())
        return CheckItem(check_id="C10", outcome="warn",
                         detail=f"charger-bus voltage rose by more than {v_rise_tolerance_pu} pu with no tap or "
                                f"capacitor change: {listed} pu", values=values)
    listed = ", ".join(f"{k} {d:+}" for k, d in deltas.items())
    return CheckItem(check_id="C10", outcome="pass",
                     detail=f"no charger-bus node rose by more than {v_rise_tolerance_pu} pu: {listed} pu", values=values)


# --------------------------------------------------------------------------
# All of Layer 1
# --------------------------------------------------------------------------


def run_code_checks(gr: GridResult, settings: Agent4Settings) -> list[CheckItem]:
    return [
        c01_baseline_exists(gr),
        c02_with_charger_exists(gr),
        c04_voltages_possible(gr, settings.sanity_v_min_pu, settings.sanity_v_max_pu),
        c09_limits_match_lists(gr),
        c10_charger_bus_no_rise(gr, settings.v_rise_tolerance_pu),
    ]
