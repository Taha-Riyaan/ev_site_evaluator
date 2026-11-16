# REFERENCE — PowerMCP tool inventory (2026-10-15)
 
> **📚 REFERENCE DOCUMENT: the full list of PowerMCP tools, for lookup only.**
> - **The project uses only the OpenDSS server** (55 tools). The other 15 servers are listed in case another solver is ever considered.
> - The tools Agent 3 actually uses, and their verified behaviour, are in `claude/Agent3_Grid_Agent_Record.md` (§7). Tool names were re-checked there against commit `20a9178` (2026-10-30).
> - PowerMCP adds servers often; re-check the source before relying on counts.
> - Archived as reference 2026-11-15 (was `claude/PowerMCP_Tool_Inventory.md`). Text below unchanged.
 
---
 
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
 
## pandapower — 10 tools
 
*Open-source (core install).* AC power flow, contingency analysis, network audit. Base install.
 
| Tool | What it does |
|---|---|
| `audit_network` | Run a deterministic structural audit on the current network |
| `create_empty_network` | Create an empty pandapower network |
| `export_network_to_format` | Export the current network to a power system case format via powerio |
| `get_network_info` | Get information about the current network |
| `load_network` | Load a pandapower network from a JSON file |
| `load_network_from_any` | Load a network from any powerio readable case file |
| `load_network_from_json` | Load PowerIO model JSON or one selected ``.pio.json`` module state |
| `run_contingency_analysis` | Run contingency analysis on the current network |
| `run_power_flow` | Run power flow analysis on the current network |
| `validate_operating_point` | Validate the current converged operating point against voltage and loading limits |
 
## PyPSA — 17 tools
 
*Open-source (core install).* Network building, linear/AC power flow, OPF, capacity-expansion (investment) optimisation.
 
| Tool | What it does |
|---|---|
| `add_bus` | Add a bus to the network |
| `add_generator` | Add a generator to the network |
| `add_line` | Add a transmission line to the network |
| `add_load` | Add a load to the network |
| `add_storage_unit` | Add a storage unit to the network |
| `create_network` | Create a new PyPSA network |
| `export_to_csv_folder` | Export network to CSV files |
| `get_component_details` | Get detailed information about a specific component or all components of a type |
| `get_network_info` | Get basic information about the network |
| `import_case_from_any` | Import any powerio readable case file as a PyPSA network saved to a NetCDF file |
| `import_case_from_json` | Import PowerIO model JSON or one selected ``.pio.json`` module state as a PyPSA network saved to a NetCDF file |
| `import_from_csv_folder` | Import a CSV network and save it to NetCDF |
| `load_network` | Load a PyPSA network from a NetCDF (.nc) file |
| `optimize_investment` | Run investment optimization to determine optimal capacity expansion |
| `optimize_network` | Run a linear optimal power flow on the network |
| `run_contingency_analysis` | Run N-1 contingency analysis on the network |
| `run_power_flow` | Run a non-linear (AC) or linear (DC) power flow on the network |
 
## PowerIO (powerio.mcp, ships with the `powerio` package) — 10 tools
 
*Open-source (core install).* Case-format hub: every other server consumes its IR.
 
| Tool | What it does |
|---|---|
| `about` | Return the PowerIO version, IR version, feature set and MCP tools |
| `calc_matrix` | Calculate matrices such as PTDF, with bus / branch identities on rows and columns |
| `diagnostics` | Return the diagnostics stored on a serialized PowerIO module |
| `display` | Parse a PowerWorld display file |
| `emit` | Write the IR out to a target format (PSS/E raw, MATPOWER, OpenDSS bundle, BMOPF JSON, GeoJSON …) |
| `parse` | Parse any supported grid case file into PowerIO IR (`powerio_ir`) |
| `summarize` | Summarize a case / IR module |
| `to_balanced` | Lower a multiconductor network to a balanced one |
| `to_balanced_report` | Readiness report for lowering a multiconductor (distribution) network to a balanced one |
| `to_normalized` | Normalize a BalancedNetwork and return PowerIO IR |
 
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
## ANDES — 6 tools
 
*Open-source extra `andes`.* Power flow, eigenvalue (small-signal) analysis, time-domain simulation.
 
| Tool | What it does |
|---|---|
| `get_system_info` | Get information about the currently loaded power system |
| `load_network_from_any` | Stage any powerio readable case as a MATPOWER file for ANDES |
| `load_network_from_json` | Stage a selected PowerIO IR module as MATPOWER for ANDES |
| `run_eigenvalue_analysis` | Run eigenvalue analysis on a power system case |
| `run_power_flow` | Run power flow analysis on a power system case |
| `run_time_domain_simulation` | Run time domain simulation on the currently loaded power system |
 
## Egret — 5 tools
 
*Open-source extra.* AC/DC OPF and unit commitment.
 
| Tool | What it does |
|---|---|
| `load_model_from_any` | Convert any powerio readable case file into an egret model |
| `load_model_from_json` | Convert a selected PowerIO IR module into an Egret model |
| `solve_ac_opf` | Solve an AC Optimal Power Flow problem using Egret |
| `solve_dc_opf` | Solve a DC Optimal Power Flow problem using Egret |
| `solve_unit_commitment_problem` | Solve a unit commitment problem using Egret |
 
## surge — 44 tools
 
*Open-source extra.* Transmission power flow, OPF, SCED/SCUC, contingencies, transfer capability, network editing.
 
| Tool | What it does |
|---|---|
| `add_bus` | Add a bus to the active network |
| `add_generator` | Add a generator at a bus |
| `add_line` | Add a transmission line from physical parameters |
| `add_load` | Add a discrete load record at a bus |
| `add_storage` | Add a storage resource (BESS / pumped hydro) as a bidirectional generator |
| `add_transformer` | Add a transformer from nameplate parameters |
| `compute_ac_atc` | Compute AC-aware Available Transfer Capability |
| `compute_lodf` | Compute Line Outage Distribution Factors |
| `compute_nerc_atc` | Compute NERC Available Transfer Capability (MOD-029 / MOD-030) |
| `compute_otdf` | Compute Outage Transfer Distribution Factors |
| `compute_ptdf` | Compute Power Transfer Distribution Factors for the loaded network |
| `create_empty_network` | Create a new empty network and make it the active network |
| `export_tables` | Export the network as per-element CSV files for spreadsheet review |
| `find_path` | Find the shortest (fewest-branch) path between two buses (BFS) |
| `get_dispatch_request_schema` | Return the JSON schema for the ``request`` argument of ``run_sced`` / ``run_scuc`` |
| `get_islands` | Return the connected islands of the network (by bus number) |
| `get_network_info` | Return a comprehensive summary of the loaded network |
| `get_topology` | Return the network topology as nodes + edges |
| `list_branches` | Enumerate branches with their metadata |
| `list_buses` | Enumerate buses with their metadata and (if available) solved voltages |
| `load_builtin_case` | Load an embedded benchmark case by name |
| `load_network` | Load a network from a file |
| `remove_branch` | Remove a branch (line or transformer) by (from, to, circuit) |
| `remove_bus` | Remove a bus and everything connected to it (branches, generators, loads) |
| `remove_generator` | Remove a generator by canonical id (e.g |
| `remove_load` | Remove the first load matching ``(bus, load_id)`` |
| `run_ac_opf` | Solve AC optimal power flow |
| `run_ac_power_flow` | Solve Newton-Raphson AC power flow on the loaded network |
| `run_dc_opf` | Solve DC optimal power flow |
| `run_dc_power_flow` | Solve DC (lossless linearized) power flow on the loaded network |
| `run_fast_decoupled_pf` | Solve fast-decoupled AC power flow |
| `run_n1_branch_contingency` | Run N-1 branch contingency analysis on the loaded network |
| `run_n1_generator_contingency` | Run N-1 generator contingency analysis on the loaded network |
| `run_n2_branch_contingency` | Run N-2 branch contingency analysis on the loaded network |
| `run_sced` | Solve single-period Security-Constrained Economic Dispatch |
| `run_scopf` | Solve Security-Constrained Optimal Power Flow with N-1 screening |
| `run_scuc` | Solve Security-Constrained Unit Commitment (multi-period MIP) |
| `save_network` | Save the currently loaded network to disk |
| `scale_generators` | Multiply every in-service generator's dispatch by ``factor`` |
| `scale_loads` | Multiply every Load's demand by ``factor`` (optionally restricted to one area) |
| `set_branch_in_service` | Set a branch in- or out-of-service (outage simulation) |
| `set_branch_rating` | Set the long-term thermal rating of a branch (MVA) |
| `set_generator_in_service` | Set the in-service status of a generator |
| `set_generator_limits` | Set the real power limits (MW) of a generator |
 
## GenX — 7 tools
 
*Open-source extra (needs GenX.jl checkout + SLURM).* Capacity-expansion case submission and result summaries.
 
| Tool | What it does |
|---|---|
| `check_capacity_setting` | Detect whether a GenX capacity.csv is a brownfield or greenfield case |
| `compute_capacity_cost` | Compute the capacity cost ($/MW-day and $/MW-yr) for a completed GenX scenario period, from the binding capacity… |
| `plot_capacity` | Plot capacity data and save to PNG file |
| `plot_diurnal_generation` | Plot the time-weighted average-day generation profile as a stacked area chart: MW of generation per resource type… |
| `preview_genx_case` | Generate the SLURM submission script for a GenX case |
| `submit_genx_case` | Submit a GenX case to SLURM via sbatch |
| `summarize_capacity` | Aggregate StartCap, RetCap, NewCap, EndCap, and NetCap by resource type |
 
## HOPE — 20 tools
 
*Open-source extra (needs Julia + HOPE repo).* Capacity expansion / production cost model runs and result analysis.
 
| Tool | What it does |
|---|---|
| `hope_aggregation_audit` | Summarize resource aggregation results from a completed HOPE run |
| `hope_cancel_job` | Cancel a background Julia job launched by hope_warmup, hope_run_hope, hope_run_holistic, or hope_run_erec |
| `hope_case_info` | Return metadata and output inventory for a HOPE case: model mode, solver, boolean settings, and list of output… |
| `hope_close_dashboard` | Stop a running HOPE dashboard that was launched by hope_open_dashboard |
| `hope_compare_cases` | Compare system cost, capacity builds (MW by technology), storage builds (MWh by technology), and total CO2… |
| `hope_debug_solver_environment` | Run a short Julia probe in the same MCP-server environment used for HOPE jobs |
| `hope_debug_solver_environment_async` | Launch the HOPE Julia environment probe as a background job and return a job_id immediately |
| `hope_emission_compliance` | Parse carbon emission and RPS (Renewable Portfolio Standard) compliance results from a completed HOPE run |
| `hope_job_status` | Poll the status of a background Julia job launched by hope_warmup, hope_run_hope, hope_run_holistic, or… |
| `hope_nodal_prices` | Read locational marginal prices (LMPs) from a completed nodal or zonal HOPE run |
| `hope_open_dashboard` | Launch the local HOPE Dash dashboard for a completed case run and return its URL |
| `hope_output_summary` | Summarize existing HOPE output CSVs for a case without running Julia |
| `hope_read_output` | Read any CSV file from a case's output/ directory |
| `hope_rep_day_audit` | Summarize representative-period clustering results from a completed HOPE run |
| `hope_run_erec` | Run EREC (Equivalent Reliability Enhancement Capability) postprocessing on a completed HOPE run |
| `hope_run_holistic` | Run the two-stage GTEP->PCM holistic workflow as a background job |
| `hope_run_hope` | Launch a HOPE single-case run as a background job |
| `hope_update_settings` | Patch fields in a case's HOPE_model_settings.yml |
| `hope_validate_case` | Check a case's HOPE_model_settings.yml for contradictions and suspicious combinations (e.g.,… |
| `hope_warmup` | Pre-compile the HOPE Julia environment in the background so subsequent hope_run_hope calls start fast |
 
## LTSpice — 7 tools
 
*Open-source extra (needs LTspice installed).* Circuit netlist creation, simulation and waveform plotting.
 
| Tool | What it does |
|---|---|
| `create_rc_transient_netlist` | Creates a netlist for a standard RC circuit |
| `create_simulation_session` | Creates a new session for a simulation, including a timestamped directory and the netlist file |
| `list_available_traces` | Reads the .raw output file and lists all available signals (traces) that can be plotted, such as 'V(node)' or… |
| `plot_specific_traces` | Generates and saves a .png plot of the specified traces from a .raw file |
| `read_simulation_log` | Reads the content of a simulation .log file, useful for debugging |
| `run_simulation` | Runs the LTSpice simulation in batch mode (-b flag) using a .net file |
| `view_netlist_in_ltspice` | Opens the specified .net file in the LTspice GUI |
 
## PLEXOS DB — 2 tools
 
*Extra (r2x).* PLEXOS study translation/comparison.
 
| Tool | What it does |
|---|---|
| `compare_solutions` | Structurally compare two PLEXOS models via r2x's parsed System representation |
| `translate_to_sienna` | Translate a PLEXOS XML study to Sienna PSY JSON via r2x |
 
## PowerWorld Simulator — 14 tools
 
*Commercial (Windows, licensed, via `esa`/COM).* Power flow, contingencies, sensitivity matrices, parameter edits.
 
| Tool | What it does |
|---|---|
| `analyze_contingencies` | Run contingency analysis on the currently open case |
| `change_and_confirm_params` | Change parameters using a DataFrame and confirm the changes were respected |
| `change_parameters_multiple_element` | Change parameters for multiple elements of the same type |
| `determine_shortest_path` | Find the shortest path between two buses in the power system |
| `get_jacobian` | Get the power flow Jacobian matrix of the system |
| `get_key_field_list` | Get the list of key fields for a given object type |
| `get_lodf_matrix` | Get the Line Outage Distribution Factors (LODF) matrix |
| `get_power_flow_results` | Get power flow results for specified object type with optional additional fields |
| `get_ptdf_matrix_fast` | Get the Power Transfer Distribution Factors (PTDF) matrix using fast calculation method |
| `get_ybus` | Get the bus admittance matrix (Ybus) of the system |
| `open_case` | Open a PowerWorld case file |
| `run_powerflow` | Run power flow analysis on the currently open case |
| `run_robustness_analysis` | Perform robustness analysis on the power system |
| `to_graph` | Convert the power system case to a NetworkX graph representation |
 
## PSS/E — 7 tools
 
*Commercial (local install).* Case solve, dynamic output reading, generic psspy API access.
 
| Tool | What it does |
|---|---|
| `list_dynamic_output_channels` | List channels available in a PSS/E dynamic simulation output file |
| `lookup_psspy_command` | Look up the API reference for a psspy function without executing it |
| `open_case` | Open a PSSE case file |
| `read_dynamic_output` | Read time-series data from a PSS/E dynamic simulation output file |
| `run_psspy_command` | Execute an allowed psspy API command using its bundled JSON reference spec |
| `search_psspy_commands` | Search the psspy API index for functions matching a query |
| `solve_case` | Solves a powerflow case using PSSE Newton-Raphson method |
 
## PSLF — 12 tools
 
*Commercial (local install).* Case editing, solve, violation queries, N-1 contingency analysis.
 
| Tool | What it does |
|---|---|
| `add_branch` | Add a new branch (transmission line, transformer, series capacitor, or series reactor) to the power system model |
| `add_bus` | Add a new bus to the power system model |
| `add_generator` | Add a new generator to the case |
| `add_load` | Add a new load to the case |
| `add_shunt` | Add a new fixed or variable shunt to the case |
| `get_overload_violations` | Queries a list of branches (transmission lines and transformers) with loading above a threshold (default 100%) |
| `get_voltage` | Queries the voltage of a single bus and reports in per unit |
| `get_voltage_violations` | Queries all bus voltages, compares against a threshold (default +/- 5%), and reports buses with voltage violations |
| `open_case` | Open a PSLF case file |
| `run_contingency_analysis` | Generates N-1 contingencies, uses SSTOOLS to run all contingencies, and generates a cross tabulated table of… |
| `save_case` | Save a PSLF case file to temp.sav |
| `solve_case` | Solves a powerflow case using PSLF |
 
## DIgSILENT PowerFactory — 43 tools
 
*Commercial (local install).* Project/study-case control, load flow, short-circuit, contingency, RMS simulation, EvEMTBench component builders.
 
| Tool | What it does |
|---|---|
| `add_component` | Create a bus, load, generator, line, or transformer |
| `add_contingency_result_variables` | Add variables to the configured AC or DC contingency result file |
| `close_digsilent` | Close the DIgSILENT PowerFactory API session |
| `configure_contingency_screening` | Configure persistent screening settings in the active study case |
| `create_contingency` | Create or reuse one switch-based contingency definition |
| `create_evemtbench_cable` | Preview or create a 20 kV Table 6 cable sequence equivalent |
| `create_evemtbench_component` | Preview or create any supported EvEMTBench-backed component |
| `create_evemtbench_external_grid` | Preview or create a seeded Table 4 external-grid equivalent |
| `create_evemtbench_line` | Preview or create a new paper-backed TypLne and connected ElmLne |
| `create_evemtbench_load` | Preview or create a seeded Table 5 balanced load |
| `create_evemtbench_synchronous_machine` | Preview or create a seeded Table 13 round-rotor machine |
| `create_evemtbench_transformer` | Preview or create a new transformer type and connected transformer |
| `create_grid_with_buses` | Preview or bootstrap a grid and its initial buses in the active project |
| `create_study_case` | Create and activate a study case without running RMS simulation |
| `delete_component` | Preview or delete one exactly named grid component |
| `export_active_grid_pdf` | Export a single-line diagram from the active PowerFactory project as PDF |
| `get_active_project` | Return the currently active PowerFactory project |
| `get_active_study_case` | Return the currently active PowerFactory study case |
| `get_config` | Return the active simulation_config.json as a JSON string |
| `get_contingency_configuration` | Read the active Contingency Analysis command without executing it |
| `get_contingency_results` | Read a bounded rectangular slice of a contingency result file |
| `get_contingency_summary` | Summarize bounded existing contingency results without running a calculation |
| `get_parameters` | Return selected attributes for calculation-relevant objects |
| `import_project` | Import a DIgSILENT PowerFactory project from a .pfd file and activate it |
| `list_components` | List components using a friendly equipment category |
| `list_contingencies` | List fault-library cases, including EvtShc faults, without creating commands |
| `list_evemtbench_cable_profiles` | List executable 20 kV EvEMTBench cable sequence profiles |
| `list_evemtbench_components` | List executable EvEMTBench transformer data without opening PowerFactory |
| `list_evemtbench_external_grid_profiles` | List executable EvEMTBench Table 4 external-grid profiles |
| `list_evemtbench_line_profiles` | List executable EvEMTBench overhead-line sequence profiles |
| `list_evemtbench_load_profiles` | List executable EvEMTBench Table 5 load-power profiles |
| `list_evemtbench_synchronous_machine_profiles` | List EvEMTBench Table 13 synchronous-machine profiles |
| `list_objects` | List calculation-relevant PowerFactory objects |
| `list_study_cases` | List the study cases in the active PowerFactory project |
| `modify_parameter` | Modify a PowerFactory attribute for all objects matching object_name |
| `ping` | Returns pong |
| `read_results_csv` | Read the RMS simulation results CSV and return its contents |
| `remove_contingency_result_variables` | Remove variables from the configured AC or DC result selection |
| `run_contingency_analysis` | Execute the configured Contingency Analysis command (ComSimoutage) |
| `run_custom_case` | Run a single custom fault case with parameters supplied at call-time |
| `run_loadflow` | Run a load flow calculation (ComLdf) on the currently active study case |
| `run_short_circuit` | Run a short-circuit calculation (ComShc) on the currently active study case |
| `run_simulation` | Run the full DIgSILENT PowerFactory RMS simulation pipeline |
 
## PSCAD — 26 tools
 
*Commercial (Windows, `mhi-pscad`).* EMT project build/run, component parameters, output channel reading.
 
| Tool | What it does |
|---|---|
| `add_task_to_set` | Add a project task to an existing simulation set |
| `build_project` | Build (compile) a project without running it, and report any messages |
| `find_components` | Find components matching criteria in a project |
| `get_build_messages` | Return the load/build messages for a project, split into errors/warnings |
| `get_component_parameters` | Get all parameter values for a specific component by its ID |
| `get_local_pscad` | Attach to a running local PSCAD instance or launch a new one |
| `get_project_output` | Get the text output messages from the PSCAD project's runtime |
| `get_project_settings` | Get all settings (run parameters) for a project |
| `get_pscad_status` | Get detailed health and status of the PSCAD instance |
| `get_run_status` | Get simulation progress and a derived high-level state |
| `list_documentation` | List available PSCAD API documentation modules that can be read |
| `list_output_channels` | List the output channels (traces) available in a project's .psout file |
| `list_projects` | List all projects in the workspace |
| `list_simulation_sets` | List all simulation sets defined in a project |
| `load_projects` | Load projects or workspace into PSCAD |
| `quit_pscad` | Terminate the PSCAD application |
| `read_documentation` | Read the Markdown documentation for a specific PSCAD module (e.g., 'mhi.pscad.types') |
| `read_output_channels` | Read selected output channels from a project's .psout file |
| `read_output_file` | Read a .psout results file (back-compatible direct-path entry point) |
| `repair_connection` | Force-reset the connection to PSCAD |
| `run_project` | Start a (build &) simulation for a given project, without blocking |
| `run_simulation_set` | Run a specific simulation set (batch of tasks) |
| `set_component_parameters` | Set parameter values for a specific component |
| `set_project_settings` | Update project settings (run parameters) |
| `sync_documentation` | Synchronize AI reference files with the currently installed library version |
| `validate_component_parameters` | Validate if the given parameters are within the legal range for a component |
 
## Non-tool features of PowerMCP
 
- **`powermcp` CLI:** `install` (interactive wizard that writes Claude Desktop / Claude Code / Codex CLI config), `run <tool>` (stdio server), `list`, `doctor` (dependency and path check), `config show` / `config set <tool>.<key> <path>`.
- **PowerIO IR bridge:** `parse` once, then hand `powerio_ir` to the pandapower, PyPSA, ANDES and Egret adapters (`load_network_from_json`, `import_case_from_json`, `load_model_from_json`). `emit` writes a target format. OpenDSS output is a directory bundle that `compile_opendss_file` accepts.
- **Typed what-if `edits` on the PowerIO adapters (12 ops):** `set_load_active_power`, `set_load_reactive_power`, `set_generator_active_power`, `set_generator_reactive_power`, `set_generator_voltage_magnitude`, `set_generator_in_service`, `set_branch_in_service`, `set_transformer_tap_ratio`, `set_transformer_phase_shift`, `set_switch_closed`, `set_branch_thermal_rating`, `set_bus_load_active_power`.
- **Path sandboxing:** `POWERIO_MCP_ALLOWED_ROOTS` restricts file access; solver artifacts go under `POWERMCP_HOME`.
## Relevance notes for the Honours project
 
- **Grid-feasibility check:** the OpenDSS tools compose it end to end: `compile_opendss_file` → `add_element` (candidate EV load) → `solve_snapshot` → `get_violation_voltage_nodes_records` + `get_violation_currents_elements_records`.
- **PowerSkills drift:** the `opendss` skill’s tool ladder names functions that don’t exist here (`compile_and_solve`, `get_bus_voltages`, …). The names above are the real ones.
- **Bigger than the earlier snapshot:** the handoff doc says “nine solvers beyond OpenDSS”. The current repo has 16 servers (including PowerIO, PowerFactory, PSCAD, PLEXOSDB, GenX, HOPE and surge), so that demo line needs updating.
 