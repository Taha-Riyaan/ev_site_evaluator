"""Agent 3: the comparison, computed by code from the two snapshots the LLM submitted.

One pure function, `build_comparison`. The runner calls it after a valid `ok`
submission and stores the result in `GridResult.comparison`. The LLM never writes
the changes, labels, counts or table.

Deliberately independent of `agent3/testing/compare.py` (the reference used to
generate the answer key): neither imports the other, so the two check each other.
No rounding anywhere: values are used exactly as submitted.
"""

from __future__ import annotations

from typing import Optional

from agent3.models import (
    THERMAL_WORSE_THRESHOLD_PCT, VOLTAGE_WORSE_THRESHOLD_PU, WORST_N_PER_LABEL,
    Comparison, LargestDropInput, Limits, Snapshot, TapChange, ViolationRow, VoltageChange,
)

LABEL_ORDER = ("new", "made_worse", "unchanged", "resolved")
KIND_ORDER = ("undervoltage", "overvoltage", "thermal")


def _violations(s: Snapshot, which: str) -> dict[tuple[str, str], float]:
    """{(node or element, kind): value} for one snapshot. Duplicates are an error (validator V7)."""
    out: dict[tuple[str, str], float] = {}
    items = [((v.node, v.kind), v.value_pu) for v in s.voltage_violations]
    items += [((t.element, "thermal"), t.loading_pct) for t in s.thermal_violations]
    for key, value in items:
        if key in out:
            raise ValueError(f"{which}: {key[0]} {key[1]} is listed more than once")
        out[key] = value
    return out


def _label(kind: str, baseline_value: Optional[float], with_charger_value: Optional[float]) -> str:
    if baseline_value is None:
        return "new"
    if with_charger_value is None:
        return "resolved"
    worsening = {
        "undervoltage": baseline_value - with_charger_value,
        "overvoltage": with_charger_value - baseline_value,
        "thermal": with_charger_value - baseline_value,
    }[kind]
    threshold = THERMAL_WORSE_THRESHOLD_PCT if kind == "thermal" else VOLTAGE_WORSE_THRESHOLD_PU
    return "made_worse" if worsening > threshold else "unchanged"  # strictly more than the threshold


def _beyond_limit(row: ViolationRow, limits: Limits) -> float:
    """How far beyond its limit a row is: the with-charger value, or the baseline value for 'resolved'."""
    v = row.baseline_value if row.label == "resolved" else row.with_charger_value
    return {
        "undervoltage": limits.v_min_pu - v,
        "overvoltage": v - limits.v_max_pu,
        "thermal": v - limits.thermal_limit_pct,
    }[row.kind]


def build_comparison(baseline: Snapshot, with_charger: Snapshot,
                     largest_drop: Optional[LargestDropInput], limits: Limits) -> Comparison:
    """Compare the two snapshots. Matching is by (node or element, kind)."""
    b, c = baseline, with_charger
    v0, v1 = _violations(b, "baseline"), _violations(c, "with_charger")

    rows = [
        ViolationRow(element=key[0], kind=key[1], baseline_value=v0.get(key), with_charger_value=v1.get(key),
                     label=_label(key[1], v0.get(key), v1.get(key)))
        for key in sorted(set(v0) | set(v1))
    ]

    counts: dict[str, dict[str, int]] = {}
    table: list[ViolationRow] = []
    for label in LABEL_ORDER:
        for kind in KIND_ORDER:
            group = [r for r in rows if r.label == label and r.kind == kind]
            if not group:
                continue  # zero entries are left out
            counts.setdefault(label, {})[kind] = len(group)
            group.sort(key=lambda r: (-_beyond_limit(r, limits), r.element))  # worst first
            table += group[:WORST_N_PER_LABEL]

    drop = None
    if largest_drop is not None:
        drop = VoltageChange(node=largest_drop.node, baseline_pu=largest_drop.baseline_pu,
                             with_charger_pu=largest_drop.with_charger_pu,
                             delta_pu=largest_drop.with_charger_pu - largest_drop.baseline_pu)

    return Comparison(
        delta_feeder_kw=c.feeder_kw - b.feeder_kw,
        delta_feeder_kvar=c.feeder_kvar - b.feeder_kvar,
        delta_losses_kw=c.losses_kw - b.losses_kw,
        charger_bus_delta_v_pu={n: c.charger_bus_v_pu[n] - b.charger_bus_v_pu[n]
                                for n in b.charger_bus_v_pu if n in c.charger_bus_v_pu},
        largest_voltage_drop=drop,
        tap_changes={r: TapChange(baseline=b.regulator_taps[r], with_charger=c.regulator_taps[r])
                     for r in b.regulator_taps
                     if r in c.regulator_taps and b.regulator_taps[r] != c.regulator_taps[r]},
        capacitor_changes={k: f"{b.capacitor_states[k]} -> {c.capacitor_states[k]}"
                           for k in b.capacitor_states
                           if k in c.capacitor_states and b.capacitor_states[k] != c.capacitor_states[k]},
        violation_counts=counts,
        violation_table=table,
    )
