# Agent 3 (Grid Agent): Design Record

2026-11-02 · Taha Riyaan (with John Lopes) · v0.2.0 (2026-11-08; changes in section 12), plus two small changes for the Orchestrator on 2026-11-09 (end of section 12) · **v0.3.0 (2026-11-16): the tool-result wrapper, section 13** · v0.3.1 (2026-11-16): tool-call budget 70; 8500-node tests (end of section 13) · **v0.3.2–0.3.3 (2026-11-16): voltage levels, charger `status=fixed`, load levels, control-iteration limit 100; section 14** · **v0.3.4 (2026-11-22): the bus check moves into the code preflight (with Agent 2's removal); section 15** · **2026-11-23: prompt caching (runner only; procedure 0.3.4 unchanged); section 16** · **v0.4.0 (2026-11-30 to 2026-12-06): business Level 2 per wire pair and service transformers; section 17** · **v0.4.1 (2026-12-16): the with-station solve starts from the baseline's settled state (Option B); section 18** · last edited 2026-12-21

This is the complete record of what was decided for Agent 3, what has been built, and everything noted for the future. For system-wide decisions, see `claude/EV_Siting_Design_Decisions.md`, which is protected and authoritative.

---

## 1. What Agent 3 is

- **Role:** given a feeder model, a bus and a charger, it solves the feeder **without** the charger (baseline), adds the charger, solves **again**, and compares the two. It reports **facts only**. *(Since v0.4.0, section 17: code plans how the station connects, through a transformer to a building bus, and writes a station model; the LLM compiles that model instead of adding a charger.)*
- **Checking the bus** (it exists, it has three phases): **Agent 3's code preflight, since v0.3.4 (2026-11-22; section 15)**, before any LLM call. This was Agent 2's job in the design; Agent 2 has been removed (Orchestrator contract §2.2).
- **Not its job:**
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
| `runner.py` | The plain loop (`submit_result`, the 3-attempt counter for failed submissions, one reminder, the tool-call cap: 40, raised to 70 in v0.3.1), preflight (since v0.3.4 also the bus check, `bus_preflight`), one stateful PowerMCP session, LLM errors returned as a failure result, and a log of every model turn and tool call. **Since 2026-11-23 also prompt caching** (`with_prompt_cache`, section 16) |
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
- **Prototype charger:** three-phase, wye, **constant power** (`model=1`), **power factor 1.0** set explicitly (the OpenDSS default of 0.88 is a generic mixed-load value). **Since v0.3.2: `status=fixed`,** so a load multiplier doesn't scale it (section 14).
- **kV:** Agent 3 reads it from the model (`get_buses_records`), not from the input. **`kv_base` is line-to-neutral**, so a three-phase charger takes kV = `kv_base × √3`. This was verified: 2.4018 → 4.16 kV.
- **Voltage band:** 0.95–1.05 pu, line-to-neutral, from configuration. It's passed to the tools every time.
  - **The basis** is ANSI C84.1 Range A (114–126 V on a 120 V base), applied at every node on the feeder (section 11). *(Basis changed 2026-12-21.)*
  - **On ANSI C84.1:** the familiar 0.95–1.05 ("Range A") is ANSI's band for **120–600 V service**. For service above 600 V, ANSI's Range A is 97.5–105% (Pacific Power handbook, section 11). Applying the 120–600 V band at every node, primary nodes included, follows the Sandia hosting-capacity study (section 11). *(Updated 2026-12-21.)*
  - **Since v0.3.2 (2026-11-16), each node has a level** from ANSI C84.1's system-voltage classes: **service** (≤ 1 kV line-to-line; basis ANSI Range A at the service point, 114–126 V), **primary** (> 1 kV and < 100 kV; the same ANSI C84.1 Range A limits applied) and **not assessed** (≥ 100 kV; outside a distribution study). The same band applies at service and primary. Section 14.
- **Thermal limit:** 100% of the **normal** rating (`norm_amps`, also the tool's default), the threshold the Sandia hosting-capacity study uses for lines (section 11).
- **Charger name:** supplied by the orchestrator. If it's missing, Agent 3 uses `ev_charger_<bus>`. If the name is already taken, Agent 3 adds `_2`, `_3`, … and records a caveat.

### 3.2 Study setup
- **Background load:** the feeder file's built-in load, used in both runs.
- **Regulators:** in service (taps move). Basis: OpenDSS default control mode (Static).
- **Baseline vs with-station comparison:** follows the same baseline / with-load / re-solve sequence as PowerWF's Grid Impact Evaluation workflow.
- **Solver:** defaults (`max_iterations` 15, `max_control_iter` 10). **Since v0.3.3: `max_control_iter` 100 on every solve** (`AGENT3_MAX_CONTROL_ITER`, a placeholder; precedent: the IEEE 9500 master). Section 14.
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
  - **Invalid:** the errors go back to the LLM. Code allows **3 failed submissions**, counted on their own. The 3 attempts per problem (section 3.3) are an instruction in `SKILL.md`, not counted by code. *(Corrected 2026-12-21.)*
- **No submission:** if the LLM stops without calling `submit_result`, it gets one reminder (cheap), then the run returns a failure status.

### 3.5 Output (`AgentSubmission` → `GridResult`)
*(Since v0.3.0 the LLM submits pointers to saved tool results, and code fills every value below. The old submission content is now called `GridFacts`, and the `GridResult` JSON is unchanged apart from added optional fields. See section 13.)*
*(Since v0.2.0, the snapshots hold **full violation lists** instead of counts, and the `comparison` is **computed by code** and sits in `GridResult` rather than being submitted by the LLM. See section 12.)*
- **`status`:**
  - `ok`
  - the failures: `model_not_found`, `compile_failed`, `bus_not_found`, `phase_mismatch`, `charger_add_failed`, `base_not_converged`, `charger_not_converged`, `unexpected_error`
  - `step_limit_reached`, set by the runner
  - **Since v0.3.4:** `bus_not_found` and `phase_mismatch` (stage `bus_check`) are set only by the code preflight. The LLM's submission schema no longer offers them or the `bus_check` stage (section 15). `GridResult` / `GridFacts` keep them.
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
*(This is the v0.2.0 procedure. In v0.3.0 (section 13): the LLM notes artifact IDs instead of copying values, `get_violation_currents_elements_records` is no longer called, and step 9 (largest drop) is done by code.)*
1. **Load the model:** compile, then check the model summary.
2. **Check the bus:** exists, has three phases, read its kV. Then list the regulators and capacitors. This comes **before** any solve. *(Since v0.3.4, 2026-11-22: the exists / three-phase check is done by the code preflight and removed from the procedure; the LLM still reads the bus's kV and lists regulators and capacitors. Section 15.)*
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
  - **The cap is 70 tool calls** in total (40 until v0.3.1; `AGENT3_MAX_TOOL_CALLS`). Hitting it gives `step_limit_reached` with no snapshots: only the connection plan is returned, and the tool results stay in the run folder. *(Corrected 2026-12-21.)*
  - The loop plugs into the outer LangGraph later through a node wrapper. It can be turned into a LangGraph graph if the debugger or checkpointing is wanted.
- **LLM:** LangChain `init_chat_model`, with the model chosen in configuration. Start with `anthropic:claude-sonnet-5-5`. **API key only**, from the project `.env`.
  - Not a system-wide `ANTHROPIC_API_KEY`: Claude Code would then bill your usage to the API instead of your Pro plan.
  - The Pro account can't be used: LangChain needs an API key.
  - **From v0.2.0:** a system-wide model (`FLOW_LLM_MODEL`) plus an optional per-agent override (`AGENT3_LLM_MODEL`). No effort setting for now (section 12).
  - **Since 2026-11-23: prompt caching** on the direct Anthropic API (`AGENT3_PROMPT_CACHE`, default true). Other providers get nothing added. Section 16.
- **PowerMCP:**
  - **The bridge:** `langchain-mcp-adapters` wraps PowerMCP's 55 tools for the LLM and passes calls through. It's still PowerMCP doing the work.
  - **Launch:** Agent 3 launches **its own OpenDSS server per run** (stdio). The command and `POWERIO_MCP_ALLOWED_ROOTS` come from configuration (portable).
  - **One stateful session per run, shut down at the end.**
- **⚠ Critical:** `MultiServerMCPClient` is **stateless by default**. Every tool call opens a new session, which means a new server process, and the loaded circuit is lost. **Must** use `async with client.session(...)` plus `load_mcp_tools(session)`.
- **Agent 3 is `async`**, because the MCP adapter is.
- **Cost (Sonnet 5.5: $2 per million input tokens, $10 per million output), measured (2026-11-15, live pipeline runs on the 123-bus):**
  - **OK run:** $1.21–1.36 at 480–600 kW (four runs, 565k–644k input tokens); $1.41 at 3 MW (one run, 657k input tokens).
  - **Stop at the bus check** (`bus_not_found`, `phase_mismatch`): $0.18 (three runs, about 87k input tokens). **$0 since v0.3.4:** the code preflight stops it before the LLM (section 15).
  - **Missing model file:** $0, because the preflight stops it before the LLM.
  - The stand-in estimate of about $2.85 (section 9) was too high, because the real LLM batches its tool calls into about 10 turns. The first estimate of $1–1.50 was about right. Run details: section 9, "Live runs".
  - **v0.3.0 (the wrapper), measured 2026-11-16:** **$0.41** for one live `ok_600` run (187,705 input, 2,987 output tokens), about 70% less than v0.2.0. The figures above are for v0.2.0. Details: section 13. On the IEEE 8500-node feeder: **$0.4785** (219,818 / 3,885 tokens), 43 calls in 9 turns.
  - **With prompt caching, measured 2026-11-23:** **$0.1202** on the 123-bus 600 kW case and **$0.1639** on the 8500 (−70% on both; cache reads $0.10 and 5-minute writes $2.50 per million). Section 16.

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
5. **A missing model file is detected through the model summary.** `compile_opendss_file` reports success even when the file doesn't exist (OpenDSS only prints "not found" on the server's stdout). So step 1 checks `get_model_summary_records`: 0 buses → `model_not_found`. *(Since v0.3.4 the code preflight does this check first; section 15.)*
6. **The charger bus's voltage comes from the LN voltage table.** `get_element_data` on a load returns its properties but no voltages, which was checked. The table is about 9k characters on the 123-bus, and it's also needed for the largest voltage drop.
7. **Thermal % comes from `get_current_loading_percent_records`.** ~~The thermal violation tool returns currents in amps, not percentages.~~ **Corrected 2026-11-16:** the violation tool returns **% loading** too. It builds the same loading table and keeps the rows over 100% (strictly), checking only Terminal1 on transformers (verified in the py-dss-toolkit source and on the dump: an exact match on every value). Until v0.3.0 the procedure used it to find the violating elements, then read their % from the loading table. **Since v0.3.0, code takes thermal violations from the loading table alone** (section 13).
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
- **More phase configurations** *(single-phase chargers: medium priority, 2026-11-22)*. Add single-phase and others, inferring phases from the station type:
  - DC fast charger: three-phase
  - commercial Level 2: three-phase, balanced across the site
  - home Level 2: single-phase

  Single-phase gives about **4× the voltage drop** (123-bus sweep). The preflight's three-phase rule (section 15) would need to follow the charger's phases.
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
**✅ Resolved in v0.3.0 (section 13).** Code now fills every value from the saved tool results, and the LLM only points to them, so risks 1–3 below are gone. A wrong pointer is caught by the pointer, state, limits and headline checks. Risk 3 had actually happened: the live 480 kW run (`20261116T005330Z_110742`, v0.2.0) reported the largest drop at 63.1, where code finds 83.1 (−0.007468 pu). The record of v0.2.0 follows.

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

### 6.5 Wrapper stage
**✅ Built in v0.3.0 (section 13).** All four open points are decided there: artifact naming and layout (`artifacts/A<NNN>_<tool>.json`), the size threshold (8,000 characters, a placeholder), the pointer format (artifact IDs per snapshot slot) and the extraction code (`agent3/extract.py`). The run folder now holds the full record of every tool result.

### 6.6 Other possible improvements
- **An `improved` label:** "unchanged" currently also covers violations that got better but are still there (e.g. 112% → 108%).
- ~~**A pre-flight check in code**~~ **Done** in the runner (section 9); **extended to the bus check in v0.3.4** (section 15).
- ~~**OpenDSS prints to stdout.**~~ **Confirmed and fixed** with `mcp_stdio_filter.py` (section 9).
- ~~**Prompt caching**~~ **Done 2026-11-23 (section 16):** Agent 3 −70% ($0.41 → $0.12 on the 123-bus; $0.55 → $0.16 on the 8500). **A curated tool list stays open** *(low priority, high effort; section 6.2)*: with caching, the 55 schemas are resent at the cache-read rate, so trimming them now saves little; its value is mainly in limiting what the LLM may call.
- ~~**Cost of `get_pd_elements_records`**~~ **Resolved in v0.3.0:** the LLM gets a view with only the capacitor names (27,752 → 127 characters). The full result is on disk.
- ~~**A provenance check**~~ **Dropped in v0.3.0:** the LLM no longer copies numbers. The 8 headline numbers it still writes are checked exactly against the pointed artifact (section 13). Numbers in its free text (reasons, notes) stay unchecked.
- **Token logging and a cost guard for `run_case`** *(added 2026-11-16; low priority)*. The v0.3.0 live run used a scratchpad wrapper to count tokens and stop at $1.30, because `run_case` has neither. Every standalone Agent 3 run should log both. *(Still open after 2026-11-23: the cache-aware logging is in the Orchestrator's path, `agent1.run`, not in `run_case`.)*
- **The LLM's reasoning can't be inspected.** Its thinking blocks come back empty (signature only), and the transcript stores the raw content blocks. Noted, not a fault.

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
| `get_violation_currents_elements_records(current_limit_type)` | violating elements, with **% loading** per terminal and phase *(corrected 2026-11-16: not amps)*. The rows of the loading table over 100% (strictly); transformers are judged on Terminal1 only. **Not used since v0.3.0** | ~1.7k |
| `get_current_loading_percent_records(current_limit_type)` | % loading for every element, per terminal and phase | ~17k |
| `get_voltage_mag_ln_nodes_records` | LN voltage per bus and node | ~9k |
| `get_element_data(class, name)` | all properties of one element (a load: **no voltages**; a capacitor: `states`) | ~1k |
| `is_element_in_model(class, name)` | `in_model` true or false | small |
| `add_element(class, name, properties)` | adds a new element; clears the solution | small |

Also: the violation tools default to **0.95 / 1.05** in the current source, although their descriptions still say 1.04. The design doc has been corrected.

## 8. Next steps
*(Rewritten 2026-11-22. Priorities for all project work are set in `claude/Project_Overview_and_Status.md` §7; this list covers Agent 3 and its studies. Done: the wrapper (v0.3.0), its 8500 test (v0.3.1), the study setup for large feeders (v0.3.2–0.3.3, section 14), the merge of `study-setup-1` into `main`, the live 8500 run at `--load-levels standard` (section 14), the bus check in the code preflight (v0.3.4, section 15) and prompt caching (2026-11-23, section 16). The provenance check was dropped; section 6.6.)*
1. **Check the 0.7 thermal results on the 8500** *(medium priority, top of the medium list)*: section 14, "8500, three levels (live)".
2. ~~**Bus check into the code preflight**~~ **Done 2026-11-22 (v0.3.4, section 15).**
3. **Decide:** should confidence be capped when the verdict rests on service-level violations (section 14, "Open")? That would be an Agent 5 change. *(Tentative; unchanged.)*
4. **More feeders** *(high priority)*, one per session, free checks first: EPRI Ckt5, then Ckt24, and the IEEE 34-bus as a contrast case (section 14, "Candidate feeders").
5. **Before using the 9500** *(parked)*: its storage divergence, open-switch nodes, 0-A cables and 69 kV classification (sections 13, 14).
6. **Guards:** elements rated 0 A drop out of the loading table silently; the summary's minimum includes 0 pu nodes (section 13).
7. **Cost:** ~~prompt caching~~ **done 2026-11-23 (section 16)**; curated tool set with the grid rule in code (low priority, high effort); token logging and a cost guard for `run_case` (low); print `kv_base × √3` in the buses view (medium, low effort).
8. **Half-winding ratings (D5)** *(low priority)*: compute each center-tap half-winding's rating, or state the limitation in the report (section 14).

## 9. Runner and checklist: what was built, tested and found (2026-11-02)

### How to run it
With the Agent 3 environment active (setup in `README.md`), from the repo root, as modules.

| Command | What it does | Cost |
|---|---|---|
| `python -m pytest agent3/testing -q` | Offline tests (58 since 2026-11-09) | free |
| `python -m agent3.testing.checklist --mode standin` | Full checklist with the scripted stand-in (tests the plumbing) | free |
| `python -m agent3.testing.checklist --mode live --cases ok_600` | One live case with Claude | about $1.21–1.36 (v0.2.0) |
| `python -m agent3.testing.checklist --mode live --cases ok_3000 bad_bus phase_bus missing_file` | The other live cases | about $1.77 (v0.2.0: `ok_3000` $1.41, each bus case $0.18, `missing_file` $0). **Since v0.3.4 the bus cases cost $0** |
| `python -m agent3.testing.checklist --mode live` | All 5 cases plus the reset check | about $3.0–3.1 (v0.2.0) |
| `python -m agent3.run_case --bus 60 --kw 600 --standin` | One run by hand with the stand-in; prints a summary and the run folder | free |
| `python -m agent3.run_case --bus 60 --kw 600` | One live run by hand | about $1.21–1.41 (an OK case, v0.2.0) |

*The checklist report doesn't print costs. The live checklist figures come from pipeline runs of the same Agent 3 cases (section 3.7), so for a checklist run they're estimates. **They're v0.2.0 figures;** under v0.3.0 an `ok_600` run measured $0.41 (section 13), and **with prompt caching (2026-11-23) $0.12** (section 16). The others haven't been measured yet.*

**Where runs go** (since 2026-11-08; `runs/` is ignored by git):

| Folder | What's in it |
|---|---|
| `runs/<run_id>/agent3/` | **System runs** (e.g. `run_case`), with `transcript.jsonl` |
| `runs/tests/checklist_<mode>_<stamp>/` | **One checklist session:** `report.md`, `report.json` and its case runs |
| `runs/tests/pytest/` | Older pytest runs, moved here on 2026-11-08. New pytest runs go to pytest's temporary folder (`tmp_path_factory`) and are cleaned up automatically |
| `runs/archive/v0.1.0/` | The old `agent3/runs/`, moved untouched |

Run IDs keep their format (`<UTC stamp>_<hex>`). `run_grid_agent` takes an optional `runs_root`, which defaults to `runs/`. **Since 2026-11-09 it also takes an optional `run_dir`,** the exact transcript folder; the Orchestrator uses it for `runs/<run_id>/agent3/attempt_N/` after a reroute to Agent 3. Without it, the folder is `<runs_root>/<run_id>/agent3/` as before.

**Test cases:**

| Case | Charger | Expected result |
|---|---|---|
| `ok_600` | 600 kW at bus 60 | `ok` |
| `ok_3000` | 3 MW at bus 60 (stress case) | `ok`, with new violations |
| `bad_bus` | bus 999 (doesn't exist) | `bus_not_found` (since v0.3.4 from the code preflight, no LLM call) |
| `phase_bus` | bus 26 (only 2 phases) | `phase_mismatch` (since v0.3.4 from the code preflight, no LLM call) |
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
| K11 | The run stayed within the tool-call cap (`AGENT3_MAX_TOOL_CALLS`; 40 until v0.3.1, now 70) |

**Failure cases (F01–F05):** the right status, the right failed stage, a one-line reason, only allowed tool calls, and (for the two bus cases) nothing solved or added before the bus check. **Since v0.3.4, F05 reads "stopped in the preflight: no LLM call, no solve, no charger added"** (section 15). **Reset (R01):** when both OK cases are run together, their baselines must match.

**First live result (2026-11-02, `claude-sonnet-5-5`):** `ok_600` passed all 11 checks, with 32 tool calls and 1 submission.

### Live runs (2026-11-15, `claude-sonnet-5-5`)
*Dates are Toronto time. The run IDs are UTC, so they read 2026-11-16. These ran before v0.3.4: the bus cases were then caught by the LLM.*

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
  - within the tool-call cap (70 since v0.3.1)
- **Three failure cases**, each checked for the right status, the right stage and a reason:
  - **bus 999:** expect `bus_not_found`
  - **bus 26, which has nodes [1, 3]:** expect `phase_mismatch`
  - **missing file:** expect `model_not_found`

  For the two bus cases, the checklist also checks that **nothing was solved or added before the bus check**, and since v0.3.4 that **no LLM call was made** (F05).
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
   - **Prompt caching** would cut most of the cost, since the procedure, tool schemas and earlier results are resent on every call. It's the obvious next optimisation. *(Done 2026-11-23, section 16.)*
4. **Preflight in code** (agreed): a missing model file, referenced files that don't exist, or a path outside the allowed folders now returns `model_not_found` **without starting the LLM**. Missing PowerMCP tools are also caught before any LLM call. *(Extended to the bus check in v0.3.4, section 15.)*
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
  - **Basis:** ANSI C84.1 Range A for the values, applied at every node on the feeder as in the Sandia study (both below).
  - **ANSI C84.1, 120–600 V service:** Range A 114–126 V, Range B 110–127 V on a 120 V base. Quoted from C84.1-2011 in USDA RUS Bulletin 1724D-113: https://rd.usda.gov/sites/default/files/UEP_Bulletin_1724D-113.pdf
  - **ANSI C84.1, service above 600 V** (2.4–34.5 kV): Range A 97.5–105%, Range B 95–105.8%. Pacific Power Engineering Handbook 1C.2.1: https://www.pacificpower.net/content/dam/pcorp/documents/en/pp-rmp/power-quality-standards/1C_2_1_PF.pdf
  - Vermont Electric Cooperative planning criteria (114 V = 0.95 pu, 126 V = 1.05 pu): https://vermontelectric.coop/client_media/files/VEC_Planning_Criteria_07122024.pdf
  - **Applying Range A at every node, and the 100% thermal limit:** K. Coogan, M. J. Reno and S. Grijalva, "Locational Dependence of PV Hosting Capacity Correlated with Feeder Load," Sandia report SAND2013-7058C: https://www.osti.gov/servlets/purl/1107705. An OpenDSS study that counts any voltage outside Range A anywhere on the feeder as a violation, and sets the line-overload threshold at 100% of the normal line rating.
  - PG&E, Voltage Tolerance: https://PGE.com/assets/pge/docs/contact-us/report-an-issue/Voltage_Tolerance.pdf
- **OpenDSS Load properties** (`conn` defaults to wye; `model=1` constant power is the default; `Vminpu` / `Vmaxpu` revert the load to constant impedance): https://opendss.epri.com/Properties7.html
- **Agent Skills format:** agentskills.io (open standard, December 2025).
- **LangChain MCP adapters, stateful sessions:** https://docs.langchain.com/oss/python/langchain/mcp
- **Claude API pricing:** https://platform.claude.com/docs/en/about-claude/pricing
- **Claude Sonnet 5.5 prices, including cache read and write:** https://platform.claude.com/docs/en/models/sonnet-5-5/overview
- **Prompt caching (Anthropic):** https://platform.claude.com/docs/en/build-with-claude/prompt-caching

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
2. **An optional `run_dir` argument to `run_grid_agent`.** If given, it's the exact folder for the transcript. The Orchestrator passes `runs/<run_id>/agent3/attempt_N/` after a reroute to Agent 3, so nothing is overwritten. Without it, the behaviour is unchanged (`<runs_root>/<run_id>/agent3/`).

**Verified (free checks only):** pytest 58 passed: the 53 earlier tests unchanged, plus 5 new ones. They check that the marker is set on an LLM failure, isn't set on other `agent_loop` failures, is only valid with `unexpected_error`, and isn't in the LLM's schema; and that `run_dir` overrides the folder. The stand-in checklist: 37/37.

## 13. v0.3.0: the tool-result wrapper (designed 2026-11-15, built and live-tested 2026-11-16)

Built by Claude Code (Opus) from `agent3_v0.3.0_wrapper_prompt.md` on branch `agent3-wrapper`, followed by one round of fixes. **Merged to `main`** (v0.3.0–0.3.1).

**The principle ("Level 2"):** the LLM stays the **operator and investigator**. It runs the procedure, makes the decisions (bus, phases, kV, charger, recovery, failure status, its own caveats) and **points to saved tool results**. **Code fills every number** from those results. This finishes the v0.2.0 split (section 12), where code already did the arithmetic.

### What it does
- **Artifacts.** Every tool call except `submit_result` and `read_artifact` is saved in full as `runs/<run_id>/agent3/[attempt_N/]artifacts/A<NNN>_<tool>.json`. Each file holds the ID, call number, tool, arguments, success flag, model state, solve number, sizes and the raw result text. `GridResult.artifacts` lists the ones used (`ArtifactRef`, design doc §3.7).
- **Model state.** The wrapper tracks the model's state: `loaded, not solved` → `baseline, solved (solve #k)` → `charger added, not solved` → `with charger, solved`, plus `… solve failed`. Every tool message starts with a header, e.g. `[A015 · get_voltage_mag_ln_nodes_records · state: baseline, solved (solve #1, converged)]`.
- **What the LLM sees:**
  - **errors:** the full text, always;
  - **six named tools, always as a view:**
    - buses: the requested bus's row plus the bus count *(the "not found" line was removed in v0.3.4: the preflight guarantees the bus exists)*
    - pd_elements: the capacitor names
    - transformers: the regulators' tap, mintap, maxtap and kvs
    - voltage violations: the count plus the worst 10 node values per kind
    - loading: the count over the limit plus the worst 10
    - voltages: the charger bus, the feeder minimum and maximum, the node count
  - **other tools:** in full up to 8,000 characters; above that, a generic view (row count, columns, first 5 rows).
- **`read_artifact(id, filter, offset, limit)`.** Filters take the form `field op value` (ops `= != < <= > >= contains`, joined with AND). It returns 20 rows by default, 100 at most, and counts against the tool-call cap (70 since v0.3.1). It's for targeted look-ups when investigating.
- **The submission** (`AgentSubmission`, now pointer-based):
  - status, stage and reason
  - feeder pointers (model summary, buses, regcontrols, pd_elements)
  - per snapshot: pointers to the solve, summary, voltage violations, loading, voltages, transformers and each capacitor, plus **8 headline numbers** (feeder kW, losses kW, min and max V for each snapshot), which must match the artifact **exactly**
  - the charger name and a pointer to its read-back
  - recovery actions
  - the LLM's own caveats (`value_unavailable`, `charger_name_changed`, `other`)
  - `caveat_notes` on code caveats

  The `submit_result` schema shrank from 8,971 to 6,623 characters.
- **Models.** The old submission content is renamed `GridFacts`, unchanged (validators V1–V8 included). `GridResult` subclasses it. **The `GridResult` JSON is unchanged** apart from new optional fields: `artifacts`, and `Caveat.source` (`code` / `llm`) and `Caveat.llm_note`. Old results still load, so Agents 4 and 5, the fixtures and `recheck` work as before.
- **Checks when the LLM submits** (errors go back to it and count against its 3 attempts):
  - each pointer exists, is from the right tool, succeeded, and was taken in the right state;
  - every capacitor has a pointer;
  - the headline numbers match exactly;
  - the charger's read-back matches what was set (`bus1`; kV, kW and pf within a relative 1e-6; `model` 1; wye);
  - **the voltage-violation and loading calls used the study's limits,** including the limits the tool reports back (these tools keep a session-wide setting);
  - **solve order:** the with-charger solve came after the last add or edit of the charger (added by Claude Code; kept);
  - no code-only caveat codes from the LLM.
- **Extraction (code)** builds `GridFacts` with no rounding:
  - the summary values;
  - voltage violations: node values below or above the limits, per table;
  - **thermal violations from the loading table** (below);
  - the charger-bus voltages, regulator taps and capacitor states;
  - the run facts, including kV = `kv_base` × √3 and the convergence and iterations of the pointed solves;
  - **the largest voltage drop,** over nodes present in both voltage tables, ties broken by node name.

  Then V1–V8 and the comparison, as before. A parse error or a V1–V8 failure at this stage gives `unexpected_error` (stage `submission`) with partial results, not a retry: it's a code or physics problem, not an LLM slip.
- **Code caveats** (`source = code`). They're raised in the header of the call that reveals them, and they can't be removed by the LLM, which can only attach an `llm_note`:
  - `placeholder_line_ratings`, `regulator_at_tap_limit`, `controls_not_settled`, `losses_decreased`
  - `no_service_transformer` and `assumed_power_factor` (always)
  - an `other` caveat for a transformer it can't scale (below)

### Thermal: a change of source (decided 2026-11-15)
- **`get_violation_currents_elements_records` is no longer called.** It returns % loading, not amps (section 4.7, corrected). It's only a filter on the loading table, and it judges transformers on Terminal1 alone, so an overload only on the secondary winding would be missed.
- **The rule:** for each element in the loading table, the highest value across the **phase columns** (`.1`, `.2`, `.3`) of **all terminals**. It's a violation if that value is **strictly over** the limit (100% of normal), which matches PowerMCP's threshold and V8.
- **Each transformer winding is divided by its own rated current** (`normamps × kV1/kV_t`). This was checked against raw currents on the 13-bus, to 3 decimals, in another chat (py-dss-toolkit 0.20.0).
  - **If a transformer has no usable `kvs`,** only its Terminal1 is used, and an `other` caveat says so.
- **The neutral (`.0`) is not assessed,** as a stated limitation. Its current would be divided by the phase rating, which isn't a real limit, and the model has no neutral rating. Our balanced three-phase charger adds almost no neutral current. **It becomes relevant with single-phase chargers** (section 6.1).
- **Later:** the toolkit scales by kV only, which assumes every winding has winding 1's kVA. When the large feeder is set up, check its split-phase transformers' winding kVAs. If they differ, code should compute each winding's rated current from its own kVA and kV.

### Other changes
- **`SKILL.md` 0.3.0:**
  - headers, views, `read_artifact` and pointing;
  - the LLM writes only the 8 headline numbers;
  - old step 9 (largest drop) removed;
  - a note that the "no solution" error names `solve_opendss_snapshot`, but the tool is `solve_snapshot`;
  - the limits error added to the list of pointer errors.
- **Settings** (defaults; placeholders, not tuned): `AGENT3_VIEW_THRESHOLD_CHARS=8000`, `AGENT3_VIEW_WORST_N=10`, `AGENT3_READ_DEFAULT_ROWS=20`, `AGENT3_READ_MAX_ROWS=100`. Added to `.env.example` by the user (checked 2026-11-16).
- **`REQUIRED_TOOLS`:** `get_violation_currents_elements_records` removed.
- **Agent 5:** one approved line in `INTERPRET_PROMPT.md` explains `source` and `llm_note`. Agent 4's prompt is unchanged; it sees the notes as plain text.
- **New files:** `agent3/artifacts.py`, `agent3/views.py`, `agent3/extract.py`, `agent3/testing/replay.py` (plays back recorded outputs), `agent3/testing/test_wrapper.py`, `agent3/testing/dump_tool_outputs.py` (`--kw`, `--out`, `--scrub`).
- **Recorded tool outputs are local test data, not committed** (`agent3/testing/fixtures/` is in `.gitignore`; decided 2026-11-16 to keep the repo small). On a fresh clone, Agent 3's replay tests are **skipped** (62 pass, 77 skip). To run them, regenerate the data for free, which needs PowerMCP: `python -m agent3.testing.dump_tool_outputs --kw <600|480|3000> --out agent3/testing/fixtures/tool_outputs/kw<kW> --scrub`. `fixtures/grid_results/` stays committed, because Agents 1, 4 and 5's tests load it.
- **Commits on `agent3-wrapper`:** `cbe1e23` (v0.3.0), `c3e511a` (docs copies), `d9a6cfa` (skip the replay tests when the data is missing). Since merged to `main`.

### Verified (free)
- **pytest: 474 passed with the recorded data present** (81 wrapper tests). **Stand-in checklist: 37/37.** The answer key is unchanged. The `GridResult` fixtures were regenerated: only the version, caveat wording and sources, `artifacts`, and the call count (32 → 30) changed; every physics value is identical.
- **Independence:** `extract.py` doesn't import the reference code, and a test enforces that. The two differ in their thermal source, tie-breaking and capacitor parsing, so the checklist matching is real evidence.
- **On the recorded 123-bus outputs:**
  - leaving out `.0` changes no element and no value, at 600, 480 or 3000 kW;
  - thermal: 5 elements at baseline, 12 with 3 MW, the same as the old method;
  - the 3 MW case has the 9 node overvoltages.
- **Largest drop:**

| Charger | Node | Change (pu) |
|---|---|---|
| 600 kW | 83.1 | −0.0094 |
| 480 kW | 83.1 | −0.007468 (1.047817713076082 → 1.0403494062772127) |
| 3 MW | 63.1 | −0.0265 |

  The live 480 kW run under v0.2.0 reported 63.1: a node-search error by the LLM, now impossible (section 6.3).
- **Context, offline** (stand-in `ok_600`): the LLM receives 19,528 characters against 187,298 for the full tool results, about 10%. For example buses 48,662 → 126 and loading 26,838 → 340. The largest message is now regcontrols (4,330, sent in full).

### Live `ok_600` (2026-11-16, run `20261116T051434Z_268ce3`, `claude-sonnet-5-5`)
- **Result:** `ok` on the first submission; 30 tool calls in 9 turns; no pointer, limits, state, headline or charger errors; `read_artifact` not used.
- **K-checks:** 11/11. The largest drop is 83.1 (−0.0094 pu).
- **Cost:** **187,705 input and 2,987 output tokens, $0.4053**, against $1.3639 for v0.2.0 on the same case (−70%; −66% to −70% across the v0.2.0 runs). No prompt caching.
- **How it was run:** through a scratchpad wrapper around `run_grid_agent`, for token counting and a $1.30 stop. `run_case` has neither (section 6.6).
- **One detail:** the LLM passed kV `4.1599999999984` (a relative error of 4e-13, within the check). Left as is. **Option:** print `kv_base × √3` in the buses view, so the LLM copies the kV instead of computing it.
- **Not yet measured under v0.3.0:** the 3 MW case live, the failure paths live (stand-in only so far), and a full pipeline run on the 123-bus. *(A full run on the 8500 has since been measured: $0.77, below. A full 123-bus run with prompt caching was measured on 2026-11-23: $0.18, section 16.)*
- **Future option** (decided 2026-11-15 to leave for now): code could call the reading tools itself after each converged solve, which would be cheaper still. For now the LLM calls them.

### Known gaps and build details (from the build report, 2026-11-16)
- **Gaps:**
  - The loading **view** applies the phase-only rule but not the `kvs` condition, since it doesn't see the transformers table. Extraction applies both, so the result is right; only the LLM's view could overstate a transformer's secondary loading.
  - The `kvs` check covers only transformers that appear in the loading table.
  - `step_limit_reached` still returns no partial results. This predates v0.3.0.
- **Details decided by the builder:**
  - Partial results after a V1–V8 failure: both snapshots if they validate, else the baseline alone, else neither.
  - `no_service_transformer` and `assumed_power_factor` are added on every submission, failures included.
  - Several `caveat_notes` on one code caveat are joined with " | ", and code caveat details name the artifact IDs.
  - A `read_artifact` limit over 100 is capped, not rejected. Unknown tools and transport errors are still saved as artifacts, marked failed.
  - Voltage violations are taken per table (below `v_min` from the undervoltage table, above `v_max` from the overvoltage table), as the reference does.
  - The stand-in retries a failed solve (50, then 100 iterations), as SKILL.md says.

### v0.3.1 and the large-feeder tests (2026-11-16)

**v0.3.1 (approved by Taha):**
- **The tool-call cap is 70** (the default of `AGENT3_MAX_TOOL_CALLS`, previously 40; a placeholder). The runner states it in the LLM's first message.
- **`SKILL.md` rule 8** now refers to that budget: "about 22 calls plus 2 per capacitor, plus 1 per solve retry".
- **The checklist's K11** checks against the setting.
- **The fixtures were regenerated;** only `procedure_version` changed.
- **Tests:** 475 pass; the stand-in checklist is 37/37.
- *(`PROCEDURE_VERSION = "0.3.0"` in `models.py` was a stale fallback; updated to match `SKILL.md` in v0.3.4.)*

**`reference.py` fixed for the installed PowerMCP:**
- The `ensure_engine` import and call are removed.
- New `--bus`, `--kw` and `--out` options. A custom case can't write to `answer_key.json`. `--out` is made absolute, because **OpenDSS changes the working directory during a compile,** so any relative path written after a compile lands in the feeder's folder.
- A solve helper retries at 50 and 100 iterations.
- **Check:** regenerating the 123-bus key reproduces `answer_key.json` (largest difference 1.9e-8).
- ~~**Open:** it matches regulator names case-sensitively.~~ **Fixed (2026-11-16):** on the 8500 the regcontrols are uppercase and the transformers lowercase, so it found no regulators. It now ignores case, as Agent 3's extraction does.

**9500-node (parked):** the files are complete, but the model doesn't solve in PowerMCP's OpenDSS (11.0.0.1).
- **Storage:** the two storage elements make every solve diverge, including with the model's own settings. It converges with both disabled.
- **Calls:** with storage off, a run needs 44 calls. The cap is now 70, so that's fine.
- **Controls:** they need about 23 control iterations against Agent 3's 10, so every run would carry `controls_not_settled`, and V-C3 would rule out "good".
- **Open switches:** dangling phases at open switches sit at 0.11 and 0 pu.
- **Cables:** some are rated 0 A.
- **Baseline voltage:** the maximum is already about 1.106 pu.

**8500-node: model facts.**
- **Master:** `8500-Node\Master.dss`. 4,876 buses, 8,531 nodes. **Real line ratings** (156–580 A).
- **Counts:** 12 regulators, 10 capacitors, 1,190 transformers, all with usable `kvs`. 1,177 are center-tap units (7.2 / 0.12 / 0.12 kV) with **every winding rated at the full kVA**, so secondary loading is probably understated.
- **The default solve doesn't converge;** the 50-iteration retry does.
- **Tool outputs are up to 2 MB** (buses 1.99 MB, pd_elements 1.26 MB, transformers 1.17 MB, loading 1.10 MB). New formats (3-winding `Terminal3` columns, null neutral columns) are handled.
- **The test bus is `m1047325`:** three-phase, 12.47 kV, halfway down the feeder.
- **Chosen as the project's final case and thermal case (2026-11-22);** the issues to state with its results are listed in the overview §7.1.

**8500-node: the wrapper with the stand-in (free).**
- **At the old cap of 40:** `step_limit_reached`. The procedure needs 43 calls.
- **At 60:** `ok`. 35,136 characters went to the LLM out of 8.66 MB of tool results (0.4%), with no view, pointer or extraction errors.
- **The independent check** (`reference.py`, same case) matches every number and every violation set exactly. Tap changes differed only because of the case-matching bug above; a case-insensitive copy agrees.

**8500-node: live Agent 3** (run `20261116T081512Z_b484e4`):
- `ok` on the first submission; 43 calls in 9 turns. The default solve failed and the LLM retried at 50 iterations correctly.
- No pointer, limits or extraction errors; `read_artifact` not used.
- **Cost:** 219,818 input and 3,885 output tokens, **$0.4785**.
- Every value matches the stand-in and the reference (within 1e-7).
- The LLM computed the kV as 12.4699999997.

**8500-node: full pipeline** (run `20261116T090135Z_3d4b23`, 600 kW at `m1047325`):
- **Verdict:** **bad, limited confidence.** V-A1 to V-A4 fired: the **first live run in which the thermal rules fired on real ratings**. C-2 fired from Agent 4's C04 warning.
- **Limiting factor:** `sx2748781a.1`, undervoltage at 0.9158 pu.
- **Cost:** **$0.7697** (Agent 3 $0.5432; Agent 4 $0.1007, 41,713 input tokens; Agent 5 $0.1258, 50,317 input tokens).

**Findings from the 8500 full run** (for the large-feeder study setup):
1. **The limiting factor is a secondary (120 V) node,** and most of the new undervoltages are at secondaries. At a 120 V service, ANSI C84.1 Range A is 114–126 V = 0.95–1.05 pu, so the band is directly sourced there. The main basis at the time applied at primary nodes only *(replaced 2026-12-21 by ANSI C84.1 Range A at both levels)*. Which nodes are checked, and on what basis, is a decision still to make. On primary nodes alone, undervoltages rose from 48 to 117.
2. **C04 warned on a value that is probably real.** 0.9158 pu at a 120 V service node is below Range B (0.9167), which is a real service-voltage problem, but it lowered confidence through C-2. With real secondaries, C04 mixes up "implausible" and "severe" (a design point for Agents 4 and 5).
3. **Substation buses appear as new overvoltages** (`_hvmv_sub_lsb.2` at 1.0526 pu; the source is set at 1.05).
4. **Agents 4 and 5 receive the full violation lists** (193 and 334 entries here). Their cost grows with the number of violations. Option: pass counts plus the worst-10 tables instead (a change to Agents 4 and 5).
5. **To verify:** Agent 5 wrote that `sx2748781a.1` fell "from 0.9256 pu", which is the feeder's baseline *minimum* (the summary gives no location). If the node's own baseline value differs, Agent 5 merged two facts. Not checked by code; the Reviewer's kind of check. *(2026-11-22: the live load-level run's as-modelled limiting factor again says "down from 0.9255562343023898 pu"; still unverified.)*

**Other findings:**
- **The results summary's minimum voltage includes 0 pu nodes,** and NaN passes through. It matters on the 9500, where Agent 4's C04 *fails* on any value ≤ 0.
- **An element rated 0 A gets a NaN loading row,** which arrives as `null` and silently drops out of the loading table, so it can never be a thermal violation. A guard is needed before any feeder with such elements (the 9500).
- **Each 8500 run writes about 9 MB of artifacts** to `runs/` (gitignored).

## 14. Study setup for large feeders (v0.3.2–0.3.3, decided and built 2026-11-16)

Decided by Taha (2026-11-16) after the 8500 full run (section 13, "Findings"). Built by Claude Code on branch `study-setup-1`, in three builds. **Merged to `main` (by 2026-11-22).** Tests: 558 offline, stand-in checklist 37/37, answer key untouched.

### Decisions

| ID | Decision | What changed |
|---|---|---|
| D1 | **Voltage levels from ANSI C84.1's system-voltage classes** (low ≤ 1 kV; medium > 1 kV and < 100 kV; high ≥ 100 kV, C84.1-2016/2020) | Each voltage violation is labelled `service`, `primary`, `not_assessed` or `unknown`. Agents 3, 4 (C09) and 5 (prompt) |
| D2 | **High-voltage nodes are not assessed** (folded into D1) | Listed separately; not in the counts, the table or the rules |
| D3 | **C04 sanity range 0.8–1.2 pu** (physical plausibility; a placeholder with no source) instead of ANSI Range B | Agent 4 settings. Severity stays with Agent 5's F-A7 |
| D4 | **Optional load levels:** `--load-levels standard` = as modelled, 0.7, 0.4 (the user's choice; no planning standard). Off by default, so cost is unchanged | Orchestrator, Agent 3 (`status=fixed`), Agent 5 (R-LIM) |
| D5 | **Center-tap service transformers:** each winding is rated at the full kVA, so secondary loading is probably understated | A stated limitation. Future work: compute each half-winding's rating *(low priority, 2026-11-22)* |
| — | **Control-iteration limit 100** (found during D4 testing) | Agent 3 (v0.3.3) |

### D1: voltage levels (v0.3.2)

| Level | Line-to-line kV (`kv_base` × √3) | Band | Basis |
|---|---|---|---|
| `service` | ≤ 1.0 | the request's limits (0.95–1.05) | ANSI C84.1 Range A at the service point (114–126 V on 120 V) |
| `primary` | > 1.0 and < 100 | the request's limits | The same ANSI C84.1 Range A limits, applied at primary nodes |
| `not_assessed` | ≥ 100 | none | outside a distribution study |
| `unknown` | `kv_base` missing or 0 | the request's limits | assessed, with a code `other` caveat giving the count |

- **Settings:** `AGENT3_SERVICE_MAX_KV_LL=1.0`, `AGENT3_PRIMARY_MAX_KV_LL=100` (exclusive). The comparison uses a 1e-9 relative tolerance at the boundaries.
- **Models (additive; old results still load):**
  - `VoltageViolation.level` (default `primary` for old results)
  - `Snapshot.voltage_not_assessed`
  - `ViolationRow.level`
  - `Comparison.violation_counts_by_level`

  `violation_counts` stays the total over the assessed levels.
- **The worst-N table** is per label, kind **and level** for voltage, so service rows can't push out primary ones. The voltage view shows counts per kind and level.
- **Agent 4, C09:** counts `voltage_violations` plus `voltage_not_assessed`, because the summary's min and max cover every node.
- **Agent 5:** a short prompt paragraph saying to name the level when describing voltage violations and the limiting factor, and that not-assessed violations are context only.
- **The 123-bus is unchanged:** every node is `primary` (4.16 kV).
- **The 8500:** 120 V nodes are `service` (0.208 kV line-to-line), 12.47 kV nodes are `primary`. Its 115 kV buses don't violate, so nothing was not assessed. The 5 baseline overvoltages are primary (the 12.47 kV low-side bus).
- **Note for the 9500:** its 69 kV buses are ANSI *medium* voltage, so they'd be `primary`. Decide then whether to treat 69 kV (subtransmission there) as not assessed.

### D3: C04
`AGENT4_SANITY_V_MIN_PU` 0.9167 → **0.8**, `AGENT4_SANITY_V_MAX_PU` 1.0583 → **1.2**. A C04 warning now means physically doubtful data. On the 8500, 0.9158 pu at a 120 V node passes C04, and the severity is Agent 5's to judge.

### D4: load levels
- **Request:** `load_levels` = `as_modelled` (the default) or `standard`. CLI: `--load-levels standard`.
- **How a level is applied:** there's no PowerMCP tool for the load multiplier. Code writes `<model stem>__loadmult_<m>.dss` (`Redirect "<model>"` and `Set loadmult=<m>`) into `FLOW_DERIVED_MODELS_DIR`, which must be under the allowed roots. It's never written next to the model's files. *(Changed 2026-12-06, section 17: into `<feeder folder>/_derived/` with a relative Redirect; `FLOW_DERIVED_MODELS_DIR` removed.)* `as_modelled` uses the model unchanged.
- **The charger is added with `status=fixed`;** the read-back shows `status` → `['fixed']`, and code checks it.
- **Each level is a full child run** (`<run_id>_L100`, `_L070`, `_L040`) with its own folder and checkpoint. `runs/<run_id>/levels.json` and a code-built summary line combine them, with no extra LLM call. A failure at one level doesn't stop the others.
- **Agent 3's request carries `load_level`,** echoed in its result, and Agent 5's R-LIM names it ("the model's own load level" / "the model's loads scaled by 0.4").
- **Checks before the build (8500):**
  - a derived master at 1.0 gives results identical to `Master.dss`;
  - at 0.4 the charger stays at its rating (Δfeeder kW − Δlosses = 594.3 kW).

### v0.3.3: control-iteration limit 100
- **The cause:** at lighter loads the 8500's regulators and capacitors needed **13 (0.7) and 20 (0.4)** control iterations, against Agent 3's 10. Hitting the limit raises OpenDSS error 485 ("Max Control Iterations Exceeded"). The engine inside PowerMCP shows it as a **modal pop-up that blocks the run until clicked** (about 6 minutes per level in testing). The run then continues with the controls **not settled**.
- **The fix:**
  - `max_control_iter` 100 on every solve: setting `AGENT3_MAX_CONTROL_ITER`, a placeholder whose precedent is the IEEE 9500 master's `maxcontroliter=100`.
  - The runner states the value in the first message; `SKILL.md` 0.3.3 refers to it.
  - `run_facts` records `baseline_max_control_iter` and `charger_max_control_iter`, taken from the solve's own report.
  - Turning the pop-ups off would be a PowerMCP change, so it wasn't done.
- **Done (2026-11-16, 558 tests, checklist 37/37):**
  - **a pointer check** rejects a `baseline.solve` or `with_charger.solve` whose call omitted `max_control_iter` or passed a different value. The error goes back to the LLM and counts as an attempt, and `SKILL.md` lists it (still 0.3.3);
  - **`reference.py` passes the same limit** (a new `--max-control-iter` option, since PowerMCP's Python can't import Agent 3's settings). The regenerated 123-bus key matches `answer_key.json` within 2e-8;
  - **the precedent is corrected** to the 9500 master in `agent3/settings.py`.
- **Cosmetic, left as is:** the committed answer key has `voltage_not_assessed: null` where a fresh one has `[]`, and its settings text still says "solver defaults". The checklist is unaffected.
- **Effect:** no pop-ups, about 26 s per level, and `controls_not_settled` gone. The earlier 0.4 results were artifacts of unsettled controls.

### 8500, three levels (stand-in, free; run `20261116T161000Z_lvl8500mci`)

| Level | Baseline control iterations | Feeder kW (baseline → with charger) | Primary under | Service under | Primary over | Thermal | Stand-in verdict |
|---|---|---|---|---|---|---|---|
| as modelled | 5 (after the 50-iteration retry) | 11,983.7 → 12,744.5 | 48 → 117 | 140 → 210 | 5 → 7 | 61 → 82 | bad (high) |
| 0.7 | 13 | 8,445.1 → 9,153.2 | 0 → 0 | 0 → 0 | 15 → 8 | 0 → 26 | bad (high) |
| 0.4 | 20 | 5,159.7 → 5,814.5 | 0 → 0 | 0 → 0 | 30 → 8 | 0 → 0 | good (high) |

- **The verdicts come from the stand-in's code-built answer,** so they test the plumbing, not real interpretation. *(The live run is below.)*
- **At 0.4 the charger lowers the voltage** on a lightly loaded feeder (primary overvoltages 30 → 8), which is physically sensible.
- **At 0.7, 26 new thermal violations** against 21 at full load: at full load many lines are already over 100% (made worse), while at 0.7 many sit just below it.

### 8500, live full run under v0.3.3 (as modelled)
- **Result:** **bad, limited confidence,** at about **$0.76**. The run ID and the per-agent costs weren't recorded here.
- **Confidence:** the stand-in gave "high". Live, **Agent 5 chose "limited" although "high" was also allowed**: no rule required it. That's within its rules, but it shows the LLM lowering confidence on its own judgement (likely the service-level results; not checked). Relevant to the tentative confidence cap below.

### 8500, three levels (live, 2026-11-22; run `20261122T182118Z_1a033f`, 600 kW at `m1047325`)
Total **$1.9631** (estimate was about $2.30). Every level `completed` on the first attempt; notice `not_reviewed` on each. `levels.json` in `runs/20261122T182118Z_1a033f/`.

| Level | Child run | Verdict | Agent 4 | Rules | Cost (Agent 3 / 4 / 5) |
|---|---|---|---|---|---|
| as modelled | `_L100` | **bad, high** | `proceed` (plausible) | V-A1–V-A4 | $0.8151 ($0.5536 / $0.1153 / $0.1463) |
| 0.7 | `_L070` | **bad, low** | `proceed_with_warnings` (Q2 and overall unsure) | V-A3, C-2 | $0.6212 ($0.5042 / $0.0523 / $0.0647) |
| 0.4 | `_L040` | **good, high** | `proceed` (plausible) | — | $0.5267 ($0.4375 / $0.0329 / $0.0564) |

- **As modelled:** 139 new undervoltages (70 service, 69 primary), 188 made worse. Limiting factor `sx2748781a.1` (service) 0.9255562343023898 → 0.9157734695299958 pu. 7 new primary overvoltages on phase 2 (worst `_hvmv_sub_lsb.2`, 1.0526 pu); 5 phase-3 overvoltages resolved. 21 lines newly over 100% (worst new `line.ln6318761-1`, just over 100%), 61 worse (`line.ln6291242-1` 138.6% → 148.4%). `vreg3_a` at maxtap in both runs (F-A9). Seven tap changes (e.g. `vreg4_a` 1.075 → 1.09375); no capacitor changes. **Confidence high,** where the earlier v0.3.3 live run of the same case gave limited.
- **0.7:** 26 new thermal violations, all 101.18–101.52% (worst `line.ln6291242-1`, 101.52503611455815%), including `line.cap_1a` at 101.17888230206952% with `capbank1a` off (state 0). No undervoltages; min 0.9645661888776602 pu. 8 primary overvoltages unchanged, 7 resolved (about 1.0507–1.0519 pu falling below 1.05). `vreg4` taps rose; no capacitor changes. Agent 4 rated Q2 and overall **unsure**: the near-identical loadings, the capacitor line, and no `placeholder_line_ratings` caveat; it found the voltage and power numbers coherent (feeder +711.43 kW for the 600 kW charger; charger-bus drops −0.014 to −0.027 pu).
- **0.4:** no new or worsened violations. 8 primary overvoltages remain (max 1.0506 pu with the charger vs 1.0517 before), 22 resolved. Min 0.9931 pu; no thermal violations in either snapshot. `vreg4` taps rose; none at a tap limit.
- **To check (medium priority, top of the medium list; overview §7.3):** whether the 0.7 thermal pattern is real. Real: lines in series on one trunk carry about the same current, and `line.cap_1a` may be an ordinary line segment despite its name. Or an extraction fault: the rule takes the highest value across every phase and terminal, and windings are scaled by their own ratings. **How (free):** read the raw currents and ratings of these lines from the run folder's saved tool results and compare with the loading table and `extract.py`. The 0.7 verdict depends entirely on these values.

### Open
- **Confidence on the 8500:** "high" at every level in the stand-in runs. Live, Agent 5 chose "limited" in the first v0.3.3 as-modelled run and "high" in the 2026-11-22 run of the same case (and again "high" in the 2026-11-23 cached run, section 16). The ratings are real, and no warning or caveat lowers it. But the service-level results rest on a weaker model (full-kVA windings, balanced loads, no service transformer for the charger). *Tentative:* cap confidence when the verdict rests on service-level violations (an Agent 5 change; not decided).
- **Candidate feeders** (`dss-extensions/electricdss-tst`, the same source as the 123-bus and 8500):
  - EPRI Ckt5 (about 3,000 buses) and Ckt24 (about 6,000), as different utilities' designs;
  - the IEEE 34-bus, as a long rural, voltage-limited contrast.
  - **Edge cases only:** the IEEE 37-bus (delta, where the wye charger is in question) and the LV networked test case (a meshed secondary).
  - Check each one's origin in its own documentation before citing it.

## 15. v0.3.4: the bus check in the code preflight (decided and built 2026-11-22)

Part of Agent 2's removal (`claude/Agent2_Removal_Plan.md`; Orchestrator contract §2.2). Approved by Taha. Built by Claude Code; git by Taha.

### What it does
- **Where:** a new `bus_preflight` function in `runner.py`. It runs after the existing preflight checks (missing model file, missing referenced files, paths outside the allowed folders, missing PowerMCP tools) and **before the LLM is created**, in the run's own PowerMCP session.
- **Calls:** `compile_opendss_file` (`force_recompile=true`), then `get_model_summary_records`, then `get_buses_records`. **Each call is retried once** if it fails.
- **Outcomes** (none of them makes an LLM call):

| Case | Status / stage | Reason text |
|---|---|---|
| Compile fails twice | `compile_failed` / `compile` | `compile_opendss_file failed 2 times: <error>` |
| Summary fails twice | `compile_failed` / `compile` | `get_model_summary_records failed 2 times: <error>` |
| Summary shows 0 buses | `model_not_found` / `compile` | `model summary shows 0 buses: the model file was not found or is empty` |
| Buses table fails twice, or can't be read | `unexpected_error` / `bus_check` | `get_buses_records failed 2 times: <error>` |
| Bus missing | `bus_not_found` / `bus_check` | e.g. `bus '999' not found among 132 buses` |
| Bus lacks phases 1, 2 and 3 | `phase_mismatch` / `bus_check` | e.g. `bus '26' has nodes [1, 3]; a 3-phase charger needs 1, 2, 3` |

- **Bus names match regardless of case,** using the same `bus_row` function the extraction already uses.
- **Fallbacks (decided 2026-11-22):** one code retry per call, then a clean stop. **No hand-off to the LLM** after a preflight failure: the procedure's only compile recovery is to reload, which the code retry already does, and a hand-off would leave the bus unchecked.
- **Recording:** one `preflight_tool` line per call attempt in `transcript.jsonl` (tool, arguments, attempt number, ok, result size, the error if it failed); a failure then writes the existing `preflight` line with its reason. The calls also go into the run's list of tool calls, numbered 0 and marked "preflight", so the checklist's tool-rule checks (F04, F05) can inspect them. They don't count toward the LLM's tool budget. The 48 KB buses table stays out of the transcript.
- **The procedure still reloads the model** in its own step 1 (`force_recompile=true`), as before.

### Removed from the LLM's side (no backstop)
- the bus check in `SKILL.md` step 2 (the LLM still reads the bus's kV and lists regulators and capacitors);
- the `bus_not_found` / `phase_mismatch` options and the `bus_check` stage in the submission schema (`AgentSubmission` has its own narrower lists; `GridResult` / `GridFacts` keep them, since the preflight sets them);
- the stand-in's bus check;
- the buses view's "not found" line (the bus always exists by then).
- **Versions:** `SKILL.md` and `PROCEDURE_VERSION` in `models.py` are both **0.3.4**.

### Tests (free)
- **pytest: 544 pass** (558 before; the Agent 2, demo, site and view tests went, 13 new Agent 3 tests came in):
  - bus 999 and bus 26 stop with no LLM call and only the three preflight calls (nothing solved or added); bus 60 lets the LLM start;
  - a call that fails once is retried; a call that fails twice stops the run, for each of the three tools, with both an error reply and an exception;
  - 0 buses gives `model_not_found`; bus names match regardless of case;
  - the LLM can no longer submit a bus-check failure.
- **Stand-in checklist: 37/37.** "No LLM call" is folded into F05, now "stopped in the preflight: no LLM call, no solve, no charger added". No check was dropped.
- **Fixtures:** `fixtures/grid_results/ok_600.json` and `ok_3000.json` regenerated; only `procedure_version` changed (0.3.3 → 0.3.4). No physics values moved.
- **Stand-in pipeline runs:** bus 60 completed (good, limited, 4 steps); bus 26 `phase_mismatch`; bus 999 `bus_not_found` (both exit code 2).
- **Live under v0.3.4** (2026-11-23, with prompt caching): the 123-bus 600 kW case and the 8500 both completed (section 16). A bad bus hasn't been run live; it should cost $0.

## 16. Prompt caching (decided and built 2026-11-22/23)

Item "Agent 3: lower cost" (high priority, overview §7.2). Decided by Taha 2026-11-22; built by Claude Code; live-tested 2026-11-23. **No new procedure version:** `SKILL.md`, `PROCEDURE_VERSION` (0.3.4), the `submit_result` schema and the answer key are unchanged.

### Why
Each turn resent the same fixed start of the request (the 55 PowerMCP tool schemas, `read_artifact`, `submit_result` and `SKILL.md`: 15,934 tokens on the first turn) plus the growing history. On the v0.3.0 `ok_600` run that fixed part was about 143k of the 188k input tokens (9 turns).

### Options considered
- **Prompt caching (chosen).** A cached start of the request is billed at the cache-read rate. Two ways:
  - **prefix only:** one breakpoint after the tools and `SKILL.md`; the history is still paid in full each turn;
  - **incremental (chosen):** the breakpoint moves to the end of the newest message each turn, so each turn pays full price only for what's new. Agent 3's history only grows, so each request starts with the whole previous one.
- **Binding only the tools the procedure uses** (about 15 of 55): **not done.** With caching, the schemas cost only the read rate, so the saving is small; it also changes what the LLM may call (the curated tool set, section 6.2; low priority, high effort).
- **Other providers:** OpenAI, Gemini and DeepSeek cache automatically, with no code change (checked 2026-11-22). Only Anthropic needs a marker.

### What was built
- **`agent3/runner.py`, `with_prompt_cache()`:** adds a top-level `cache_control={"type": "ephemeral"}` to the model's `model_kwargs`, **only for `ChatAnthropic` on the direct API** (`_llm_type == "anthropic-chat"`). On the direct API this is Anthropic's automatic caching: incremental, 5-minute lifetime, refreshed on each hit. It applies only to the model the runner creates itself, so stand-ins and passed-in models are untouched.
- **Setting:** `AGENT3_PROMPT_CACHE` (default `true`) in `agent3/settings.py`.
- **Agents 1, 4 and 5 are not cached** (Taha, 2026-11-22): mostly single calls, where a cache write (1.25× input) would never be read.
- **Checked before the build** (Claude Code, `langchain-anthropic` 1.7.10, `anthropic` SDK 2.6.0): the library passes the top-level keyword into the request body on the direct API; `usage_metadata.input_tokens` includes cache reads and writes, broken out in `input_token_details`; Agent 3's loop sends an identical system prompt and tool list each turn and only appends messages. Between runs only the tools and `SKILL.md` match (the first user message holds the request), as long as `SKILL.md`, the PowerMCP version and the `AGENT3_READ_*` settings stay the same.
- **Cost logging made cache-aware** (Orchestrator contract §4.5): `ModelTokens` gains `cache_read_tokens` and `cache_write_tokens`; `FLOW_LLM_PRICES` gains optional `cache_read_usd_per_mtok` and `cache_write_usd_per_mtok` (5-minute); cached tokens are priced at their own rates. A missing price never stops a run: the cost is left empty with a note naming the missing field (Taha, 2026-11-23).
- **Prices (Sonnet 5.5,** per million tokens; Anthropic's Sonnet 5.5 page, confirmed by Taha 2026-11-23): input $2, output $10, **cache read $0.10** (0.05× input), **5-minute cache write $2.50** (1.25×).

### Tests (free)
- **pytest: 568 pass** (553 before): 4 Agent 3 caching tests (the marker for Anthropic only; off with `AGENT3_PROMPT_CACHE=false`; the request as sent equals the uncached one plus a top-level `cache_control`, with no block-level markers), 10 pricing and logging tests, 1 UI test.
- **Stand-in checklist: 37/37.**

### Live (2026-11-23, `claude-sonnet-5-5`, 600 kW `dc_fast`, full pipeline)

| Run | Feeder, bus | Agent 3 status | Input / output tokens | Agent 3 cost | Before caching | Run total |
|---|---|---|---|---|---|---|
| `20261123T070802Z_f41498` | 123-bus, `60` | `ok` | 198,917 / 2,999 | **$0.1202** | $0.4053 (v0.3.0, Agent 3 alone) | $0.1817 (good, limited) |
| `20261123T071035Z_9a1a73` | 8500, `m1047325` | `ok` | 255,862 / 4,372 | **$0.1639** | $0.5536 (`_L100`) | $0.4187 (bad, high) |

- **Agent 3 −70% on both feeders.** The estimate before the build was $0.11–0.17 (123-bus) and $0.15–0.20 (8500).
- **`input_tokens` is the total including cached tokens,** so the counts are similar to before; at the full input price, the 8500 run's input alone would have cost about $0.51. The read/write split for each run is in its `history.json` (`tokens_by_model`); it isn't shown in the CLI or web tables.
- **Results unchanged.** The 8500 run matches `_L100` exactly: 139 new undervoltages (70 service, 69 primary), 188 made worse; 21 lines newly over 100%, 61 worse (`line.ln6291242-1` 138.58% → 148.42%); 7 new primary overvoltages, 5 resolved; limiting factor `sx2748781a.1` 0.9255562343023898 → 0.9157734695299958 pu; `vreg3_a` at maxtap; bad, high. The 123-bus run matches the earlier ones (good, limited; 0.9706–1.0436 pu).
- **On the 8500, Agents 4 and 5 now cost more than Agent 3** ($0.25 of $0.42), because they receive the full violation lists. The next cost lever is passing counts plus the worst-10 tables (overview §7.3).

### Small items from the build
- **The "a price field is needed only if those tokens were used" rule also covers input and output:** a model with no output price but 0 output tokens is now priced (before, its cost was empty).
- ~~**The existing test prices** in `agent1/testing/test_parts.py` use $3 / $15 for `claude-sonnet-5-5`. Test data only; worth correcting to $2 / $10 so it isn't copied.~~ **Done:** corrected to $2 / $10.
- **`run_case` still logs no tokens** (section 6.6).

## 17. v0.4.0: business Level 2 per wire pair, and service transformers (built 2026-11-30 to 2026-12-06)

Planned in `docs/businesss_l2_and_service_transformer_build_plan.md` (all decisions approved by Taha), built by Claude Code on branch `business-l2-and-transformer`. Procedure 0.4.0.

### What changed
- **Station types:** `dc_fast`, `level2_commercial`. `level2_home` removed.
- **Every station connects through a transformer**, or directly at a three-wire ≤ 240 V bus. **The connection plan is built by code in the preflight** (`agent3/connection.py`), before any LLM call:

| Chosen bus | DC fast | Business Level 2 |
|---|---|---|
| Above 27 kV | stop `bus_level_not_supported` | same |
| Feeder bus (> 1, ≤ 27 kV), not 3 wires | `phase_mismatch` | `phase_mismatch` |
| Feeder bus, 3 wires | new pad-mount to a new 480 V building bus | 1 suitable existing transformer (3-phase, high side on the bus, 208 V wye low side): use its building bus · several: stop `multiple_service_transformers` (lists the building buses) · none: new pad-mount to a new 208 V building bus |
| Low voltage (≤ 1 kV) | stop `bus_level_not_supported` | ≤ 240 V, 3 wires: direct · > 240 V and ≤ 600 V, 3 wires: new dry-type step-down to a new 208 V bus · > 600 V: stop `bus_level_not_supported` · not 3 wires: `phase_mismatch` |

- **New transformers:** the smallest standard size ≥ the full load (ports × kW per port, simultaneity not applied, kVA = kW at pf 1.0). Pad-mount sizes from Con Edison EO-6229 §4.8.6.1 (208 V: 150–1,000 kVA; 480 V: 500–2,500 kVA); dry-type from US DOE 10 CFR 431.196 (15–1,000 kVA). Above the largest: stop `station_too_large`. Impedance 5.75% as `XHL` (EO-5015 Appendix D, top of every range; DOE 431.192 Table 2). Resistance and winding connection left at the OpenDSS defaults.
- **Loads:** DC fast is one three-phase load at 0.48 kV. Business Level 2 is one single-phase load per wire pair, ports rotating A-B, B-C, C-A (`phases=1 bus1=<bus>.1.2 kV=0.208`); kW per pair = ports on it × kW per port × simultaneity. All `model=1`, pf 1.0, `status=fixed`.
- **Names:** `ev_tx_<bus>`, `ev_tx208_<bus>`, `ev_bldg_<bus>`, `ev_bldg208_<bus>`, loads `ev_charger_<bus>` (`_ab`, `_bc`, `_ca`); a taken name gets `_2`, `_3` and the code caveat `charger_name_changed`.

### The two-file study
- **The baseline** compiles and solves the request's own model file, as before.
- **The with-station run** compiles a **station model** that code writes in `<feeder folder>/_derived/`: a relative Redirect to the model (e.g. `Redirect "../IEEE123Master.dss"`), the planned elements, then for new buses **`MakeBusList` and `SetkVBase`**. Load-level masters go in the same folder (`<stem>__loadmult_<m>.dss`), and a level's station model redirects to that level's master. The file name is `<stem>__station_<hash of its text>.dss`, the same on any machine.
- **Why two files:** PowerMCP has no tool to set a bus's voltage base. A bus added with `add_element` gets `kv_base` 0, and OpenDSS then reports its voltages in volts as if they were per unit (117.9 "pu"; the feeder max read 122.36). **`MakeBusList` is needed:** without it `SetkVBase` silently does nothing, because the new bus isn't in the bus list yet.
- **Why `_derived` next to the feeder** (2026-12-06): one shared `FLOW_DERIVED_MODELS_DIR` let feeders with the same file name (`Master.dss`) overwrite each other's generated files, and absolute Redirects made the files machine-specific. No reason for the old "never next to the model" rule was recorded; the feeder's own files are still never changed. `FLOW_DERIVED_MODELS_DIR` removed. Checked at use: `FLOW_ALLOWED_ROOTS` is set and holds the folder, and the folder is writable.

### Procedure 0.4.0 (`SKILL.md`)
- Steps 1–4 unchanged, except the LLM no longer computes a kV.
- **Step 5:** compile the station model (path in the first message, with the connection plan; *since 0.4.1 the path returned by `prepare_station_model`, section 18*); `get_model_summary_records` → `station.model_summary`; `get_buses_records` → `station.buses`.
- **Step 6:** one `get_element_data(load)` per planned load → `station.loads`.
- **New transformers are confirmed from the with-station `get_transformers_records`** (step 8): `get_element_data` on a new transformer before a solve stops the PowerMCP server.
- The LLM never calls `add_element` (checklist K10 flags it); `edit_element` only on the station's own elements.

### Checks
- **Pointer checks (back to the LLM):** the station pointers (after the last station-model compile and edit, one per load), each load read back against the plan (`bus1`, `phases`, `kv`, `kw`, `pf`, `model`, `conn` wye, `status` fixed), each new transformer read back from the with-station table (`phases`, `windings`, `buses`, `kvs` to 1e-3, `kvas`, `xhl`). **(d)** the baseline is solved on the request's model file and the with-station run on the station model.
- **Integrity checks (code; a failure is `unexpected_error`):** **(a)** the station model is exactly what code wrote, holding only a Redirect to the model, the planned elements, `MakeBusList` and `SetkVBase`; **(b)** the model's files are unchanged since the preflight (SHA-256); **(c)** every model-summary count = the original's + exactly the station's elements; the new buses carry their planned kV base.

### Output changes
- `ChargerSpec`: `station_type`, `ports`, `kw_per_port`, `simultaneity`.
- New statuses `multiple_service_transformers`, `bus_level_not_supported`, `station_too_large` (stage `bus_check`).
- `RunFacts.connection` (the plan; required for `ok` from procedure 0.4.0; older results still load). `charger_kv_ll` and `charger_name` now describe the station's loads.
- `Snapshot.building_bus_v_pu`; `Comparison.building_bus_delta_v_pu` (empty when the building bus is new). `charger_bus_v_pu` is still the chosen bus.
- Submission: `station` pointers replace `charger`.
- **Caveats:** `assumed_service_transformer` (code; specs and sources) for each new transformer. `no_service_transformer` retired (kept for old results). `charger_name_changed` is now code's; the LLM may submit only `value_unavailable` and `other`.

### Found (free probes, 2026-11-30)
- **OpenDSS defaults:** winding connection wye–wye (`conns=[wye, wye, ]`); with `XHL=5.75`, `%Rs=[0.2, 0.2]` (0.4% total, `%loadloss` 0.4), `%noloadloss` 0, `%imag` 0, normal rating 1.1 × kVA.
- **A one-phase load across two nodes:** `phases=1 bus1=<bus>.1.2 kV=0.208`, connection left at the default (reads back `wye`).
- **`get_transformers_records`:** text columns per transformer (`buses` like `'[61s, 610, ]'`, `conns`, `kvs`, `kvas`, `xhl`, `%rs`, `phases`, `windings`, `tap` and about 60 more).
- **123-bus:** one three-phase 480 V bus (`610`), fed by `xfm1` (4.16→0.48 kV, delta–delta, 150 kVA); no suitable 208 V transformer.
- **8500:** 647 three-phase 12.47 kV buses; 2,354 secondaries at kv_base 0.12, never three-wire; 1,177 single-phase centre-tap transformers; no suitable transformer. **Its high-voltage buses are 115 kV** (the build plan said 66 kV).

### Results (stand-in, real PowerMCP, free)

| Case | Connection | Feeder kW change | Calls | Notes |
|---|---|---|---|---|
| 123-bus DC fast 4×150 | 750 kVA, 4.16→0.48 kV | +629.0 | 30 | 3 regulators tap |
| 123-bus DC fast 16×150 | 2,500 kVA | +2,591.9 | 30 | new undervoltage `ev_bldg_60.1` 0.9491 pu (service); `reg1a` 135% (real rating) |
| 123-bus Level 2 5×7, bus 60 | 150 kVA, 4.16→0.208 kV | +36.2 | 32 | wire B 25.5% vs A 19.5%, C 19.4% |
| 123-bus Level 2 5×7, bus 610 | 45 kVA dry-type, 0.48→0.208 kV | +36.3 | 32 | wire B 85.5% vs A/C 65.3% |
| 8500 DC fast 4×150, `m1047325` | 750 kVA, 12.47→0.48 kV | +752.0 | 44 | budget 70 |
| 8500 Level 2 5×7, `m1047325` | 150 kVA | +42.4 | 46 | wire B 25.2% vs 19.3% |

- **Load levels** with the station (2026-12-06): as modelled 3,615 → 3,651 kW; 0.7: 2,502 → 2,538; 0.4: 1,420 → 1,455.

### Tests
- **Answer key** (regenerated with Taha's OK): cases `ok_600`, `ok_2400` (replaces `ok_3000`: 3 MW is above 2,500 kVA and stops), `ok_l2_35`, `ok_l2_610`; stop cases `bad_bus`, `phase_bus`, `too_large_3000`, `dc_on_lv`, `missing_file`. `reference.py` builds the same connection with its own copy of the rules.
- **Checklist:** new **K12** (connection matches the key) and **K13** (per-wire: the most-loaded wire is the transformer's most-loaded phase). Stand-in **75/75**.
- **Offline:** 710 pass, including the new `agent3/testing/test_connection.py` (every row of the rule, sizing, pairs for 1–6 ports, the station model and its checks).

### Still open
- ~~**No live LLM run on procedure 0.4.0 yet.**~~ Live full runs on the 8500: 2026-12-07 (v0.4.0) and 2026-12-16 (v0.4.1, section 18).
- **The direct, existing-transformer and multiple-transformer paths** are tested only on synthetic tables: neither feeder has them. A tiny synthetic feeder would test them through PowerMCP for free.

## 18. v0.4.1: Option B, the with-station solve starts from the baseline's settled state (decided 2026-12-14, built 2026-12-16)

Decided by Taha (Option B 2026-12-14; method 2026-12-16). Reviewed first by Claude Code with free probes, then built by Claude Code; git by Taha. Procedure 0.4.1.

### Why
- **Under v0.4.0 the with-station solve started from the feeder's initial taps** ("Option A"): compiling the station model reloads the feeder, so regulators and capacitors restart from their defaults.
- **A regulator stops as soon as the voltage enters its band,** so more than one tap is valid and the starting tap decides where it settles. OpenDSS: with a 3 V bandwidth there are commonly 3 valid solutions, depending on the initial tap (https://opendss.epri.com/ModelingRegulatorsasAutotransfor.html).
- **On the 8500 this changed the result** (600 kW DC fast at `m1047325`, new under / over / thermal):
  - v0.3.4, station added after the baseline solve, so starting from its settled taps: 139 / 7 / 21 (run `20261123T071035Z_9a1a73`);
  - the same model solved from scratch through the two-file method: 66 / 14 / 0;
  - v0.4.0 (with the service transformer): 6 / 14 / 0 (run `20261215T012748Z_3486f5`).

  One tap step flips dozens of nodes near 0.95 pu.
- **Option B is closer to a running grid:** when a station switches on, the regulators react from where they already are. Both options are one snapshot at full draw; B changes only the starting point.
- **The two-file method itself adds nothing:** under v0.4.0, a station model with only the Redirect, or with a 0 kW load, matched the baseline exactly on both feeders.

### What changed
- **Procedure 0.4.1:** the station model's path is no longer in the first message. After the baseline solve the LLM calls `prepare_station_model()` (no arguments), then compiles the path it returns. Budget still 70; an 8500 run is about 44 calls (+1 for the tool, −1 because the with-station solve no longer needs its retry).
- **`prepare_station_model`** (a runner tool like `read_artifact`, not a PowerMCP tool; approved by Taha):
  - only when the loaded circuit is the solved baseline of the request's model file; otherwise a tool error back to the LLM;
  - **code reads the values itself** from PowerMCP in the run's session (regcontrols, pd_elements, transformers, each capacitor; each retried once), as the preflight does: logged as `prepare_tool` in the transcript and listed with the preflight's calls (n = 0); not saved as artifacts, not counted in the budget;
  - writes `<stem>__station_<hash>.dss` and returns the path. Load levels use their own baseline.
- **Station model order:** the relative Redirect; **state lines**, `Transformer.<name>.wdg=<tapwinding> Tap=<pu>` per regulator and `Capacitor.<name>.states=[...]` per capacitor (Python `repr` values; states space-separated, e.g. `[1 0]`); the station's elements; `MakeBusList` and `SetkVBase`. The controls stay active and react from there.
  - **Syntax** from the OpenDSS docs: Transformer properties (`Wdg`, `Tap`; Properties16) and Capacitor `states` (https://opendss.epri.com/Properties12.html). The 123-bus files already write taps this way.
  - **Taps are set on the Transformer, not with the RegControl's `TapNum`** (Taha): `Tap` is in per unit, the unit already recorded, so nothing is converted.
- **The tap is read from the tap winding:** `taps[tapwinding]`, not the `tap` column (which is the *active* winding's). One shared function for the tool, extraction, the `regulator_at_tap_limit` caveat, the transformers view and `reference.py`. On both feeders every RegControl has `tapwinding` 2 and the active winding is 2, so no value changed.
- **Checks:**
  - **(a)** also checks one state line per regulator (at its tap winding) and per capacitor, none extra or missing, the order, and that each value equals the **submitted** baseline, so a baseline re-solved after the tool call is caught. A mismatch is `unexpected_error`, like the rest of (a).
  - **(d)** the with-station run compiles the tool's path; a run that never called the tool is rejected ("never prepared").
- **Solver tolerance unchanged** (Taha, 2026-12-16): OpenDSS's default (`Tolerance` 0.0001; https://opendss.epri.com/Options.html).
- **Builder's choices:** a tool error stops the stand-in with `charger_add_failed`; the preflight now checks only the station folder; the unused `regulator_names` was removed; the checklist has a `--key` option; replay writes station models into `<recording>/_derived`.

### Found in the review (free probes, 2026-12-16)
- **Other controls:** none besides RegControl and CapControl. The 8500 has 12 RegControls and 9 CapControls (`capbank3` has none); the 123-bus has 7 RegControls and no CapControls.
- **The solver's stopping point:** at OpenDSS's default tolerance, re-solving the baseline from its own settled state differs by up to 3.17e-4 pu on the 8500 (4.05e-6 pu on the 123-bus); at `Tolerance=1e-10` the gap vanishes. The 8500 baseline itself is up to 1.67e-4 pu from the tight solution, with 59 thermal violations there against 61 at the default. This is in every version; it's covered by the stated limitation (trust the verdict, not the exact count).
- **An idle station transformer** (`%noloadloss 0`, `%imag 0`) changes almost nothing: 1.7e-8 pu (123-bus) and 3.2e-8 pu (8500), from OpenDSS's default `ppm_antifloat` (1e-10 pu with it set to 0).

### Tests (free)
- **Null-station test** (`agent3/testing/test_null_station.py`, `test_the_state_lines_reproduce_the_baseline[feeder-case]`):
  - both feeders; (i) Redirect + state lines; (ii) the same plus the station transformer and 0 kW loads;
  - solved at `Set Tolerance=1e-10` (**arbitrary**, test only), each must match the baseline solved at the same tolerance; margin 1e-7 pu (placeholder);
  - worst gaps: (i) 2.2e-12 pu (123-bus), 3.8e-11 pu (8500); (ii) 1.7e-8, 3.2e-8 pu. Taps and capacitor states equal in all four;
  - the 8500 cases need `AGENT3_TEST_FEEDER_8500` and skip without it. Run alone: `python -m pytest agent3/testing/test_null_station.py -q -s`.
- **pytest: 881 passed, 2 skipped** (845 before; the skipped ones are the 8500 null-station cases). Stand-in checklist **75/75**. Null-station test 4/4 with the 8500 set.
- **Answer key, fixtures (`ok_600`, `ok_2400`) and recorded tool outputs regenerated** (approved by Taha 2026-12-16), each from the official generator and identical to the scratch copies reviewed first:
  - baselines unchanged;
  - `ok_600`: no tap changes (v0.4.0: reg4a, reg4b, reg4c), so Agent 4's C10 now runs on it (pass); largest drop at 83.1 (was 63.1); feeder kW change +624.9 (was +629.0); with-station v_max 1.0431 pu (was 1.0497);
  - `ok_2400`: reg4a 1.09375 → 1.0875, reg4c 1.05625 → 1.05; with-station v_min 0.9489530124612956 pu (`ev_bldg_60.1`);
  - `ok_l2_35`: thermal made worse 1 → 3 (l3 and l7);
  - 13 tests' expected values updated, each read from the regenerated data.

### Results

| 8500, 600 kW at `m1047325` (stand-in / reference, no LLM) | v0.3.4 | v0.4.0 | v0.4.1 |
|---|---|---|---|
| New under / over / thermal | 139 / 7 / 21 | 6 / 14 / 0 | **111 / 7 / 21** |
| `vreg4_a` | 1.09375 | 1.09375 | **1.1** (its maximum; `regulator_at_tap_limit` fires) |
| `vreg4_b` | 1.0875 | 1.09375 | 1.09375 |
| With-station solve needs the 50-iteration retry | no | yes | no |

- **The baseline still needs its retry.**
- **The old run is reproduced:** the v0.3.4 model under Option B matches `20261123T071035Z_9a1a73` (feeder kW within 4e-8 kW, voltages within about 1e-12 pu, every tap equal).
- **Live, full pipeline** (2026-12-16, run `20261216T233421Z_959567`, as modelled): **bad, high, $0.5274** (Agent 3 $0.1200, Agent 4 $0.1124, Agent 5 $0.1567, Agent 6 $0.1382; Agent 4 `proceed`; Agent 6 approved).
  - 111 new undervoltages (42 service, 69 primary), 188 worse; 7 new primary overvoltages on phase 2 (highest `_hvmv_sub_lsb.2`, 1.0525 pu), 5 resolved; 21 new thermal, 61 worse (`line.ln6291242-1` about 138.6% → 148.5%).
  - Limiting factor `sx2748781a.1` (service undervoltage), 0.9256 → 0.9154 pu. `vreg4_a` 1.075 → 1.1; `vreg3_a` at 1.1. Losses +162.7 kW. Rules V-A1 to V-A4.

### Limitations
- **Tap limits:** PowerMCP gives `maxtap` / `mintap` only for a transformer's active winding (the `wdg` column; `get_element_data` has the same properties), and switching the active winding would change the circuit. On both feeders every regulator's active winding is its tap winding (2; maxtap 1.1, mintap 0.9), so `regulator_at_tap_limit` is correct there. On a feeder where they differ it would use another winding's limits. A guard comparing `wdg` with `tapwinding` is possible (not built).
- **Tap values** are written as PowerMCP prints them: exact for these feeders' 0.00625 steps, not checked for other step sizes.

### Outside the project (Taha pastes)
- `.env.example`: `AGENT3_TEST_FEEDER_8500=` (optional).
- `CLAUDE.md`: the Agent 3 row (v0.4.1), the two-file study bullet, and the null-station test in the free tests table.