# Agent 3 (Grid Agent): Contract

2026-12-19 · Taha Riyaan (with John Lopes) · contract v0.1.0, drafted by Claude Code from the Agent 3 record and `agent3/models.py` · describes **Agent 3 v0.4.1** (procedure 0.4.1)

This contract defines what Agent 3 receives, how a run works and what it returns, so the agents downstream can rely on it without knowing how it works inside.
- **System-wide rules:** `claude/EV_Siting_Design_Decisions.md` (protected, authoritative).
- **Everything decided and found for Agent 3** (history, probes, live runs, version changes): `claude/Agent3_Grid_Agent_Record.md`. This contract is the current summary; the record is the evidence.
- **Who calls it:** the Orchestrator (`claude/agent_contracts/agent1_orchestrator.md`). **Who reads its output:** Agents 4, 5 and 6.

**Format.** Each field is listed with its name, type, whether it's required, its meaning and an example. Every field maps one-to-one onto a Pydantic model in `agent3/models.py`.

---

## 1. Job

- **Does:** for one feeder model, one bus and one station, solves the feeder **without** the station (baseline), adds the station, solves **again**, and compares the two. It reports **facts only**.
- **Doesn't:**
  - judge whether the numbers are believable (Agent 4)
  - give a verdict (Agent 5)
  - reroute anything (the Orchestrator decides)
- **Design: an LLM-led agent with code around it.** The LLM runs the procedure through PowerMCP's OpenDSS tools and points to the tool results it used; **code** checks the bus, plans the connection, writes the station model, reads every number from the saved tool results and computes the comparison.
- **One owner per check:** Agent 3 owns **internal consistency** (is the result consistent with itself?, section 8); Agent 4 owns **plausibility** (does it fit the physics?).

## 2. Interface

- **Entry point:** `run_grid_agent(request, settings=None, llm=None, run_id=None, runs_root=None, run_dir=None)` in `agent3/runner.py`, async. It returns an `AgentRun`, whose `result` is the `GridResult` (section 6).
  - `run_id`: the Orchestrator's run ID.
  - `run_dir`: the exact log folder; the Orchestrator passes `runs/<run_id>/agent3/attempt_N/` after a reroute to Agent 3, so nothing is overwritten.
  - `settings`, `llm`: for stand-ins in tests.
- **Stateless:** each call is a fresh run. It starts **its own PowerMCP OpenDSS server** and holds **one stateful session** for the whole run (`async with client.session(...)` plus `load_mcp_tools`), closed at the end.
- **The node wrapper** builds the `GridRequest` from the form (Orchestrator `intake.py`) and writes the `GridResult` into the run state's `grid_result` slot. Agent 3 itself never touches the run state.

## 3. Input: `GridRequest`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `model_file` | text | yes | The feeder's master `.dss` file, under `FLOW_ALLOWED_ROOTS`. For a load level, the generated master in `_derived/` | `.../123Bus/IEEE123Master.dss` |
| `bus` | text | yes | The bus from the form. Matched regardless of case | `60` |
| `charger` | `ChargerSpec` | yes | The station (below) | — |
| `limits` | `Limits` | no (defaults below) | The study limits, passed to the tools explicitly every time. The Orchestrator fills them from `FLOW_V_MIN_PU`, `FLOW_V_MAX_PU`, `FLOW_THERMAL_LIMIT_PCT` | — |
| `load_level` | text, or empty | no | For tracing and Agent 5 only; Agent 3 doesn't act on it. `as_modelled`, or the multiplier (`0.7`, `0.4`) | `as_modelled` |

**`ChargerSpec`** (built by the Orchestrator from the station profile)

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `station_type` | one of `dc_fast` / `level2_commercial` | yes (empty only in results from before v0.4.0) | Decides the connection (section 5.2) | `dc_fast` |
| `ports` | whole number ≥ 1 | with `station_type` | Number of ports | `4` |
| `kw_per_port` | number > 0 | with `station_type` | kW per port | `150` |
| `simultaneity` | number, above 0 and up to 1 | no (default 1.0) | Share of ports at full power at once, applied per port | `1.0` |
| `kw` | number > 0 | yes | Total: `ports × kw_per_port × simultaneity`. A mismatch is rejected | `600` |
| `power_factor` | number, above 0 and up to 1 | no (default 1.0) | Set explicitly: the OpenDSS default is 0.88 | `1.0` |
| `phases`, `conn`, `load_model` | fixed: 3, `wye`, 1 | no | Three-phase sites only; constant power (OpenDSS `model=1`) | — |
| `name` | text, or empty | no | Name prefix for the station's loads; default `ev_charger_<bus>` | — |

**`Limits`**

| Field | Default | Basis |
|---|---|---|
| `v_min_pu`, `v_max_pu` | 0.95, 1.05 (line-to-neutral) | ANSI C84.1 Range A (114–126 V on a 120 V base), applied at every node on the feeder, primary nodes included, as in Sandia SAND2013-7058C |
| `thermal_limit_pct` | 100 | % of the normal rating; the threshold Sandia SAND2013-7058C uses for lines |
| `current_limit_type` | `norm_amps` | Normal rating; emergency rating is future work |

## 4. Settings (prefix `AGENT3_`; shared ones `FLOW_`)

| Setting | Default | Meaning |
|---|---|---|
| `AGENT3_LLM_MODEL` | not set | Overrides `FLOW_LLM_MODEL` (default `anthropic:claude-sonnet-5-5`) for this agent |
| `AGENT3_PROMPT_CACHE` | `true` | Anthropic prompt caching on the direct API (about −70% cost); other providers cache automatically |
| `AGENT3_MAX_TOOL_CALLS` | 70 | The tool-call budget (`submit_result` and `read_artifact` count; preflight calls don't) |
| `AGENT3_MAX_ATTEMPTS` | 3 | Failed submissions allowed, counted by code. The limit of 3 attempts per solve or compile problem is an instruction in `SKILL.md`, not counted by code |
| `AGENT3_MAX_CONTROL_ITER` | 100 | `max_control_iter` on every solve (OpenDSS default 10). **Placeholder;** precedent: the IEEE 9500 master |
| `AGENT3_SERVICE_MAX_KV_LL`, `AGENT3_PRIMARY_MAX_KV_LL` | 1.0, 100 | Voltage-level boundaries, line-to-line kV (section 6.3) |
| `AGENT3_VIEW_THRESHOLD_CHARS`, `AGENT3_VIEW_WORST_N`, `AGENT3_READ_DEFAULT_ROWS`, `AGENT3_READ_MAX_ROWS` | 8000, 10, 20, 100 | What the LLM sees of each tool result (section 5.4). Conventions |
| `FLOW_MCP_COMMAND`, `FLOW_MCP_ARGS`, `FLOW_ALLOWED_ROOTS` | — | How to launch PowerMCP, and the folders it may read |

## 5. How a run works

**Order:** code preflight → the LLM's procedure → code builds and checks the result. Every step before the LLM costs $0.

### 5.1 Code preflight (before any LLM call)

1. **File checks:** the model file exists, is under the allowed roots, and every file it redirects to exists → otherwise `model_not_found`. The PowerMCP command and tools exist → otherwise `unexpected_error`.
2. **Bus check** (`bus_preflight`): compile, model summary, buses table (each call retried once).
   - compile or summary fails twice → `compile_failed`; 0 buses → `model_not_found`; buses table fails twice → `unexpected_error`;
   - bus missing → `bus_not_found`; bus lacks phases 1, 2 and 3 → `phase_mismatch`.
3. **Connection plan** (`agent3/connection.py`, section 5.2). A bus the station can't use stops here (`bus_level_not_supported`, `multiple_service_transformers`, `station_too_large`, `phase_mismatch`).

A preflight stop never hands off to the LLM.

### 5.2 The connection rule

| Chosen bus (line-to-line kV) | DC fast | Business Level 2 |
|---|---|---|
| Above 27 kV | stop `bus_level_not_supported` | same |
| Feeder bus (> 1, ≤ 27 kV), not 3 wires | `phase_mismatch` | `phase_mismatch` |
| Feeder bus, 3 wires | new pad-mount transformer to a new 480 V building bus | one suitable existing 208Y/120 transformer: use its building bus · several: stop `multiple_service_transformers` (lists them; the user picks) · none: new pad-mount to a new 208 V building bus |
| Low voltage (≤ 1 kV) | stop `bus_level_not_supported` | ≤ 240 V, 3 wires: connect directly · 240–600 V, 3 wires: new dry-type step-down to a new 208 V bus · > 600 V: stop `bus_level_not_supported` · not 3 wires: `phase_mismatch` |

- **Transformer size:** the smallest standard size ≥ the full load (ports × kW per port, simultaneity not applied, kVA = kW at pf 1.0). Pad-mount: Con Edison EO-6229 §4.8.6.1 (208 V: 150–1,000 kVA; 480 V: 500–2,500 kVA). Dry-type: US DOE 10 CFR 431.196 (15–1,000 kVA). Above the largest → stop `station_too_large`. The largest listed size is this tool's modelling limit, not a utility maximum.
- **Transformer impedance:** 5.75% as `XHL` (EO-5015 Appendix D; DOE 431.192 Table 2). Resistance and winding connection at the OpenDSS defaults.
- **Loads:** DC fast is one three-phase load at 0.48 kV. Business Level 2 is one single-phase load per wire pair at 0.208 kV, with ports rotating A-B, B-C, C-A. All `model=1`, pf 1.0, `status=fixed`, so a load multiplier doesn't scale them.
- **Names:** `ev_tx_<bus>`, `ev_tx208_<bus>`, `ev_bldg_<bus>`, `ev_bldg208_<bus>`, loads `ev_charger_<bus>` (`_ab`, `_bc`, `_ca`). A taken name gets `_2`, `_3` and the caveat `charger_name_changed`.

### 5.3 The two-file study

- **Baseline:** solved on the request's own model file. The feeder's files are never changed.
- **With station:** solved on a **station model** that code writes in `<feeder folder>/_derived/` when the LLM calls `prepare_station_model()` after the baseline solve. In order, it holds:
  1. a relative `Redirect` to the model;
  2. **the baseline's settled control states:** each regulator's tap and each capacitor's state;
  3. the station's elements;
  4. `MakeBusList` and `SetkVBase` for new buses. PowerMCP has no tool to set a bus's voltage base.
- **Why the control states** (Option B, v0.4.1): a regulator stops at the first tap inside its band, so the starting tap decides where it settles. Starting from the baseline's settled state is how a running grid reacts when a station switches on. On the 8500 the starting point changed the count of new undervoltages from 6 to 111.

### 5.4 The LLM's procedure (`SKILL.md` 0.4.1)

All nine steps are mandatory and in this order:
1. **Load the model:** compile (`force_recompile=true`), model summary.
2. **Read the bus and the controls:** buses, regulator controls, capacitors.
3. **Solve the baseline** (`max_control_iter` 100). If it doesn't converge, retry at 50, then 100 iterations, then `base_not_converged`.
4. **Record the baseline:** results summary, voltage violations, loading, LN voltages, transformers, each capacitor.
5. **Load the station model:** `prepare_station_model()`, compile the path it returns, model summary, buses. A compile error gets up to 3 attempts, then `charger_add_failed`.
6. **Confirm the station's loads:** read each one back against the plan; fix only that load with `edit_element`.
7. **Solve with the station:** same retry rule. If it still doesn't converge, `charger_not_converged`, with the baseline included.
8. **Record with the station:** same readings as step 4. New transformers are confirmed from this transformers table.
9. **Submit** (`submit_result`).

**What the LLM sees:** every tool result is saved in full as an artifact. The LLM gets a header (artifact ID, tool, model state) plus a **view**: errors in full; six named tools summarised (for example, the violation count plus the worst 10); other tools in full up to 8,000 characters. `read_artifact(id, filter)` allows targeted look-ups.

**Rules for the LLM:**
- **Don't change the grid.** The only model changes allowed are compiling the model file and the station model, and fixing a station element. Code catches changes to the model's files and any extra elements (section 8).
- **Never write a number except the 8 headline numbers,** copied exactly. Everything else is a pointer to an artifact.
- **Pass the limits explicitly** to the tools, every time.
- **Existing violations aren't failures.**
- **At most 3 attempts per problem.**
- **Anything unexpected:** submit `unexpected_error`.

### 5.5 Submission and ending the run

- **`submit_result` takes pointers:** feeder IDs; per snapshot, the solve, summary, voltage violations, loading, voltages, transformers and capacitor IDs, plus 4 headline numbers (feeder kW, losses kW, min V, max V); station IDs; recovery actions; the LLM's own caveats (`value_unavailable`, `other` only); notes on code caveats.
- **Checked on submission** (errors go back to the LLM and count against its 3 attempts): each pointer exists, comes from the right tool, succeeded and was taken in the right state and solve; the headline numbers match exactly; every capacitor and station load has one pointer; violation and loading calls used the study's limits; station loads and transformers read back as planned.
- **The run ends** on a valid submission; after 3 failed attempts (`unexpected_error`); after one reminder if the LLM stops without submitting (`unexpected_error`); or at the 70-call budget (`step_limit_reached`: no snapshots; only the connection plan is returned, and the tool results stay in the run folder).

## 6. Output: `GridResult`

**Any status other than `ok` is the failure flag.** `GridResult` is code's work: the LLM only points to the tool results.

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `status` | one of the statuses in section 7 | yes | The outcome | `ok` |
| `failed_stage` | one of `compile` / `bus_check` / `baseline` / `charger_add` / `charger_run` / `submission` / `agent_loop` | when not `ok` | Where it failed | `bus_check` |
| `reason` | text | when not `ok` | One line | `bus '999' not found among 132 buses` |
| `run_facts` | `RunFacts` | yes | Facts about the run (6.1) | — |
| `baseline` | `Snapshot` | when `ok`; also on a failure, whenever the baseline solved, unless the run ended without a valid submission (5.5) | The feeder without the station (6.2) | — |
| `with_charger` | `Snapshot` | when `ok` | The feeder with the station | — |
| `largest_voltage_drop` | `{node, baseline_pu, with_charger_pu}`, or empty | when `ok` (or a `value_unavailable` caveat) | The node whose LN voltage fell most, computed by code | `83.1` |
| `comparison` | `Comparison` | when `ok`; never otherwise | Computed by code from the two snapshots (6.3) | — |
| `caveats` | list of `Caveat` | yes (may be empty) | Factual flags, no judgement (6.4) | — |
| `request` | `GridRequest` | yes | The request, echoed | — |
| `artifacts` | list of `{path, kind, description, rows}` | yes (may be empty) | The saved tool results the facts came from | `agent3/artifacts/A008_solve_snapshot.json` |
| `tool_calls_used`, `submission_attempts` | whole numbers | yes | Counted by the runner | `44`, `1` |
| `llm_model` | text | yes | The configured model | `anthropic:claude-sonnet-5-5` |
| `llm_call_failed` | true / false | yes (default false) | **Set by the runner only:** the LLM call itself failed (API, credits, network, rate limit). Only with `unexpected_error`. The Orchestrator retries only these | `false` |

### 6.1 `RunFacts`

| Field | Meaning | Required for `ok` |
|---|---|---|
| `procedure_version` | From `SKILL.md`'s metadata | always |
| `bus_nodes`, `bus_kv_base_ln` | The chosen bus's nodes and kV base (line-to-neutral) | yes |
| `charger_kv_ll`, `charger_name` | The station loads' kV (0.48 DC fast, 0.208 Level 2) and the first load's name | yes |
| `control_mode` | `Static` (regulator taps move) | — |
| `baseline_max_iterations`, `charger_max_iterations` | Iterations of the solves that were kept | yes |
| `baseline_max_control_iter`, `charger_max_control_iter` | Control-iteration limits as the solves reported them | no |
| `baseline_converged`, `charger_converged` | Convergence of each kept solve | yes |
| `charger_confirmed_in_model` | Every station element read back matches the plan | yes |
| `connection` | The `ConnectionPlan` (below) | yes (from procedure 0.4.0) |
| `recovery_actions` | Each retry: stage, problem, action, attempt (1–3), succeeded | — |

**`ConnectionPlan`:** `chosen_bus` and its kV and level (`low_voltage` / `feeder`); `action` (`direct` / `existing_transformer` / `new_transformer`); `building_bus` and its kV; `existing_transformer`; `transformers` (each with role, buses, kVs, kVA, XHL and the source of its size and impedance); `loads` (each with bus, phases, kV, kW, wire pair, ports); `new_buses`; `names_changed`; `station_master` (the station model's path).

### 6.2 `Snapshot` (baseline, or with the station)

| Field | Meaning | Example |
|---|---|---|
| `feeder_kw`, `feeder_kvar`, `losses_kw`, `losses_kvar` | From the results summary | — |
| `v_min_pu`, `v_max_pu` | Feeder minimum and maximum LN voltage, values only | `0.9706` |
| `charger_bus_v_pu` | LN voltage per node at the chosen bus | `{"1": 0.98, "2": 1.01, "3": 0.99}` |
| `building_bus_v_pu` | The same at the building bus. Empty in the baseline when the building bus is new | — |
| `voltage_violations` | **Every** node value outside the limits at assessed levels: `{node, kind, value_pu, level}` | `{"node": "83.2", "kind": "undervoltage", ...}` |
| `voltage_not_assessed` | Out-of-limit values at ≥ 100 kV buses; context only, never compared | — |
| `thermal_violations` | **Every** element over the thermal limit: `{element, loading_pct}`, the highest across its terminals and phases | `{"element": "line.ln6291242-1", "loading_pct": 148.42}` |
| `regulator_taps`, `capacitor_states` | Regulator tap (per unit, at its tap winding); capacitor step states | `{"reg4a": 1.09375}` |

Values are **exactly as the tools returned them; no rounding.**

### 6.3 `Comparison` (code, `agent3/compare.py`)

| Field | Meaning |
|---|---|
| `delta_feeder_kw`, `delta_feeder_kvar`, `delta_losses_kw` | With station minus baseline. `delta_feeder_kw` should be close to the station kW |
| `charger_bus_delta_v_pu`, `building_bus_delta_v_pu` | Voltage change per node (building bus empty when it's new) |
| `largest_voltage_drop` | Node, both values and the change |
| `tap_changes`, `capacitor_changes` | Only the regulators and capacitors that changed |
| `violation_counts` | Totals per label and kind, e.g. `{"new": {"undervoltage": 111}}` |
| `violation_counts_by_level` | The voltage counts split by level |
| `violation_table` | The **worst 10** rows per label and kind (and voltage level). Each row: element, kind, baseline value, with-station value, label, level |

**Labels**

| Label | Meaning |
|---|---|
| `new` | only with the station |
| `made_worse` | in both, and worse by **more than 0.001 pu** (voltage) or **more than 1 percentage point** (thermal) |
| `unchanged` | in both, not worse by more than that (includes small improvements) |
| `resolved` | only in the baseline |

**Voltage levels** (ANSI C84.1 system-voltage classes, by line-to-line kV = `kv_base × √3`): `service` ≤ 1 kV; `primary` above 1 and below 100 kV; `not_assessed` ≥ 100 kV (outside a distribution study); `unknown` when the bus has no kV base. The same 0.95–1.05 pu band applies at service and primary.

### 6.4 `Caveat`

Each caveat has a `code`, a one-line `detail` with the numbers, a `source` (`code` / `llm`) and an optional `llm_note` (a comment, not a fact).

| Code | Raised by | When |
|---|---|---|
| `placeholder_line_ratings` | code | All lines share one rating (e.g. OpenDSS's default 400 A); thermal results are artifacts of missing data |
| `regulator_at_tap_limit` | code | A regulator sits at its maximum or minimum tap |
| `controls_not_settled` | code | A solve converged but hit the control-iteration limit |
| `losses_decreased` | code | Losses fell with the station while taps or capacitors changed |
| `assumed_service_transformer` | code | The study added a transformer with assumed specs (one per new transformer, with sources) |
| `assumed_power_factor` | code | Power factor assumed (1.0) |
| `charger_name_changed` | code | A planned name was taken; suffix added |
| `value_unavailable` | LLM | A value couldn't be obtained from the tools |
| `other` | LLM (or code: a transformer it can't scale) | Anything else factual |

`no_service_transformer` is retired (kept so old results load).

## 7. Statuses

| Status | Set by | Stage | Meaning | Orchestrator route |
|---|---|---|---|---|
| `ok` | LLM, checked by code | — | Both solves done and recorded | Agent 4 |
| `model_not_found` | preflight (or LLM) | `compile` | File missing, outside the allowed roots, a redirected file missing, or 0 buses | stop (`setup_problem`) |
| `compile_failed` | preflight (or LLM) | `compile` | Compile or summary failed twice (LLM: 3 attempts) | stop (`setup_problem`) |
| `bus_not_found` | preflight | `bus_check` | The bus isn't in the model | stop |
| `phase_mismatch` | preflight | `bus_check` | The bus doesn't have the 3 phases or wires the station needs | stop, back to the user |
| `multiple_service_transformers` | preflight | `bus_check` | Several suitable building transformers; the reason lists them | stop |
| `bus_level_not_supported` | preflight | `bus_check` | The bus's voltage doesn't suit the station (5.2) | stop |
| `station_too_large` | preflight | `bus_check` | Above the largest listed transformer size: outside what this tool models | stop |
| `charger_add_failed` | LLM | `charger_add` | The station model wouldn't compile, or a load wouldn't read back right, after 3 attempts | reroute to Agent 3 once |
| `base_not_converged` | LLM | `baseline` | The feeder doesn't solve even without the station | stop |
| `charger_not_converged` | LLM | `charger_run` | It doesn't solve with the station; baseline included. Cause unknown | stop, no verdict |
| `step_limit_reached` | runner | `agent_loop` | The 70-call budget ran out; no snapshots, only the connection plan | reroute to Agent 3 once |
| `unexpected_error` | runner or LLM | any | The LLM call failed (`llm_call_failed`), no submission after a reminder, 3 invalid submissions, an extraction or integrity check failed, the server or tools missing, or anything the procedure doesn't cover | wait and retry once **only if `llm_call_failed`**; otherwise stop (`grid_study_failed`) |

## 8. Guarantees (checked by code; downstream agents don't re-check)

**V1–V8**, run on every result (a failure after extraction is `unexpected_error`, stage `submission`):
- **V1:** feeder kW > 0 and losses ≥ 0 in both snapshots.
- **V2:** the chosen bus's and building bus's voltages lie within that snapshot's own min and max.
- **V3:** feeder kW rose with the station (otherwise the snapshots may be swapped).
- **V4:** losses rose, unless taps or capacitors changed (then `losses_decreased` is required).
- **V5:** the required run facts are filled in for `ok` (6.1).
- **V6:** a missing largest drop carries a `value_unavailable` caveat naming it.
- **V7:** no duplicate nodes or elements.
- **V8:** every listed violation is really outside its limit; a value exactly at the limit isn't a violation.

The violation table must also match its counts, and every row's label must match its values.

**Integrity checks** (a failure is `unexpected_error`):
- **(a)** the station model is exactly what code wrote: the Redirect, one state line per regulator and capacitor equal to the **submitted** baseline, the planned elements, `MakeBusList` and `SetkVBase`;
- **(b)** the model's own files are unchanged since the preflight (SHA-256);
- **(c)** the station model's element counts equal the original's plus exactly the station's elements, and new buses carry their planned kV base;
- **(d)** the baseline was solved on the request's model file, and the with-station run on the station model from `prepare_station_model`.

## 9. Tracing

- **Run folder:** `runs/<run_id>/agent3/` (after a reroute: `agent3/attempt_N/`):
  - `transcript.jsonl`: the request, every model turn and tool call, the preflight's calls;
  - `artifacts/A<NNN>_<tool>.json`: every tool result in full.
- **Generated models:** `<feeder folder>/_derived/` holds the station models (`<stem>__station_<hash>.dss`) and the load-level masters. Relative Redirects mean they're the same on any machine.

## 10. Testing (free)

| Command | Checks |
|---|---|
| `python -m pytest agent3/testing/test_runner.py -q` | Offline: models, validators, pointer checks, extraction, the runner loop |
| `python -m pytest agent3/testing/test_connection.py -q` | The connection rule, sizing, wire pairs, station model |
| `python -m pytest agent3/testing/test_null_station.py -q -s` | Redirect plus state lines reproduce the baseline (real PowerMCP; the 8500 cases need `AGENT3_TEST_FEEDER_8500`) |
| `python -m agent3.testing.checklist --mode standin` | The full checklist (75 checks) with a scripted stand-in against `answer_key.json`, which `testing/reference.py` builds with no LLM |
| `python -m agent3.run_case --bus 60 --kw 600 --standin` | One run with the stand-in |

**Live cost** (Sonnet 5.5, with caching): about $0.12–0.16 per `ok` run (123-bus $0.1202; 8500 $0.1200 under v0.4.1). A preflight stop costs $0.

## 11. Limitations

- **One snapshot at full draw,** at the feeder's built-in load (or a chosen load level). No time series.
- **Three-phase sites only.** The neutral isn't assessed (no neutral rating in the models).
- **IEEE 123-bus line ratings are placeholders** (400 A), so thermal results there are flagged, not trusted.
- **Trust the verdict, not the exact count:** at OpenDSS's default solver tolerance, re-solving can move node voltages by up to about 3e-4 pu on the 8500, which can shift a few borderline counts.
- **Tap limits** are read from a transformer's active winding. On both test feeders that is the tap winding; a guard for feeders where they differ isn't built.
- **The direct, existing-transformer and multiple-transformer connection paths** are tested only on synthetic tables; neither test feeder has them.

## 12. Sources

Full list in the Agent 3 record §11 and §17. The main ones:
- **Voltage limits:** ANSI C84.1 Range A, 114–126 V on a 120 V base (quoted in USDA RUS Bulletin 1724D-113).
- **Applying Range A at every node, and the 100% thermal limit:** K. Coogan, M. J. Reno and S. Grijalva, "Locational Dependence of PV Hosting Capacity Correlated with Feeder Load," Sandia report SAND2013-7058C, https://www.osti.gov/servlets/purl/1107705
- **Transformer sizes:** Con Edison EO-6229 §4.8.6.1 (pad-mount); US DOE 10 CFR 431.196 (dry-type).
- **Transformer impedance:** Con Edison EO-5015 Appendix D; DOE 431.192 Table 2.
- **Regulator behaviour:** https://opendss.epri.com/ModelingRegulatorsasAutotransfor.html.
- **OpenDSS properties:** Transformer `Wdg`/`Tap`; Capacitor `states` (https://opendss.epri.com/Properties12.html).
