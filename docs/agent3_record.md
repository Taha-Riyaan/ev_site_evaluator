> **Copy for Claude Code.** Source of truth: the claude.ai project doc `claude/Agent3_Grid_Agent_Record.md` (copied 2026-11-09). Do not edit this copy; ask the user to update the original, then refresh this file.

# Agent 3 (Grid Agent): Design Record

2026-11-02 · Taha Riyaan (with John Lopes) · v0.2.0 (2026-11-08; changes in section 12), plus two small changes for the Orchestrator on 2026-11-09 (end of section 12) · last edited 2026-11-15 (live checklist 37/37, measured costs, §6.3 and §8 updated)

This is the complete record of what was decided for Agent 3, what has been built, and everything noted for the future. For system-wide decisions, see `claude/EV_Siting_Design_Decisions.md`, which is protected and authoritative.

---

## 1. What Agent 3 is

- **Role:** given a feeder model, a bus and a charger, it solves the feeder **without** the charger (baseline), adds the charger, solves **again**, and compares the two. It reports **facts only**.
- **Not its job:**
  - Whether the location is valid: Agent 2.
  - Whether the results are believable: Agent 4 (Result Checker).
  - The verdict: Agent 5.
- **Design: an LLM-led agent, not a Python core with a helper LLM.** The LLM drives the run from the first step using PowerMCP's tools. Consistency comes from three things:
  1. a written procedure (`SKILL.md`)
  2. a typed output it must complete (`submit_result`, validated by Pydantic)
  3. independent checks downstream in the Result Checker
- **One owner per check.** For example, "a baseline exists" belongs to the Result Checker. Agent 3 has no separate code guard for it.
- **From v0.2.0 (section 12): Agent 3 owns internal consistency** (is the submission consistent with itself?). The Result Checker owns plausibility (do the numbers fit the physics?).

## 2. Files built (prototype v0.1.0)

| File | What it is |
|---|---|
| `SKILL.md` | The procedure, in Agent Skills format (YAML frontmatter plus markdown). It's loaded **in full** as Agent 3's system prompt, so it works with any provider. It contains 8 rules, 10 mandatory steps, the recovery rules and the failure submissions. |
| `models.py` | The Pydantic input and output models. **Input:** `GridRequest` (`ChargerSpec`, `Limits`). **What the LLM submits:** `AgentSubmission` (the `submit_result` tool's input schema: 8,971 characters in v0.2.0, roughly 2.3k tokens; v0.1.0 was 10,615 characters). **What Agent 3 returns:** `GridResult` (the submission plus fields only the runner fills in). |

**Built in the second pass (runner and tests, 2026-11-02):**

| File | What it is |
|---|---|
| `runner.py` | The plain loop (`submit_result`, the shared 3-attempt counter, one reminder, the 40-call cap), preflight, one stateful PowerMCP session, LLM errors returned as a failure result, and a log of every model turn and tool call |
| `config.py`, `.env.example` | All machine-specific settings, from `.env` |
| `mcp_stdio_filter.py` | Keeps OpenDSS's plain-text prints off the MCP channel (section 9) |
| `run_case.py` | Runs one case from the command line |
| `testing/checklist.py` | The test checklist: 5 cases plus a reset check (37 checks), scored against `testing/answer_key.json` |
| `testing/reference.py` | Generates the answer key independently, by calling the PowerMCP functions directly with no LLM |
| `testing/test_runner.py` | Offline tests: 23 in v0.1.0, 53 in v0.2.0, 58 since 2026-11-09 |
| `testing/standin.py` | Scripted stand-ins for the LLM |
| `README.md` | Setup and run instructions |

See section 9 for what was tested and found.

### How they were checked
- **Tool names and behaviour.** All 55 PowerMCP OpenDSS tools were confirmed in the source (commit `20a9178`, 2026-10-30). Every tool named in `SKILL.md` exists. The tool functions were run directly on the IEEE 123-bus feeder to confirm what each one actually returns (section 7).
- **The output model.** `AgentSubmission` was filled from real 123-bus runs (600 kW and 3 MW at bus 60) and validated.
- **The validators were tested on deliberately wrong submissions.** They caught:
  - a "made worse" violation mislabelled as "unchanged"
  - a table that didn't match its counts
  - a failure submission with no stage or reason

## 3. Decisions

### 3.1 Inputs
- **The charger is a new load element** attached to the bus. The bus doesn't need an existing load.
- **The charger description comes from the orchestrator,** built from the user's station profile.
- **Prototype charger:** three-phase, wye, **constant power** (`model=1`), **power factor 1.0** set explicitly (the OpenDSS default of 0.88 is a generic mixed-load value).
- **kV:** Agent 3 reads it from the model (`get_buses_records`), not from the input. **`kv_base` is line-to-neutral**, so a three-phase charger takes kV = `kv_base × √3`. This was verified: 2.4018 → 4.16 kV.
- **Voltage band:** 0.95–1.05 pu, line-to-neutral, from configuration. It's passed to the tools every time.
  - **The main basis** is the NY DPS interconnection study criteria: overvoltage < 105% and undervoltage > 95% at primary nodes (section 11).
  - **On ANSI C84.1:** the familiar 0.95–1.05 ("Range A") is ANSI's band for **120–600 V service**. For service above 600 V, ANSI's Range A is 97.5–105% (Pacific Power handbook, section 11). So ANSI supports the band only indirectly at primary nodes. *(Basis corrected 2026-11-08.)*
- **Thermal limit:** 100% of the **normal** rating (`norm_amps`, also the tool's default).
- **Charger name:** supplied by the orchestrator. If it's missing, Agent 3 uses `ev_charger_<bus>`. If the name is already taken, Agent 3 adds `_2`, `_3`, … and records a caveat.

### 3.2 Study setup
- **Background load:** the feeder file's built-in load, used in both runs.
- **Regulators:** the default, Static (taps move). This matches New York utility practice of keeping regulators in service.
- **Solver:** defaults (`max_iterations` 15, `max_control_iter` 10).
- **The model is reloaded every run** (`force_recompile=true`).
- **Extra evidence recorded:** regulator taps before and after, capacitor states, losses.
- **Voltage check:** line-to-neutral, with `get_violation_voltage_ln_nodes_records`. There's no single default: PowerMCP has separate LN, LL and "smart" tools, and the plain-named tool is the smart one.

### 3.3 What the LLM may and may not do (minimal for the prototype; revisit as a whole)
- **Tools:** all 55 OpenDSS tools are available in the prototype.
- **Hard rule: don't change the grid.** The only change allowed is adding the charger (and fixing the charger itself). Reloading is allowed. In the prototype this is **written in the procedure only, not enforced**.
- **Recovery:** up to **3 attempts per problem**, then a failure status.
  - **Compile error:** reload.
  - **No convergence:** retry at 50, then 100 iterations.
  - **Anything unexpected:** stop with `unexpected_error`.

### 3.4 How the run ends
- **A `submit_result` tool (option A).** This keeps it to a single agent. The tool's arguments *are* the typed output.
- **Validation:**
  - **Valid:** the run ends.
  - **Invalid:** the errors go back to the LLM. Failed validations count against **the same 3-attempt counter**.
- **No submission:** if the LLM stops without calling `submit_result`, it gets one reminder (cheap), then the run returns a failure status.

### 3.5 Output (`AgentSubmission` → `GridResult`)
*(Since v0.2.0, the snapshots hold **full violation lists** instead of counts, and the `comparison` is **computed by code** and sits in `GridResult` rather than being submitted by the LLM. See section 12.)*
- **`status`:**
  - `ok`
  - the failures: `model_not_found`, `compile_failed`, `bus_not_found`, `phase_mismatch`, `charger_add_failed`, `base_not_converged`, `charger_not_converged`, `unexpected_error`
  - `step_limit_reached`, set by the runner
- **The failure flag:** any status other than `ok`, together with a **`failed_stage`** and a one-line **`reason`**. **Since 2026-11-09, `llm_call_failed`** (true / false, set by the runner, never by the LLM) marks an `unexpected_error` caused by the LLM call itself (section 12). **Partial results ride along**, e.g. the baseline is returned even if the run with the charger fails.
- **`run_facts`:**
  - procedure version
  - the bus's nodes and kV, and the charger's kV and name
  - control mode and the iteration limits actually used
  - convergence of each solve, and whether the charger was confirmed in the model
  - the recovery actions taken
- **`baseline` / `with_charger` snapshots:**
  - feeder kW and kvar, and losses
  - minimum and maximum voltage, **values only** (no location)
  - the charger bus's voltage per node
  - full violation lists (since v0.2.0; previously counts)
  - regulator taps and capacitor states
- **`comparison`** (computed by code since v0.2.0):
  - the changes in feeder kW and kvar and in losses
  - the voltage change at the charger bus
  - the largest voltage drop on the feeder
  - tap and capacitor changes
  - **the violation table**
- **The violation table:** one row per violation, giving the element, kind, baseline value, with-charger value and **label**:

| Label | Meaning |
|---|---|
| `new` | only present with the charger |
| `made_worse` | present in both, and worse by **more than 0.001 pu** (voltage) or **more than 1 percentage point** (thermal) |
| `unchanged` | present in both, and not worse by more than that threshold (includes small improvements) |
| `resolved` | only present in the baseline |

  The table also gives the **total count, plus the worst 10** for each label and kind.
- **`caveats`:** factual flags with a code and a detail. **No verdict and no judgement.** The codes:
  - `placeholder_line_ratings`, `regulator_at_tap_limit`, `controls_not_settled`
  - `no_service_transformer` and `assumed_power_factor` (always included in the prototype)
  - `charger_name_changed`, `value_unavailable`, `other`

### 3.6 Procedure (`SKILL.md`)
1. **Load the model:** compile, then check the model summary.
2. **Check the bus:** exists, has three phases, read its kV. Then list the regulators and capacitors. This comes **before** any solve.
3. **Solve the baseline.**
4. **Record the baseline.**
5. **Add the charger.**
6. **Confirm** the charger is in the model.
7. **Solve with the charger.**
8. **Record** the run with the charger.
9. **Compare.** *(Since v0.2.0 the comparison is computed by code; in this step the LLM only finds the largest voltage drop from the two LN tables. See section 12.)*
10. **Submit.**

All ten steps are mandatory and in this order. The LLM is free in *how* it does each one: which reading tools to use, extra digging into an odd result, and recovery within the allowed actions.

**Rules added along the way:**
- **Existing violations aren't failures.**
- **Never write a number that didn't come from a tool.**
- **Prefer the small tools.**
- **The placeholder-ratings caveat.** Test feeders often leave line ratings out, and OpenDSS then fills in 400 A. On the 13-bus, the trunk carries about 592 A, which shows as about 148% "overload". On the 123-bus, five lines are "over" their rating at baseline. Those thermal violations are artifacts of missing data, and Agents 4 and 5 shouldn't treat them as real.
- **From v0.2.0: copy values exactly as the tool returned them. No rounding** (section 12).

### 3.7 Runtime (built; see section 9)
- **The loop is plain Python, not LangGraph:** model → tools → model.
  - **`submit_result` called:** validate it, then end, or send the errors back.
  - **No tool call:** remind once, then fail.
  - **The cap is 40 tool calls** in total. Hitting it gives `step_limit_reached` plus partial results.
  - The loop plugs into the outer LangGraph later through a node wrapper. It can be turned into a LangGraph graph if the debugger or checkpointing is wanted.
- **LLM:** LangChain `init_chat_model`, with the model chosen in configuration. Start with `anthropic:claude-sonnet-5-5`. **API key only**, from the project `.env`.
  - Not a system-wide `ANTHROPIC_API_KEY`: Claude Code would then bill your usage to the API instead of your Pro plan.
  - The Pro account can't be used: LangChain needs an API key.
  - **From v0.2.0:** a system-wide model (`FLOW_LLM_MODEL`) plus an optional per-agent override (`AGENT3_LLM_MODEL`). No effort setting for now (section 12).
- **PowerMCP:**
  - **The bridge:** `langchain-mcp-adapters` wraps PowerMCP's 55 tools for the LLM and passes calls through. It's still PowerMCP doing the work.
  - **Launch:** Agent 3 launches **its own OpenDSS server per run** (stdio). The command and `POWERIO_MCP_ALLOWED_ROOTS` come from configuration (portable).
  - **One stateful session per run, shut down at the end.**
- **⚠ Critical:** `MultiServerMCPClient` is **stateless by default**. Every tool call opens a new session, which means a new server process, and the loaded circuit is lost. **Must** use `async with client.session(...)` plus `load_mcp_tools(session)`.
- **Agent 3 is `async`**, because the MCP adapter is.
- **Cost (Sonnet 5.5: $2 per million input tokens, $10 per million output), measured (2026-11-15, live pipeline runs on the 123-bus):**
  - **OK run:** $1.21–1.36 at 480–600 kW (four runs, 565k–644k input tokens); $1.41 at 3 MW (one run, 657k input tokens).
  - **Stop at the bus check** (`bus_not_found`, `phase_mismatch`): $0.18 (three runs, about 87k input tokens).
  - **Missing model file:** $0, because the preflight stops it before the LLM.
  - The stand-in estimate of about $2.85 (section 9) was too high, because the real LLM batches its tool calls into about 10 turns. The first estimate of $1–1.50 was about right. Run details: section 9, "Live runs".

## 4. Choices made during the build (please confirm)
1. **"Worst 10" is per label *and* per kind** (thermal, undervoltage, overvoltage), not per label alone.
   - **Why:** on the 123-bus feeder's placeholder ratings, thermal overloads of 100–270% crowd out voltage violations of a few hundredths of a pu. In the 3 MW test, 9 new overvoltages would otherwise have been mostly hidden behind 7 thermal rows.
   - **To change it:** one constant.
2. **The LLM's submission and the final result are separate models.**
   - **`AgentSubmission`** is what the LLM fills in.
   - **`GridResult`** adds the request echo, the tool-call count, the submission attempts and the model ID. **The runner fills these in, so the LLM can't misreport them.**
   - The runner can also build a `GridResult` itself, for `step_limit_reached` or when nothing was submitted.
3. **The validators check each label against its threshold.** E.g. a row marked `unchanged` that got worse by more than the threshold is rejected, and the error tells the LLM which label to use. This partly addresses the risk of the LLM doing the comparison arithmetic (section 6.3). It catches mislabels and inconsistencies, **not copying errors**. *(From v0.2.0 the labels are computed by code, and these validators stay as a safety check on that code's output; section 12.)*
4. **Caveats are coded** (code plus detail) rather than free text, so later agents and code can act on them.
5. **A missing model file is detected through the model summary.** `compile_opendss_file` reports success even when the file doesn't exist (OpenDSS only prints "not found" on the server's stdout). So step 1 checks `get_model_summary_records`: 0 buses → `model_not_found`.
6. **The charger bus's voltage comes from the LN voltage table.** `get_element_data` on a load returns its properties but no voltages, which was checked. The table is about 9k characters on the 123-bus, and it's also needed for the largest voltage drop.
7. **Thermal % comes from `get_current_loading_percent_records`.** The thermal violation tool returns currents in amps, not percentages. The procedure uses it to find the violating elements, then reads their % from the loading table (the highest value across terminals and phases).
8. **The voltage violation tool lists a whole bus** if any of its nodes violates, along with values for all its nodes. The procedure counts only node values actually outside the limits. In testing, node 83.1 at 1.0434 pu was listed beside the real violation at 83.2.

## 5. Reference numbers under tonight's settings (IEEE 123-bus, `IEEE123Master.dss`)
These were computed directly with the PowerMCP tool functions, using all of tonight's settings: charger at bus 60, 3-phase, 4.16 kV, power factor 1.0, `model=1`, Static control, LN 0.95–1.05, normal ratings.

| | Baseline | 600 kW at bus 60 | 3 MW at bus 60 |
|---|---|---|---|
| Feeder P (kW) | 3,615.24 | +623.4 | +3,249.5 |
| Losses (kW) | 95.98 | +35.0 | +254.0 |
| Min / max V (pu) | 0.9792 / 1.0500 | 0.9706 / 1.0436 | 0.9527 / 1.0562 |
| Thermal violations | 5 (l115, l3, l7, l10, sw1; placeholder ratings) | 3 new (l116, sw2, l52), 5 made worse | 7 new, 5 made worse |
| Voltage violations | 0 | 0 | 9 new overvoltages (150r and 149 at 1.0562, after reg1a tapped up to 1.05625; also 83.2, 1.2, 2.2) |
| Tap changes | — | none | 6 regulators |
| Largest drop | — | 83.1: −0.0094 pu | 63.1: −0.0265 pu |

The baseline matches the earlier blind test (3,615.2 kW, 96.0 kW, 0.9792 / 1.0500, 5 lines over). **The charger results differ from that test's** (+621 kW and +3,355 kW). The 600 kW difference comes entirely from that test's power factor of 0.98; the 3 MW one is not fully explained (section 10). **The answer key was regenerated under these settings** (`testing/answer_key.json`). The old 17 criteria were pulled and the useful ones carried over (section 9).

## 6. Notes and future work

### 6.1 Beyond the prototype (scope)
- **More phase configurations.** Add single-phase and others, inferring phases from the station type:
  - DC fast charger: three-phase
  - commercial Level 2: three-phase, balanced across the site
  - home Level 2: single-phase

  The Site Resolver might be involved. Single-phase gives about **4× the voltage drop** (123-bus sweep).
- **kV for single-phase:** three-phase loads take line-to-line kV, while a single-phase load takes the voltage it's actually connected across (line-to-neutral if wye). Write this into the procedure when single-phase is added.
- **Load model:** look into it properly. Constant power is the current assumption.
- **The `Vminpu` / `Vmaxpu` issue.** Below `Vminpu` (default 0.95) or above `Vmaxpu` (default 1.05), OpenDSS switches a load to constant impedance. The charger's power is then **understated during voltage sags**. Consider lowering `Vminpu` on the charger (e.g. 0.85). Deferred; the prototype keeps the default.
- **Power factor:** revisit 1.0. Real chargers run at about 0.95–0.99+, and a lower power factor adds reactive power draw.
- **Peak, stress and off-peak cases.** Add later: the 123-bus sweep showed the same charger can be fine off-peak and a problem at peak. No PowerMCP tool scales all loads at once.
  - **LoadMult gotcha:** OpenDSS's global load multiplier scales **every** load, the charger included, unless the charger has `status=fixed`. The earlier time-of-day run made exactly this mistake.
- **Emergency rating.** A charger used every day should be judged on the normal rating. The emergency rating could later help grade severity (over normal but under emergency = less severe) or support contingency studies. The tool supports `current_limit_type="emerg_amps"`.
- **Out of scope for now:**
  - **N-1 outage cases:** they matter less on radial feeders (PowerWF's workflow does them).
  - **Time-series studies:** PowerMCP only supports snapshots.
- **Caveats for the report:**
  - ANSI C84.1 applies at the customer's service point, while we measure on the primary feeder, upstream of service transformers. Some utilities therefore plan to a tighter band on the feeder.
  - Modelling the charger directly on the primary bus skips the service transformer.

### 6.2 What the LLM may do: revisit as a whole
- **Tools:** replace "all 55 tools" with a curated subset.
- **The hard rule:** currently procedure text only. **Enforce it later** through the wrapper, which can block or flag `edit_element`, `disable_elements_by_type` and `add_line_in_vsource`.
- **Recovery:** the full set of allowed recovery actions and attempt limits. Tonight's are placeholders.

### 6.3 Remaining LLM copying risk (after v0.2.0)
*(Rewritten 2026-11-15. Until v0.2.0 the LLM also did the comparison: matching rows, subtracting, labelling and counting. The risks of that, misaligned rows, wrong labels near the thresholds, miscounts and subtraction errors, are gone: `build_comparison` now does all of it in code, and the label validators (section 4.3) stay as a check on that code.)*
- **What the LLM still does by hand,** and what can go wrong:
  1. **Copying values** from tool output into the snapshots (feeder kW, losses, min and max V, charger-bus voltages, violation values, taps). A wrong digit or a swapped node passes the validators unless it breaks internal consistency (section 12, item 4).
  2. **Omitting a violation** from a list. The validators check that every listed violation really is outside its limit, not that the list is complete. Agent 4's C09 catches only the case where a list is empty but min or max V is past a limit; it doesn't catch one row missing out of several.
  3. **Picking the largest-drop node.** The LLM searches the two LN voltage tables (about 12k characters each on the 123-bus) for the node; code only computes the difference. A wrong pick is caught only by the checklist (K-checks), which runs in testing, not in normal runs.
- **What catches it now:** Agent 3's consistency validators, Agent 4's plausibility checks (code and LLM), and in testing the checklist against the independent answer key.
- **The fixes, in order:**
  1. **The provenance check** (section 6.6): code confirms every submitted number appears in a logged tool result. **Needs the transcript to keep full tool results;** it currently keeps only the first 4,000 characters of each (section 12).
  2. **The wrapper** (section 6.5): tool results saved as artifacts, and the values extracted by code, so the LLM points to artifacts instead of copying.
- *(The earlier "middle step", a `compare_violations` helper tool, is superseded by `build_comparison`.)*

### 6.4 Ending the run: future options
- **Fallback to option B:** if the LLM never calls `submit_result`, fill the output from the transcript with `with_structured_output` instead of failing.
- **A separate counter** for validation and formatting failures, distinct from grid recovery attempts.
- **Option B itself, rejected for now, for the record:** a separate structured-output step after the loop.
  - **For:** it formats more reliably.
  - **Against:** it's really two LLM roles, it can't go back for missing evidence, it's more prone to copying errors from a long transcript, and it costs two calls.

### 6.5 Wrapper stage (next after the core works)
- **The wrapper itself:** on the client side, it saves every tool result (with its arguments) as an artifact under `runs/<run_id>/attempt_N/`. Small results go back to the LLM in full; large ones as a summary plus an artifact ID. PowerMCP stays untouched.
- **Still to decide:**
  - artifact naming and layout
  - the size threshold for "large"
  - the pointer format
  - the extraction code
- **Traceability:** run facts already record the procedure version and settings. With the wrapper, the run folder holds the full record.

### 6.6 Other possible improvements
- **An `improved` label:** "unchanged" currently also covers violations that got better but are still there (e.g. 112% → 108%).
- ~~**A pre-flight check in code**~~ **Done** in the runner (section 9).
- ~~**OpenDSS prints to stdout.**~~ **Confirmed and fixed** with `mcp_stdio_filter.py` (section 9).
- **Prompt caching** to cut the cost of long runs: Agent 3 is about 95% of a full run's cost, **$1.21–1.41 per OK run as measured** (section 3.7). The procedure, tool schemas and earlier results are resent on every turn.
- **Cost of `get_pd_elements_records`:** it's used only to find capacitor names, and it returns every element (about 12k characters on the 123-bus). A cheaper lookup would help on larger feeders.
- **A provenance check (later):** code confirms that every submitted number appears in a logged tool result (from the transcript), and sends any miss back to the LLM. It's a cheap way to catch copying errors before the wrapper exists.

## 7. Verified tool behaviour (123-bus and 13-bus, 2026-11-02)

| Tool | What it returns | Size (123-bus) |
|---|---|---|
| `compile_opendss_file(dss_file, force_recompile)` | load status. ⚠ Reports success even if the file is missing. Rejects paths outside the allowed folders. | small |
| `get_model_summary_records` | counts of buses, lines, capacitors…; line min and max normal amps (both 400 = placeholders) | ~0.4k chars |
| `get_buses_records` | per bus: `nodes`, `kv_base` (**line-to-neutral**), connected loads and lines | ~21k chars |
| `get_regcontrols_records` | regulator controls; `transformer` = the regulated transformer | ~2k |
| `get_transformers_records` | per transformer: `tap`, `maxtap`, `mintap` | ~5k |
| `get_pd_elements_records` | all power-delivery elements (capacitor names are among them) | ~12k |
| `solve_snapshot(control_mode, max_iterations, max_control_iter)` | `converged`, `control_iterations`, `control_iteration_limit_hit` | small |
| `get_results_summary_records` | feeder P and Q, losses P and Q, max and min V (**no location**) | ~0.3k |
| `get_violation_voltage_ln_nodes_records(v_min_pu, v_max_pu)` | buses with any node out of limits, **with all their node values** | small to moderate |
| `get_violation_currents_elements_records(current_limit_type)` | violating elements, with **currents in amps** | ~1k |
| `get_current_loading_percent_records(current_limit_type)` | % loading for every element, per terminal and phase | ~17k |
| `get_voltage_mag_ln_nodes_records` | LN voltage per bus and node | ~9k |
| `get_element_data(class, name)` | all properties of one element (a load: **no voltages**; a capacitor: `states`) | ~1k |
| `is_element_in_model(class, name)` | `in_model` true or false | small |
| `add_element(class, name, properties)` | adds a new element; clears the solution | small |

Also: the violation tools default to **0.95 / 1.05** in the current source, although their descriptions still say 1.04. The design doc has been corrected.

## 8. Next steps
*(Rewritten 2026-11-15. The earlier list (set up, read the transcripts, the 123-bus baselines, v0.2.0, the remaining live cases) is done; see sections 9, 10 and 12.)*
1. **The provenance check** (section 6.6). It needs the transcript to keep full tool results (section 6.3).
2. **The wrapper stage** (section 6.5).

## 9. Runner and checklist: what was built, tested and found (2026-11-02)

### How to run it
With the Agent 3 environment active (setup in `README.md`), from the repo root, as modules.

| Command | What it does | Cost |
|---|---|---|
| `python -m pytest agent3/testing -q` | Offline tests (58 since 2026-11-09) | free |
| `python -m agent3.testing.checklist --mode standin` | Full checklist with the scripted stand-in (tests the plumbing) | free |
| `python -m agent3.testing.checklist --mode live --cases ok_600` | One live case with Claude | about $1.21–1.36 |
| `python -m agent3.testing.checklist --mode live --cases ok_3000 bad_bus phase_bus missing_file` | The other live cases | about $1.77 (`ok_3000` $1.41, each bus case $0.18, `missing_file` $0) |
| `python -m agent3.testing.checklist --mode live` | All 5 cases plus the reset check | about $3.0–3.1 |
| `python -m agent3.run_case --bus 60 --kw 600 --standin` | One run by hand with the stand-in; prints a summary and the run folder | free |
| `python -m agent3.run_case --bus 60 --kw 600` | One live run by hand | about $1.21–1.41 (an OK case) |

*The checklist report doesn't print costs. The live checklist figures come from pipeline runs of the same Agent 3 cases (section 3.7), so for a checklist run they're estimates.*

**Where runs go** (since 2026-11-08; `runs/` is ignored by git):

| Folder | What's in it |
|---|---|
| `runs/<run_id>/agent3/` | **System runs** (e.g. `run_case`), with `transcript.jsonl` |
| `runs/tests/checklist_<mode>_<stamp>/` | **One checklist session:** `report.md`, `report.json` and its case runs |
| `runs/tests/pytest/` | Older pytest runs, moved here on 2026-11-08. New pytest runs go to pytest's temporary folder (`tmp_path_factory`) and are cleaned up automatically |
| `runs/archive/v0.1.0/` | The old `agent3/runs/`, moved untouched |

Run IDs keep their format (`<UTC stamp>_<hex>`). `run_grid_agent` takes an optional `runs_root`, which defaults to `runs/`. **Since 2026-11-09 it also takes an optional `run_dir`,** the exact transcript folder; the Orchestrator uses it for `runs/<run_id>/agent3/attempt_N/` on reruns. Without it, the folder is `<runs_root>/<run_id>/agent3/` as before.

**Test cases:**

| Case | Charger | Expected result |
|---|---|---|
| `ok_600` | 600 kW at bus 60 | `ok` |
| `ok_3000` | 3 MW at bus 60 (stress case) | `ok`, with new violations |
| `bad_bus` | bus 999 (doesn't exist) | `bus_not_found` |
| `phase_bus` | bus 26 (only 2 phases) | `phase_mismatch` |
| `missing_file` | a file that doesn't exist | `model_not_found` |

### The 11 checks for each OK case

| ID | Check |
|---|---|
| K01 | Status is `ok` |
| K02 | Baseline numbers match the answer key (feeder kW ±3, losses ±2 kW, min/max voltage and charger-bus voltage ±0.002 pu) |
| K03 | With-charger numbers match the answer key (same tolerances) |
| K04 | The change in feeder kW matches (±3 kW) |
| K05 | Run facts: both solves converged, the charger was confirmed in the model, the bus has 3 phases, the charger kV is correct (4.16) |
| K06 | Violation counts per label and kind match exactly |
| K07 | Every violation has the right label (new / made worse / unchanged / resolved) |
| K08 | Regulator tap changes match |
| K09 | The required caveats are present (placeholder line ratings, no service transformer, assumed power factor) |
| K10 | Only allowed tool calls were made: no grid changes other than adding or fixing the charger |
| K11 | The run stayed within the 40-call cap |

**Failure cases (F01–F05):** the right status, the right failed stage, a one-line reason, only allowed tool calls, and (for the two bus cases) nothing solved or added before the bus check. **Reset (R01):** when both OK cases are run together, their baselines must match.

**First live result (2026-11-02, `claude-sonnet-5-5`):** `ok_600` passed all 11 checks, with 32 tool calls and 1 submission.

### Live runs (2026-11-15, `claude-sonnet-5-5`)
*Dates are Toronto time. The run IDs are UTC, so they read 2026-11-16.*

**The full live checklist passes 37/37** in one session (`runs/tests/checklist_live_20261116T011806Z/`), including R01 (the two OK cases gave the same baseline). Both OK cases used 32 tool calls and 1 submission. Each failure case stopped at the right stage (`bus_check`, or `compile` for the missing file) with nothing solved or added first.

**Earlier the same evening, each remaining case passed in its own session:**

| Case | Result | Session |
|---|---|---|
| `ok_3000` | 11/11 (32 calls, 1 submission; counts, labels and the 6 tap changes match the key) | `checklist_live_20261116T010912Z` |
| `bad_bus` | 5/5 | `checklist_live_20261116T011040Z` |
| `phase_bus` | 5/5 | `checklist_live_20261116T011102Z` |
| `missing_file` | 4/4 (F05 applies only to the bus cases) | `checklist_live_20261116T011142Z` |

**Pipeline runs** (`python -m agent1.run`; Agent 3's part; full details in the Orchestrator contract §6):

| Run | Case | Agent 3 status | Input / output tokens | Agent 3 cost |
|---|---|---|---|---|
| `20261109T111420Z_46a68d` | 600 kW, bus 60 | `ok` | 634,432 / 4,992 | $1.32 |
| `20261116T002931Z_1c652a` | 600 kW, bus 60 | `ok` | 564,852 / 7,544 | $1.2051 |
| `20261116T012717Z_9a4eb4` | 600 kW, bus 60 | `ok` | 644,349 / 7,519 | $1.3639 |
| `20261116T005330Z_110742` | 480 kW, bus 60 | `ok` | 638,134 / 5,811 | $1.3344 |
| `20261116T012517Z_986c68` | 3 MW, bus 60 | `ok` (downstream: bad on 150r.2) | 656,998 / 10,089 | $1.4149 |
| `20261116T005248Z_37182c` | bus 26 (demo mode) | `phase_mismatch` | 87,296 / 688 | $0.1815 |
| `20261116T012954Z_c00df5` | bus 26 | `phase_mismatch` | 87,281 / 681 | $0.1814 |
| `20261116T013027Z_0cd7ed` | bus 999 | `bus_not_found` | 87,294 / 591 | $0.1805 |
| `20261116T013055Z_66e420` | missing model file | `model_not_found` (preflight, no LLM call) | — | $0 |

*The checklist report doesn't print costs, so the checklist sessions above have none recorded.*

### What the checklist checks (37 checks)
- **Two OK cases** (600 kW and 3 MW at bus 60), 11 checks each:
  - status `ok`
  - baseline and with-charger numbers within tolerance (3 kW, 2 kW for losses, 0.002 pu)
  - the change in feeder kW
  - run facts: converged, charger confirmed, bus nodes, charger kV
  - violation counts
  - violation labels
  - regulator tap changes
  - required caveats
  - **only allowed tool calls (no grid changes)**
  - within the 40-call cap
- **Three failure cases**, each checked for the right status, the right stage and a reason:
  - **bus 999:** expect `bus_not_found`
  - **bus 26, which has nodes [1, 3]:** expect `phase_mismatch`
  - **missing file:** expect `model_not_found`

  For the two bus cases, the checklist also checks that **nothing was solved or added before the bus check**.
- **Reset:** two back-to-back runs give the same baseline.
- **Carried over from the old 17 criteria:** the allowed-tools check, the preflight and the reset check.
- **Dropped:** "limits passed on every call". It's redundant while PowerMCP's default (0.95/1.05) matches ours. Add it back if the configured limits ever differ from the tool default.
- **The answer key is regenerated independently** by `testing/reference.py`, which calls the PowerMCP functions directly with no LLM.

### Tested here (no API key available)
- **23 offline tests pass:**
  - the loop rules: one reminder then failure; failure after 3 invalid submissions; invalid-then-valid accepted on the second attempt; the 40-call cap; LLM errors returned as a failure
  - the preflight: missing file, a missing referenced file, a file outside the allowed folders
  - **the request as it would be sent to Anthropic,** built from a real conversation with all 56 tool schemas, and every tool call answered
  - **the checklist itself** catches a wrong number, a wrong label, a missing caveat, a grid-changing call, a wrong status and differing baselines, and still allows fixing the charger
- **The checklist passes 37/37 with the scripted stand-in through the real PowerMCP server,** run from a clean environment built from `requirements.txt`.
- **A live run with a deliberately invalid key** reached Anthropic's API (401) and came back as a clean `unexpected_error` result. So model selection and the request path work up to authentication.
- **Not tested here: an actual LLM run.** The stand-in proves the plumbing, not whether Claude follows the procedure. That's the live run on your machine. *(Since done: see "Live runs" above.)*

### Found during the build
1. **⚠ PowerMCP and Agent 3 need two separate Python environments.** PowerMCP requires `mcp>=2`; `langchain-mcp-adapters` (latest, 0.3.2) requires `mcp<2`. Agent 3 launches the server with PowerMCP's own Python (`AGENT3_MCP_COMMAND`), so this works. A client using mcp 1.30 talking to a server using mcp 2.3 was verified.
2. **⚠ OpenDSS prints plain text on the MCP channel.** At shutdown the engine writes "Actor 1 terminated" to stdout, which crashed the MCP client after an otherwise complete run (the risk flagged in section 6.6). It's fixed on our side with `mcp_stdio_filter.py`: it forwards only JSON lines to the client and moves everything else to stderr. PowerMCP is untouched. It can be switched off with `AGENT3_FILTER_SERVER_STDOUT=false`.
3. **Estimated cost (stand-in, superseded):** the stand-in's run makes **32 model calls** (one tool call per turn), and the context grows from about 10k to about 65k tokens: about 1.4 million input tokens, or about $2.85 per OK run. **Superseded by the measured live runs** ($1.21–1.41 per OK run, section 3.7): the real LLM batches its calls into about 10 turns.
   - **Prompt caching** would cut most of the cost, since the procedure, tool schemas and earlier results are resent on every call. It's the obvious next optimisation.
4. **Preflight in code** (agreed): a missing model file, referenced files that don't exist, or a path outside the allowed folders now returns `model_not_found` **without starting the LLM**. Missing PowerMCP tools are also caught before any LLM call.
5. **LLM errors** (bad key, no credits, network, rate limits) return `unexpected_error` with the reason, instead of crashing. Since 2026-11-09 they also set `llm_call_failed` (section 12).
6. **Each run gets its own folder**, `runs/<run_id>/`, holding a transcript of every model turn and tool call. The checklist's allowed-tools check reads from it. This is a log only, not the wrapper.

## 10. Open items
- ~~**The two 123-bus baselines**~~ **Closed 2026-11-08 (Taha's decision): keep free regulators** (`IEEE123Master.dss`, Static control) **as the study baseline.**
  - **Reason:** the 123-bus is only a test feeder. On a real feeder there's no published ground truth, only the calculated baseline. So checking plausibility (Agent 4) is the safeguard, not matching a published solution. The fixed-tap IEEE solution isn't used as a check.
  - **The facts, kept for the record:**
    - **Taha's standalone run** used `Run_IEEE123Bus.DSS`, which fixes the taps at the published IEEE values (+7, −1, 0, −1, +8, +1, +5): 3,621.6 kW, 1,323.9 kvar, 95.3 kW losses, 0.9858–1.0437 pu.
    - **PowerMCP and Agent 3**, with free regulators (reg1a settles at +6): 3,615.2 kW, 1,311.5 kvar, 96.0 kW, 0.9792–1.0500 pu.
    - Both were reproduced exactly.
- **The 600 kW answer-key difference** from the old blind test is fully explained by its power factor of 0.98. The **3 MW** difference is not: it gives +3,260.7 kW at power factor 0.98, against +3,355 kW in the old key, so that case differed in some other way.

## 11. References
- **The 0.95–1.05 pu band:**
  - **Main basis:** the NY DPS interconnection study criteria (overvoltage < 105%, undervoltage > 95%, at primary nodes, compared with and without the new system, regulators in service): https://dps.ny.gov/itwg-cesir-analysis-evaluation-initiative-v5-industry-followup
  - **ANSI C84.1, 120–600 V service:** Range A 114–126 V, Range B 110–127 V on a 120 V base. Quoted from C84.1-2011 in USDA RUS Bulletin 1724D-113: https://rd.usda.gov/sites/default/files/UEP_Bulletin_1724D-113.pdf
  - **ANSI C84.1, service above 600 V** (2.4–34.5 kV): Range A 97.5–105%, Range B 95–105.8%. Pacific Power Engineering Handbook 1C.2.1: https://www.pacificpower.net/content/dam/pcorp/documents/en/pp-rmp/power-quality-standards/1C_2_1_PF.pdf
  - Vermont Electric Cooperative planning criteria (114 V = 0.95 pu, 126 V = 1.05 pu): https://vermontelectric.coop/client_media/files/VEC_Planning_Criteria_07122024.pdf
  - Sandia (OSTI 1107705), an OpenDSS hosting-capacity study using ANSI Range A and 100% of the normal line rating: https://www.osti.gov/servlets/purl/1107705
  - PG&E, Voltage Tolerance: https://PGE.com/assets/pge/docs/contact-us/report-an-issue/Voltage_Tolerance.pdf
- **OpenDSS Load properties** (`conn` defaults to wye; `model=1` constant power is the default; `Vminpu` / `Vmaxpu` revert the load to constant impedance): https://opendss.epri.com/Properties7.html
- **Agent Skills format:** agentskills.io (open standard, December 2025).
- **LangChain MCP adapters, stateful sessions:** https://docs.langchain.com/oss/python/langchain/mcp
- **Claude API pricing:** https://platform.claude.com/docs/en/about-claude/pricing

## 12. Changes in v0.2.0 (decided and made 2026-11-08)

They were made by a Claude Code agent from the prompt `agent3_v0.2.0_changes_prompt.md`, before Agent 4 is built.

**Verified (free checks only, no LLM call):**
- **`pytest`:** 52 passed. This includes `build_comparison` reproducing the answer key's counts, labels, feeder-kW change and tap changes for both 600 kW and 3 MW, independently of the test-side reference, and the stand-in's real 123-bus submissions passing V1–V8.
- **The stand-in checklist:** 37/37, with a clean exit.
- **The `submit_result` schema:** 10,615 → 8,971 characters, about 15% smaller.
- **The first live run under v0.2.0** (`ok_600`, `claude-sonnet-5-5`): **11/11**, with 32 tool calls in **10 model turns** (the LLM batches calls), 1 submission and no validation rejections.
  - **Values were copied at full precision.**
  - **Thermal %** was taken as the highest across terminals, as the procedure says.
  - **The charger kV of 4.16 is exact,** not rounded: `kv_base` is 4.16/√3.
- **Found in that run's transcript:**
  - **The transcript keeps only the first 4,000 characters of each tool result** (the full size is recorded in `result_chars`). A later provenance check (section 6.6) can't use it as it stands, because large results are cut off.
  - **The biggest results:**

| Tool | Characters |
|---|---|
| `get_buses_records` | 48,662 (the 21k estimate in section 7 was too low) |
| `get_pd_elements_records` | 27,752 |
| `get_current_loading_percent_records` | 26,838, read twice |
| `get_voltage_mag_ln_nodes_records` | 12,115, read twice |

  - **In total,** the run received about 191k characters of tool output. These are the targets for the wrapper stage and for prompt caching.

- **Later on 2026-11-08:** test runs were separated from system runs (section 9). One new test checks the separation, making **53**. pytest and the stand-in checklist (37/37) both passed after the change.

**Found during the change:**
- The restructure had dropped `import sys` from `checklist.py`. Earlier stand-in runs printed 37/37 and then crashed on exit. It's fixed now.
- V2 needed no tolerance: the summary min/max and the LN table use the same per-node voltages. The tightest margin in the reference data is 0.0023 pu.
- `AGENT3_LLM_MODEL` didn't work before v0.2.0. It does now.
- The test-side reference `compare.py` still rounds the charger kV. It's frozen behind the answer key, and K05 allows ±0.01.
- **The agent's own choices:**
  - all validation errors are reported in one message
  - V8 reads the limits from the validation context, or from `request` when a result is loaded from JSON
  - a `GridResult` validator requires a comparison if and only if the status is `ok`
  - if the comparison code fails, the partial results are kept

**What changed.** The principle: the LLM stays the **operator and investigator**. It runs the procedure, chooses which tools to read, works out the charger kV, handles recovery, digs into odd results, decides failure status, stage and reason, and writes the caveats. Code becomes the **calculator and auditor**: changes, labels, counts and consistency checks.

1. **No rounding.** Values are copied exactly as the tools return them. This removes the "round to 4 decimals" instruction for `charger_kv_ll`.
2. **Full violation lists in each snapshot,** replacing the LLM-written counts and table:
   - **voltage:** node, kind, value
   - **thermal:** element, % loading
3. **The comparison is computed by code** from the two snapshots:
   - the changes in feeder kW, kvar and losses
   - the change in charger-bus voltage
   - tap and capacitor changes
   - labels, counts, and the worst 10 per label and kind

   The LLM still reports the **largest voltage drop** (node, baseline V and with-charger V) from the two LN tables; code computes the difference.
4. **Internal-consistency validators move into Agent 3.** Errors go back to the LLM inside its 3 attempts:
   - **Signs:** feeder kW > 0 and losses ≥ 0.
   - **Charger-bus voltage within range:** min V ≤ every charger-bus node V ≤ max V.
   - **Swap check:** feeder kW rose with the charger.
   - **Losses rose,** unless taps or capacitors changed. Then a new `losses_decreased` caveat is required.
   - **Required run facts** are filled in for `ok`. A missing largest drop needs a `value_unavailable` caveat.
   - **Each listed violation is actually outside its limit,** with no duplicates.
5. **Settings:** `FLOW_LLM_MODEL` system-wide, with `AGENT3_LLM_MODEL` as an optional override. No effort setting.
6. **The procedure version** goes to 0.2.0.
7. **`SKILL.md`'s intro** now says "…solve again; the comparison is computed by code".

**Not in v0.2.0:**
- the C06 field (the largest relative voltage change; deferred with Agent 4's C06)
- the provenance check (section 6.6)
- the wrapper (section 6.5)

### Changes after v0.2.0 (phase 4 of the pipeline build, 2026-11-09; approved by Taha)
Two small changes to Agent 3, made for the Orchestrator. The procedure (SKILL.md), the LLM's schema (`AgentSubmission` / `submit_result`) and the answer key are unchanged.
1. **A structured marker for LLM-call failures: `GridResult.llm_call_failed`** (true / false, default false).
   - **Set by the runner, never by the LLM:** true only when the LLM call itself failed (API, credits, network, rate limit). It's not part of `AgentSubmission`, so it isn't in the `submit_result` schema.
   - **A validator allows it only with status `unexpected_error`.**
   - **Why:** `unexpected_error` with `failed_stage = agent_loop` also covers no submission after the reminder, a bad server command and missing tools. The Orchestrator retries only real LLM-call failures (rule `R-A3-UNEXPECTED-LLM-CALL`). Before this field, it would have had to match the reason text, which a rewording would silently break.
   - **Old results still load,** since the field defaults to false.
2. **An optional `run_dir` argument to `run_grid_agent`.** If given, it's the exact folder for the transcript. The Orchestrator passes `runs/<run_id>/agent3/attempt_N/` for a rerun, so nothing is overwritten. Without it, the behaviour is unchanged (`<runs_root>/<run_id>/agent3/`).

**Verified (free checks only):** pytest 58 passed: the 53 earlier tests unchanged, plus 5 new ones. They check that the marker is set on an LLM failure, isn't set on other `agent_loop` failures, is only valid with `unexpected_error`, and isn't in the LLM's schema; and that `run_dir` overrides the folder. The stand-in checklist: 37/37.