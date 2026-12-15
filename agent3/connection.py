"""Agent 3 (v0.4.0): the connection plan and the station model. Code only, before any LLM call.

1. `plan_connection`: the connection rule (build plan §3). From the chosen bus's voltage and wires, the
   station type and the feeder's transformers, it either stops the run (a status, stage bus_check, and a
   one-line reason) or returns a ConnectionPlan: the building bus, any new transformer(s) and the loads,
   every value exact.
2. `station_master_text` / `write_station_master`: the station model, a derived master in the `_derived`
   folder next to the request's model file (derived_models.py), holding only a relative Redirect to that
   model, the station's elements, and (for new buses) `MakeBusList` plus `SetkVBase`, so OpenDSS reports
   true per-unit values at them.
   The LLM compiles it for the with-station run; the baseline uses the request's model file, untouched.
3. The integrity checks on it (`master_problems`, `model_hashes`, `count_problems`).

v0.5.0 (several stations in sequence): `plan_connection` takes the earlier stations' plans (`prior_plans`):
their names count as taken, and their transformers are never "existing" ones a later station may use (by their
exact planned names). The station model is a COMBINED model for a list of plans: one Redirect to the original
feeder, then each station's elements in order, then MakeBusList and SetkVBase for all their new buses. One plan
gives exactly the single-station text, so its file name (a hash of the text) is unchanged. A step's baseline is
the combined model of the earlier stations, the same text (so the same file) as the previous step's
with-station model.

Values and their sources (build plan §7). Nothing here is feeder-specific.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence, Union

from agent3.models import ConnectionPlan, GridRequest, PlannedLoad, PlannedTransformer
from derived_models import DerivedFolderError, derived_folder, relative_ref

SQRT3 = math.sqrt(3)
KV_REL_TOL = 1e-9  # kv_base x sqrt(3) is rounded: a bus exactly on a boundary must not flip side

# --- Bus levels (build plan §3.1). Line-to-line kV = kv_base x sqrt(3) ---
# Low voltage: <= the project's 'service' level (AGENT3_SERVICE_MAX_KV_LL, default 1 kV, ANSI C84.1).
# Feeder: above it and up to 33 kV: Con Edison's E-Mobility Interconnection Guide offers service only up to
# 33 kV (its high-tension tier: 4, 13, 27 or 33 kV).
FEEDER_MAX_KV_LL = 33.0
# Level 2 needs 208 or 240 V (NREL/TP-5400-74538, Bennett et al. 2019, §3.1): a three-phase low-voltage bus up to
# 240 V line-to-line is the building bus itself.
LEVEL2_DIRECT_MAX_KV_LL = 0.240
# US DOE 10 CFR 431.192: a low-voltage dry-type transformer has an input of 600 V or less.
DRY_TYPE_MAX_HV_KV_LL = 0.600

# --- Low-side voltages (build plan §4.1) ---
# Business Level 2: 208Y/120 three-phase business service (Con Edison EV Charging Station Installation Guide v1,
# Jan 2022; NREL/TP-5400-74538 Table 5: Level 2 per port single-phase, 208 V on A-B / B-C / C-A).
LEVEL2_KV_LL = 0.208
# DC fast: three-phase input, typically 480Y/277 (AFDC electricity-stations page; ABB Terra 360 UL data sheet).
DC_FAST_KV_LL = 0.48

# --- Standard sizes, kVA (pf 1.0, so kVA = kW; full load = ports x kW per port, simultaneity NOT applied) ---
# Pad-mounted, feeder -> building: Con Edison EO-6229 (Rev 8, 2023) §4.8.6.1, per secondary voltage.
PAD_MOUNT_SIZES_KVA: dict[float, tuple[float, ...]] = {
    LEVEL2_KV_LL: (150, 300, 500, 750, 1000),        # 208/120 V
    DC_FAST_KV_LL: (500, 750, 1000, 1500, 2000, 2500),  # 480/277 V
}
PAD_MOUNT_SIZE_BASIS = "Con Edison EO-6229 (Rev 8, 2023) §4.8.6.1 standard pad-mounted sizes"
# In-building dry-type, low voltage -> 208 V: US DOE 10 CFR 431.196 (three-phase low-voltage dry-type).
DRY_TYPE_SIZES_KVA: tuple[float, ...] = (15, 30, 45, 75, 112.5, 150, 225, 300, 500, 750, 1000)
DRY_TYPE_SIZE_BASIS = "US DOE 10 CFR 431.196 three-phase low-voltage dry-type sizes"

# --- Impedance: 5.75% for every size, entered as XHL with OpenDSS's default resistance (build plan §4.3) ---
# Pad-mounted: the top of every range in Con Edison EO-5015 (Rev 23, 2022) Appendix D (45-75 kVA 2.70-5.75%;
# 150-300 kVA 3.10-5.75%; 500 kVA 4.35-5.75%; 750-2500 kVA 5.75%). Dry-type: within the DOE's normal impedance
# range for every size (10 CFR 431.192, Table 2).
XHL_PCT = 5.75
PAD_MOUNT_IMPEDANCE_BASIS = "Con Edison EO-5015 (Rev 23, 2022) Appendix D, top of every range (5.75%)"
DRY_TYPE_IMPEDANCE_BASIS = "US DOE 10 CFR 431.192 Table 2, within the normal range for dry-type (5.75%)"

# A suitable existing transformer: three-phase, high-voltage winding on the chosen bus, a low-voltage winding at
# 208 V line-to-line, wye (208Y/120). Winding kVs come back from the tool as short text (e.g. '0.208').
EXISTING_LV_KV_LL = LEVEL2_KV_LL
EXISTING_KV_REL_TOL = 1e-3

# Wire pairs for business Level 2 (build plan §5.2): port 1 -> A-B, port 2 -> B-C, port 3 -> C-A, then repeat.
# How an electrician spreads them: the customer must balance load across phases (Con Edison Blue Book §III
# item 7; PG&E Electric Rule 2).
PAIRS: tuple[tuple[str, str, str], ...] = (("A-B", "1.2", "ab"), ("B-C", "2.3", "bc"), ("C-A", "3.1", "ca"))

THREE_PHASE_NODES = {1, 2, 3}


@dataclass
class Stop:
    """The plan can't be built: the run stops in the preflight, $0."""

    status: str
    reason: str
    stage: str = "bus_check"

    def as_tuple(self) -> tuple[str, str, str]:
        return self.status, self.stage, self.reason


def _le(a: float, b: float) -> bool:
    return a <= b * (1 + KV_REL_TOL)


def _close(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol * max(abs(a), abs(b))


def smallest_size(full_load_kva: float, sizes: Iterable[float]) -> Optional[float]:
    """The smallest standard size >= the full load, or None above the largest."""
    fits = [s for s in sorted(sizes) if s >= full_load_kva]
    return fits[0] if fits else None


def pair_ports(ports: int) -> dict[str, int]:
    """Business Level 2: ports per wire pair, by rotation (A-B, B-C, C-A, repeat). Pairs with no port are left out."""
    out: dict[str, int] = {}
    for i in range(ports):
        pair = PAIRS[i % 3][0]
        out[pair] = out.get(pair, 0) + 1
    return out


def _bare(bus: str) -> str:
    """'61s.1.2.3' -> '61s'."""
    return str(bus).split(".")[0]


def _list(text) -> list[str]:
    if isinstance(text, list):
        return [str(x) for x in text]
    t = str(text or "").strip()
    if t.startswith("[") and t.endswith("]"):
        t = t[1:-1]
    return [x.strip() for x in t.replace(",", " ").split() if x.strip()]


def _rows(table: Optional[dict]) -> list[dict]:
    if not table or not isinstance(table, dict) or not table.get("name"):
        return []
    n = len(table["name"])
    return [{k: (v[i] if isinstance(v, list) and i < len(v) else None) for k, v in table.items()} for i in range(n)]


def suitable_transformers(transformers: Optional[dict], bus: str,
                          exclude: Iterable[str] = ()) -> list[tuple[str, str]]:
    """(transformer name, building bus) for each suitable existing transformer on `bus` (build plan §3.1).
    `exclude`: transformer names that are never suitable (v0.5.0: the earlier stations' planned transformers,
    matched by their exact names; OpenDSS reports names in lower case, so the match ignores case)."""
    skip = {str(n).lower() for n in exclude}
    out = []
    for row in _rows(transformers):
        if str(row.get("name")).lower() in skip:
            continue
        try:
            if int(float(row.get("phases"))) != 3:
                continue
            buses = [_bare(b) for b in _list(row.get("buses"))]
            kvs = [float(x) for x in _list(row.get("kvs"))]
            conns = [c.lower() for c in _list(row.get("conns"))]
        except (TypeError, ValueError):
            continue
        if len(buses) < 2 or len(kvs) != len(buses) or buses[0].lower() != bus.lower():
            continue
        for w in range(1, len(buses)):
            if (_close(kvs[w], EXISTING_LV_KV_LL, EXISTING_KV_REL_TOL) and kvs[w] < kvs[0]
                    and w < len(conns) and conns[w] == "wye"):
                out.append((str(row["name"]), buses[w]))
                break
    return out


def _free(name: str, taken: set[str], changed: list[str]) -> str:
    """`name`, or name_2, name_3 ... if it is taken (case-insensitive)."""
    if name.lower() not in taken:
        taken.add(name.lower())
        return name
    k = 2
    while f"{name}_{k}".lower() in taken:
        k += 1
    new = f"{name}_{k}"
    taken.add(new.lower())
    changed.append(f"{name} -> {new}")
    return new


def plan_connection(request: GridRequest, buses: dict, transformers: Optional[dict], load_names: Iterable[str],
                    service_max_kv_ll: float = 1.0,
                    prior_plans: Sequence[ConnectionPlan] = ()) -> Union[ConnectionPlan, Stop]:
    """The connection rule (build plan §3.2-§3.3) for one request. Pure: tables in, a plan or a Stop out.

    `buses` and `transformers` are the payloads of get_buses_records and get_transformers_records (taken right
    after the compile); `load_names` are the model's load names (for name clashes). The chosen bus is known to be
    in the buses table (the preflight checked it). `prior_plans` (v0.5.0): the earlier stations of a sequence;
    their names count as taken, and their transformers are excluded from the existing-transformer rule."""
    names = [str(n) for n in buses["name"]]
    i = [n.lower() for n in names].index(request.bus.lower())
    bus = names[i]
    nodes = {int(n) for n in buses["nodes"][i]}
    three = THREE_PHASE_NODES <= nodes
    try:
        kv_base = float(buses["kv_base"][i])
    except (TypeError, ValueError):
        kv_base = 0.0
    if not math.isfinite(kv_base) or kv_base <= 0:
        return Stop("bus_level_not_supported", f"bus '{request.bus}' has no voltage base in the model "
                                               f"(kv_base {buses['kv_base'][i]!r}), so its voltage level is unknown")
    kv_ll = kv_base * SQRT3
    c = request.charger
    station = c.station_type or "dc_fast"
    ports = c.ports or 1
    kw_per_port = c.kw_per_port if c.kw_per_port is not None else c.kw
    full_load_kva = ports * kw_per_port  # a utility sizes for the peak: simultaneity not applied; pf 1.0 -> kVA = kW

    # --- §3.1: above 33 kV -> reject ---
    if not _le(kv_ll, FEEDER_MAX_KV_LL):
        return Stop("bus_level_not_supported",
                    f"bus '{request.bus}' is at {kv_ll!r} kV line-to-line, above {FEEDER_MAX_KV_LL} kV: pick a "
                    "distribution-level bus; stations aren't connected directly at this voltage")
    level = "low_voltage" if _le(kv_ll, service_max_kv_ll) else "feeder"

    # --- §3.2: DC fast needs a feeder bus ---
    if station == "dc_fast" and level == "low_voltage":
        return Stop("bus_level_not_supported",
                    f"bus '{request.bus}' is a low-voltage bus ({kv_ll!r} kV line-to-line): a DC fast station "
                    "needs a feeder bus (above 1 kV and up to 33 kV), where a new transformer is added")
    if not three:
        return Stop("phase_mismatch", f"bus '{request.bus}' has nodes {sorted(nodes)}; a three-phase site needs 1, 2, 3")

    prior_tx = [t.name for p in prior_plans for t in p.transformers]
    taken_tx = {str(r["name"]).lower() for r in _rows(transformers)} | {n.lower() for n in prior_tx}
    taken_bus = {n.lower() for n in names} | {b.lower() for p in prior_plans for b in p.new_buses}
    taken_load = {str(n).lower() for n in load_names} | {ld.name.lower() for p in prior_plans for ld in p.loads}
    changed: list[str] = []
    prefix = c.name or f"ev_charger_{bus}"
    common = dict(chosen_bus=bus, chosen_bus_kv_ll=kv_ll, chosen_bus_level=level)

    def new_tx(role: str, lv_kv: float, sizes: tuple[float, ...], size_basis: str, imp_basis: str,
               tx_name: str, bus_name: str) -> Union[PlannedTransformer, Stop]:
        kva = smallest_size(full_load_kva, sizes)
        if kva is None:
            kind = "pad-mounted" if role == "feeder_to_building" else "low-voltage dry-type"
            return Stop("station_too_large",
                        f"the station's full load is {full_load_kva!r} kW ({ports} x {kw_per_port!r} kW), above the "
                        f"largest standard {kind} transformer at {lv_kv * 1000:g} V ({max(sizes):g} kVA, "
                        f"{size_basis}): the station is too large for a single transformer")
        return PlannedTransformer(name=_free(tx_name, taken_tx, changed), role=role, hv_bus=bus,
                                  lv_bus=_free(bus_name, taken_bus, changed), kv_hv_ll=kv_ll, kv_lv_ll=lv_kv, kva=kva,
                                  xhl_pct=XHL_PCT, size_basis=size_basis, impedance_basis=imp_basis)

    def loads(building: str, kv: float) -> list[PlannedLoad]:
        if station == "dc_fast":
            return [PlannedLoad(name=_free(prefix, taken_load, changed), bus1=f"{building}.1.2.3", phases=3, kv=kv,
                                kw=c.kw, pf=c.power_factor, ports=ports)]
        out = []
        per_pair = pair_ports(ports)
        for pair, nodes_ab, suffix in PAIRS:
            n = per_pair.get(pair, 0)
            if n:
                out.append(PlannedLoad(name=_free(f"{prefix}_{suffix}", taken_load, changed),
                                       bus1=f"{building}.{nodes_ab}", phases=1, kv=kv,
                                       kw=n * kw_per_port * c.simultaneity, pf=c.power_factor, pair=pair, ports=n))
        return out

    def with_tx(tx: Union[PlannedTransformer, Stop]) -> Union[ConnectionPlan, Stop]:
        if isinstance(tx, Stop):
            return tx
        return ConnectionPlan(**common, action="new_transformer", building_bus=tx.lv_bus,
                              building_bus_kv_ll=tx.kv_lv_ll, transformers=[tx], loads=loads(tx.lv_bus, tx.kv_lv_ll),
                              new_buses={tx.lv_bus: tx.kv_lv_ll}, names_changed=changed)

    if station == "dc_fast":  # feeder bus, all 3 wires: a new pad-mount to a new 480 V building bus
        return with_tx(new_tx("feeder_to_building", DC_FAST_KV_LL, PAD_MOUNT_SIZES_KVA[DC_FAST_KV_LL],
                              PAD_MOUNT_SIZE_BASIS, PAD_MOUNT_IMPEDANCE_BASIS, f"ev_tx_{bus}", f"ev_bldg_{bus}"))

    # --- §3.3: business Level 2 ---
    if level == "low_voltage":
        if _le(kv_ll, LEVEL2_DIRECT_MAX_KV_LL):  # it is the building bus: connect directly
            return ConnectionPlan(**common, action="direct", building_bus=bus, building_bus_kv_ll=kv_ll,
                                  loads=loads(bus, kv_ll), names_changed=changed)
        if not _le(kv_ll, DRY_TYPE_MAX_HV_KV_LL):
            return Stop("bus_level_not_supported",
                        f"bus '{request.bus}' is at {kv_ll!r} kV line-to-line: a step-down to 208 V would need a "
                        f"low-voltage dry-type transformer, whose input is {DRY_TYPE_MAX_HV_KV_LL * 1000:g} V or less "
                        "(US DOE 10 CFR 431.192)")
        return with_tx(new_tx("building_to_208v", LEVEL2_KV_LL, DRY_TYPE_SIZES_KVA, DRY_TYPE_SIZE_BASIS,
                              DRY_TYPE_IMPEDANCE_BASIS, f"ev_tx208_{bus}", f"ev_bldg208_{bus}"))
    found = suitable_transformers(transformers, bus, exclude=prior_tx)
    if len(found) > 1:
        listed = ", ".join(sorted({b for _, b in found}))
        return Stop("multiple_service_transformers",
                    f"Bus {bus} feeds several buildings. Rerun with one of these building buses: {listed}")
    if len(found) == 1:
        tx_name, building = found[0]
        j = [n.lower() for n in names].index(building.lower()) if building.lower() in taken_bus else None
        if j is not None and THREE_PHASE_NODES <= {int(n) for n in buses["nodes"][j]}:
            bkv = float(buses["kv_base"][j]) * SQRT3
            return ConnectionPlan(**common, action="existing_transformer", building_bus=names[j],
                                  building_bus_kv_ll=bkv, existing_transformer=tx_name, loads=loads(names[j], bkv),
                                  names_changed=changed)
    return with_tx(new_tx("feeder_to_building", LEVEL2_KV_LL, PAD_MOUNT_SIZES_KVA[LEVEL2_KV_LL],
                          PAD_MOUNT_SIZE_BASIS, PAD_MOUNT_IMPEDANCE_BASIS, f"ev_tx_{bus}", f"ev_bldg_{bus}"))


# --------------------------------------------------------------------------
# The station model: a derived master
# --------------------------------------------------------------------------

HEADER = "! Generated by ev_site_evaluator (agent3/connection.py): the station model for one study. Don't edit it."


def transformer_line(t: PlannedTransformer) -> str:
    """The winding connection is left at the OpenDSS default (not set); %R likewise."""
    return (f"New Transformer.{t.name} phases={t.phases} windings={t.windings} "
            f"buses=[{t.hv_bus}.1.2.3 {t.lv_bus}.1.2.3] kVs=[{t.kv_hv_ll!r} {t.kv_lv_ll!r}] "
            f"kVAs=[{t.kva!r} {t.kva!r}] XHL={t.xhl_pct!r}")


def load_line(ld: PlannedLoad) -> str:
    return (f"New Load.{ld.name} phases={ld.phases} bus1={ld.bus1} kV={ld.kv!r} kW={ld.kw!r} pf={ld.pf!r} "
            f"model={ld.model} status={ld.status}")


Plans = Union[ConnectionPlan, Sequence[ConnectionPlan]]


def as_plans(plans: Plans) -> list[ConnectionPlan]:
    """One plan or a list of plans (v0.5.0: the stations of a sequence, in order) as a list."""
    return [plans] if isinstance(plans, ConnectionPlan) else list(plans)


def new_buses_of(plans: Plans) -> dict[str, float]:
    """Every new bus of the plans, in order, with its kV line-to-line."""
    out: dict[str, float] = {}
    for p in as_plans(plans):
        out.update(p.new_buses)
    return out


def _master_text(model_ref: str, plans: Plans) -> str:
    """The station model with `model_ref` where the model's path goes (in the comment and the Redirect). For
    several plans (a combined model, v0.5.0): each station's comment line and elements, in order, then one
    MakeBusList and every new bus's SetkVBase. One plan gives exactly the single-station text."""
    plans = as_plans(plans)
    lines = [HEADER, f"! Model: {model_ref}"]
    lines += [f"! Station at bus {p.chosen_bus}: {p.action}, building bus {p.building_bus}." for p in plans]
    lines.append(f'Redirect "{model_ref}"')
    for p in plans:
        lines += [transformer_line(t) for t in p.transformers]
        lines += [load_line(ld) for ld in p.loads]
    new_buses = new_buses_of(plans)
    if new_buses:
        lines.append("MakeBusList")
        lines += [f"SetkVBase bus={b} kVLL={kv!r}" for b, kv in new_buses.items()]
    return "\n".join(lines) + "\n"


def station_master_text(model_file: Union[str, Path], plans: Plans, folder: Union[str, Path]) -> str:
    """Only: comments, one Redirect to the model (relative to `folder`, where the station model goes), the
    stations' elements, and for new buses MakeBusList (OpenDSS adds a new bus to its bus list only then; without
    it SetkVBase does nothing) plus SetkVBase. No machine-specific path."""
    return _master_text(relative_ref(model_file, folder), plans)


def station_master_path(folder: Path, model_file: Union[str, Path], text: str) -> Path:
    """<folder>/<model stem>__station_<first 12 hex of the text's SHA-256>.dss. The text holds only a relative
    Redirect, so the same station on the same model gets the same name on any machine; each feeder has its own
    `_derived` folder, so feeders with the same file name (e.g. Master.dss) never share a file."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return Path(folder) / f"{Path(model_file).stem}__station_{digest}.dss"


class StationModelError(ValueError):
    """The station model can't be written (its `_derived` folder: outside the allowed roots, or not writable)."""


def write_station_master(model_file: Union[str, Path], plans: Plans,
                         allowed_roots: list[str]) -> tuple[Path, str]:
    """Write the station model into the `_derived` folder next to the model (derived_models.py: created if
    missing, inside FLOW_ALLOWED_ROOTS, writable). For a load level, the model is that level's generated master,
    already in a `_derived` folder: the station model goes next to it. `plans`: one plan, or (v0.5.0) the
    stations of a sequence for a combined model. A file whose content is unchanged isn't rewritten. Returns
    (path, text)."""
    try:
        folder = derived_folder(model_file, allowed_roots)
    except DerivedFolderError as e:
        raise StationModelError(str(e)) from e
    text = station_master_text(model_file, plans, folder)
    path = station_master_path(folder, model_file, text)
    try:
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
    except OSError as e:
        raise StationModelError(f"the station model {path.as_posix()} couldn't be written: {e}") from e
    return path, text


# --------------------------------------------------------------------------
# Integrity checks (free, code only)
# --------------------------------------------------------------------------

_ALLOWED = (re.compile(r'(?i)^redirect\s+"[^"]+"$'), re.compile(r"(?i)^new\s+(transformer|load)\.\S+\s"),
            re.compile(r"(?i)^makebuslist$"), re.compile(r"(?i)^setkvbase\s+bus=\S+\s+kvll=\S+$"))


def master_problems(path: Union[str, Path], expected_text: str, plans: Plans,
                    model_file: Union[str, Path], what: str = "the station model") -> list[str]:
    """Check (a): the station model on disk is exactly what code wrote, and holds only a Redirect to the model
    (relative to the station model's folder), the planned elements, MakeBusList and SetkVBase for the planned
    new buses. `plans`: one plan, or (v0.5.0) the stations of a combined model; `what` names the file in the
    messages (e.g. 'the baseline model')."""
    plans = as_plans(plans)
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        return [f"{what} {p.as_posix()} can't be read: {e}"]
    out = []
    if text != expected_text:
        out.append(f"{what} {p.as_posix()} changed since code wrote it")
    body = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("!")]
    bad = [ln for ln in body if not any(rx.match(ln) for rx in _ALLOWED)]
    if bad:
        out.append(f"{what} has lines that aren't a Redirect, a planned element, MakeBusList or "
                   f"SetkVBase: {bad[:3]}")
    redirects = [ln for ln in body if ln.lower().startswith("redirect")]
    want = f'Redirect "{relative_ref(model_file, p.parent)}"'
    if redirects != [want]:
        out.append(f"{what} must Redirect only to the request's model ({want}); it has {redirects}")
    news = sorted(ln.split()[1].lower() for ln in body if ln.lower().startswith("new "))
    planned = sorted(f"transformer.{t.name}".lower() for pl in plans for t in pl.transformers) + \
        sorted(f"load.{ld.name}".lower() for pl in plans for ld in pl.loads)
    if news != sorted(planned):
        out.append(f"{what}'s elements {news} aren't the planned ones {sorted(planned)}")
    new_buses = new_buses_of(plans)
    setkv = sorted(ln.split("=")[1].split()[0].lower() for ln in body if ln.lower().startswith("setkvbase"))
    if setkv != sorted(b.lower() for b in new_buses):
        out.append(f"{what} sets kV bases for {setkv}, but the new buses are {sorted(new_buses)}")
    return out


def model_hashes(files: Iterable[Union[str, Path]]) -> dict[str, str]:
    """Check (b)'s fingerprint: SHA-256 of each file (the request's model file and the files it redirects to)."""
    out = {}
    for f in files:
        p = Path(f)
        try:
            out[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
        except OSError:
            out[str(p)] = "unreadable"
    return out


def expected_counts(plans: Plans) -> dict[str, int]:
    """What compiling the station model adds to the model summary's counts (check c). Several plans: the sum."""
    plans = as_plans(plans)
    n_tx = sum(len(p.transformers) for p in plans)
    n_loads = sum(len(p.loads) for p in plans)
    n_bus = len(new_buses_of(plans))
    return {"transformer": n_tx, "load": n_loads, "ckt elements": n_tx + n_loads, "buses": n_bus, "nodes": 3 * n_bus}


@dataclass
class StationModel:
    """What the runner hands the pointer checks and the extraction: the plan, the station model's text as code
    wrote it, and the fingerprint of the request's model files taken in the preflight (check b).

    v0.5.0 (a step of a sequence): `prior_plans` are the earlier stations, already in the baseline;
    `baseline_model` / `baseline_text` the combined model of those stations as code wrote it (None: the baseline
    is the request's model file); `original_summary` the original feeder's model summary, read in the preflight
    (check c compares both models' counts with it)."""

    plan: ConnectionPlan
    master_text: str = ""
    model_file: str = ""
    hashes: Optional[dict[str, str]] = None   # None: not taken (offline tests); check (b) is then skipped
    prior_plans: list[ConnectionPlan] = field(default_factory=list)
    baseline_model: Optional[str] = None
    baseline_text: str = ""
    original_summary: Optional[dict] = None

    @property
    def master_path(self) -> Optional[str]:
        return self.plan.station_master

    @property
    def all_plans(self) -> list[ConnectionPlan]:
        """Every station in the with-station model: the earlier ones, then this one."""
        return [*self.prior_plans, self.plan]

    @property
    def baseline_file(self) -> str:
        """The file the baseline is solved on: the combined model of the earlier stations, else the model file."""
        return self.baseline_model or self.model_file


def count_problems(feeder_summary: dict, station_summary: dict, plans: Plans,
                   what: str = "with the station") -> list[str]:
    """Check (c): every count in the model summary equals the original's plus exactly the stations' elements.
    `feeder_summary`: the original feeder's; `plans`: the stations the other model holds (v0.5.0: one plan, or
    every station of a combined model); `what` names that model in the messages."""
    add = expected_counts(plans)
    out = []
    for key, value in feeder_summary.items():
        if isinstance(value, bool) or not isinstance(value, int):
            continue  # lengths, ratings and kW ranges aren't counts
        got = station_summary.get(key)
        want = value + add.get(key, 0)
        if got != want:
            out.append(f"model summary '{key}': {got} {what}, expected {want} ({value} + {add.get(key, 0)})")
    return out
