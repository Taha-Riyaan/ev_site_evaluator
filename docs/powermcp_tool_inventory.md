> **Copy for Claude Code (excerpt).** Source of truth: the claude.ai project doc `claude/PowerMCP_Tool_Inventory.md` (copied 2026-11-08). This copy keeps the summary, the full **OpenDSS** section (the server this project uses), the non-tool features and the project notes. The other 15 servers' tool tables are only in the original. Do not edit this copy; ask the user to update the original, then refresh this file.

# PowerMCP — Complete Tool Inventory

Source: `git clone` of [Power-Agent/PowerMCP](https://github.com/Power-Agent/PowerMCP) (shallow, main), 2026-10-15. Tool names were extracted programmatically from the source (every function registered via `@mcp.tool` / `mcp.tool()(fn)`), not from the README. The PowerIO server isn’t in the clone; it ships in the `powerio` 0.11.2 PyPI package, and I read its source there.

**285 MCP tools across 16 servers.** PowerMCP exposes *tools* (raw software operations). It has no skills of its own. The “when to use which tool / what to verify / mitigation playbooks” layer is the separate **PowerSkills** repo.

## Summary

| Server | Software | Tools | Install / requirement |
|---|---|---|---|
| pandapower | pandapower | 10 | Open-source (core install) |
| PyPSA | PyPSA | 17 | Open-source (core install) |
| PowerIO | PowerIO | 10 | Open-source (core install) |
| OpenDSS | OpenDSS | 55 | Open-source extra `opendss` |
| ANDES | ANDES | 6 | Open-source extra `andes` |
| Egret | Egret | 5 | Open-source extra |
| surge | surge | 44 | Open-source extra |
| GenX | GenX | 7 | Open-source extra (needs GenX.jl checkout + SLURM) |
| HOPE | HOPE | 20 | Open-source extra (needs Julia + HOPE repo) |
| LTSpice | LTSpice | 7 | Open-source extra (needs LTspice installed) |
| PLEXOSDB | PLEXOS DB | 2 | Extra (r2x) |
| PowerWorld | PowerWorld Simulator | 14 | Commercial (Windows, licensed, via `esa`/COM) |
| PSSE | PSS/E | 7 | Commercial (local install) |
| PSLF | PSLF | 12 | Commercial (local install) |
| PowerFactory | DIgSILENT PowerFactory | 43 | Commercial (local install) |
| PSCAD | PSCAD | 26 | Commercial (Windows, `mhi-pscad`) |

## OpenDSS — 55 tools

*Open-source extra `opendss`.* Distribution feeder compile / solve / query. Most relevant to the EV-siting grid check.

**Load, edit & clear the model** — Compile a master `.dss`, add/edit/disable elements, inspect one element’s properties.

- `compile_opendss_file`
- `clear_all_opendss_memory`
- `add_element`
- `edit_element`
- `add_line_in_vsource`
- `disable_elements_by_type`
- `is_element_in_model`
- `get_element_data`

**Solve** — Snapshot power flow. Edits clear the snapshot, so re-solve after any change.

- `solve_snapshot`

**Model inventory (needs compiled circuit)** — Element-class records (buses, lines, transformers, loads, DER, regulators, meters, etc.) and enabled/disabled sets.

- `get_model_summary_records`
- `get_buses_records`
- `get_lines_records`
- `get_transformers_records`
- `get_loads_records`
- `get_generators_records`
- `get_pvsystems_records`
- `get_storage_records`
- `get_vsources_records`
- `get_regcontrols_records`
- `get_meters_records`
- `get_monitors_records`
- `get_pc_elements_records`
- `get_pd_elements_records`
- `get_segments_records`
- `get_enabled_pc_elements_records`
- `get_enabled_pd_elements_records`
- `get_enabled_segments_records`
- `get_disabled_pc_elements_records`
- `get_disabled_pd_elements_records`
- `get_disabled_segments_records`

**Voltage results (needs solution)** — Nodal and element voltage magnitudes / angles. “Smart” picks LN vs LL from the feeding transformer connection.

- `get_voltage_mag_ln_nodes_records`
- `get_voltage_mag_ll_nodes_records`
- `get_voltage_mag_smart_nodes_records`
- `get_voltage_ang_ln_nodes_records`
- `get_voltage_ang_ll_nodes_records`
- `get_voltage_ang_smart_nodes_records`
- `get_voltages_element_mag_records`
- `get_voltages_element_ang_records`

**Current, power & loss results (needs solution)** — Currents vs ratings, loading %, P/Q flows, losses, feeder summary.

- `get_currents_element_mag_records`
- `get_currents_element_ang_records`
- `get_currents_element_norm_amps_records`
- `get_currents_element_emerg_amps_records`
- `get_current_loading_percent_records`
- `get_powers_p_records`
- `get_powers_q_records`
- `get_losses_p_records`
- `get_losses_q_records`
- `get_all_losses_records`
- `get_results_summary_records`

**Violation checks (needs solution)** — Over/under-voltage nodes and over-loaded elements, no hand-rolled 0.95–1.05 pu comparison needed.

- `get_violation_voltage_nodes_records`
- `get_violation_voltage_ln_nodes_records`
- `get_violation_voltage_ll_nodes_records`
- `get_violation_currents_elements_records`

**Plots** — Voltage-vs-distance profile and one-line circuit map (Plotly).

- `get_voltage_profile_plotly_figure`
- `get_opendss_circuit_map_plotly_figure`

## Non-tool features of PowerMCP

- **`powermcp` CLI:** `install` (interactive wizard that writes Claude Desktop / Claude Code / Codex CLI config), `run <tool>` (stdio server), `list`, `doctor` (dependency and path check), `config show` / `config set <tool>.<key> <path>`.
- **PowerIO IR bridge:** `parse` once, then hand `powerio_ir` to the pandapower, PyPSA, ANDES and Egret adapters (`load_network_from_json`, `import_case_from_json`, `load_model_from_json`). `emit` writes a target format. OpenDSS output is a directory bundle that `compile_opendss_file` accepts.
- **Typed what-if `edits` on the PowerIO adapters (12 ops):** `set_load_active_power`, `set_load_reactive_power`, `set_generator_active_power`, `set_generator_reactive_power`, `set_generator_voltage_magnitude`, `set_generator_in_service`, `set_branch_in_service`, `set_transformer_tap_ratio`, `set_transformer_phase_shift`, `set_switch_closed`, `set_branch_thermal_rating`, `set_bus_load_active_power`.
- **Path sandboxing:** `POWERIO_MCP_ALLOWED_ROOTS` restricts file access; solver artifacts go under `POWERMCP_HOME`.

## Relevance notes for the Honours project

- **Grid-feasibility check:** the OpenDSS tools compose it end to end: `compile_opendss_file` → `add_element` (candidate EV load) → `solve_snapshot` → `get_violation_voltage_nodes_records` + `get_violation_currents_elements_records`.
- **PowerSkills drift:** the `opendss` skill’s tool ladder names functions that don’t exist here (`compile_and_solve`, `get_bus_voltages`, …). The names above are the real ones.
- **Bigger than the earlier snapshot:** the handoff doc says “nine solvers beyond OpenDSS”. The current repo has 16 servers (including PowerIO, PowerFactory, PSCAD, PLEXOSDB, GenX, HOPE and surge), so that demo line needs updating.
