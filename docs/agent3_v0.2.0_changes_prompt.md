# Task: Agent 3 (Grid Agent) v0.1.0 → v0.2.0

## Read first
1. `.claude/CLAUDE.md`: the project rules. They still apply.
2. `docs/agent3_record.md`: Agent 3's design record. **Section 12** lists these changes; sections 3–4 describe the current design.
3. `docs/agent_contracts/agent4_result_checker.md`: the next agent, which consumes Agent 3's output. It explains *why* these changes are needed (section 5: "Already guaranteed by Agent 3").
4. The current code in `agent3/`. **The repo was restructured recently** (package imports, shared `config.py` at the root, `agent3/settings.py`). Work from what's actually there. If anything below doesn't match the code (a name, a file, a field), stop and tell me before guessing.

## Permissions for this task
- **You have my permission to edit `agent3/models.py` and `agent3/SKILL.md`** for the changes described here, and nothing beyond them. Claude Code will still prompt me for each edit; that's expected.
- **Don't change `agent3/testing/answer_key.json`.** If you think it must change, stop and explain why.
- **Don't edit anything in `docs/`.** Those files are copies; I update them myself.
- **Don't touch PowerMCP. Don't read or print `.env`.**
- **Don't run any tests or commands that execute code until I confirm** (section "When you're done"). **Never run `--mode live`.**

## The goal, in one paragraph
Today the LLM writes the whole comparison: changes, violation labels, counts and the worst-10 table. Arithmetic, labelling and counting by an LLM is a known error source (record section 6.3). In v0.2.0:
- **The LLM reports raw facts only:** both snapshots, *full* violation lists and the largest voltage drop.
- **Code computes the comparison.**
- **New validators** catch internally inconsistent submissions *inside* Agent 3's loop, so the LLM fixes them within its existing 3 attempts. That's much cheaper than the Orchestrator rerunning all of Agent 3.
- **The LLM keeps its role:** running the procedure, choosing tools, recovery, investigating odd results, deciding failure status, and writing the caveats.

## Changes

### 1. No rounding anywhere (`SKILL.md`)
- **Add a rule** to the Rules section: *"Copy every value exactly as the tool returned it. Never round, truncate or reformat numbers."*
- **Remove** the instruction in step 2 to round `charger_kv_ll` to 4 decimals. The value is `kv_base × √3`, unrounded.
- **Search the rest of `SKILL.md`** for any other rounding or formatting instruction and remove it. Tell me what you found.
- **Don't add rounding anywhere in code either,** including in the new comparison code.

### 2. Full violation lists in each snapshot (`models.py`)
- **Add two models:**
  - **`VoltageViolation`**:
    - `node: str`, in the form `'<bus>.<node>'`, e.g. `'83.2'`
    - `kind: Literal["undervoltage", "overvoltage"]`
    - `value_pu: float`
  - **`ThermalViolation`**:
    - `element: str`, e.g. `'line.l115'`
    - `loading_pct: float`, the % of the normal rating: the highest across terminals and phases, as the procedure already says
- **In `Snapshot`, add:**
  - `voltage_violations: list[VoltageViolation]`, **every** node value outside the limits, not a top N
  - `thermal_violations: list[ThermalViolation]`, **every** element over the thermal limit
- **Remove** `voltage_violation_count` and `thermal_violation_count` from `Snapshot`. The counts now come from the lists. If anything needs per-snapshot counts, add a plain Python `@property`, not a field (see the round-trip note in change 3).
- **Keep every other `Snapshot` field as it is.**

### 3. The comparison is computed by code (`models.py`, a new `agent3/compare.py`, `runner.py`)
- **In `AgentSubmission`:**
  - **Remove** the `comparison` field. The LLM no longer submits it.
  - **Add** `largest_voltage_drop: Optional[LargestDropInput]`, where **`LargestDropInput`** has `node: str`, `baseline_pu: float` and `with_charger_pu: float`. The LLM still finds it from the two LN voltage tables (as step 9 says now). It doesn't write the difference.
- **In `GridResult`:** add `comparison: Optional[Comparison]`, **filled in by the runner**, never by the LLM. It's `None` unless the status is `ok`.
- **Create `agent3/compare.py`** with one pure function, `build_comparison(baseline, with_charger, largest_drop, limits) -> Comparison`. It produces the same `Comparison` model as today, with these fields:
  - **`delta_feeder_kw`, `delta_feeder_kvar`, `delta_losses_kw`:** with-charger minus baseline.
  - **`charger_bus_delta_v_pu`:** per node present in both snapshots.
  - **`largest_voltage_drop`:** a `VoltageChange` built from `LargestDropInput`, with `delta_pu` computed. `None` if the input is `None`.
  - **`tap_changes`:** only regulators whose tap differs. **`capacitor_changes`:** only capacitors whose state differs, in the existing string format `'[1] -> [0]'`.
  - **Matching violations:** match by `(node or element, kind)` between the two snapshots.
    - In both runs: `made_worse` or `unchanged`. The thresholds are the existing constants `VOLTAGE_WORSE_THRESHOLD_PU` and `THERMAL_WORSE_THRESHOLD_PCT`; a row is `made_worse` only if it got worse by **strictly more than** the threshold.
    - Only with the charger: `new`. Only in the baseline: `resolved`.
    - A node that's undervoltage in one run and overvoltage in the other gives two rows: one `resolved` and one `new`.
  - **`violation_counts`:** totals per label and kind, with zero entries left out (as today).
  - **`violation_table`:** for each label and kind, the worst `WORST_N_PER_LABEL` rows. "Worst" is defined as `SKILL.md` step 9 defines it now: furthest beyond the limit, using the with-charger value (the baseline value for `resolved`).
- **Keep the existing validators** on `ViolationRow` (labels match their thresholds) and `Comparison` (the table matches the counts). They now act as a safety check on `build_comparison`'s output.
- **The runner:** after a submission passes validation and the status is `ok`, call `build_comparison` and put the result in `GridResult.comparison`.
  - Anything `build_comparison` could object to must already be caught by the submission validators (change 4), so the LLM gets the error inside its loop.
  - If `build_comparison` still raises, return `status = unexpected_error`, `failed_stage = "submission"`, and the exception message as the reason.
- **Round-trip:** `GridResult.model_validate(gr.model_dump(mode="json"))` must work, because Agent 4 will load `GridResult` from JSON. Watch out for `extra="forbid"` together with any computed or derived values.
- **Leave `testing/compare.py` alone as an independent implementation.** It's the reference that `testing/reference.py` uses to generate the answer key.
  - Don't make the production `agent3/compare.py` import it, and don't make it import the production one.
  - Two independent implementations checking each other is intended.
  - Update `testing/compare.py` only where the model shapes changed (e.g. it builds a `Snapshot`).

### 4. New validators on `AgentSubmission` (internal consistency)
**How they behave:**
- They raise `ValueError` with a message that tells the LLM exactly what's wrong and what to do, like the existing validators.
- They count against the same 3-attempt counter (no runner change needed for that).
- Several of them need `request.limits`. The submission doesn't contain the request, so **pass the limits in through Pydantic's validation context** (`model_validate(data, context={"limits": ...})`) from wherever the runner validates `submit_result`.
- **Apply V1–V4 to each snapshot that's present,** for any status, since partial results may be submitted. **Apply V3 and V4 only when both snapshots are present.**

| ID | Rule | Message should say |
|---|---|---|
| V1 | `feeder_kw > 0` and `losses_kw >= 0` | which snapshot and value |
| V2 | `v_min_pu <= every value in charger_bus_v_pu <= v_max_pu` | which snapshot, node and values |
| V3 | `with_charger.feeder_kw > baseline.feeder_kw` | that feeder power didn't rise after adding a load, so the two snapshots may be swapped |
| V4 | `with_charger.losses_kw > baseline.losses_kw`, **unless** `regulator_taps` or `capacitor_states` differ between the snapshots. **In that case** a caveat with the new code `losses_decreased` must be present | losses fell; if controls changed, add the `losses_decreased` caveat with the numbers, otherwise recheck the values |
| V5 | When `status == "ok"`, these `run_facts` fields must not be `None`: `bus_nodes`, `bus_kv_base_ln`, `charger_kv_ll`, `charger_name`, `baseline_max_iterations`, `charger_max_iterations`, `baseline_converged`, `charger_converged`, `charger_confirmed_in_model` | the missing field names |
| V6 | When `status == "ok"` and `largest_voltage_drop is None`, a `value_unavailable` caveat whose `detail` contains `largest_voltage_drop` must be present | that the caveat is missing |
| V7 | Within each snapshot, there are no duplicate `node` values in `voltage_violations` and no duplicate `element` values in `thermal_violations` | the duplicates |
| V8 | Every listed violation is really outside its limit. Undervoltage: `value_pu < v_min_pu`. Overvoltage: `value_pu > v_max_pu`. Thermal: `loading_pct > thermal_limit_pct`. A value exactly at a limit isn't a violation | the entry, its value and the limit. Remind the LLM that the voltage tool lists *every* node of a violating bus, so only out-of-limit node values belong in the list |

**Also:**
- **Add `losses_decreased`** to `CaveatCode`, with a comment ("losses fell with the charger; controls changed").
- **Update `_status_consistency`:** `ok` now requires `baseline` and `with_charger`, not `comparison`.
- **Before finalising V2, check it against the 123-bus reference data** (the stand-in or reference numbers). Does the results-summary min/max actually bound the LN-table charger-bus values *exactly*? If not, **stop and tell me the size of the mismatch.** Don't invent a tolerance.

### 5. Settings
- **The system-wide model** is `FLOW_LLM_MODEL` (default `anthropic:claude-sonnet-5-5`).
- **Agent 3 uses `AGENT3_LLM_MODEL` if it's set, and `FLOW_LLM_MODEL` otherwise.** Check how `agent3/settings.py` handles `llm_model` now. If this already works, say so and change nothing. If not, make it work using the existing `validation_alias` pattern.
- **No effort or reasoning setting.** Don't add one.
- **`.env.example`:** make sure there's a commented `# AGENT3_LLM_MODEL=` line with a one-line explanation.

### 6. `Limits` field descriptions (`models.py`, text only)
Change the `v_min_pu` / `v_max_pu` descriptions from "ANSI C84.1 Range A lower/upper limit" to: *"NY DPS interconnection criteria: undervoltage > 95% / overvoltage < 105% at primary nodes."*

### 7. `SKILL.md` procedure updates (version 0.2.0)
- **Version:** `metadata.version` goes to `"0.2.0"`, and `PROCEDURE_VERSION` in `models.py` to `"0.2.0"`. Step 10's mention of the version must match.
- **Steps 4 and 8 (recording each run):** fill `voltage_violations` (each node value actually outside the limits, with its kind and value) and `thermal_violations` (each element over the limit, with its % from the loading table). Remove any instruction to write counts.
- **Step 9:** rename it to "Find the largest voltage drop". The LLM only fills `largest_voltage_drop` (node, baseline value, with-charger value) from the two LN voltage tables, and adds a `value_unavailable` caveat if it can't. **Remove** every instruction about labels, counts, the worst-10 table, changes and the comparison, and add one line: *"The comparison, labels and counts are computed by code from your snapshots."*
- **Losses:** add a short instruction. If losses fell after adding the charger, check whether regulator taps or capacitors changed. If they did, add a `losses_decreased` caveat with the numbers. If they didn't, recheck the values, because a fall is almost certainly a recording error.
- **Step 10 (submit):** briefly list the new validation rules (V1–V8) so the LLM knows what will be rejected.
- **Keep everything else unchanged:** the steps, their order, the rules, recovery and the failure submissions. Don't reword sections you aren't changing.
- **Report** the `submit_result` schema size before and after (`len(json.dumps(AgentSubmission.model_json_schema()))`), since it's resent on every LLM call.

### 8. Tests and test tools (`agent3/testing/`)
- **`standin.py`:** update the scripted submissions to the new schema: lists in the snapshots, `largest_voltage_drop`, no `comparison`.
- **`checklist.py`:** it reads `r.comparison` from the `GridResult`, which now comes from code. Confirm that K02–K09 still read the right fields; update the field paths if the snapshot shape changed (e.g. counts). **Keep the checks' meaning and tolerances unchanged.**
- **`reference.py`:** it must still produce an answer key in the **same format**. If its output would change in any way, stop and tell me.
- **`test_runner.py`:** fix any tests broken by the schema change, and add:
  - **`build_comparison` on the 123-bus data** (from the stand-in or reference) for `ok_600` and `ok_3000`, reproducing the answer key's `violation_counts`, labels, `delta_feeder_kw` and `tap_changes`
  - **`build_comparison` edge cases:** a change exactly at a threshold gives `unchanged`; a node changing from undervoltage to overvoltage gives one `resolved` and one `new` row; more than 10 rows of one label and kind are truncated to the worst 10
  - **one rejecting test and one accepting test for each validator V1–V8,** including V4's caveat case and V2 on partial results
  - **`GridResult`** JSON round-trip
  - **the runner:** an `ok` submission leads to `GridResult.comparison` being filled in; a failure status leaves it `None`
- **Tell me the new test count** (it was 23, plus whatever the restructure added).

## Out of scope (don't do)
- The C06 field (the largest *relative* voltage change, including rises). It's deferred.
- A provenance check against the transcript (record 6.6).
- The wrapper stage (record 6.5).
- Any Agent 4 code.
- Prompt caching, the curated tool subset, single-phase chargers, the `Vminpu` change.

## When you're done
**Report:**
1. the files you changed
2. a field map: old field → new field, or removed
3. anything in this prompt you couldn't do as written, and why
4. the schema size before and after
5. the new test count

**Then ask me before running anything.** The tests I expect to approve:
- `python -m pytest agent3/testing -q` (or the restructured equivalent)
- the checklist with `--mode standin`

Both are free. **No `--mode live`.**
