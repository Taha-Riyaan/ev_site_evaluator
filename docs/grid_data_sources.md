> **Copy for Claude Code.** Source of truth: the claude.ai project doc `claude/Grid_Data_Sources_NYC_and_Synthetic.md` (copied 2026-11-08). Do not edit this copy; ask the user to update the original, then refresh this file.

# Grid data sources: NYC (Con Edison), other cities, synthetic stand-ins

2026-11-01 · @Taha · research note for Weeks 5-7 (data sources)

## Bottom line
- No utility publishes a solvable distribution model (topology + impedances + ratings) of its real grid. What utilities *do* publish is GIS + capacity data (hosting capacity / EV load capacity maps).
- NYC = Con Edison. Con Ed publishes **capacity data, not a network model**. Transmission models (NYISO/FERC 715 power-flow cases) are CEII: NDA + approved request only.
- So the realistic architecture is: **real Con Ed capacity data as a screening layer + a synthetic/test OpenDSS model for the power-flow check.**

## Con Edison public ArcGIS REST (verified live 2026-11-01, anonymous, no key)
Base: `https://services.arcgis.com/ciPnsNFi1JLWVjva/arcgis/rest/services`  (maxRecordCount 2000 → paginate)

| Service | What it is | Key fields |
|---|---|---|
| `CECONY_EVM_Feeders_Prod/0` | "Summer Load Capacity for 3PH Feeders" — polylines, 82,809 segments | SUBSTATION, FEEDER_ID, VOLTAGE_KV, TOTAL_XFMR_CAPACITY (MW), SUBST_PEAK, EV_HEADROOM (summer MW), ELEC_HEADROOM (winter MW), UPDATED_DATE (sample: 2026-03-30) |
| `CECONY_EVM_Prod/0` | 460 V transformers, summer capacity (points) | Transformer, MSPlate_1, Voltage, CapacityRange |
| `CECONY_NetworkLCSD_Prod/0` | 89 network polygons (Manhattan, Bronx, Brooklyn, Westchester…) | NETWORK, BOROUGH, CapacityRange (MW, as of 2026-09-17), LoadCurve URL (8760 forecast) |
| `CECONY_NwkSuppliedArea_Prod` | network-supplied area polygon (geometry only) | — |
| `CECONY_33Kv_Prod/0` | 33 kV feeders (polylines) | not inspected |
| `CECONY_NodalHCV_Prod` | PV hosting capacity, 3-phase segments | FEEDER_ID, LOCAL_MIN/MAX… |
| also | `CE_NwkHcv_MSPlateHCV_Prod`, `CE_NwkHcv_StructureHCV_Prod`, `CECONY_EV_Storage_Prod`, `CECONY_EVM_Winter_Prod`, `IEDR_CECONY`; O&R equivalents incl. `ORU_Charger_Siting_Prod` | not inspected |

Caveats: indicative only, not a substitute for interconnection review; no impedances/topology; network (underground) feeder routes are not displayed. ~87% of Con Ed load is on underground low-voltage networks (meshed), not radial feeders.

Also: NY IEDR (iedr.nyserda.ny.gov) consolidates all NY utilities' hosting/EV load capacity with downloads; DOE "U.S. Atlas of Hosting Capacity Maps" lists maps for other states.

## Synthetic / test stand-ins (OpenDSS unless noted)
- **IEEE 342-node LV Network Test System** — urban meshed secondary network (13.2 kV primaries, 120/208 V grid network, 277/480 V spot networks). Closest structural analogue to Manhattan. Ships with OpenDSS IEEE test cases (believed to be the `LVTestCaseNorthAmerican` folder — confirm).
- **NREL SMART-DS** — full-scale synthetic feeders on real building footprints: SF Bay Area, Austin, Greensboro, Santa Fe. OpenDSS/CYME/GeoJSON, CC-BY 4.0, OEDI S3 (`--no-sign-request`). No NYC.
- **Texas A&M** — synthetic combined T&D for Texas / Travis County (distribution in OpenDSS).
- **EPRI test circuits** — J1, K1, M1, Ckt5, Ckt7, Ckt24 (real-derived, radial).
- **IEEE 13/34/37/123/8500** — radial; already in use.
- **PNNL taxonomy feeders** (24, GridLAB-D) — explicitly non-urban-core radial.
- **SimBench** (Germany, pandapower, ODbL) — LV→EHV with year-long profiles.
- NY transmission (public, not actual): Cornell **NYgrid**; UW-Madison **PERFORM** NY cases (Texas A&M repo). HIFLD Open shut down Aug 2025 — archive on DataLumos. OSM/OpenInfraMap for line geography.

## Suggested use in the pipeline (proposal, not decided)
1. Map candidate sites → Con Ed feeder/network polygon → read EV_HEADROOM / CapacityRange (real NYC constraint).
2. Run detailed voltage/thermal check on a stand-in OpenDSS model (IEEE 342 for network areas; SMART-DS or IEEE 123/8500 for radial areas), scaled to the real headroom.
