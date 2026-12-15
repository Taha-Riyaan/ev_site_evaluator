"""Several stations in sequence (stage 1, 2026-12-15): the code around the steps. Pure apart from reading and
writing files in the run folder.

A sequence studies its stations one after another on one feeder: step k is Agent 3 (with stations 1 to k-1
already in the baseline) then Agent 4, under the existing routing table. The graph (agent1/nodes.py) calls:
- `snapshot_differences`: the consistency check (step k's baseline must equal step k-1's with-station result
  exactly);
- `step_record`: a completed step's record (StepRecord), with its own comparison summarised;
- `steps_record` / `summary_line`: runs/<run_id>/steps.json and its code-built summary line;
- `sequence_result`: after the last step, the original grid (step 1's baseline) against the final one (the last
  step's with-station result), with `first_step` on every new, made_worse and resolved row.
Folders: runs/<run_id>/step_NN/agent3/ and step_NN/agent4/ (two-digit step numbers; attempt_N/ inside for reruns),
runs/<run_id>/sequence/ (the up-front check in sequence/check/, and sequence_result.json).

Stage 2 (2026-12-15): after the last step the sequence result also holds the request's limits and the caveats (every
step's, exact duplicates merged, each with its steps: `sequence_caveats`), and `combined_losses` applies Agent 3's
losses rule to the original-vs-final comparison (a losses_decreased caveat, or an inconsistency that stops the run).
`step_checks` gives Agents 5 and 6 each step's Agent 4 result. Agents 5 and 6 then give one verdict on the sequence.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from agent1.history import run_cost_detail, unique_notes
from agent1.intake import intake_notices
from agent1.models import (
    AgentUsage, ChangedRow, HistoryEntry, SequenceCaveat, SequenceComparison, SequenceResult, SequenceRow,
    SequenceStation, StationEntry, StepCheck, StepComparison, StepRecord, StepRow,
)
from agent3.compare import all_rows, build_comparison
from agent3.models import Comparison, GridResult, Limits, Snapshot
from agent4.models import CheckResult
from config import ModelPrice

SEQUENCE_FOLDER = "sequence"
CHECK_FOLDER = "sequence/check"
CHANGE_LABELS = ("new", "made_worse", "resolved")


def step_folder(step: int) -> str:
    """step_01, step_02 ... (two-digit step numbers)."""
    return f"step_{step:02d}"


def step_agent_dir(runs_root: Path, run_id: str, step: int, agent: str, attempt: int = 1) -> Path:
    """runs/<run_id>/step_NN/<agent>/ for the first run, .../<agent>/attempt_N/ for a rerun."""
    d = Path(runs_root) / run_id / step_folder(step) / agent
    return d if attempt <= 1 else d / f"attempt_{attempt}"


# --------------------------------------------------------------------------
# The consistency check
# --------------------------------------------------------------------------

CONSISTENCY_FIELDS = ("feeder_kw", "feeder_kvar", "losses_kw", "losses_kvar", "v_min_pu", "v_max_pu")


def snapshot_differences(previous_with_station: Snapshot, baseline: Snapshot) -> list[str]:
    """Step k's baseline against step k-1's with-station result: feeder kW and kvar, losses, min and max V, and
    the voltage and thermal violation lists (elements and values). Exact match: an empty list means it passed."""
    a, b = previous_with_station, baseline
    out = [f"{f} {getattr(b, f)!r} vs {getattr(a, f)!r}" for f in CONSISTENCY_FIELDS if getattr(a, f) != getattr(b, f)]
    va = {(v.node, v.kind): v.value_pu for v in a.voltage_violations}
    vb = {(v.node, v.kind): v.value_pu for v in b.voltage_violations}
    if va != vb:
        keys = sorted(set(va) | set(vb))
        diff = [f"{n} {k} {vb.get((n, k))!r} vs {va.get((n, k))!r}" for n, k in keys if va.get((n, k)) != vb.get((n, k))]
        out.append(f"voltage violations differ ({len(diff)}): " + "; ".join(diff[:5]))
    ta = {t.element: t.loading_pct for t in a.thermal_violations}
    tb = {t.element: t.loading_pct for t in b.thermal_violations}
    if ta != tb:
        keys = sorted(set(ta) | set(tb))
        diff = [f"{e} {tb.get(e)!r} vs {ta.get(e)!r}" for e in keys if ta.get(e) != tb.get(e)]
        out.append(f"thermal violations differ ({len(diff)}): " + "; ".join(diff[:5]))
    return out


# --------------------------------------------------------------------------
# A step's record
# --------------------------------------------------------------------------


def _usage(entries: list[HistoryEntry], prices: dict[str, ModelPrice]) -> AgentUsage:
    llm = [e for e in entries if e.input_tokens is not None or e.output_tokens is not None]
    if not llm:
        return AgentUsage()
    cost, notes = run_cost_detail(entries, prices)
    return AgentUsage(input_tokens=sum(e.input_tokens or 0 for e in llm),
                      output_tokens=sum(e.output_tokens or 0 for e in llm), cost_usd=cost, cost_notes=notes)


def step_usage(history: list[HistoryEntry], step: int, prices: dict[str, ModelPrice]) -> dict[str, AgentUsage]:
    """Tokens and cost per agent for one step (its history entries; reruns included)."""
    mine = [e for e in history if e.site_step == step]
    return {agent: _usage([e for e in mine if e.agent == agent], prices) for agent in ("agent3", "agent4")}


def changed_rows(gr: GridResult) -> list[ChangedRow]:
    """Every row of the step's own comparison labelled new, made_worse or resolved (not just the worst N)."""
    return [ChangedRow(element=r.element, kind=r.kind, label=r.label)
            for r in all_rows(gr.baseline, gr.with_charger) if r.label in CHANGE_LABELS]


def step_record(step: int, entry: StationEntry, gr: GridResult, cr: CheckResult, *, consistent: Optional[bool],
                history: list[HistoryEntry], prices: dict[str, ModelPrice]) -> StepRecord:
    c = gr.comparison
    return StepRecord(
        step=step, bus=entry.bus, station_profile=entry.station_profile, connection=gr.run_facts.connection,
        agent3_status=gr.status, agent4_outcome=cr.outcome, warnings=list(cr.warnings), needs_review=cr.needs_review,
        notices=intake_notices(entry.station_profile),
        comparison=StepComparison(
            violation_counts=c.violation_counts, violation_counts_by_level=c.violation_counts_by_level,
            worst=c.violation_table, delta_feeder_kw=c.delta_feeder_kw, delta_losses_kw=c.delta_losses_kw,
            site_bus_v_pu=gr.with_charger.charger_bus_v_pu, site_bus_delta_v_pu=c.charger_bus_delta_v_pu,
            building_bus_v_pu=gr.with_charger.building_bus_v_pu, tap_changes=c.tap_changes,
            capacitor_changes=c.capacitor_changes),
        changed=changed_rows(gr), consistency_check_passed=consistent,
        grid_result_path=f"{step_folder(step)}/agent3/grid_result.json",
        check_result_path=f"{step_folder(step)}/agent4/check_result.json",
        usage=step_usage(history, step, prices), caveats=list(gr.caveats),
        power_factor=gr.request.charger.power_factor)


def write_step_files(runs_root: Path, run_id: str, step: int, gr: GridResult, cr: CheckResult) -> None:
    """The step's accepted results in full: step_NN/agent3/grid_result.json and step_NN/agent4/check_result.json."""
    for agent, name, obj in (("agent3", "grid_result.json", gr), ("agent4", "check_result.json", cr)):
        folder = step_agent_dir(runs_root, run_id, step, agent)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(obj.model_dump_json(indent=2), encoding="utf-8")


# --------------------------------------------------------------------------
# steps.json and its summary line
# --------------------------------------------------------------------------


def _total(counts: dict, label: str) -> int:
    return sum((counts.get(label) or {}).values())


def step_row(r: StepRecord) -> StepRow:
    counts = r.comparison.violation_counts
    costs = [u.cost_usd for u in r.usage.values() if u.input_tokens is not None or u.output_tokens is not None]
    notes = unique_notes(n for u in r.usage.values() for n in u.cost_notes)
    cost = None if any(c is None for c in costs) else sum(costs)
    return StepRow(step=r.step, bus=r.bus, station_type=r.station_profile.station_type,
                   total_kw=r.station_profile.total_kw, agent3_status=r.agent3_status,
                   agent4_outcome=r.agent4_outcome, warnings=len(r.warnings), needs_review=r.needs_review,
                   new=_total(counts, "new"), made_worse=_total(counts, "made_worse"),
                   resolved=_total(counts, "resolved"), violation_counts=counts, notices=list(r.notices),
                   cost_usd=cost, cost_notes=notes)


def _counts_part(new: int, worse: int, resolved: int) -> str:
    return f"{new} new, {worse} worse" + (f", {resolved} resolved" if resolved else "")


def summary_line(rows: list[StepRow], combined: Optional[dict], failed: Optional[dict] = None) -> str:
    """e.g. 'step 1 (bus 60): 0 new, 3 worse; step 2 (bus 67): 1 new, 4 worse; original vs final: 1 new, 5 worse'.
    'resolved' is added to a part only when it isn't 0. A stopped sequence ends with the failed step
    ('step 3 (bus 76): stopped (blocked_by_checker)') and 'original vs final: not built'."""
    parts = [f"step {r.step} (bus {r.bus}): {_counts_part(r.new, r.made_worse, r.resolved)}" for r in rows]
    if failed is not None and failed.get("combined"):   # stage 2: every step passed, the combined result didn't
        parts.append(f"original vs final: stopped ({failed['stop_reason']})")
        return "; ".join(parts)
    if failed is not None:
        where = "up-front check, station" if failed.get("before_steps") else "step"
        parts.append(f"{where} {failed['step']} (bus {failed['bus']}): stopped ({failed['stop_reason']})")
    if combined is not None:
        parts.append("original vs final: " + _counts_part(combined["new"], combined["made_worse"],
                                                          combined["resolved"]))
    else:
        parts.append("original vs final: not built")
    return "; ".join(parts)


def combined_counts(comparison) -> dict:
    vc = comparison.violation_counts
    return {"new": _total(vc, "new"), "made_worse": _total(vc, "made_worse"), "resolved": _total(vc, "resolved"),
            "unchanged": _total(vc, "unchanged"), "violation_counts": vc}


def steps_record(run_id: str, records: list[StepRecord], combined: Optional[dict],
                 failed: Optional[dict] = None) -> dict:
    """What runs/<run_id>/steps.json holds: one row per completed step, the combined counts (original vs final;
    empty unless the sequence completed), the summary line, the total cost, and the failed step if any."""
    rows = [step_row(r) for r in records]
    costs = [r.cost_usd for r in rows]
    return {"run_id": run_id, "summary": summary_line(rows, combined, failed),
            "steps": [r.model_dump(mode="json") for r in rows], "combined": combined,
            "total_cost_usd": None if any(c is None for c in costs) else sum(costs),
            "total_cost_notes": unique_notes(n for r in rows for n in r.cost_notes),
            "failed_step": failed}


# --------------------------------------------------------------------------
# The sequence result (after the last step)
# --------------------------------------------------------------------------


def first_step(element: str, kind: str, label: str, records: list[StepRecord]) -> Optional[int]:
    """The first step whose own comparison gave this element (and node and kind) this label, or None."""
    for r in records:
        if any(c.element == element and c.kind == kind and c.label == label for c in r.changed):
            return r.step
    return None


def _ln_table(run_folder: Path, gr: GridResult, slot: str) -> Optional[dict]:
    """The LN voltage table a snapshot was built from ('baseline.voltages' or 'with_charger.voltages'), read from
    the step's saved artifact; None if it can't be read."""
    from agent3.artifacts import payload
    ref = next((a for a in gr.artifacts if a.description.startswith(f"{slot}:")), None)
    if ref is None:
        return None
    try:
        art = json.loads((run_folder / ref.path).read_text(encoding="utf-8"))
        return payload(art)
    except Exception:
        return None


def _bus_v(table: Optional[dict], bus: Optional[str]) -> Optional[dict[str, float]]:
    from agent3.extract import bus_voltages
    if table is None or bus is None:
        return None
    try:
        return bus_voltages(table, bus)
    except Exception:
        return None


def sequence_caveats(records: list[StepRecord]) -> list[SequenceCaveat]:
    """Every step's caveats, in step order; an exact duplicate (same code, detail, source and note) is kept once,
    with every step that carries it (e.g. placeholder_line_ratings, which every step carries)."""
    return caveat_union([(r.step, r.caveats) for r in records])


def caveat_union(steps: list[tuple[int, list]]) -> list[SequenceCaveat]:
    """sequence_caveats on (step, caveats) pairs."""
    out: dict[tuple, SequenceCaveat] = {}
    for step, caveats in steps:
        for c in caveats:
            key = (c.code, c.detail, c.source, c.llm_note)
            if key in out:
                if step not in out[key].steps:
                    out[key].steps.append(step)
            else:
                out[key] = SequenceCaveat(**c.model_dump(), steps=[step])
    return list(out.values())


def combined_losses(original: Snapshot, final: Snapshot, comparison: Comparison
                    ) -> tuple[Optional[SequenceCaveat], Optional[str]]:
    """Agent 3's losses rule on the combined comparison: when losses fell (or stayed the same) from original to final,
    a tap or capacitor change in the comparison gives a losses_decreased caveat naming those changes (raised by code;
    no steps); without one the combined result is inconsistent. Returns (caveat, inconsistency): at most one is set."""
    if final.losses_kw > original.losses_kw:
        return None, None
    changed = [f"{r} tap {tc.baseline} -> {tc.with_charger}" for r, tc in comparison.tap_changes.items()]
    changed += [f"{k} {v}" for k, v in comparison.capacitor_changes.items()]
    if not changed:
        return None, (f"losses fell or stayed the same from the original feeder ({original.losses_kw!r} kW) to the "
                      f"feeder with every station ({final.losses_kw!r} kW) and no regulator tap or capacitor changed, "
                      "so the combined result is inconsistent")
    return SequenceCaveat(code="losses_decreased", source="code", steps=[],
                          detail=(f"Losses fell or stayed the same with every station connected ({original.losses_kw!r} "
                                  f"kW original, {final.losses_kw!r} kW with every station) while controls changed: "
                                  f"{'; '.join(changed)}.")), None


def step_checks(records: list[StepRecord]) -> list[StepCheck]:
    """Each completed step's Agent 4 result, for Agents 5 and 6 (the rules read them)."""
    return [StepCheck(step=r.step, bus=r.bus, outcome=r.agent4_outcome, warnings=list(r.warnings),
                      needs_review=r.needs_review) for r in records]


def sequence_result(run_id: str, run_folder: Path, entries: list[StationEntry], records: list[StepRecord],
                    first: GridResult, last: GridResult, limits: Limits) -> SequenceResult:
    """original = step 1's baseline, final = the last step's with-station result; the comparison is Agent 3's
    comparison code on them, with the request's limits (stage 2: kept in the result, with every step's caveats and
    the combined losses_decreased caveat, if any) (the chosen-bus and building-bus deltas are left empty: the
    two snapshots are at different stations' buses). Each station's bus voltages come from the LN voltage tables of
    step 1's baseline and the last step's with-station run (saved artifacts); a table that can't be read leaves
    them empty, with a note."""
    from agent3.extract import largest_drop

    original, final = first.baseline, last.with_charger
    ln_original = _ln_table(run_folder, first, "baseline.voltages")
    ln_final = _ln_table(run_folder, last, "with_charger.voltages")
    drop = None
    if ln_original is not None and ln_final is not None:
        try:
            drop = largest_drop(ln_original, ln_final)
        except Exception:
            drop = None
    blank = {"charger_bus_v_pu": {}, "building_bus_v_pu": None}
    comp = build_comparison(original.model_copy(update=blank), final.model_copy(update=blank), drop, limits)
    table = [SequenceRow(**row.model_dump(), first_step=first_step(row.element, row.kind, row.label, records)
                         if row.label in CHANGE_LABELS else None) for row in comp.violation_table]
    comparison = SequenceComparison(**{**comp.model_dump(), "violation_table": [r.model_dump() for r in table]})

    stations = []
    for r, entry in zip(records, entries):
        plan = r.connection
        site_o = _bus_v(ln_original, plan.chosen_bus if plan else entry.bus)
        site_f = _bus_v(ln_final, plan.chosen_bus if plan else entry.bus)
        bldg_f = _bus_v(ln_final, plan.building_bus if plan else None)
        if r.step == 1 and site_o is None:
            site_o = first.baseline.charger_bus_v_pu
        if r.step == len(records):
            site_f = site_f or last.with_charger.charger_bus_v_pu
            bldg_f = bldg_f or last.with_charger.building_bus_v_pu
        missing = [n for n, v in (("site bus (original)", site_o), ("site bus (final)", site_f),
                                  ("building bus (final)", bldg_f)) if v is None]
        stations.append(SequenceStation(
            step=r.step, bus=r.bus, connection=plan, power_factor=r.power_factor,
            site_bus_v_pu_original=site_o, site_bus_v_pu_final=site_f,
            building_bus_v_pu_final=bldg_f,
            note=(f"not read ({', '.join(missing)}): the voltage table couldn't be read from the saved artifacts"
                  if missing else None)))
    caveats = sequence_caveats(records)
    losses_caveat, _ = combined_losses(original, final, comparison)   # the inconsistency: checked by the caller
    if losses_caveat is not None:
        caveats.append(losses_caveat)
    return SequenceResult(run_id=run_id, original=original, final=final, comparison=comparison, stations=stations,
                          step_table=[step_row(r) for r in records], limits=limits, caveats=caveats)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data.model_dump_json(indent=2) if hasattr(data, "model_dump_json") else json.dumps(data, indent=2)
    path.write_text(text, encoding="utf-8")
