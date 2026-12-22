# Agent 4 (Result Checker): Contract

2026-11-08 · Taha Riyaan (with John Lopes) · contract v0.1.0 (built and live-tested 2026-11-09; build notes in section 15) · changes 2026-11-16 in section 16 (C04 range, C09) · **changes 2026-11-30 in section 17 (v0.2.0: the building bus in C04 and C10; the connection in the review)** · 2026-12-16: fixtures after Agent 3 v0.4.1, section 18

This contract defines what Agent 4 receives, what it checks and what it returns, so it can be built without knowing how Agent 3 works inside. System-wide rules are in `claude/EV_Siting_Design_Decisions.md` (protected, authoritative). Agent 3's output is described in `claude/agent_contracts/agent3_grid_agent.md`; its history is in `claude/Agent3_Grid_Agent_Record.md`.

**Built after Agent 3 v0.2.0.** It relies on Agent 3's v0.2.0 changes (Agent 3 record, section 12): full violation lists in each snapshot, the comparison computed by code, and the internal-consistency validators moved into Agent 3.

**Format.** Each field is listed with its name, type, whether it's required, its meaning and an example. Every field is meant to map one-to-one onto a Pydantic model.

---

## 1. Job

- **Does:** decides whether Agent 3's numbers are **believable** (physically and electrically plausible) before anyone interprets them.
- **Doesn't:**
  - judge the site (that's Agent 5)
  - reroute anything (the Orchestrator decides)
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
| `AGENT4_SANITY_V_MIN_PU` | number | **0.8** | Lower bound for C04's warning: physical plausibility. **Placeholder, no source** *(changed 2026-11-16; was 0.9167, ANSI Range B; section 16)* |
| `AGENT4_SANITY_V_MAX_PU` | number | **1.2** | Upper bound for C04's warning. **Placeholder, no source** *(changed 2026-11-16; was 1.0583)* |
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
| C04 | Voltages possible | `v_min_pu`, `v_max_pu`, `charger_bus_v_pu` and *(since 2026-11-30)* `building_bus_v_pu` in both snapshots | **Fail** if any value isn't a finite number or is ≤ 0. **Warn** if any value is outside the plausibility range (**0.8–1.2 pu**, placeholder; section 16) | fail / warn |
| C09 | Limits agree with the violation lists | `v_max_pu`, `v_min_pu`, the voltage violation lists, `request.limits` | In each snapshot: `v_max_pu > v_max` **if and only if** there's at least one overvoltage, and `v_min_pu < v_min` **if and only if** there's at least one undervoltage. A value exactly at a limit isn't a violation. **Since 2026-11-16, the lists counted are `voltage_violations` plus `voltage_not_assessed`** (section 16) | fail |
| C10 | Charger-bus voltage didn't rise | `charger_bus_v_pu`, *(since 2026-11-30)* `comparison.building_bus_delta_v_pu`, `comparison.tap_changes`, `comparison.capacitor_changes` | **Only when no regulator tap or capacitor changed:** every charger-bus node (and every building-bus node that existed before the station) has a with-charger V ≤ its baseline V + 0.001 pu. Skipped when taps or capacitors changed (a rise is then legitimate) | warn |

**About C04's range** *(superseded 2026-11-16, kept for the record)*: it was ANSI C84.1 Range B for 120–600 V service voltage (110–127 V on a 120 V base). With real 120 V secondaries (the 8500), real but severe service voltages fell outside it, so the warning lowered confidence (Agent 5's C-2) for a result that wasn't doubtful. It's now a plausibility range; severity is judged by Agent 5 (F-A7).

**Why C04 is only a warn:** a voltage outside the range is *possible* on a badly overloaded feeder. It's a real (bad) result, not proof of an error. Only values that can't physically exist block.

**`suggested_next` when blocked:** `rerun_grid_agent` for C01, C02, C04 or C09 (most likely a run or copying problem).

## 7. Layer 2: LLM review

- **One call, fresh context.**
- **Gets:**
  - the station profile and charger kW
  - *(since 2026-11-30)* the connection: Agent 3's connection plan, without the station model's path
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
| `checker_version` | text | yes | The contract and code version | `0.2.0` *(was `0.1.0` until 2026-11-30)* |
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
| `message` | text | yes | One line, with the numbers | `with-charger min V 0.7900 pu is below the plausibility range (0.8)` |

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
- **C04:** pass. Every voltage, including the extremes 0.9706 and 1.0436, is inside the plausibility range (0.8–1.2 since 2026-11-16; also inside the earlier 0.9167–1.0583).
- **C09:** pass. The min of 0.9706 is ≥ 0.95, the max of 1.0436 is ≤ 1.05, and no voltage violations are listed.
- **C10:** runs, since no taps or capacitors changed. It passes if every charger-bus node fell or stayed within +0.001 pu.
- **Outcome:** with an LLM rating of plausible, `proceed`.

**3 MW**
- **C04:** pass. The max of 1.0562 is inside the range.
- **C09:** pass. The max of 1.0562 is > 1.05, and 9 overvoltages are listed.
- **C10:** skipped, because 6 regulators changed tap.
- **Outcome:** `proceed` if the LLM rates it plausible. The new violations are real results, which the Interpreter judges, not the checker.

## 11. Tracing

- **The run folder:** `runs/<run_id>/agent4/transcript.jsonl`, holding the LLM prompt and reply plus the Layer 1 results. This matches Agent 3 (`runs/<run_id>/agent3/transcript.jsonl`).
- **After a reroute to Agent 4:** it writes to `attempt_N/`, so nothing is overwritten.

## 12. Testing plan

- **Fixtures:**
  - the `ok_600` and `ok_2400` results *(`ok_3000` until 2026-11-30)*, built the same way Agent 3's stand-in builds them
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
- **Rerouting on `implausible`.** Instead of only flagging, the Orchestrator could reroute to Agent 3 once. The solver is deterministic, so identical numbers would rule out a copying slip. A reroute to Agent 3 costs about $0.4–0.5 since Agent 3 v0.3 (measured; it was about $3 before).
- **Which missing values are acceptable.** Once the Interpreter's rubric shows which values the verdict needs, decide which missing ones should warn or block.
- **The reroute limits after `blocked`:** part of the Orchestrator's contract.

## 14. Sources

- **ANSI C84.1 Range B, service voltage 110–127 V on a 120 V base** (quoted from C84.1-2011): USDA RUS Bulletin 1724D-113, https://rd.usda.gov/sites/default/files/UEP_Bulletin_1724D-113.pdf *(the earlier basis for C04; superseded 2026-11-16)*
- **Rows for service above 600 V** (2.4–34.5 kV: Range B 95–105.8%): Pacific Power Engineering Handbook 1C.2.1, https://www.pacificpower.net/content/dam/pcorp/documents/en/pp-rmp/power-quality-standards/1C_2_1_PF.pdf
- **When Range B applies** (limited in extent, frequency and duration): PG&E, Voltage Tolerance, https://PGE.com/assets/pge/docs/contact-us/report-an-issue/Voltage_Tolerance.pdf
- **OpenDSS load models, `Vminpu` / `Vmaxpu`:** https://opendss.epri.com/Properties7.html
- **Marginal losses (context for C06):** RAP, Lazar, *Line Losses and Reserves*, https://aceee.org/files/pdf/conferences/eer/2011/BS5C_Lazar.pdf

## 15. Build notes (2026-11-09)

- **Built** as `agent4/` (`checks.py`, `review.py`, `REVIEW_PROMPT.md`, `runner.py`) in the pipeline build, with a scripted LLM stand-in for offline tests.
- **The LLM review runs even when Layer 1 blocks** (Taha's choice), so its ratings are on disk when the Orchestrator reroutes. It still can't change a `blocked` outcome.
- **Structured output:** the review uses `with_structured_output(..., method="json_schema", include_raw=True)`, after LangChain warned that the default method may fail to parse on Claude Sonnet 5.5.
- **Live results:**
  - **600 kW at bus 60:** all code checks pass, Q1–Q3 and overall rated plausible, outcome `proceed`.
  - **3 MW at bus 60:** C01, C02, C04 and C09 pass (C09 finds the 9 listed overvoltages), C10 skipped (6 tap changes), all rated plausible, outcome `proceed`.

## 16. Changes 2026-11-16 (study setup for large feeders; approved by Taha)

Background: the first full run on the IEEE 8500-node (Agent 3 record §13–14).
1. **C04 is a plausibility check, 0.8–1.2 pu** (placeholder, no source), instead of ANSI Range B.
   - **Why:** on the 8500, 0.9158 pu at a real 120 V service node was below Range B, so C04 warned and Agent 5's C-2 lowered confidence. But the value was severe, not doubtful.
   - **Now:** a C04 warning means physically doubtful data, and severity is Agent 5's to judge (F-A7).
   - **Settings:** `AGENT4_SANITY_V_MIN_PU=0.8`, `AGENT4_SANITY_V_MAX_PU=1.2`.
2. **C09 counts not-assessed violations too.** Agent 3 now labels each voltage violation with a level (ANSI C84.1 classes) and moves nodes ≥ 100 kV to `voltage_not_assessed`. The summary's min and max still cover every node, so C09 counts `voltage_violations` plus `voltage_not_assessed`. Otherwise a run whose only violation is not assessed would be wrongly blocked.
3. **What the LLM review sees:** the caveats can carry `source` and `llm_note` (Agent 3 v0.3.0), and voltage rows carry a `level`. The review prompt is unchanged; it sees these as plain data.
4. **Tests:** Agent 4's tests updated and extended. The full suite passes (555), with the stand-in checklist at 37/37.

## 17. Changes 2026-11-30: v0.2.0 (business Level 2 and service transformers; approved by Taha)

Agent 3 v0.4.0 connects every station through a transformer to a low-voltage **building bus**, with one or more loads (Agent 3 record §17).

1. **C04** also checks every building-bus node voltage (`building_bus_v_pu`; a new building bus has none in the baseline).
2. **C10** also covers the building bus when it existed before the station (`comparison.building_bus_delta_v_pu`; empty for a new building bus). "Charger bus" still means the chosen bus.
3. **No check compares the feeder kW change with the station's kW,** so the new transformer's small losses need no allowance.
4. **The review gets `connection`** (the plan, without the station model's path). `REVIEW_PROMPT.md` v0.2.0: the station's loads sit on a building bus, usually behind a transformer the study added; a DC fast station is one three-phase load; business Level 2 is one single-phase load per wire pair (A-B, B-C, C-A), so the wires can be unevenly loaded; the feeder kW change includes the transformer's losses.
5. **`checker_version` 0.2.0.**
6. **Fixtures:** `ok_3000` replaced by `ok_2400`. On both fixtures C10 is now skipped (the regulators tap: 3 on `ok_600`, 5 on `ok_2400`); `ok_2400`'s C09 finds 1 listed undervoltage (the new building bus, `ev_bldg_60.1`, 0.9491 pu). *(Since 2026-12-16, `ok_600` has no tap changes, so C10 runs and passes there; section 18.)*

## 18. Fixtures after Agent 3 v0.4.1 (2026-12-16)

Agent 3 v0.4.1 starts the with-station solve from the baseline's settled regulator taps and capacitor states (Agent 3 record §18). **Agent 4's checks and prompt are unchanged** (`checker_version` 0.2.0); only the fixtures and the tests' expected values moved.
- **`ok_600`:** no tap or capacitor changes now, so **C10 runs** (it was skipped) and passes: no charger-bus node rose by more than 0.001 pu. With-station v_min 0.9677207007737914 pu (the building bus, node 1).
- **`ok_2400`:** still 5 tap changes, so C10 is still skipped. With-station v_min 0.9489530124612956 pu, the new building bus `ev_bldg_60.1`.