"""Offline tests for voltage levels (ANSI C84.1 system-voltage classes): classification, routing to
voltage_not_assessed, per-level worst-N and counts, V7/V8 on both lists, old JSON, the kV settings,
and the status=fixed charger read-back check.

    python -m pytest agent3/testing/test_levels.py -q

Classification and comparison tests are pure. The routing and view tests replay RECORDED PowerMCP
outputs (local test data, see test_wrapper.py), with the buses table edited so some buses of the IEEE
123-bus feeder get other kV levels. No server, no LLM.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent3.compare import build_comparison
from agent3.extract import bus_kv_base_map, classify_level, node_level
from agent3.models import (
    DEFAULT_PRIMARY_MAX_KV_LL, DEFAULT_SERVICE_MAX_KV_LL, WORST_N_PER_LABEL, Comparison, GridFacts, GridResult,
    Limits, Snapshot, ViolationRow, VoltageViolation,
)
from agent3.settings import load_settings
from agent3.testing.test_runner import _snap, _sub
from agent3.testing.test_wrapper import STATION, WITH, Recording, raw, replay_run, tool_messages
from fixtures import GRID_DIR

SQRT3 = math.sqrt(3)
LIM = Limits()


def ln(kv_ll: float) -> float:
    """kv_base (line-to-neutral) of a bus with this line-to-line kV."""
    return kv_ll / SQRT3


# ---------------------------------------------------------------- classification


@pytest.mark.parametrize("kv_ll,level", [
    (0.208, "service"), (0.48, "service"), (1.0, "service"), (1.0001, "primary"),
    (12.47, "primary"), (69.0, "primary"), (99.99, "primary"), (100.0, "not_assessed"), (115.0, "not_assessed"),
    (4.16, "primary"),   # the IEEE 123-bus feeder
])
def test_classify_level_boundaries(kv_ll, level):
    assert classify_level(ln(kv_ll)) == level


def test_the_boundaries_survive_the_sqrt3_round_trip():
    """kv_base x sqrt(3) is rounded: a bus exactly on a boundary kV must not flip level."""
    for kv_ll, level in ((1.0, "service"), (100.0, "not_assessed")):
        for kv_base in (ln(kv_ll), math.nextafter(ln(kv_ll), 0), math.nextafter(ln(kv_ll), 1e9)):
            assert classify_level(kv_base) == level, kv_base


@pytest.mark.parametrize("kv_base", [0, 0.0, None, -2.4, float("nan"), float("inf")])
def test_classify_level_unknown(kv_base):
    assert classify_level(kv_base) == "unknown"


def test_classify_level_uses_the_given_boundaries():
    assert classify_level(ln(5.0), service_max_kv_ll=6.0, primary_max_kv_ll=20.0) == "service"
    assert classify_level(ln(25.0), service_max_kv_ll=6.0, primary_max_kv_ll=20.0) == "not_assessed"
    assert classify_level(ln(12.47), service_max_kv_ll=6.0, primary_max_kv_ll=20.0) == "primary"


def test_node_level_reads_the_bus_from_the_node_and_missing_buses_are_unknown():
    kv = bus_kv_base_map({"name": ["Bus1", "b2", "b3"], "kv_base": [ln(0.208), 0, "n/a"]})
    assert kv == {"bus1": pytest.approx(ln(0.208)), "b2": 0.0, "b3": None}
    assert node_level("BUS1.2", kv) == "service"          # case-insensitive
    assert node_level("b2.1", kv) == node_level("b3.1", kv) == node_level("nope.1", kv) == "unknown"


def test_defaults_match_ansi_classes():
    assert (DEFAULT_SERVICE_MAX_KV_LL, DEFAULT_PRIMARY_MAX_KV_LL) == (1.0, 100.0)


# ---------------------------------------------------------------- settings


def test_kv_boundary_settings(monkeypatch):
    for name in ("AGENT3_SERVICE_MAX_KV_LL", "AGENT3_PRIMARY_MAX_KV_LL"):
        monkeypatch.delenv(name, raising=False)
    s = load_settings()
    assert (s.service_max_kv_ll, s.primary_max_kv_ll) == (1.0, 100.0)
    monkeypatch.setenv("AGENT3_SERVICE_MAX_KV_LL", "0.6")
    monkeypatch.setenv("AGENT3_PRIMARY_MAX_KV_LL", "150")
    s = load_settings()
    assert (s.service_max_kv_ll, s.primary_max_kv_ll) == (0.6, 150.0)
    monkeypatch.setenv("AGENT3_PRIMARY_MAX_KV_LL", "0.5")   # below the service boundary
    with pytest.raises(ValidationError, match="AGENT3_SERVICE_MAX_KV_LL"):
        load_settings()


# ---------------------------------------------------------------- comparison: not-assessed, per-level worst-N, counts


def vv(node, kind, value, level="primary"):
    return {"node": node, "kind": kind, "value_pu": value, "level": level}


def snap(*, voltage=(), not_assessed=(), **over) -> Snapshot:
    return Snapshot.model_validate(_snap(voltage_violations=list(voltage), voltage_not_assessed=list(not_assessed),
                                         thermal_violations=[], **over))


def test_not_assessed_nodes_stay_out_of_the_comparison():
    na = [vv("hv.1", "overvoltage", 1.2, "not_assessed")]
    comp = build_comparison(snap(not_assessed=na), snap(not_assessed=na), None, LIM)
    assert comp.violation_counts == {} and comp.violation_counts_by_level == {} and comp.violation_table == []
    c = snap(voltage=[vv("7.1", "overvoltage", 1.06)], not_assessed=na)
    comp = build_comparison(snap(not_assessed=na), c, None, LIM)
    assert comp.violation_counts == {"new": {"overvoltage": 1}}
    assert [r.element for r in comp.violation_table] == ["7.1"]


def test_worst_n_is_per_label_kind_and_level():
    service = [vv(f"s{i}.1", "overvoltage", 1.2 + i / 1000, "service") for i in range(12)]     # far worse
    primary = [vv(f"p{i}.1", "overvoltage", 1.06 + i / 1000, "primary") for i in range(12)]
    comp = build_comparison(snap(), snap(voltage=service + primary), None, LIM)
    assert comp.violation_counts == {"new": {"overvoltage": 24}}
    assert comp.violation_counts_by_level == {"service": {"new": {"overvoltage": 12}},
                                              "primary": {"new": {"overvoltage": 12}}}
    rows = comp.violation_table
    assert len(rows) == 2 * WORST_N_PER_LABEL
    for level, prefix in (("service", "s"), ("primary", "p")):
        mine = [r for r in rows if r.level == level]
        assert len(mine) == WORST_N_PER_LABEL and all(r.element.startswith(prefix) for r in mine)
        values = [r.with_charger_value for r in mine]
        assert values == sorted(values, reverse=True)           # worst first
        assert min(values) == pytest.approx((1.2 if prefix == "s" else 1.06) + 2 / 1000)   # the 2 mildest dropped
    assert all(r.level is None for r in build_comparison(
        snap(), Snapshot.model_validate(_snap(voltage_violations=[], thermal_violations=[
            {"element": "line.x", "loading_pct": 120.0}])), None, LIM).violation_table)


def test_counts_by_level_split_by_label_kind_and_level():
    b = snap(voltage=[vv("a.1", "undervoltage", 0.94, "service"), vv("b.1", "overvoltage", 1.06, "primary"),
                      vv("c.1", "overvoltage", 1.06, "unknown")])
    c = snap(voltage=[vv("a.1", "undervoltage", 0.92, "service"), vv("b.1", "overvoltage", 1.0601, "primary"),
                      vv("d.1", "undervoltage", 0.9, "primary")])
    comp = build_comparison(b, c, None, LIM)
    assert comp.violation_counts_by_level == {
        "service": {"made_worse": {"undervoltage": 1}},
        "primary": {"unchanged": {"overvoltage": 1}, "new": {"undervoltage": 1}},
        "unknown": {"resolved": {"overvoltage": 1}},
    }
    assert comp.violation_counts == {"new": {"undervoltage": 1}, "made_worse": {"undervoltage": 1},
                                     "unchanged": {"overvoltage": 1}, "resolved": {"overvoltage": 1}}
    assert {(r.element, r.level) for r in comp.violation_table} == {
        ("a.1", "service"), ("b.1", "primary"), ("c.1", "unknown"), ("d.1", "primary")}


def test_the_comparison_validator_checks_the_level_counts_and_rows():
    comp = build_comparison(snap(), snap(voltage=[vv("a.1", "overvoltage", 1.06), vv("b.1", "overvoltage", 1.07)]),
                            None, LIM)
    data = comp.model_dump()
    Comparison.model_validate(data)
    bad = json.loads(json.dumps(data))
    bad["violation_counts_by_level"]["primary"]["new"]["overvoltage"] = 3
    with pytest.raises(ValidationError, match="adds up to 3"):
        Comparison.model_validate(bad)
    bad = json.loads(json.dumps(data))
    bad["violation_table"].pop()
    with pytest.raises(ValidationError, match="only 1 rows listed"):
        Comparison.model_validate(bad)
    bad = json.loads(json.dumps(data))
    bad["violation_table"][0]["level"] = None
    with pytest.raises(ValidationError, match="every voltage row needs a level"):
        Comparison.model_validate(bad)


def test_a_node_whose_level_differs_between_the_snapshots_is_an_error():
    with pytest.raises(ValueError, match="level 'service' in the baseline but 'primary'"):
        build_comparison(snap(voltage=[vv("a.1", "overvoltage", 1.06, "service")]),
                         snap(voltage=[vv("a.1", "overvoltage", 1.06, "primary")]), None, LIM)


# ---------------------------------------------------------------- V7 and V8 apply to both lists


def _facts(**snapshot_over) -> dict:
    d = _sub()
    d["with_charger"] = {**d["with_charger"], **snapshot_over}
    return d


def _validate(d):
    return GridFacts.model_validate(d, context={"limits": LIM})


def test_v7_counts_a_node_across_both_lists():
    with pytest.raises(ValidationError, match="V7"):
        _validate(_facts(voltage_violations=[vv("9.1", "overvoltage", 1.2)],
                         voltage_not_assessed=[vv("9.1", "overvoltage", 1.2, "not_assessed")]))
    with pytest.raises(ValidationError, match="V7"):
        _validate(_facts(voltage_not_assessed=[vv("9.1", "overvoltage", 1.2, "not_assessed")] * 2))


def test_v8_checks_the_not_assessed_list_too():
    with pytest.raises(ValidationError, match="V8.*9.1 overvoltage 1.05 is not above"):
        _validate(_facts(voltage_not_assessed=[vv("9.1", "overvoltage", 1.05, "not_assessed")]))
    _validate(_facts(voltage_not_assessed=[vv("9.1", "overvoltage", 1.0501, "not_assessed")]))


# ---------------------------------------------------------------- old results still load


def test_old_grid_result_json_without_levels_still_loads():
    path = GRID_DIR / "ok_2400.json"
    d = json.loads(path.read_text(encoding="utf-8"))
    for snap_name in ("baseline", "with_charger"):
        d[snap_name].pop("voltage_not_assessed", None)
        for v in d[snap_name]["voltage_violations"]:
            v.pop("level", None)
    d["comparison"].pop("violation_counts_by_level", None)
    for row in d["comparison"]["violation_table"]:
        row.pop("level", None)
    gr = GridResult.model_validate(d)
    assert gr.comparison.violation_counts_by_level == {}
    assert gr.with_charger.voltage_violations and all(v.level == "primary" for v in gr.with_charger.voltage_violations)
    assert gr.with_charger.voltage_not_assessed == []
    assert all(r.level is None for r in gr.comparison.violation_table)
    assert GridResult.model_validate_json(gr.model_dump_json()) == gr


def test_voltage_violation_level_defaults_to_primary():
    assert VoltageViolation(node="1.1", kind="overvoltage", value_pu=1.06).level == "primary"
    assert ViolationRow(element="1.1", kind="overvoltage", baseline_value=None, with_charger_value=1.06,
                        label="new").level is None


# ---------------------------------------------------------------- routing and caveat on recorded outputs


def edited_buses(kv_ll_by_bus: dict, call: int = 3) -> str:
    """A recorded buses table of the 2,400 kW dump (the feeder's, call 3, or the station model's) with these buses
    set to this line-to-line kV (0 = kv_base 0)."""
    data = json.loads(raw("dc2400", call))
    p = data["payload"]
    names = [str(n).lower() for n in p["name"]]
    for bus, kv in kv_ll_by_bus.items():
        p["kv_base"][names.index(bus)] = 0 if kv == 0 else ln(kv)
    return json.dumps(data)


# The with-station overvoltages of the 3 MW case before v0.4.0 (record §5): 150r.1-3, 149.1-3, 83.2, 1.2, 2.2.
# v0.4.0's 2,400 kW case has none (its only violation is the new building bus's undervoltage), so these tests
# inject that table into its with-station voltage-violation reading. The tool lists whole buses; the other node
# values of 83, 1 and 2 are within the limits.
OVER = {"150r": (1.056, 1.0562, 1.0551), "149": (1.0558, 1.056, 1.0549), "83": (1.04, 1.051, 1.04),
        "1": (1.04, 1.0505, 1.04), "2": (1.04, 1.0505, 1.04)}


def injected_violations() -> str:
    data = json.loads(raw("dc2400", WITH["vv"]))
    data["payload"]["records"]["overvoltage"] = {"index": list(OVER), **{
        f"node{k + 1}": [vals[k] for vals in OVER.values()] for k in range(3)}}
    return json.dumps(data)


def levels_override(kv_ll_by_bus: dict) -> dict:
    """Both buses tables (the feeder's and the station model's, which code merges) edited the same way, and the
    injected with-station violations."""
    return {("get_buses_records", "unsolved"): edited_buses(kv_ll_by_bus),
            ("get_buses_records", "added"): edited_buses(kv_ll_by_bus, STATION["buses"]),
            ("get_violation_voltage_ln_nodes_records", "with"): injected_violations()}


def test_levels_route_violations_on_recorded_outputs():
    """With the injected overvoltages: make 150r a 115 kV bus (not assessed), 149 a bus with no kV (unknown) and
    83 a 0.208 kV bus (service). The new building bus's undervoltage stays at the service level."""
    run, _ = replay_run("dc2400", override=levels_override({"150r": 115.0, "149": 0, "83": 0.208}))
    r = run.result
    assert r.status == "ok", r.reason
    c = r.with_charger
    assert sorted(v.node for v in c.voltage_not_assessed) == ["150r.1", "150r.2", "150r.3"]
    assert {v.level for v in c.voltage_not_assessed} == {"not_assessed"}
    levels = {v.node: v.level for v in c.voltage_violations}
    assert levels == {"149.1": "unknown", "149.2": "unknown", "149.3": "unknown", "83.2": "service",
                      "1.2": "primary", "2.2": "primary", "ev_bldg_60.1": "service"}
    assert r.baseline.voltage_violations == [] and r.baseline.voltage_not_assessed == []
    assert r.comparison.violation_counts_by_level == {
        "service": {"new": {"overvoltage": 1, "undervoltage": 1}}, "primary": {"new": {"overvoltage": 2}},
        "unknown": {"new": {"overvoltage": 3}}}
    assert r.comparison.violation_counts["new"]["overvoltage"] == 6      # the not-assessed 3 are not counted
    assert not any(row.element.startswith("150r") for row in r.comparison.violation_table)
    other = [cv for cv in r.caveats if cv.code == "other" and "level is unknown" in cv.detail]
    assert len(other) == 1 and other[0].source == "code"
    assert "3 voltage violation node value(s)" in other[0].detail and "3 in the with charger snapshot" in other[0].detail
    assert GridResult.model_validate_json(r.model_dump_json()) == r


def test_no_unknown_caveat_when_every_level_is_known():
    run, _ = replay_run("dc2400", override=levels_override({"150r": 115.0}))
    assert run.result.status == "ok"
    assert not [cv for cv in run.result.caveats if "level is unknown" in cv.detail]
    assert len(run.result.with_charger.voltage_not_assessed) == 3


def test_feeder_nodes_are_primary_and_the_building_bus_is_service():
    """Unedited 2,400 kW run: the 123-bus feeder's nodes are primary (4.16 kV); the new 480 V building bus, whose kV
    base the station model sets, is service."""
    run, _ = replay_run("dc2400", override={("get_violation_voltage_ln_nodes_records", "with"): injected_violations()})
    r = run.result
    assert r.status == "ok"
    assert r.with_charger.voltage_not_assessed == []
    assert {v.node: v.level for v in r.with_charger.voltage_violations if v.node.startswith("ev_bldg")} == \
        {"ev_bldg_60.1": "service"}
    assert {v.level for v in r.with_charger.voltage_violations if not v.node.startswith("ev_bldg")} == {"primary"}
    assert r.comparison.violation_counts_by_level == {"service": {"new": {"undervoltage": 1}},
                                                      "primary": {"new": {"overvoltage": 9}}}
    plain, _ = replay_run("dc2400")
    assert plain.result.comparison.violation_counts_by_level == {"service": {"new": {"undervoltage": 1}}}


def test_the_voltage_view_shows_counts_and_worst_per_kind_and_level():
    llm = Recording()
    replay_run("dc2400", llm=llm, override=levels_override({"150r": 115.0, "149": 0, "83": 0.208}))
    texts = [t for t in tool_messages(llm).values() if "Study limits" in t and "Overvoltage: 6 node values" in t]
    assert len(texts) == 1
    text = texts[0]
    assert "Overvoltage: 6 node values above 1.05 (service 1, primary 2, unknown 3)." in text
    for level in ("service", "primary", "unknown"):
        assert f"  Overvoltage, {level}: worst 10: " in text
    assert "Not assessed (>= 100.0 kV line-to-line, outside a distribution study): 3 node values." in text
    assert "Undervoltage: 1 node values below 0.95 (service 1)." in text
    assert "150r" not in text                                       # not listed anywhere: only counted


def test_the_baseline_view_has_a_not_assessed_line_even_when_empty():
    llm = Recording()
    replay_run("dc2400", llm=llm)
    texts = [t for t in tool_messages(llm).values() if "Study limits" in t]
    assert len(texts) == 2 and all("Not assessed (>= 100.0 kV line-to-line, outside a distribution study): 0 node values." in t
                                   for t in texts)
