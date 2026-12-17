"""Offline tests for the connection plan and the station model (v0.4.0; v0.4.1 its control states and check (a),
agent3/connection.py). Pure: synthetic
buses and transformers tables, no server, no LLM.

    python -m pytest agent3/testing/test_connection.py -q

Covers every row of build plan §3.2 (DC fast) and §3.3 (business Level 2), each stop and its message, the 33 kV
limit, transformer sizing for both types (exact sizes, rounding up, above the largest), the wire-pair rotation and
per-pair kW (1 to 6 ports, simultaneity 1.0 and below), name clashes, and the station model's text and checks
(v0.4.1: the control-state lines; check (a) on a missing, extra, wrong or out-of-order line).
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from agent3.connection import (
    DRY_TYPE_SIZES_KVA, PAD_MOUNT_SIZES_KVA, BaselineControls, Stop, count_problems, expected_counts, master_problems,
    model_hashes, pair_ports, plan_connection, smallest_size, state_lines, station_folder, station_master_text,
    write_station_master,
)
from agent3.models import ChargerSpec, ConnectionPlan, GridRequest

SQRT3 = math.sqrt(3)


def ln(kv_ll: float) -> float:
    return kv_ll / SQRT3


# A synthetic feeder: a 4.16 kV three-phase bus, a 4.16 kV two-wire bus, a 480 V three-phase bus, a 208 V
# three-phase bus, a 120/240 V home secondary (not three-phase), a 33 kV bus, a 34.5 kV bus, a 0.9 kV bus and
# a bus with no voltage base.
BUSES = {
    "name": ["f1", "f2", "lv480", "lv208", "sec1", "hv33", "hv345", "lv900", "nokv", "bldg_a", "bldg_b", "bldg_c"],
    "nodes": [[1, 2, 3], [1, 3], [1, 2, 3], [1, 2, 3], [1, 2], [1, 2, 3], [1, 2, 3], [1, 2, 3], [1, 2, 3],
              [1, 2, 3], [1, 2, 3], [1, 2, 3]],
    "kv_base": [ln(4.16), ln(4.16), ln(0.48), ln(0.208), 0.12, ln(33.0), ln(34.5), ln(0.9), 0,
                ln(0.208), ln(0.208), ln(0.208)],
}


def tx_table(*rows) -> dict:
    """get_transformers_records-shaped table from (name, phases, buses, kvs, conns) rows."""
    cols = {"name": [], "phases": [], "buses": [], "kvs": [], "conns": []}
    for name, phases, buses, kvs, conns in rows:
        cols["name"].append(name)
        cols["phases"].append(str(phases))
        cols["buses"].append("[" + ", ".join(buses) + ", ]")
        cols["kvs"].append("[" + ", ".join(str(k) for k in kvs) + ", ]")
        cols["conns"].append("[" + ", ".join(conns) + ", ]")
    return cols


NO_TX = tx_table(("reg1", 3, ["f1", "f1r"], [4.16, 4.16], ["wye", "wye"]))   # a regulator: never "suitable"
ONE_TX = tx_table(("t_a", 3, ["f1.1.2.3", "bldg_a.1.2.3"], [4.16, 0.208], ["delta", "wye"]))
TWO_TX = tx_table(("t_a", 3, ["f1", "bldg_a"], [4.16, 0.208], ["delta", "wye"]),
                  ("t_b", 3, ["f1", "bldg_b"], [4.16, 0.208], ["delta", "wye"]))


def req(bus: str, station: str = "dc_fast", ports: int = 4, kw_per_port: float = 150.0, simultaneity: float = 1.0,
        name=None) -> GridRequest:
    return GridRequest(model_file="m.dss", bus=bus, charger=ChargerSpec(
        kw=ports * kw_per_port * simultaneity, station_type=station, ports=ports, kw_per_port=kw_per_port,
        simultaneity=simultaneity, name=name))


def plan(request: GridRequest, tx: dict = NO_TX, loads=()):
    return plan_connection(request, BUSES, tx, loads)


def stop(outcome) -> tuple[str, str]:
    assert isinstance(outcome, Stop), outcome
    return outcome.status, outcome.stage


# ---------------------------------------------------------------- §3.2 DC fast


def test_dc_fast_on_a_feeder_bus_gets_a_new_480_v_transformer():
    p = plan(req("f1"))
    assert isinstance(p, ConnectionPlan)
    assert (p.chosen_bus, p.chosen_bus_level, p.action, p.building_bus) == ("f1", "feeder", "new_transformer",
                                                                           "ev_bldg_f1")
    [t] = p.transformers
    assert (t.name, t.role, t.hv_bus, t.lv_bus, t.kv_lv_ll, t.kva, t.xhl_pct) == (
        "ev_tx_f1", "feeder_to_building", "f1", "ev_bldg_f1", 0.48, 750, 5.75)
    assert t.kv_hv_ll == ln(4.16) * SQRT3 and t.connection == "OpenDSS default"
    assert "EO-6229" in t.size_basis and "EO-5015" in t.impedance_basis
    [ld] = p.loads
    assert (ld.name, ld.bus1, ld.phases, ld.kv, ld.kw, ld.pf, ld.model, ld.status, ld.pair, ld.ports) == (
        "ev_charger_f1", "ev_bldg_f1.1.2.3", 3, 0.48, 600.0, 1.0, 1, "fixed", None, 4)
    assert p.new_buses == {"ev_bldg_f1": 0.48}


def test_dc_fast_on_a_feeder_bus_without_three_wires_is_a_phase_mismatch():
    assert stop(plan(req("f2"))) == ("phase_mismatch", "bus_check")
    assert "has nodes [1, 3]; a three-phase site needs 1, 2, 3" in plan(req("f2")).reason


@pytest.mark.parametrize("bus", ["lv480", "lv208", "sec1", "lv900"])
def test_dc_fast_on_a_low_voltage_bus_is_rejected(bus):
    out = plan(req(bus))
    assert stop(out) == ("bus_level_not_supported", "bus_check")
    assert "a DC fast station needs a feeder bus" in out.reason


def test_dc_fast_ignores_an_existing_transformer():
    p = plan(req("f1"), ONE_TX)
    assert p.action == "new_transformer" and p.transformers[0].kv_lv_ll == 0.48


# ---------------------------------------------------------------- §3.1 the 33 kV limit


@pytest.mark.parametrize("station", ["dc_fast", "level2_commercial"])
def test_33_kv_is_a_feeder_bus_and_above_is_rejected(station):
    assert isinstance(plan(req("hv33", station, ports=2, kw_per_port=7 if station != "dc_fast" else 150)),
                      ConnectionPlan)
    out = plan(req("hv345", station, ports=2, kw_per_port=7))
    assert stop(out) == ("bus_level_not_supported", "bus_check")
    assert "above 33.0 kV: pick a distribution-level bus; stations aren't connected directly at this voltage" in \
        out.reason


def test_a_bus_without_a_voltage_base_is_rejected():
    out = plan(req("nokv"))
    assert stop(out) == ("bus_level_not_supported", "bus_check") and "no voltage base" in out.reason


# ---------------------------------------------------------------- §3.3 business Level 2


def L2(bus, ports=5, kw=7.0, sim=1.0, **kw_args):
    return req(bus, "level2_commercial", ports, kw, sim, **kw_args)


def test_level2_low_voltage_up_to_240_v_with_three_wires_connects_directly():
    p = plan(L2("lv208"))
    assert (p.chosen_bus_level, p.action, p.building_bus, p.transformers, p.new_buses) == (
        "low_voltage", "direct", "lv208", [], {})
    assert {ld.bus1 for ld in p.loads} == {"lv208.1.2", "lv208.2.3", "lv208.3.1"}
    assert all(ld.kv == p.chosen_bus_kv_ll and ld.phases == 1 for ld in p.loads)


def test_level2_home_secondary_is_a_phase_mismatch():
    """The 8500's 120/240 V secondaries: kv_base 0.12 (0.208 kV by the sqrt(3) rule), two wires."""
    assert stop(plan(L2("sec1"))) == ("phase_mismatch", "bus_check")


def test_level2_low_voltage_above_240_v_gets_a_dry_type_step_down():
    p = plan(L2("lv480"))
    assert (p.chosen_bus_level, p.action, p.building_bus) == ("low_voltage", "new_transformer", "ev_bldg208_lv480")
    [t] = p.transformers
    assert (t.role, t.hv_bus, t.kv_lv_ll, t.kva, t.xhl_pct) == ("building_to_208v", "lv480", 0.208, 45, 5.75)
    assert "10 CFR 431.196" in t.size_basis and "10 CFR 431.192" in t.impedance_basis
    assert p.new_buses == {"ev_bldg208_lv480": 0.208}


def test_level2_low_voltage_above_600_v_is_rejected():
    out = plan(L2("lv900"))
    assert stop(out) == ("bus_level_not_supported", "bus_check") and "600 V or less" in out.reason


def test_level2_low_voltage_above_240_v_without_three_wires_is_a_phase_mismatch():
    buses = {k: list(v) for k, v in BUSES.items()}
    buses["nodes"][buses["name"].index("lv480")] = [1, 2]
    out = plan_connection(L2("lv480"), buses, NO_TX, [])
    assert stop(out) == ("phase_mismatch", "bus_check")


def test_level2_feeder_bus_without_three_wires_is_a_phase_mismatch():
    assert stop(plan(L2("f2"))) == ("phase_mismatch", "bus_check")


def test_level2_feeder_bus_with_one_suitable_transformer_uses_its_building_bus():
    p = plan(L2("f1"), ONE_TX)
    assert (p.action, p.existing_transformer, p.building_bus, p.transformers, p.new_buses) == (
        "existing_transformer", "t_a", "bldg_a", [], {})
    assert p.building_bus_kv_ll == pytest.approx(0.208) and {ld.bus1.split(".")[0] for ld in p.loads} == {"bldg_a"}


def test_level2_feeder_bus_with_several_suitable_transformers_stops():
    out = plan(L2("f1"), TWO_TX)
    assert stop(out) == ("multiple_service_transformers", "bus_check")
    assert out.reason == "Bus f1 feeds several buildings. Rerun with one of these building buses: bldg_a, bldg_b"


def test_level2_feeder_bus_with_no_suitable_transformer_gets_a_new_208_v_one():
    p = plan(L2("f1"))
    [t] = p.transformers
    assert (p.action, t.role, t.kv_lv_ll, t.kva, p.building_bus) == ("new_transformer", "feeder_to_building", 0.208,
                                                                     150, "ev_bldg_f1")


@pytest.mark.parametrize("row,why", [
    (("t_x", 1, ["f1", "bldg_a"], [4.16, 0.208], ["wye", "wye"]), "single-phase"),
    (("t_x", 3, ["f1", "bldg_a"], [4.16, 0.48], ["wye", "wye"]), "480 V low side"),
    (("t_x", 3, ["f1", "bldg_a"], [4.16, 0.208], ["wye", "delta"]), "delta low side"),
    (("t_x", 3, ["other", "bldg_a"], [4.16, 0.208], ["wye", "wye"]), "high side on another bus"),
    (("t_x", 3, ["bldg_a", "f1"], [0.208, 4.16], ["wye", "wye"]), "the chosen bus on its low side"),
])
def test_unsuitable_existing_transformers_are_ignored(row, why):
    p = plan(L2("f1"), tx_table(row))
    assert p.action == "new_transformer", why


# ---------------------------------------------------------------- sizing (§4.1, §4.2)


@pytest.mark.parametrize("load,sizes,want", [
    (500, PAD_MOUNT_SIZES_KVA[0.48], 500), (501, PAD_MOUNT_SIZES_KVA[0.48], 750), (2500, PAD_MOUNT_SIZES_KVA[0.48], 2500),
    (2501, PAD_MOUNT_SIZES_KVA[0.48], None), (1, PAD_MOUNT_SIZES_KVA[0.48], 500),
    (150, PAD_MOUNT_SIZES_KVA[0.208], 150), (151, PAD_MOUNT_SIZES_KVA[0.208], 300), (1000, PAD_MOUNT_SIZES_KVA[0.208], 1000),
    (1001, PAD_MOUNT_SIZES_KVA[0.208], None),
    (15, DRY_TYPE_SIZES_KVA, 15), (100, DRY_TYPE_SIZES_KVA, 112.5), (112.6, DRY_TYPE_SIZES_KVA, 150),
    (1000, DRY_TYPE_SIZES_KVA, 1000), (1000.1, DRY_TYPE_SIZES_KVA, None),
])
def test_smallest_standard_size(load, sizes, want):
    assert smallest_size(load, sizes) == want


def test_the_standard_sizes_are_the_sourced_lists():
    assert PAD_MOUNT_SIZES_KVA == {0.208: (150, 300, 500, 750, 1000), 0.48: (500, 750, 1000, 1500, 2000, 2500)}
    assert DRY_TYPE_SIZES_KVA == (15, 30, 45, 75, 112.5, 150, 225, 300, 500, 750, 1000)


def test_sizing_uses_the_full_load_not_simultaneity():
    """A utility sizes for the peak: 6 x 100 kW at simultaneity 0.5 is a 300 kW load but a 600 kW (750 kVA) unit."""
    p = plan(req("f1", ports=6, kw_per_port=100, simultaneity=0.5))
    assert p.transformers[0].kva == 750 and p.loads[0].kw == 300.0


@pytest.mark.parametrize("request_, largest", [
    (req("f1", ports=17, kw_per_port=150), "480 V (2500 kVA"),                         # 2,550 kW DC fast
    (req("f1", "level2_commercial", ports=61, kw_per_port=16.64), "208 V (1000 kVA"),  # 1,015 kW Level 2
    (req("lv480", "level2_commercial", ports=61, kw_per_port=16.64), "208 V (1000 kVA"),  # dry-type
])
def test_above_the_largest_size_stops(request_, largest):
    out = plan(request_)
    assert stop(out) == ("station_too_large", "bus_check")
    assert largest in out.reason and "too large for a single transformer" in out.reason


# ---------------------------------------------------------------- wire pairs (§5.2)


@pytest.mark.parametrize("ports,want", [
    (1, {"A-B": 1}), (2, {"A-B": 1, "B-C": 1}), (3, {"A-B": 1, "B-C": 1, "C-A": 1}),
    (4, {"A-B": 2, "B-C": 1, "C-A": 1}), (5, {"A-B": 2, "B-C": 2, "C-A": 1}), (6, {"A-B": 2, "B-C": 2, "C-A": 2}),
])
def test_pair_rotation(ports, want):
    assert pair_ports(ports) == want


@pytest.mark.parametrize("ports", [1, 2, 3, 4, 5, 6])
@pytest.mark.parametrize("sim", [1.0, 0.6])
def test_per_pair_kw(ports, sim):
    p = plan(L2("f1", ports=ports, kw=7.0, sim=sim))
    got = {ld.pair: (ld.ports, ld.kw, ld.bus1) for ld in p.loads}
    nodes = {"A-B": "1.2", "B-C": "2.3", "C-A": "3.1"}
    assert got == {pair: (n, n * 7.0 * sim, f"ev_bldg_f1.{nodes[pair]}") for pair, n in pair_ports(ports).items()}
    assert sum(ld.kw for ld in p.loads) == pytest.approx(ports * 7.0 * sim)
    assert all((ld.phases, ld.kv, ld.status, ld.model) == (1, 0.208, "fixed", 1) for ld in p.loads)


def test_the_worked_example_5_ports_of_7_kw():
    """Build plan §5.2: A-B 14 kW, B-C 14 kW, C-A 7 kW; per wire A 10.5, B 14, C 10.5 kW."""
    p = plan(L2("f1", ports=5, kw=7.0))
    by_pair = {ld.pair: ld.kw for ld in p.loads}
    assert by_pair == {"A-B": 14.0, "B-C": 14.0, "C-A": 7.0}
    per_wire = {w: sum(kw / 2 for pair, kw in by_pair.items() if w in pair.split("-")) for w in "ABC"}
    assert per_wire == {"A": 10.5, "B": 14.0, "C": 10.5}


# ---------------------------------------------------------------- names


def test_names_that_are_taken_get_a_suffix():
    buses = {k: list(v) for k, v in BUSES.items()}
    buses["name"].append("EV_BLDG_F1")   # case-insensitive
    buses["nodes"].append([1, 2, 3])
    buses["kv_base"].append(ln(0.48))
    tx = tx_table(("ev_tx_f1", 3, ["x", "y"], [4.16, 4.16], ["wye", "wye"]))
    p = plan_connection(req("f1"), buses, tx, ["ev_charger_f1", "ev_charger_f1_2"])
    assert (p.transformers[0].name, p.building_bus, p.loads[0].name) == ("ev_tx_f1_2", "ev_bldg_f1_2", "ev_charger_f1_3")
    assert p.names_changed == ["ev_tx_f1 -> ev_tx_f1_2", "ev_bldg_f1 -> ev_bldg_f1_2", "ev_charger_f1 -> ev_charger_f1_3"]


def test_the_request_name_is_the_load_prefix():
    p = plan(L2("f1", ports=2, name="hub"))
    assert [ld.name for ld in p.loads] == ["hub_ab", "hub_bc"]


def test_an_old_request_without_a_station_type_is_one_dc_fast_port():
    old = GridRequest(model_file="m.dss", bus="f1", charger=ChargerSpec(kw=600))
    p = plan(old)
    assert p.loads[0].kw == 600 and p.loads[0].ports == 1 and p.transformers[0].kva == 750


# ---------------------------------------------------------------- the station model and its checks

# The baseline's control states code copies into the station model (v0.4.1): two regulators (one moving its
# winding 2, one its winding 1) and two capacitors (one with two steps).
CONTROLS = BaselineControls(regulators=(("reg1", 2, 1.0375), ("reg2", 1, 0.99375)),
                            capacitors=(("c1", (1,)), ("c2", (1, 0))))
REGS = {"reg1": 2, "reg2": 1}          # the feeder's regulators -> tap winding (get_regcontrols_records)
CAPS = ["c1", "c2"]                    # the feeder's capacitors (get_pd_elements_records)
BASE_TAPS = {"reg1": 1.0375, "reg2": 0.99375}       # the submitted baseline's regulator_taps
BASE_CAPS = {"c1": [1], "c2": [1, 0]}               # ... and capacitor_states
STATE_LINES = ["Transformer.reg1.wdg=2 Tap=1.0375", "Transformer.reg2.wdg=1 Tap=0.99375",
               "Capacitor.c1.states=[1]", "Capacitor.c2.states=[1 0]"]


def test_station_master_text(tmp_path):
    p = plan(L2("f1", ports=5))
    text = station_master_text(tmp_path / "m.dss", p, tmp_path / "_derived", CONTROLS)
    body = [ln_ for ln_ in text.splitlines() if not ln_.startswith("!")]
    assert body == [
        'Redirect "../m.dss"',
        *STATE_LINES,
        f"New Transformer.ev_tx_f1 phases=3 windings=2 buses=[f1.1.2.3 ev_bldg_f1.1.2.3] "
        f"kVs=[{ln(4.16) * SQRT3!r} 0.208] kVAs=[150.0 150.0] XHL=5.75",
        "New Load.ev_charger_f1_ab phases=1 bus1=ev_bldg_f1.1.2 kV=0.208 kW=14.0 pf=1.0 model=1 status=fixed",
        "New Load.ev_charger_f1_bc phases=1 bus1=ev_bldg_f1.2.3 kV=0.208 kW=14.0 pf=1.0 model=1 status=fixed",
        "New Load.ev_charger_f1_ca phases=1 bus1=ev_bldg_f1.3.1 kV=0.208 kW=7.0 pf=1.0 model=1 status=fixed",
        "MakeBusList",
        "SetkVBase bus=ev_bldg_f1 kVLL=0.208",
    ]
    assert not any("conn" in line.lower() for line in body)   # the winding connection is the OpenDSS default
    assert str(tmp_path) not in text                            # no machine-specific path anywhere


def test_state_lines_write_values_that_read_back_exactly():
    """Python repr: a tap reads back to the same float; a feeder with no regulators or capacitors gets no lines."""
    odd = BaselineControls(regulators=(("r", 2, 1.0 + 1 / 3),), capacitors=())
    assert float(state_lines(odd)[0].split("Tap=")[1]) == 1.0 + 1 / 3
    assert state_lines(BaselineControls()) == []


def test_a_direct_connection_has_no_new_bus_lines(tmp_path):
    text = station_master_text(tmp_path / "m.dss", plan(L2("lv208")), tmp_path / "_derived", CONTROLS)
    assert "MakeBusList" not in text and "SetkVBase" not in text and "New Transformer" not in text


def _setup(tmp_path):
    """An allowed root (tmp_path) holding a feeder folder with its master; generated files go in <feeder>/_derived."""
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    model = model_dir / "m.dss"
    model.write_text("Clear\n", encoding="utf-8")
    return model, model_dir / "_derived"


def _written(tmp_path):
    model, _ = _setup(tmp_path)
    p = plan(req("f1"))
    path, text = write_station_master(model, p, station_folder(model, [str(tmp_path)]), CONTROLS)
    return model, p, path, text


def _check_a(path, text, p, model, taps=BASE_TAPS, caps=BASE_CAPS, regs=REGS, cap_names=CAPS):
    return master_problems(path, text, p, model, regs, cap_names, taps, caps)


def test_write_station_master_and_check_a(tmp_path):
    model, p, path, text = _written(tmp_path)
    assert path.parent == (model.parent / "_derived").resolve() and path.name.startswith("m__station_")
    assert path.read_text() == text and 'Redirect "../m.dss"' in text
    assert write_station_master(model, p, path.parent, CONTROLS) == (path, text)   # same station, same file
    assert _check_a(path, text, p, model) == []
    path.write_text(text + "New Line.extra bus1=a bus2=b\n", encoding="utf-8")
    problems = _check_a(path, text, p, model)
    assert any("changed since code wrote it" in m for m in problems)
    assert any("aren't a Redirect, a control state, a planned element, MakeBusList or SetkVBase" in m
               for m in problems)


def _edited(path, text, old, new):
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize("old,new,msg", [
    ("Transformer.reg2.wdg=1 Tap=0.99375\n", "", "regulator lines"),                       # a missing state line
    ("Capacitor.c2.states=[1 0]\n", "", "capacitor lines"),
    ("Capacitor.c1.states=[1]\n", "Capacitor.c1.states=[1]\nCapacitor.c1.states=[1]\n", "capacitor lines"),  # extra
    ("Tap=1.0375", "Tap=1.04375", "to tap 1.04375, but the submitted baseline has 1.0375"),  # a wrong value
    ("states=[1 0]", "states=[1 1]", "to states [1, 1], but the submitted baseline has [1, 0]"),
    ("reg1.wdg=2", "reg1.wdg=1", "regulator lines"),                                     # the wrong winding
    ("Transformer.reg2.", "Transformer.reg9.", "regulator lines"),                       # not in the feeder
    ("Capacitor.c2.", "Capacitor.c9.", "capacitor lines"),
])
def test_check_a_rejects_a_changed_state_line(tmp_path, old, new, msg):
    model, p, path, text = _written(tmp_path)
    _edited(path, text, old, new)
    problems = _check_a(path, text, p, model)
    assert any("changed since code wrote it" in m for m in problems)
    assert any(msg in m for m in problems), problems


def test_check_a_rejects_a_value_that_differs_from_the_submitted_baseline(tmp_path):
    """The file is exactly what code wrote, but the baseline the LLM submitted (e.g. re-solved after the tool call)
    has other values."""
    model, p, path, text = _written(tmp_path)
    problems = _check_a(path, text, p, model, taps={**BASE_TAPS, "REG2": 1.0}, caps={**BASE_CAPS, "c1": [0]})
    assert problems == ["the station model sets reg2 to tap 0.99375, but the submitted baseline has 1.0",
                        "the station model sets c1 to states [1], but the submitted baseline has [0]"]


def test_check_a_rejects_a_feeder_that_has_other_regulators_or_capacitors(tmp_path):
    model, p, path, text = _written(tmp_path)
    problems = _check_a(path, text, p, model, regs={**REGS, "reg3": 2}, cap_names=["c1"])
    assert any("aren't one per regulator of the feeder" in m and "('reg3', 2)" in m for m in problems)
    assert any("aren't one per capacitor of the feeder ['c1']" in m for m in problems)


@pytest.mark.parametrize("swap", ["state_after_element", "redirect_after_state", "setkv_before_element"])
def test_check_a_rejects_the_wrong_order(tmp_path, swap):
    model, p, path, text = _written(tmp_path)
    lines = text.splitlines()
    i = {k: next(n for n, line in enumerate(lines) if line.startswith(k))
         for k in ("Redirect", "Capacitor.c2", "New Transformer", "New Load", "SetkVBase", "Transformer.reg1")}
    a, b = {"state_after_element": ("Capacitor.c2", "New Load"), "redirect_after_state": ("Redirect", "Transformer.reg1"),
            "setkv_before_element": ("SetkVBase", "New Transformer")}[swap]
    lines[i[a]], lines[i[b]] = lines[i[b]], lines[i[a]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert any("out of order" in m for m in _check_a(path, text, p, model))


def test_the_station_model_is_the_same_on_any_machine_and_separate_per_feeder(tmp_path):
    """Relative Redirect: the same station on the same feeder and baseline gives the same text and name wherever
    the feeder is. Each feeder has its own _derived folder: two feeders both called Master.dss never share a file."""
    p = plan(req("f1"))
    a_dir, b_dir = tmp_path / "machine_a" / "feeder", tmp_path / "machine_b" / "x" / "feeder"
    for d in (a_dir, b_dir):
        d.mkdir(parents=True)
        (d / "Master.dss").write_text("Clear\n", encoding="utf-8")

    def write(model_dir, the_plan, controls=CONTROLS):
        model = model_dir / "Master.dss"
        return write_station_master(model, the_plan, station_folder(model, [str(tmp_path)]), controls)

    (pa, ta), (pb, tb) = write(a_dir, p), write(b_dir, p)
    assert ta == tb and pa.name == pb.name                   # identical on both "machines"
    assert pa.parent == a_dir / "_derived" and pb.parent == b_dir / "_derived" and pa != pb
    assert write(a_dir, plan(req("f1", ports=5)))[0].name != pa.name      # a different station: a different file
    assert write(a_dir, p, BaselineControls())[0].name != pa.name           # another baseline: a different file


@pytest.mark.parametrize("problem,roots,msg", [
    ("no_roots", [], "FLOW_ALLOWED_ROOTS isn't set"),
    ("outside", ["elsewhere"], "outside FLOW_ALLOWED_ROOTS"),
    ("not_writable", ["."], "can't be written"),
])
def test_station_folder_setup_problems(tmp_path, problem, roots, msg):
    from agent3.connection import StationModelError
    model, derived = _setup(tmp_path)
    if problem == "not_writable":
        derived.write_text("a file where the folder should be", encoding="utf-8")
    with pytest.raises(StationModelError, match=msg):
        station_folder(model, [str((tmp_path / r).resolve()) for r in roots])


def test_a_load_level_master_gets_its_station_model_beside_it(tmp_path):
    """At a load level Agent 3's model is <feeder>/_derived/<stem>__loadmult_<x>.dss: the station model goes in the
    same _derived folder (not _derived/_derived) and reaches the level's master by its bare name (found by the
    free load-levels run, 2026-12-06)."""
    model, derived = _setup(tmp_path)
    derived.mkdir()
    level = derived / "m__loadmult_0.70.dss"
    level.write_text('Redirect "../m.dss"\nSet loadmult=0.7\n', encoding="utf-8")
    folder = station_folder(level, [str(tmp_path)])
    path, text = write_station_master(level, plan(req("f1")), folder, CONTROLS)
    assert path.parent == derived.resolve() and path.name.startswith("m__loadmult_0.70__station_")
    assert 'Redirect "m__loadmult_0.70.dss"' in text
    assert _check_a(path, text, plan(req("f1")), level) == []


def test_check_b_model_hashes(tmp_path):
    model, _ = _setup(tmp_path)
    before = model_hashes([model])
    assert model_hashes([model]) == before
    model.write_text("Clear\nNew Load.x\n", encoding="utf-8")
    assert model_hashes([model]) != before
    assert model_hashes([tmp_path / "gone.dss"]) == {str(tmp_path / "gone.dss"): "unreadable"}


def test_check_c_counts():
    p = plan(L2("f1", ports=5))
    assert expected_counts(p) == {"transformer": 1, "load": 3, "ckt elements": 4, "buses": 1, "nodes": 3}
    feeder = {"buses": 132, "nodes": 278, "ckt elements": 237, "transformer": 8, "load": 91, "line": 126,
              "line length": 38.983, "load max kw": 210.0}
    ok = {**feeder, "buses": 133, "nodes": 281, "ckt elements": 241, "transformer": 9, "load": 94, "load max kw": 14.0}
    assert count_problems(feeder, ok, p) == []
    assert count_problems(feeder, {**ok, "line": 127}, p) == ["model summary 'line': 127 with the station, expected 126 "
                                                               "(126 + 0)"]
    assert count_problems(feeder, {**ok, "buses": 132}, p)   # the new bus missing (e.g. no MakeBusList)
