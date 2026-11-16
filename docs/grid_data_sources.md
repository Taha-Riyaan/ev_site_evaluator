> **Copy for Claude Code.** Source of truth: the claude.ai project doc `claude/Grid_Data_Sources_NYC_and_Synthetic.md` (copied 2026-11-08). Do not edit this copy; ask the user to update the original, then refresh this file.

# REFERENCE — Grid data sources research (NYC, synthetic)
 
2026-11-01 research · consolidated 2026-11-15 · Taha Riyaan (with John Lopes)
 
> **📚 REFERENCE DOCUMENT: research record, not the current plan.**
> - This records the data-source research done on 2026-11-01, when the original brief named **New York City as a starting point**. It is kept so the same research isn't repeated when the question comes up again.
> - **It is not the project's goal or current direction.** The pipeline currently evaluates one site on **test feeders** (IEEE 123-bus). The open data-source question is a test feeder **with real line ratings** (supervisor's request, 2026-11-09).
> - System-wide decisions: `claude/EV_Siting_Design_Decisions.md` (protected). Current status: `claude/Project_Overview_and_Status.md`.
> - Merged from: `claude/Grid_Data_Sources_NYC_and_Synthetic.md` (all of it) and the detailed §4 of the design doc (moved here 2026-11-15, with permission).
 
---
 
## 1. Bottom line
- **No utility publishes a solvable distribution model** (topology, impedances, ratings) of its real grid. What utilities publish is GIS and capacity data (hosting-capacity and EV load-capacity maps).
- **NYC is served by Con Edison.** Con Ed publishes **capacity data, not a network model**.
- **Transmission models** (NYISO / FERC 715 power-flow cases) are restricted as critical energy infrastructure information (**CEII**): access requires an NDA and an approved request.
- **So a test or synthetic OpenDSS feeder is needed for the power-flow check.** The real Con Ed capacity data could still serve as a screening layer or cross-check (a possibility, never decided).
## 2. Con Edison public ArcGIS REST services (verified live 2026-11-01; anonymous, no key)
 
Base: `https://services.arcgis.com/ciPnsNFi1JLWVjva/arcgis/rest/services` (maxRecordCount 2000, so paginate).
 
| Service | What it is | Key fields |
|---|---|---|
| `CECONY_EVM_Feeders_Prod/0` | "Summer Load Capacity for 3PH Feeders": polylines, 82,809 segments | SUBSTATION, FEEDER_ID, VOLTAGE_KV, TOTAL_XFMR_CAPACITY (MW), SUBST_PEAK, EV_HEADROOM (summer MW), ELEC_HEADROOM (winter MW), UPDATED_DATE (sample: 2026-03-30) |
| `CECONY_EVM_Prod/0` | 460 V transformers, summer capacity (points) | Transformer, MSPlate_1, Voltage, CapacityRange |
| `CECONY_NetworkLCSD_Prod/0` | 89 network polygons (Manhattan, Bronx, Brooklyn, Westchester…) | NETWORK, BOROUGH, CapacityRange (MW, as of 2026-09-17), LoadCurve URL (8760-hour forecast) |
| `CECONY_NwkSuppliedArea_Prod` | Network-supplied area polygon (geometry only) | — |
| `CECONY_33Kv_Prod/0` | 33 kV feeders (polylines) | not inspected |
| `CECONY_NodalHCV_Prod` | PV hosting capacity, 3-phase segments | FEEDER_ID, LOCAL_MIN/MAX… |
| also | `CE_NwkHcv_MSPlateHCV_Prod`, `CE_NwkHcv_StructureHCV_Prod`, `CECONY_EV_Storage_Prod`, `CECONY_EVM_Winter_Prod`, `IEDR_CECONY`; Orange & Rockland equivalents incl. `ORU_Charger_Siting_Prod` | not inspected |
 
**Caveats on the Con Ed data:**
- indicative only; no substitute for an interconnection review
- no impedances and no topology
- underground network feeder routes are not shown
- about 87% of Con Ed load is on underground meshed low-voltage networks, not radial feeders
**Other capacity sources:**
- **NY IEDR** (iedr.nyserda.ny.gov): hosting and EV load capacity from all NY utilities, with downloads.
- **DOE "U.S. Atlas of Hosting Capacity Maps"**: lists maps for other states.
## 3. Synthetic and test feeders (OpenDSS unless noted)
 
| Feeder / dataset | Notes |
|---|---|
| **IEEE 342-node LV Network Test System** | Urban meshed secondary network (13.2 kV primaries, 120/208 V grid network, 277/480 V spot networks). Closest structural match to Manhattan. Believed to ship with the OpenDSS IEEE test cases as `LVTestCaseNorthAmerican` (confirm) |
| **NREL SMART-DS** | Full-scale synthetic feeders on real building footprints: SF Bay Area, Austin, Greensboro, Santa Fe (no NYC). OpenDSS / CYME / GeoJSON, CC-BY 4.0, on OEDI S3 (`--no-sign-request`) |
| **Texas A&M** | Synthetic combined transmission and distribution for Texas / Travis County (distribution in OpenDSS) |
| **EPRI test circuits** | J1, K1, M1, Ckt5, Ckt7, Ckt24 (real-derived, radial) |
| **IEEE 13 / 34 / 37 / 123 / 8500** | Radial. The 13-bus and 123-bus have been used; both leave line ratings out (OpenDSS defaults every line to 400 A) |
| **PNNL taxonomy feeders** | 24 feeders, GridLAB-D; explicitly not urban-core |
| **SimBench** | Germany, pandapower, ODbL; LV to EHV with year-long profiles |
| **NY transmission (public, not actual)** | Cornell **NYgrid**; UW-Madison **PERFORM** NY cases (Texas A&M repo). HIFLD Open shut down Aug 2025 (archive on DataLumos). OSM / OpenInfraMap for line geography |
 
**Not yet checked:** which of these include real line ratings. That is the current question (§1 header).
 
## 4. How the Con Ed data could have been used (proposal from 2026-11-01, never decided)
1. Map a site to its Con Ed feeder or network polygon and read EV_HEADROOM / CapacityRange (a real NYC constraint).
2. Run the detailed voltage and thermal check on a stand-in OpenDSS model (IEEE 342 for network areas; SMART-DS or IEEE 123 / 8500 for radial areas), scaled to the real headroom.