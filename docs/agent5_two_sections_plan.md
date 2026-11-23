# Agent 5 response: OVERALL and RELATIVE sections

## 1. Data for each section

### OVERALL — feeder with the charger

Use `grid_result.with_charger` for `v_min_pu`, `v_max_pu`, every assessed `voltage_violations` row, every `thermal_violations` row, and `voltage_not_assessed` as explicitly out-of-scope context. These snapshot lists are complete, unlike the comparison table. Use the `regulator_at_tap_limit` caveat(s) to identify regulators at limits; `regulator_taps` alone has tap positions but does not state the tap range/limit. Keep pre-existing violations in this section rather than treating them as charger-caused.

### RELATIVE — changes versus baseline

Existing `Comparison` fields cover most requested facts:

- `violation_counts[label][kind]`: counts for new, made_worse, resolved, and unchanged violations across assessed levels, including thermal.
- `violation_counts_by_level[level][label][kind]`: voltage counts by service, primary, and unknown level; thermal violations have no voltage level.
- `violation_table`: row `label`, `element`, `kind`, optional voltage `level`, and nullable `baseline_value` / `with_charger_value` (the before → after evidence).
- `charger_bus_delta_v_pu`: voltage change per charger-bus node. The exact before/after voltages are also in the two snapshots.
- `largest_voltage_drop`: node, baseline and with-charger values, and computed delta.
- `tap_changes`: baseline and with-charger tap values; `capacitor_changes`: before/after states.
- `delta_feeder_kw`, `delta_feeder_kvar`, and `delta_losses_kw`.

Facts missing or constrained for the requested report:

- `Comparison` has no `delta_losses_kvar`; it can be computed as `with_charger.losses_kvar - baseline.losses_kvar`.
- The violation table is deliberately capped at the worst 10 rows per label/kind and, for voltage, per level. Counts are complete, but a report of every relative violation row needs to derive rows from the complete baseline and with-charger snapshot violation lists (or clearly retain the table’s top-10 scope).
- Existing table rows already contain before/after values, but “worst” means furthest beyond the applicable limit, not necessarily the largest relative change. If the required worst rows mean largest change, compute/select by change magnitude and state the selection rule.
- `voltage_not_assessed` is excluded from Comparison and its counts/table; retain it as context, not as a relative verdict driver.

## 2. Existing `summary` / `Point` consumers and impact

- [agent5/models.py](../agent5/models.py): `InterpretationSubmission.summary` and `points` define the model output; `InterpretationResult.summary` and `points` define the returned result. Replace or adapt this contract to represent two named sections while preserving the verdict, confidence, limiting factor, statements, rules, and failure fields.
- [agent5/checks.py](../agent5/checks.py): requires a non-empty summary and at least one point; checks point values and factor IDs. Update validation to require both sections and check their relevant structured facts, rather than accepting one undifferentiated summary/point list.
- [agent5/runner.py](../agent5/runner.py): passes the prompt and serializes the accepted submission into `InterpretationResult`; must map the new section fields through the result and retry path.
- [agent5/INTERPRET_PROMPT.md](../agent5/INTERPRET_PROMPT.md): currently specifies one overall `summary` and shared `points`, and forbids calculated differences in prose. Rework instructions to distinguish OVERALL from RELATIVE and permit facts already computed in `Comparison`.
- [agent1/run.py](../agent1/run.py): CLI renders `ir.summary` and `ir.points`; render both sections distinctly.
- [agent1/recheck.py](../agent1/recheck.py): `prose_numbers_not_in_data` scans summary, point texts, limiting-factor description, and required statements; include both sections. `render()` prints summary and points; render both sections.
- [agent1/escalation.py](../agent1/escalation.py): check-6 guidance currently says to write a summary paragraph and list a point. Revise it for missing/invalid OVERALL or RELATIVE content. The Orchestrator otherwise uses checks and fired rules, not summary prose to assign its fallback verdict.
- [agent1/final_output.py](../agent1/final_output.py), [agent1/agents.py](../agent1/agents.py), and the run graph: the final envelope preserves `InterpretationResult` unchanged; field-type/checkpoint serialization compatibility and downstream tests must follow the new result schema.
- [front_end/script.js](../front_end/script.js): web verdict block displays `ir.summary` only; show the two sections. [back_end/main.py](../back_end/main.py) returns `FinalOutput` unchanged and does not read the interpretation summary or points; its `levels_summary` is unrelated. The full-result JSON view will reflect the new result automatically.
- Tests: [agent5/testing/test_interpreter.py](../agent5/testing/test_interpreter.py) builds old-shaped `valid_600` / `valid_3000` answers and tests required fields, checks, retries, schemas, and round trips. [agent1/testing/test_parts.py](../agent1/testing/test_parts.py), [agent1/testing/test_graph.py](../agent1/testing/test_graph.py), [agent1/testing/test_recheck.py](../agent1/testing/test_recheck.py), and [agent1/testing/test_run.py](../agent1/testing/test_run.py) cover output preservation, retries/guidance, prose-number scanning, and CLI rendering; update assertions and test data accordingly. [agent1/testing/standins.py](../agent1/testing/standins.py) `auto_answer()` constructs the current one-summary answer and must construct both sections. [agent5/testing/standin.py](../agent5/testing/standin.py) is a generic scripted reply runner and likely needs no behavioral change.
- [fixtures/grid_results/ok_600.json](../fixtures/grid_results/ok_600.json) and [fixtures/grid_results/ok_3000.json](../fixtures/grid_results/ok_3000.json) are Agent 3 inputs, not interpretation outputs; they already supply the snapshots and comparisons used by Agent 5 tests. They should remain unchanged unless tests establish a missing input-data case.

## 3. Conflicts with the requested definitions

- Verdict rules in [rubric.py](../rubric.py) already fire V-A1..V-A4 only for `new` or `made_worse` rows; pre-existing violations are not part of those rules. Keep this separation.
- The current Agent 5 prompt permits broad LLM judgement for verdicts: the verdict definitions allow “marginal” for concerns such as headroom or a regulator at its limit, and F-A7 (severity), F-A8 (headroom), and F-A9 (tap limit) are discretionary factors. This can let the overall connected-feeder condition affect a verdict even when the charger caused no new/worsened violation. That conflicts with making OVERALL context-only and RELATIVE the basis for the verdict.
- The prompt currently says never to state a calculated difference, despite `Comparison` deliberately computing voltage, feeder, and loss deltas. The new RELATIVE section should cite those code-computed deltas (and the missing losses-kvar delta once computed), rather than instructing the model to invent or avoid the requested change facts.
- `Comparison.violation_table` is a worst-row sample, not the full violation table; presenting it as every relative violation would conflict with the requirement to report all rows. Snapshot lists are complete and can be compared to produce a full set.
- The existing `summary` is free prose, so it cannot guarantee that OVERALL includes every connected-state violation and tap-limit regulator, or that RELATIVE includes the required change fields. Those requirements need explicit section/schema and validation coverage.
- The Agent 5 contract’s §1 still records the relative-vs-overall split as planned and “not yet designed”; it will need a corresponding update when implementation is approved.

## Deferred to Agent 6

- Check that each point's `section` agrees with its `factor_id`; in particular, F-A5 (unchanged pre-existing violations) belongs in the RELATIVE section.
- Check that RELATIVE prose does not misattribute baseline problems to the charger.
- Check direction wording against the data (for example, do not say taps "rose" when some taps fell).
- Check numbers in sentences against the input, including rounded values and code-built relative facts.
