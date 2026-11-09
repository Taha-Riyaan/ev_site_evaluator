> **Copy for Claude Code.** Source of truth: the claude.ai project doc `claude/agent_contracts/agent4_result_checker.md` (copied 2026-11-08). Do not edit this copy; ask the user to update the original, then refresh this file.

# Agent 4 (Result Checker): Contract

2026-11-08 · Taha Riyaan (with John Lopes) · contract v0.1.0 (not built yet)

This contract defines what Agent 4 receives, what it checks and what it returns, so it can be built without knowing how Agent 3 works inside. System-wide rules are in `claude/EV_Siting_Design_Decisions.md` (protected, authoritative). Agent 3's output is described in `claude/Agent3_Grid_Agent_Record.md`.

**Built after Agent 3 v0.2.0.** This contract assumes Agent 3's planned changes have been made first (Agent 3 record, section 12): full violation lists in each snapshot, the comparison computed by code, and the internal-consistency validators moved into Agent 3.

**Format.** Each field is listed with its name, type, whether it's required, its meaning and an example. Every field is meant to map one-to-one onto a Pydantic model.

---

## 1. Job

- **Does:** decides whether Agent 3's numbers are **believable** (physically and electrically plausible) before anyone interprets them.
- **Doesn't:**
  - judge the site (that's Agent 5)
  - rerun anything
  - re-check what Agent 3's validators already guarantee (section 5)
- **Two layers:** code checks first, then one LLM review.

## 2. When it runs

- **Only when Agent 3 returns `status = ok`.**
- Any other status goes straight back to the Orchestrator. Agent 3's own failure report is enough (`status`, `failed_stage`, `reason`, partial results, recovery actions).

## 3. Input

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `run_id` | text | yes | The run this check belongs to | `20261108T171900Z_4fbe57` |
| `grid_result` | Agent 3's `GridResult` | yes | Agent 3's full output: `request` (including `limits`), `run_facts`, `baseline`, `with_charger`, `comparison`, `caveats` | — |
| `station_profile` | the Orchestrator's station profile | yes | `station_type`, `ports`, `kw_per_port`, `simultaneity`, `total_kw`. The LLM layer needs the station type | DC fast, 4 × 150 kW, simultaneity 1.0 → 600 kW |

**How the data gets here:** the node wrapper reads `grid_result` from Agent 3's slot in the shared run state and `station_profile` from the Orchestrator's slot. Agent 4 itself never touches the run state.

## 4. Settings (configuration, prefix `AGENT4_`)

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `AGENT4_LLM_MODEL` | text | not set | Overrides the system-wide `FLOW_LLM_MODEL` for this agent only. If not set, `FLOW_LLM_MODEL` is used (`anthropic:claude-sonnet-5-5`). No effort setting for now |
| `AGENT4_SANITY_V_MIN_PU` | number | 0.9167 | Lower bound for C04's warning (section 6). **Placeholder** |
| `AGENT4_SANITY_V_MAX_PU` | number | 1.0583 | Upper bound for C04's warning. **Placeholder** |
| `AGENT4_V_RISE_TOLERANCE_PU` | number | 0.001 | Tolerance for C10. The same value as Agent 3's voltage threshold for `made_worse` |

The voltage limits (0.95 / 1.05 pu) and the thermal limit (100%) are **not** Agent 4 settings. They are read from `grid_result.request.limits`, so every agent uses the same values.

**No rounding** anywhere. Values are compared exactly as Agent 3 reported them.

## 5. Already guaranteed by Agent 3 (don't re-check)

Agent 3's validators reject any submission that breaks these, and its LLM fixes the problem within its own 3 attempts:

- feeder kW > 0 and losses ≥ 0 in both runs
- min V ≤ every charger-bus node voltage ≤ max V in both runs
- feeder kW rose with the charger (otherwise the runs may be swapped)
- losses rose with the charger, unless regulator taps or capacitors changed (then a `losses_decreased` caveat is required)
- every required run fact is filled in for `ok`, and a missing largest voltage drop carries a `value_unavailable` caveat
- every listed violation is actually outside its limit, with no duplicates
- the changes, labels, counts and worst-10 table are **computed by code**, not written by the LLM

## 6. Layer 1: code checks

Each check gives one of:
- **pass**
- **warn:** goes forward with a warning
- **fail:** blocks; the result goes back to the Orchestrator, not on to the Interpreter
- **skipped:** with the reason

| ID | Check | Reads | Rule | If broken |
|---|---|---|---|---|
| C01 | Baseline exists | `baseline` | Snapshot present. Agent 3's model already requires this for `ok`; it's kept because this check was assigned to the checker | fail |
| C02 | With-charger run exists | `with_charger` | Snapshot present | fail |
| C04 | Voltages possible and tolerable | `v_min_pu`, `v_max_pu`, `charger_bus_v_pu` in both snapshots | **Fail** if any value isn't a finite number or is ≤ 0. **Warn** if any value is outside the sanity range (0.9167–1.0583 pu, placeholder) | fail / warn |
| C09 | Limits agree with the violation lists | `v_max_pu`, `v_min_pu`, the voltage violation lists, `request.limits` | In each snapshot: `v_max_pu > v_max` **if and only if** there's at least one overvoltage, and `v_min_pu < v_min` **if and only if** there's at least one undervoltage. A value exactly at a limit isn't a violation | fail |
| C10 | Charger-bus voltage didn't rise | `charger_bus_v_pu`, `comparison.tap_changes`, `comparison.capacitor_changes` | **Only when no regulator tap or capacitor changed:** every charger-bus node has a with-charger V ≤ its baseline V + 0.001 pu. Skipped when taps or capacitors changed (a rise is then legitimate) | warn |

**About C04's range:** it's ANSI C84.1 Range B for 120–600 V service voltage (110–127 V on a 120 V base). That row is used because the feeder's customers sit behind service transformers. ANSI's rows for service above 600 V put Range B's floor at 0.95 pu, the same as the healthy limit, so a warning based on them would add nothing.

**Why C04 is only a warn:** a voltage outside Range B is *possible* on a badly overloaded feeder. It's a real (bad) result, not proof of an error. Only values that can't physically exist block.

**`suggested_next` when blocked:** `rerun_grid_agent` for C01, C02, C04 or C09 (most likely a run or copying problem).

## 7. Layer 2: LLM review

- **One call, fresh context.**
- **Gets:**
  - the station profile and charger kW
  - both snapshots
  - the computed comparison (including the worst-10 table)
  - the caveats
  - the Layer 1 results
- **Doesn't get:** Agent 3's transcript or reasoning.
- **Answers three questions,** each rated `plausible` / `unsure` / `implausible`, with a one-line reason citing numbers from the input:

| ID | Question |
|---|---|
| Q1 | Does the size of the voltage change fit the charger's size and type? |
| Q2 | Do the new and worsened violations make sense, e.g. overloads on lines feeding the bus, or overvoltages explained by tap changes? |
| Q3 | Do the numbers form a coherent picture overall? |

- **Then an overall rating** (same three values) with a one-line reason.
- **Rules:**
  - No verdict on the site.
  - No numbers that aren't in the input.
  - Thermal violations under a `placeholder_line_ratings` caveat are artifacts of missing data, not a sign the results are implausible.
- **Effect on the outcome:**
  - **The LLM never blocks.**
  - **`implausible`** (any question or overall) sets `needs_review = true` and adds a warning.
  - **`unsure`** adds a warning.
- **If the LLM call fails:** `llm_review` is left empty and a warning is added. The run isn't blocked.
- **Prompt wording:** written by the builder from the questions and rules above.

## 8. Outcome logic

1. Any Layer 1 **fail** → `blocked`.
2. Otherwise, any warn, any LLM `unsure` or `implausible`, or the LLM unavailable → `proceed_with_warnings`.
3. Otherwise → `proceed`.

**`blocked` doesn't mean the whole run failed.** It means the result goes back to the Orchestrator instead of on to the Interpreter, and the Orchestrator decides what happens next.

## 9. Output: `CheckResult`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `outcome` | one of `proceed` / `proceed_with_warnings` / `blocked` | yes | The overall result (section 8) | `proceed` |
| `needs_review` | true / false | yes | True if the LLM rated anything `implausible`. The final answer must show it | `false` |
| `code_checks` | list of `CheckItem` | yes | One item per Layer 1 check | — |
| `llm_review` | `LLMReview`, or empty | no | Empty if the LLM call failed | — |
| `warnings` | list of `Warning` | yes (may be empty) | Everything the Interpreter must mention | — |
| `block` | `BlockInfo`, or empty | only when `blocked` | Why it was blocked, and the suggested next step | — |
| `checker_version` | text | yes | The contract and code version | `0.1.0` |
| `settings_used` | settings | yes | The settings values in force for this check (section 4) | — |

**`CheckItem`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `check_id` | text | yes | `C01`, `C02`, `C04`, `C09`, `C10` | `C09` |
| `outcome` | one of `pass` / `warn` / `fail` / `skipped` | yes | The result | `pass` |
| `detail` | text | yes | One line, with the numbers | `max 1.0436 ≤ 1.05 and no overvoltages listed` |
| `values` | name → number | yes | The numbers the check used, exactly as received | `{"v_max_pu": 1.0436, "v_max": 1.05}` |

**`LLMReview`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `answers` | list of `{question_id, rating, reason}` | yes | One item each for Q1–Q3 | `Q1, plausible, "largest drop −0.0094 pu for 600 kW"` |
| `overall` | `{rating, reason}` | yes | The overall rating | `plausible, "rise of 623.4 kW matches the charger and losses"` |
| `llm_model` | text | yes | The model actually used | `anthropic:claude-sonnet-5-5` |

**`Warning`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `source` | one of `code` / `llm` | yes | Where it came from | `code` |
| `check_id` | text | yes | A check (`C04`) or a question (`Q2`, `overall`, `llm_unavailable`) | `C04` |
| `message` | text | yes | One line, with the numbers | `with-charger min V 0.9100 pu is below ANSI Range B (0.9167)` |

**`BlockInfo`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `failed_checks` | list of text | yes | The checks that failed | `["C09"]` |
| `reason` | text | yes | One line | `with-charger max V 1.0562 > 1.05 but no overvoltages listed` |
| `suggested_next` | one of `rerun_grid_agent` / `stop` | yes | A suggestion only: the Orchestrator decides | `rerun_grid_agent` |

**Agent 3's numbers are referenced, not copied.** `CheckResult` doesn't repeat the grid data. The Interpreter's node wrapper reads both `grid_result` and `check_result` from the run state, so there's only one copy of the numbers.

## 10. Worked examples (IEEE 123-bus, charger at bus 60)

**600 kW**
- **C01, C02:** pass.
- **C04:** pass. Every voltage, including the extremes 0.9706 and 1.0436, is inside 0.9167–1.0583.
- **C09:** pass. The min of 0.9706 is ≥ 0.95, the max of 1.0436 is ≤ 1.05, and no voltage violations are listed.
- **C10:** runs, since no taps or capacitors changed. It passes if every charger-bus node fell or stayed within +0.001 pu.
- **Outcome:** with an LLM rating of plausible, `proceed`.

**3 MW**
- **C04:** pass. The max of 1.0562 is ≤ 1.0583.
- **C09:** pass. The max of 1.0562 is > 1.05, and 9 overvoltages are listed.
- **C10:** skipped, because 6 regulators changed tap.
- **Outcome:** `proceed` if the LLM rates it plausible. The new violations are real results, which the Interpreter judges, not the checker.

## 11. Tracing

- **The run folder:** `runs/<run_id>/agent4/transcript.jsonl`, holding the LLM prompt and reply plus the Layer 1 results. This matches Agent 3 (`runs/<run_id>/agent3/transcript.jsonl`).
- **If the check is rerun:** it writes to `attempt_N/`, so nothing is overwritten.

## 12. Testing plan

- **Fixtures:**
  - the `ok_600` and `ok_3000` results, built the same way Agent 3's stand-in builds them
  - **one deliberately broken copy per check,** e.g. a max V of 1.06 with no overvoltages listed (C09), or a charger-bus V rising with no tap changes (C10)
- **The LLM layer:** a scripted stand-in, the same approach as Agent 3, covering plausible, unsure, implausible and a failed call. Each must lead to the right outcome and `needs_review`.
- **Cost:** everything above is free. One optional live LLM call costs cents.

## 13. Later (not in this contract)

- **C06, energy balance (deferred).** It would check that the feeder rise is explained by the charger, the extra losses and voltage-dependent loads:
  - **The left-over** = rise in feeder kW − rise in losses − charger kW. That's the change in all the *other* loads.
  - **The bound:** |left-over| ≤ ((1 + r)² − 1) × baseline load kW, where r is the largest relative voltage change at any node and baseline load = baseline feeder kW − baseline losses.
  - **Basis:** no OpenDSS load responds more strongly than constant impedance (power proportional to voltage squared), and loads outside `Vminpu` / `Vmaxpu` revert to constant impedance (OpenDSS Load properties).
  - **600 kW example:** 623.4 − 35.0 − 600 = −11.6 kW, against an allowance of about ±66 kW.
  - **Why it's deferred:**
    - it's loose, so it only catches gross errors
    - it needs a new Agent 3 field: the largest relative voltage change, rises included
    - it has two exceptions: exponential loads with an exponent above 2, and the charger itself dropping below 0.95 pu
  - **Possibly simpler:** compare the charger's actual drawn kW with the requested kW, *if* a PowerMCP tool returns a load's power (not yet checked).
  - **Context, not used as a check:** extra losses from extra load run at about twice the average resistive loss rate, because losses grow with current squared (RAP). It's an estimate, not a bound.
- **Rerunning on `implausible`.** Instead of only flagging, the Orchestrator could rerun Agent 3 once. The solver is deterministic, so identical numbers would rule out a copying slip. The cost is about $3 per rerun.
- **Which missing values are acceptable.** Once the Interpreter's rubric shows which values the verdict needs, decide which missing ones should warn or block.
- **The rerun limits after `blocked`:** part of the Orchestrator's contract.

## 14. Sources

- **ANSI C84.1 Range B, service voltage 110–127 V on a 120 V base** (quoted from C84.1-2011): USDA RUS Bulletin 1724D-113, https://rd.usda.gov/sites/default/files/UEP_Bulletin_1724D-113.pdf
- **Rows for service above 600 V** (2.4–34.5 kV: Range B 95–105.8%): Pacific Power Engineering Handbook 1C.2.1, https://www.pacificpower.net/content/dam/pcorp/documents/en/pp-rmp/power-quality-standards/1C_2_1_PF.pdf
- **When Range B applies** (limited in extent, frequency and duration): PG&E, Voltage Tolerance, https://PGE.com/assets/pge/docs/contact-us/report-an-issue/Voltage_Tolerance.pdf
- **OpenDSS load models, `Vminpu` / `Vmaxpu`:** https://opendss.epri.com/Properties7.html
- **Marginal losses (context for C06):** RAP, Lazar, *Line Losses and Reserves*, https://aceee.org/files/pdf/conferences/eer/2011/BS5C_Lazar.pdf
