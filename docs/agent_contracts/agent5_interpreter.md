# Agent 5 (Interpreter): Contract

2026-11-09 · Taha Riyaan (with John Lopes) · contract v0.2.0 (two-section output; additive legacy loading) · changes 2026-11-16 in section 16 (voltage levels, R-LIM load level, `llm_note`) · **change 2026-11-22 in section 17 (`nearest_station` removed)** · two-section output (v0.2.0) 2026-11-23, section 18 · **2026-11-30: the connection (R-TX, R-LIM wording, building bus), section 19** · 2026-12-07: the Reviewer (Agent 6) is built; Agent 5 unchanged (sections 3, 4.5, 8) · **2026-12-07: the writing standard (prompt v0.4.0; R-C1 in plain words), section 20**

This contract defines what Agent 5 receives, how its verdict is constrained and what it returns, so it can be built without knowing how the other agents work inside.
- **System-wide rules:** `claude/EV_Siting_Design_Decisions.md` (protected, authoritative).
- **The escalation logic** that sits in the Orchestrator: `claude/agent_contracts/agent1_orchestrator.md`.
- **The inputs it reads:** Agent 3's `GridResult` (`claude/agent_contracts/agent3_grid_agent.md`; history in `claude/Agent3_Grid_Agent_Record.md`) and Agent 4's `CheckResult` (`claude/agent_contracts/agent4_result_checker.md`).

**Format.** Each field is listed with its name, type, whether it's required, its meaning and an example. Every field is meant to map one-to-one onto a Pydantic model.

---

## 1. Job

Turns the checked grid results into a response for the user:
- a **verdict**
- a **confidence** rating
- an **OVERALL assessment** of the feeder with the charger connected
- a **RELATIVE assessment** of what the charger changed versus baseline
- a **breakdown of the points behind it**
- the **main limiting factor** (when there is one)
- the **statements that must always be made**

It must not invent numbers or claim causes the data doesn't support.

**Scope: grid feasibility only,** for the requested station type. Distance to the nearest station is out of scope: it needed real coordinates from Agent 2, which was removed on 2026-11-22. Its reserved output slot (`nearest_station`) was removed with it (section 17).

**The verdict is argued from the RELATIVE condition.** OVERALL describes the resulting feeder condition and supplies context and required statements; it must not, by itself, push the verdict. The two summaries and their supporting points are separately labelled.

## 2. Decided approach: modified C (2026-11-09)

- **The LLM always picks the verdict and the confidence,** with its reasons.
- **Code only rules out verdicts (and confidence levels) the rubric forbids.** The LLM then chooses among what's left. A rule can rule out two options when only one answer is acceptable.
- **Why this approach:**
  - It matches the original design: the Interpreter gives the verdict, and fixed rules catch clearly wrong ones.
  - It's the easiest to build and to cover. A missing rule fails safely: the LLM judges the case, rather than a wrong fixed verdict being returned.
  - The rule logic tests offline; the LLM's pick is tested as "inside the allowed set".

## 3. The guardrail (decided 2026-11-09)

1. **The LLM is told up front.**
   - **Code evaluates the rules first** (section 6) and gives the LLM the allowed verdicts and confidence levels, plus the reason each other option was ruled out. E.g. "good is ruled out: V-A1, new overvoltage at 150r".
   - **The output's verdict and confidence fields are limited to the allowed values.**
   - **Code still checks** after every attempt (section 8).
2. **Owner, for now: Agent 5's own code check.** Errors go back to the LLM inside Agent 5's attempts, the same pattern as Agent 3's validators.
3. **One rules module in code** (`rubric.py`, at the repo root).
   - **It holds the logic only.** The rules are about *kinds of outcome*, so they apply to any feeder.
   - **The values come in from outside:**
     - limits from the request
     - feeder facts from Agent 3's caveats
     - *(per-utility planning criteria from a settings profile: benched 2026-11-22; overview §7.7)*
   - **Nothing feeder-specific is written into the module.** The Reviewer can import the same module later.
4. **Attempts: up to 3,** each with the exact error from the previous one. This matches Agent 3, and is our convention, not a sourced number.
5. **If all 3 fail,** Agent 5 returns a **failure report** (section 9) to the Orchestrator. **Escalation is the Orchestrator's job.**
6. **Two optional inputs, for a reroute to Agent 5:**
   - **`guidance`:** a corrective note
   - **a model override**

   Agent 5 stays stateless: a reroute to Agent 5 is a fresh call with these filled in. **The rule check still applies after every reroute,** and the guidance can't override it.

### Future work (recorded, not now)
*(2026-12-07: the Reviewer is built. What it checks and may change is in its own contract, `claude/agent_contracts/agent6_reviewer.md` §4 and §6; the split below is how it was scoped.)*
- **The full split of responsibilities:**
  - **Agent 5** owns "the verdict obeys the rules".
  - **The Reviewer (Agent 6)** owns "the explanation matches the data": no invented numbers, no unsupported causes, the caveats included, the limiting factor points to real data, and reworded required statements still say what they must. It *reads* Agent 5's rule results instead of re-checking them. For the two sections, it also checks that:
    - each point's `section` agrees with its `factor_id` (e.g. F-A5, unchanged pre-existing violations, belongs in RELATIVE);
    - the RELATIVE prose does not blame the charger for baseline problems;
    - direction words ("rose", "fell") match the data.
  - **The Orchestrator** owns what happens after a failure.

## 4. The rubric (decided 2026-11-09)

### 4.1 Verdicts (what each one means to the user)

| Verdict | Meaning |
|---|---|
| **good** | No new or worsened problems. The site can connect as studied |
| **marginal** | No new or worsened violation, but charger-related changes warrant a closer look |
| **bad** | New or worsened violations. It would need mitigation or upgrades before connecting |

Three levels for now. **Possible later:** splitting bad into "minor fix" and "major upgrade", which needs a sourced severity grading first.

### 4.2 Verdict rules (each rules out verdicts; they combine)

| ID | When this happens | Rule out | Basis |
|---|---|---|---|
| V-A1 | A **new** voltage violation (outside the request's limits, 0.95–1.05 pu) | good | Violates the study's voltage limits (0.95–1.05 pu) |
| V-A2 | A voltage violation **made worse** by the charger | good | Extends V-A1 to violations the station makes worse; the 0.001 pu threshold is a convention |
| V-A3 | A **new** thermal overload (over 100% of the normal rating), **only if the ratings are real**, i.e. no `placeholder_line_ratings` caveat | good | Violates the study's thermal limit (100% of the normal rating), the threshold the Sandia hosting-capacity study (SAND2013-7058C) uses for lines |
| V-A4 | A thermal overload **made worse**, same condition as V-A3 | good | Same reasoning as V-A3. "Made worse" means more than 1 percentage point |
| V-C2 | Agent 4 set **`needs_review`** (the LLM rated the numbers implausible) | good | **Assumption:** a "good" verdict on numbers flagged as doubtful contradicts that flag |
| V-C3 | Agent 3's caveat **`controls_not_settled`** | good | **Assumption:** the results may not be final. No source found |

**Since 2026-11-16,** V-A1 and V-A2 act on the comparison, which covers only the **assessed** voltage levels (service and primary). Not-assessed nodes (≥ 100 kV) are context only (section 16).

**With placeholder ratings,** V-A3 and V-A4 don't fire. The LLM still sees the thermal results, together with the caveat, and confidence can't be high (4.3). **The thermal results must not drive the verdict** *(prompt rule, 2026-11-09, after the first live run gave marginal on them)*: their doubt is already counted in the limited confidence and R-LIM, so counting it again in the verdict would count it twice. The verdict rests on what can be trusted (voltage, taps and capacitors, convergence); the limiting factor, if any, comes from the voltage results; the heaviest thermal loading is mentioned only as context. **Expected for the 123-bus 600 kW case:** good, with limited confidence (confirmed as acceptable, 2026-11-09).

### 4.3 Confidence rules (levels: high, limited, low; each rule rules out levels)

| ID | When this happens | Rule out |
|---|---|---|
| C-1 | `placeholder_line_ratings` | high |
| C-2 | Any Agent 4 warning | high |
| C-3 | `value_unavailable` | high |
| C-4 | `controls_not_settled` | high |
| C-5 | `needs_review` | high and limited (only low is left) |

- **All of these are assumptions** about trust levels, not sourced thresholds.
- **The standard limitations (4.5) don't lower confidence** on their own, since they're always present.

### 4.4 Factors the LLM weighs (no rule)

| ID | Factor | How it's used |
|---|---|---|
| F-A5 | Violations that existed before and are **unchanged** | Context only. The site didn't cause them |
| F-A6 | Violations the charger **resolves** | Context. It may count in the site's favour |
| F-A7 | **Severity** (how far over, how many) | The LLM's judgement. **Reference tiers in its prompt:** voltage, ANSI Range B for service above 600 V, where 1.05–1.058 pu is the "tolerable, not for long" zone (Pacific Power handbook, quoting C84.1); thermal, over the normal rating but under the emergency rating is less severe than over both |
| F-A8 | **Headroom** (close to a limit without crossing it) | The LLM may mention it as OVERALL context. It cannot by itself push the verdict; no sourced margin exists (deferred) |
| F-A9 | **A regulator at its tap limit** | OVERALL context, with the caveat. It cannot by itself push the verdict; no planning criterion was found that makes it a fail |
| F-A10 | **Regulators tapped or capacitors switched** to stay within limits | The changes are RELATIVE facts; normal regulator behaviour is context, not a verdict rule |
| F-A11 | **Losses rose** | Information only. A cost, not a feasibility limit |
| F-B1 | **Station size and type** | Context, e.g. "a 600 kW DC fast hub". The size is already in the grid results |

### 4.5 Statements that must always be made

**Code supplies a template for each one.** The LLM **may adjust the wording** to fit the case, but must keep every item the statement covers. Code checks that each required statement is present (section 8); whether reworded text still covers its items is the Reviewer's job later.

| ID | When | It must cover |
|---|---|---|
| R-B2 | Simultaneity is 1.0 | The verdict assumes the worst case: every port drawing full power at once |
| R-B3 | Simultaneity is below 1.0 | The real peak could be higher if more ports charge at the same time |
| R-B4 | Always | The verdict covers **the requested station only** |
| R-B5 | Baseline has assessed voltage violations | The violation counts by assessed voltage level; the violations existed before the charger and this site did not cause them |
| R-C1 | Agent 4 warnings exist | Each warning, in plain words *(changed 2026-12-07; was "by check ID". The template lists each warning's message without its check ID. Section 20)* |
| R-C2 | `needs_review` | A prominent notice that the numbers were flagged for review |
| R-C6 | `value_unavailable` or `losses_decreased` | What's missing, or why losses fell |
| R-TX *(2026-11-30)* | The study added a transformer | The station connects through a transformer added by the study, with its assumed specs (size, voltages, 5.75% impedance, winding connection) and their sources; a real site's transformer could differ |
| R-LIM | Always | **The standard limitations:** one snapshot **at the stated load level** *(changed 2026-11-16; was "not peak load")*; a test feeder; **how the station was connected** *(changed 2026-11-30; was "the charger placed on the primary feeder with no service transformer", still used for results without a connection plan)*; the assumed power factor; distance to existing stations was not evaluated |

### 4.6 Mechanics

| ID | Item | Decision |
|---|---|---|
| D1 | Precedence | Rules only rule options out, so they simply combine. **Invariants:** **bad** is never ruled out, and **low** confidence is never ruled out, so at least one choice always remains |
| D2 | What comes out | Section 9 |
| D3 | The main limiting factor | **Required when the verdict is marginal or bad,** and it must point to something specific in the data (an element and its value). **Optional for good:** it may be "none", and anything near a limit is labelled as information, not as a limiting factor, so no issue is inflated |
| D4 | Reserved slot | **`followup_request` only** *(changed 2026-11-22: `nearest_station` removed, section 17)*. It exists in the output but is **always empty in this version**, and its description says "reserved for later; always empty". It's there so the Orchestrator, Reviewer and tests don't need changing when follow-up studies arrive |
| D5 | When it runs | Only when Agent 4 says `proceed` or `proceed_with_warnings`. A `blocked` result never reaches Agent 5 |

## 5. Input: `InterpretRequest`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `run_id` | text | yes | The run this belongs to | `20261108T171900Z_4fbe57` |
| `grid_result` | Agent 3's `GridResult` | yes | Read from Agent 3's slot. Its `status` must be `ok` | — |
| `check_result` | Agent 4's `CheckResult` | yes | Read from Agent 4's slot. Its `outcome` must be `proceed` or `proceed_with_warnings` | — |
| `station_profile` | `StationProfile` | yes | Defined in the Orchestrator contract §4.1 (code: `station.py`) | — |
| `guidance` | text | no | The Orchestrator's corrective note for a reroute to Agent 5. It may only point to data already in the input, not add new facts or numbers | `Your verdict 'good' isn't allowed: V-A1 fired...` |
| `llm_model` | text | no | A model override for this call. Without it, `AGENT5_LLM_MODEL` is used, then `FLOW_LLM_MODEL` | `anthropic:claude-sonnet-5-5` |

**How the data gets here:** the node wrapper reads `grid_result`, `check_result` and `station_profile` from their slots in the shared run state. Agent 5 never touches the run state.

**`StationProfile`** (summary; the Orchestrator contract §4.1 is the definition)

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `station_type` | one of `dc_fast` / `level2_commercial` / `level2_home` | yes | The kind of station | `dc_fast` |
| `ports` | whole number ≥ 1 | yes | The number of ports | `4` |
| `kw_per_port` | number > 0 | yes | The power per port, in kW | `150` |
| `simultaneity` | number, 0 to 1 | yes | The share of ports drawing full power at once. Default 1.0 | `1.0` |
| `total_kw` | number > 0 | yes | `ports × kw_per_port × simultaneity`, computed by code | `600` |
| `phases` | 3 or 1 | yes | Set from `station_type`, computed by code | `3` |

**Settings (configuration, prefix `AGENT5_`):**
- **`AGENT5_LLM_MODEL`:** optional. It overrides `FLOW_LLM_MODEL` for this agent. No effort setting for now.
- **`AGENT5_MAX_ATTEMPTS`:** default 3.

## 6. Step 1, code: `RuleEvaluation` (built before the LLM is called)

| Field | Type | Required | Meaning | Example (3 MW case) |
|---|---|---|---|---|
| `fired_rules` | list of `FiredRule` | yes (may be empty) | Every verdict or confidence rule that applies | V-A1, C-1 |
| `allowed_verdicts` | list from `good` / `marginal` / `bad` | yes | What the LLM may choose. Always contains `bad` | `["marginal", "bad"]` |
| `allowed_confidence` | list from `high` / `limited` / `low` | yes | What the LLM may choose. Always contains `low` | `["limited", "low"]` |
| `required_statements` | list of `RequiredStatement` | yes | Every statement from 4.5 that applies to this case, each with its template | R-B2, R-B4, R-LIM |

**`RelativeFacts`** is built by code from `GridResult` before the LLM call and included in its input and transcript. It reuses Agent 3's comparison counts, worst-row selection data, voltage changes, tap/capacitor changes, feeder changes and kW loss delta exactly; code computes the kvar loss delta and baseline violation counts. It includes counts by label/kind and by assessed voltage level, baseline assessed counts for R-B5, and before/after values for worst new and made-worse rows. Nodes at or above 100 kV remain context only.

**`RelativeFacts`** (model in `rubric.py`, shared with Agent 6; built by `build_relative_facts`)

| Field | Type | Required | Meaning | Example (600 kW case, `ok_600` fixture) |
|---|---|---|---|---|
| `violation_counts` | label → kind → whole number | yes | Assessed violation counts by change label and kind. Reused from the comparison | `{"new": {"thermal": 3}, "made_worse": {"thermal": 5}}` |
| `violation_counts_by_level` | level → label → kind → whole number | yes | Assessed voltage violation counts by level, label and kind. Reused from the comparison | `{}` |
| `worst_new_rows` | kind → `ViolationRow` | yes (may be empty) | The worst `new` row per kind, with its before/after values. A kind with no rows is left out | `{"thermal": {"element": "line.l116", "kind": "thermal", "baseline_value": null, "with_charger_value": 105.09355502817857, "label": "new", "level": null}}` |
| `worst_made_worse_rows` | kind → `ViolationRow` | yes (may be empty) | The worst `made_worse` row per kind, same rule | `{"thermal": {"element": "line.l115", "kind": "thermal", "baseline_value": 157.8598929480138, "with_charger_value": 178.88875483436252, "label": "made_worse", "level": null}}` |
| `building_bus_delta_v_pu` *(2026-11-30)* | node → number | no (default empty) | The building-bus voltage change per node, when the building bus existed before the station. Reused from the comparison | `{}` |
| `charger_bus_delta_v_pu` | node → number | yes | The charger-bus voltage change per node. Reused from the comparison | `{"1": -0.008673776112935183, "2": -0.006093156534909605, "3": -0.006023428050922264}` |
| `largest_voltage_drop` | `VoltageChange`, or empty | yes (may be empty) | The largest voltage drop, with baseline and with-charger values. Reused from the comparison | `{"node": "83.1", "baseline_pu": 1.047817713076082, "with_charger_pu": 1.0384391091423202, "delta_pu": -0.009378603933761775}` |
| `tap_changes` | regulator → `TapChange` (`{baseline, with_charger}`) | yes (may be empty) | Regulator tap changes. Reused from the comparison | `{}` |
| `capacitor_changes` | capacitor → text | yes (may be empty) | Capacitor state changes. Reused from the comparison | `{}` |
| `delta_feeder_kw` | number | yes | Feeder kW change. Reused from the comparison | `623.3890260441194` |
| `delta_feeder_kvar` | number | yes | Feeder kvar change. Reused from the comparison | `77.00092669923333` |
| `delta_losses_kw` | number | yes | Losses kW change. Reused from the comparison | `35.04184493142151` |
| `delta_losses_kvar` | number | yes | Losses kvar change, **computed by code**: with-charger `losses_kvar` minus baseline `losses_kvar` | `72.52620761935097` |
| `baseline_violation_counts` | kind → whole number | yes | Baseline counts by kind: voltage violations at assessed levels only, and all baseline thermal violations. Computed by code | `{"undervoltage": 0, "overvoltage": 0, "thermal": 5}` |
| `baseline_violation_counts_by_level` | level (`service` / `primary` / `unknown`) → `undervoltage` / `overvoltage` → whole number | yes | Baseline assessed voltage violation counts by level. Computed by code; R-B5 fires when any is above zero | `{"service": {"undervoltage": 0, "overvoltage": 0}, "primary": {"undervoltage": 0, "overvoltage": 0}, "unknown": {"undervoltage": 0, "overvoltage": 0}}` |

**The worst-row rule.** `worst_new_rows` and `worst_made_worse_rows` are taken from the comparison's `violation_table`, which Agent 3 caps at 10 rows per label and kind, and for voltage rows per level too (`WORST_N_PER_LABEL`, `agent3/models.py`). Per kind, code picks the lowest `with_charger_value` for undervoltage and the highest for overvoltage and thermal; ties are broken by element name (the sort key is `(with_charger_value, element)`).

**`FiredRule`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `rule_id` | text | yes | The ID from 4.2 or 4.3 | `V-A1` |
| `rules_out` | list of verdicts or confidence levels | yes | What it removes | `["good"]` |
| `reason` | text | yes | One line, with the numbers, taken from the input | `new overvoltage at 150r (1.0562 pu > 1.05)` |
| `values` | name → number | yes | The values the rule used, exactly as received. Names as built, e.g. `new_overvoltage_count`, `worst_overvoltage_value`, `v_max_pu` | `{"worst_overvoltage_value": 1.0562380800731714, "v_max_pu": 1.05}` |

**`RequiredStatement`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `statement_id` | text | yes | The ID from 4.5 | `R-LIM` |
| `template` | text | yes | Code's wording. The LLM may adjust it | `This is a single snapshot study (one loading condition: the model's own load level) on a test feeder...` |
| `must_cover` | list of text | yes | The items the statement must keep | `["one snapshot at the stated load level", "a test feeder", "how the station was connected", "assumed power factor", "distance not evaluated"]` |

## 7. Step 2, the LLM: `InterpretationSubmission` (its structured output)

| Field | Type | Required | Meaning | Example (600 kW case) |
|---|---|---|---|---|
| `verdict` | one of `allowed_verdicts` | yes | Its pick | `good` |
| `confidence` | one of `allowed_confidence` | yes | Its pick | `limited` |
| `summary` | text | yes | **OVERALL:** the feeder condition with the charger connected, including all with-charger violations and regulator tap-limit context | `Voltage stays within limits...` |
| `relative_summary` | text | yes | **RELATIVE:** what the charger changed versus baseline and why those changes support the verdict; use code-built `RelativeFacts`, never calculate differences, sums or ratios | `The charger created ...` |
| `points` | list of `Point` | yes | Every point behind the decision, tagged for its OVERALL or RELATIVE section | — |
| `limiting_factor` | `LimitingFactor`, or empty | required for marginal and bad; optional for good | The main thing driving the verdict (D3) | empty |
| `required_statements` | list of `{statement_id, text}` | yes | One entry for **every** required statement in `RuleEvaluation`. The text may adjust the template's wording but must cover its items | `R-LIM: This is one snapshot...` |

**`Point`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `kind` | one of `reason` / `risk` / `caveat` / `context` | yes | What role it played | `caveat` |
| `section` | `overall` / `relative` | yes | Which assessment section the point supports | `relative` |
| `text` | text | yes | One short sentence | `Thermal overloads appear only because every line uses a 400 A placeholder rating` |
| `values` | list of `NamedValue` (`{name, value}`) | no | The numbers it relies on, **exactly as they appear in the input**. A list, not a map, since strict structured output (`json_schema`) can't carry a map *(changed 2026-11-09)* | `[{"name": "line.l116 loading_pct", "value": 105.09355502817857}]` |
| `in_summary` | true / false | yes | Whether the summary for this section mentions it, or it was factored in without being mentioned | `true` |
| `factor_id` | text | no | The rubric item it relates to, if any (4.2–4.4) | `F-A7` |

**`LimitingFactor`**

| Field | Type | Required | Meaning | Example (3 MW case) |
|---|---|---|---|---|
| `element` | text | yes | A node or element **that appears in the input data**, in the data's own form (nodes as `<bus>.<node>`) | `150r.2` |
| `kind` | one of `overvoltage` / `undervoltage` / `thermal` / `other` | yes | The kind of problem | `overvoltage` |
| `value` | number | yes | Its value, exactly as in the input | `1.0562380800731714` |
| `description` | text | yes | One line | `Highest new overvoltage, after reg1a tapped up` |

## 8. Code checks on each submission (errors go back to the LLM; all problems reported in one message)

1. **`verdict` is in `allowed_verdicts`,** and **`confidence` is in `allowed_confidence`.**
2. **`limiting_factor` is present** when the verdict is marginal or bad.
3. **`limiting_factor.element` exists in the input data.** Accepted *(decided in phase 0)*: a node or element in either snapshot's violation lists; a charger-bus node in `<bus>.<node>` form (e.g. `60.1`); *(since 2026-11-30)* a building-bus node (e.g. `ev_bldg_60.1`); the largest-drop node; a regulator or capacitor name (since a regulator at its limit can be the limiting factor, F-A9). For marginal and bad verdicts, check 10 narrows this further: a charger-bus node or the largest-drop node passes check 3 but fails check 10 unless it is a `new` or `made_worse` row.
4. **Every number in `values` and `limiting_factor.value` appears in the input, including code-built `RelativeFacts`.** This is how "no invented numbers" is checked. *(Confirmed 2026-11-09; RelativeFacts added in v0.2.0.)*
5. **Every `statement_id` in `RuleEvaluation.required_statements` appears in `required_statements`,** with non-empty text.
6. **At least one `Point` is present,** and `summary` isn't empty.
7. **A `factor_id` that names a V- or C- rule must name a rule that fired** *(added 2026-11-09)*. Factor IDs (F-…) and an empty one are always accepted. The Orchestrator has a matching guidance template that lists the rules that did fire.
8. **`relative_summary` is not empty.**
9. **At least one point has `section="relative"`.**
10. **For marginal and bad verdicts, `limiting_factor.element` is a `new` or `made_worse` violation-table row, or a regulator or capacitor.** An `unchanged` or `resolved` violation cannot be the limiting factor; the error identifies its table label.

**Not checked by code (prompt rule only):** numbers in sentences (summary, point text, descriptions, statements) must be values from the data, at most rounded; no differences, sums, ratios or other numbers worked out by the LLM *(added 2026-11-09)*. A code check is a later item; the recheck tool (section 15) reports any such number.
- **Allowed in sentences,** because they are not invented numbers:
  - rounding a data value;
  - the magnitude of a signed value (e.g. 0.0094 for a delta of `-0.009378603933761775`);
  - the prompt's reference-tier numbers (e.g. 1.05, 1.058; not run data).
- **Still not allowed:** any number the LLM computes (differences, sums, counts, ratios, percentages), except an approximate figure with its data value beside it (below).
- **Since 2026-12-07 (prompt v0.4.0, section 20):**
  - counts and sums are calculated numbers too ("21 new and 61 made worse", not "82");
  - a data value rounded more coarsely ("about 148%") is allowed;
  - an approximate figure that isn't a data value is allowed only with the data value beside it ("about 8% below normal voltage (0.9158 pu)");
  - a voltage drop is written as a positive amount with a direction word, not as a negative number.
- **The recheck tool** (`agent1/recheck.py`) matches a sentence number against data values or their magnitudes (sign dropped), rounded to the digits shown, so a rounded data value and a magnitude (e.g. 0.0094) both pass *(magnitudes since 2026-12-07)*. It may still report a reference-tier number that is not in the run data (e.g. 1.058, live `ok_3000` recheck) as unmatched; that is known and harmless. Since 2026-12-07 it checks the final (reviewed, code-rounded) response.
- **Since 2026-12-07,** code rounds the numbers in the delivered response's sentences when the final output is built (Orchestrator §4.6); Agent 5's own result keeps its text.

## 9. Output: `InterpretationResult`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `status` | one of `ok` / `failed` | yes | `failed` after all attempts fail | `ok` |
| `verdict`, `confidence`, `summary`, `relative_summary`, `points`, `limiting_factor`, `required_statements` | from the submission | when `ok` | The LLM's accepted submission | — |
| `rules_applied` | list of `FiredRule` | yes | From `RuleEvaluation`, **filled in by code** | — |
| `allowed_verdicts`, `allowed_confidence` | lists | yes | From `RuleEvaluation`, filled in by code | — |
| `followup_request` | empty | yes | **Reserved for later; always empty** (D4) | empty |
| `failure` | `FailureReport`, or empty | when `failed` | For the Orchestrator's escalation | — |
| `attempts` | whole number | yes | Counted by code | `1` |
| `guidance_used` | text, or empty | yes | The guidance this call received, for tracing | empty |
| `llm_model` | text | yes | The model actually used | `anthropic:claude-sonnet-5-5` |
| `contract_version` | text | yes | | `0.2.0` |

*(`nearest_station` was removed 2026-11-22; section 17.)*

**`FailureReport`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `failure_type` | one of `service` / `output` | yes | **Service:** API, rate limit, network. **Output:** malformed output, missing fields, forbidden option | `output` |
| `attempt_errors` | list of text | yes | The error from each attempt, in order | `["confidence 'high' not allowed (C-1)", ...]` |
| `last_output` | the last submission, or empty | no | What the LLM last returned, if anything | — |
| `fired_rules` | list of `FiredRule` | yes | So the Orchestrator can fall back to a rule-based verdict. **Only V-A1 to V-A4 count** for that fallback (Orchestrator contract §2.5) | — |

**The grid data is referenced, not copied.** `InterpretationResult` doesn't repeat Agent 3's or Agent 4's numbers, apart from the values its points and rules cite. Old saved results load with an empty `relative_summary` and old points defaulted to `section="overall"`; new submissions must supply both.

**An `InterpretationResult` with status `ok` is rejected if `relative_summary` was supplied but is empty** (or blank; validator `_status_consistency` in `agent5/models.py`). Old saved results that omit the field still load.

## 10. Worked examples (IEEE 123-bus, charger at bus 60)

**600 kW**
- **Code:**
  - **Fired:** C-1 only (placeholder ratings).
  - **Allowed:** all three verdicts; limited or low confidence.
  - **Required statements:** R-B2, R-B4, R-LIM.
- **Expected:** **good, limited confidence.** No limiting factor. The points cover:
  - clean voltage (0.9706 to 1.0436 pu)
  - three new thermal overloads that are meaningless on placeholder ratings
  - the 5 pre-existing overloads, made worse by the charger; placeholder-rating artifacts
  - losses up about 35.0 kW (F-A11). In `values` the exact number must be used (`35.04184493142151` in the shared fixture)
- **Two sections:**
  - **`relative_summary` focus:** no new or made-worse voltage violation (`violation_counts` holds thermal rows only, and `violation_counts_by_level` is empty), no tap or capacitor changes, and the voltage drops the charger causes. That is what supports good.
  - **Relative points** (from `RelativeFacts`):
    - the charger-bus drops (`charger_bus_delta_v_pu`: `-0.008673776112935183`, `-0.006093156534909605`, `-0.006023428050922264`)
    - the largest drop, at `83.1` (`delta_pu` `-0.009378603933761775`)
    - 3 new and 5 made-worse thermal rows, context only on placeholder ratings: worst new `line.l116` at `105.09355502817857`; worst made worse `line.l115`, `157.8598929480138` → `178.88875483436252`
    - `delta_losses_kw` `35.04184493142151` (F-A11)
  - **R-B5 does not fire:** baseline has no voltage violations, so the required statements stay R-B2, R-B4, R-LIM.
  - **Live recheck (`docs/agent5_two_sections_results.md`):** good, limited, no limiting factor; the prose said there were zero voltage violations before and after the charger.

**3 MW**
- **Code:**
  - **Fired:** V-A1 (9 new overvoltages) and C-1.
  - **Allowed:** marginal or bad; limited or low confidence.
- **Expected:** **bad, limited confidence.**
  - **Limiting factor:** the overvoltage at node `150r.2`, value `1.0562380800731714` pu. The bus name alone, or a rounded value, would fail checks 3 and 4 *(corrected after phase 2)*.
  - **The points also cover:**
    - the 6 regulator tap changes (F-A10)
    - severity: 1.0562 is inside the 1.05–1.058 tier (F-A7)
    - the placeholder thermal results
- **Two sections:**
  - **`relative_summary` focus:** the 9 new primary overvoltages (`violation_counts_by_level`), which drive bad. The limiting factor `150r.2` is a `new` row, so it passes check 10.
  - **Relative points** (from `RelativeFacts`):
    - the worst new overvoltage: `150r.2`, no baseline value, `1.0562380800731714` with the charger
    - the 6 tap changes: reg1a, reg4a, reg4b, reg4c tapped up; reg2a, reg3c tapped down (`tap_changes`); no capacitor changes
    - the largest drop, at `63.1` (`delta_pu` `-0.02653387938040286`)
    - 7 new and 5 made-worse thermal rows, context only on placeholder ratings: worst new `line.l116` at `193.64130362918598`; worst made worse `line.l115`, `157.8598929480138` → `266.2150796390475`
    - `delta_losses_kw` `254.01490919646523` (F-A11)
  - **R-B5 does not fire:** baseline has no voltage violations (the `ok_3000` baseline lists none).
  - **Live recheck (`docs/agent5_two_sections_results.md`):** bad, limited, limiting factor `150r.2` at `1.0562380800731714`; the prose said no voltage violations existed in baseline and identified the with-charger overvoltages as new.

## 11. Tracing

- **The run folder:** `runs/<run_id>/agent5/transcript.jsonl`, holding the `RuleEvaluation`, `RelativeFacts`, every LLM prompt and reply, and every check result.
- **After a reroute to Agent 5:** `attempt_N/`, so nothing is overwritten.

## 12. Testing plan

- **The rules module (free, exact):**
  - fixtures from the `ok_600` and `ok_2400` results *(`ok_3000` until 2026-11-30)*
  - **one case per rule** (V-A1 to V-C3, C-1 to C-5)
  - the two invariants (bad and low always allowed)
  - the required statements per case
- **The code checks (free):** one rejecting and one accepting case per check in section 8.
  - **Checks 8 to 10, `RelativeFacts` and legacy loading** are covered in `agent5/testing/test_interpreter.py`:
    - checks 8 and 9: `test_check_rejects` (cases `8` and `9`), `test_missing_relative_summary_is_fed_back_then_fixed`
    - check 10: `test_check_3_accepts_known_elements_and_check_10_limits_bad_factors`, `test_check_10_rejects_preexisting_violation_rows`, `test_check_10_accepts_new_limiting_factor_from_three_mw_example`, `test_unchanged_limiting_factor_is_fed_back_then_fixed`
    - `RelativeFacts`: `test_relative_facts_reuse_comparison_and_compute_missing_losses_kvar`, `test_relative_facts_keep_heavy_baseline_violations_as_unchanged`, `test_check_4_accepts_code_built_relative_facts`
    - legacy loading: `test_legacy_interpretation_result_defaults_to_overall_section`, `test_new_interpretation_submissions_require_relative_summary_and_point_section`
- **The LLM layer:**
  - **a scripted stand-in,** as for Agent 3: a valid pick, a forbidden pick, a missing limiting factor, an invented number, a missing statement, and a service error
  - **one optional live call per case** (cents)

## 13. Options considered (reference only; not in use)

**A. Code decides, the LLM only explains.**
- **Kept as a fallback** if fully repeatable verdicts become the priority, e.g. at the supervisor's request.
- **For:** the same input always gives the same verdict, and it's fully testable offline.
- **Against:** the rubric must cover every case, and the LLM only writes.

**C (original). Code fixes the verdict in clear cases, and the LLM picks only within a range in grey cases.**
- **Not chosen:** it needs every case classified as clear or grey, which is more rubric work, and a gap gives a wrong fixed verdict.
- Modified C can behave like C wherever needed, by ruling out two options.

**D. Follow-up studies (a later add-on).**
- **What it is:** when the verdict is marginal or bad, the Interpreter may ask for a what-if study, e.g. "what's the largest charger this bus can take?".
- **The reserved `followup_request` field (D4) is its hook.** Follow-up results are kept separate from the original.
- **The original verdict never changes** because of a follow-up.
- **The full write-up** is in `claude/Pipeline_Future_Options_FollowUps_and_Code_Paths.md` (locked).

**Rejected:**
- **B, the LLM decides with the rubric only in its prompt:** a verdict could contradict the rules.
- **A+, code decides and the LLM can flag disagreement:** a verdict with a disagreement attached confuses the user.
- **Guardrail variant, letting the LLM pick freely and rejecting afterwards:** more retries, and an explanation that argues for a rejected verdict.
- **Doubt as an `inconclusive` verdict,** or ignoring thermal results with a caveat: replaced by the separate confidence rating.

## 14. Build notes (phase 2, 2026-11-09)

- **Code:** `rubric.py` (the rules, shared with the future Reviewer) and `agent5/` (`checks.py`, `runner.py`, `INTERPRET_PROMPT.md`).
- **The allowed verdicts and confidence levels** are enforced in the schema itself: the submission model is rebuilt per call with `Literal[...]` of only the allowed values.
- **Service versus output errors:** `with_structured_output(..., include_raw=True)`. A reply that doesn't fit the schema is an output error; only an exception from the call is a service error.
- **Check 4** also accepts numbers written inside text in the input (e.g. the 400.0 in a caveat), never booleans.
- **The prompt defines high, limited and low confidence;** the wording is the builder's, in `INTERPRET_PROMPT.md`.
- **The prompt wording** was written by the builder from sections 3, 4 and 6.

## 15. Live runs and changes (2026-11-09)

**First live run** (full pipeline, run `20261109T111420Z_46a68d`, 600 kW at bus 60): **marginal, limited confidence.** Only C-1 fired, so all three verdicts were allowed. Agent 5 cost $0.04 (9,008 in, 2,194 out).
- **Found:**
  1. The verdict rested on the placeholder thermal results (limiting factor `line.l115`, 178.9%), against the expected good.
  2. A caveat point was tagged `V-A1`, a rule that hadn't fired.
  3. The summary said the overloads rose "by about 21 points", a difference the LLM calculated, not a data value.
  4. LangChain warned that forced tool calling isn't supported for structured output on Sonnet 5.5.

**Changes made:**
- **The prompt:** the placeholder thermal rule (4.2) and the rule on numbers in sentences (section 8).
- **Check 7** (section 8).
- **`Point.values` is a list of `{name, value}`.** Strict mode rewrites a map into an object with no allowed keys, so every point would have silently lost its numbers.
- **Structured output uses `method="json_schema"`** in Agents 4 and 5 and the Orchestrator's router, still with `include_raw` and the per-call `Literal` schemas.
  - **A single allowed value** (e.g. only `low` confidence when C-5 fires) is also written as an explicit `enum`, since strict mode drops `const` and would then allow any string.
  - A test runs the SDK's schema transform for several allowed-value sets, including a single one.
- **`python -m agent1.recheck <run_id> [--standin]`** reruns only Agents 4 and 5 on a saved run's `GridResult`, writing to `runs/tests/recheck_<source>/<new run_id>/`. It also reports any number in Agent 5's sentences that isn't a data value. It's meant for prompt tuning at a few cents a run.
- **Tests:** 389 offline tests pass (Agent 5: 78).

**Live recheck** (run `20261109T112913Z_aecbe6`, on the first run's grid results): **good, limited confidence, no limiting factor** (allowed for good, D3), as expected in section 10.
- **The verdict rests on** voltage (0.9706 to 1.0436 pu), the charger-bus drops, unchanged taps and capacitors, and convergence. The thermal results appear only as context and caveat.
- **All checks passed on the first attempt.** No calculated numbers were found in sentences, and there were no warnings.
- **Cost:** Agent 4 $0.016, Agent 5 $0.040; total $0.056.

**Live recheck, 3 MW** (run `20261109T113554Z_be7fe3`, Agents 4–5 on the frozen `ok_3000` grid result via `python -m agent1.recheck --grid-file`): **bad, limited confidence**, matching the worked example in section 10 exactly.
- **Limiting factor:** `150r.2`, overvoltage, `1.0562380800731714` (exact).
- **Fired:** V-A1 (9 new overvoltages) and C-1. Agent 4: all checks pass (C10 skipped, 6 tap changes), all plausible, `proceed`.
- **All seven checks passed on the first attempt.** Thermal loadings were context only. No calculated numbers in sentences. Cost $0.070.
- **One loose sentence:** the summary says the regulator taps "rose"; four rose and two (reg2a, reg3c) went down. Not checked by code; it's the kind of wording the Reviewer (Agent 6) is meant to catch.
- **Tests:** 393 offline tests pass.

## 16. Changes 2026-11-16 (approved by Taha)

1. **`llm_note` and `source` on caveats** (with Agent 3 v0.3.0). One line in `INTERPRET_PROMPT.md`: a caveat has a `source` (`code` or `llm`) and may carry an `llm_note`. A code caveat is a fact; an `llm_note` is Agent 3's comment on it, not a fact.
2. **Voltage levels** (with Agent 3 v0.3.2). Each voltage violation has a level from ANSI C84.1's system-voltage classes:
   - **`service`** (≤ 1 kV; basis ANSI Range A at the service point);
   - **`primary`** (> 1 kV and < 100 kV; the same ANSI C84.1 Range A limits applied);
   - nodes ≥ 100 kV are in `voltage_not_assessed`, context only.

   A short prompt paragraph tells the LLM to **name the level** when describing voltage violations and the limiting factor. The counts by level are in `comparison.violation_counts_by_level`. No rules or code changed: V-A1 and V-A2 already act on the comparison, which now leaves out not-assessed nodes.
3. **R-LIM names the load level** (with the Orchestrator's optional load levels).
   - **The template now reads** "one loading condition: the model's own load level", or "…the model's loads scaled by <m>". It's taken from `grid_result.request.load_level`, and a missing value means as modelled.
   - **`must_cover`:** "one snapshot at the stated load level" replaces "one snapshot, not peak load", which was wrong on the 8500, whose default load *is* its peak case.
4. **C04 (Agent 4) is now a plausibility check (0.8–1.2 pu),** so a real but severe service voltage no longer raises a warning, and **C-2 no longer lowers confidence** for it. Severity is weighed under F-A7. No Agent 5 change.
5. **Observed (stand-in, 8500):** with real ratings and no warnings, nothing rules out **high** confidence, even when the verdict rests largely on service-level violations, whose model is weaker (full-kVA windings, balanced loads, no service transformer for the charger). *Tentative:* a rule capping confidence in that case. Not decided. *(Live, 2026-11-22: the as-modelled 8500 case gave high; an earlier live run of the same case gave limited. Overview §7.6.)*
6. **Tests:** updated for the R-LIM wording and the new fields. The full suite passes (555).

## 17. Change 2026-11-22: `nearest_station` removed (with Agent 2's removal)

- **The reserved `nearest_station` field is removed** from `InterpretationResult`, with anything that set, checked or described it (schema, prompt text, tests). It was to be fed by Agent 2's coordinates, and Agent 2 was removed (Orchestrator contract §2.2; `claude/Agent2_Removal_Plan.md`).
- **`followup_request` is unchanged.** D4 now covers it alone.
- **R-LIM keeps** "distance to existing stations was not evaluated": still true.
- **The last version with the field** is at git tag `agent2-stub-v0.1`.
- **Tests:** Agent 5's tests updated; the full suite passes (544 after the whole Agent 2 removal).

## 18. Change: two-section output (v0.2.0) (2026-11-23)

- `summary` is the OVERALL feeder condition with the charger connected; required `relative_summary` explains changes versus baseline and why they support the verdict. The verdict argument is driven by RELATIVE changes, not the overall condition by itself.
- `Point.section` is required on new submissions. Old saved results load with an empty `relative_summary` and points defaulted to `overall`.
- `RelativeFacts` is built from `GridResult`, sent to the LLM, and logged alongside `RuleEvaluation`. Check 4 accepts its values. R-B5 supplies baseline assessed-voltage counts and says those violations existed before the charger and were not caused by the site.
- The CLI, recheck report, and web output identify both sections; recheck scans `relative_summary` against the data and code-built facts.
- **Contract version:** `0.2.0`.

## 19. Changes 2026-11-30: the connection (business Level 2 and service transformers; approved by Taha)

Agent 3 v0.4.0 connects every station through a transformer (or directly, at a three-wire ≤ 240 V bus) to a **building bus**; its plan is in `grid_result.run_facts.connection` (Agent 3 record §17).

1. **R-TX (new required statement):** whenever the study added a transformer. Template: "The station connects through a transformer added by the study, with assumed specs: <name>: <kVA> kVA, <kV> kV to <kV> kV line-to-line, 5.75% impedance, winding connection OpenDSS default (sizes: <source>; impedance: <source>). A real site's transformer could differ." Must cover: the transformer was added by the study; its assumed size, voltages, impedance and connection; the sources of those specs. **Wording drafted by Claude Code, not sourced; for Taha's review.**
2. **R-LIM:** "the charger placed on the primary feeder with no service transformer" is replaced by a code-built sentence from the plan, e.g. "The station is connected at bus 60 (a feeder bus) through a new transformer added by the study (ev_tx_60), with its loads on the new building bus ev_bldg_60, as one three-phase load". For business Level 2 it lists the wire pairs and their kW. Must-cover item: "how the station was connected". A result without a plan (before Agent 3 v0.4.0) keeps the old wording.
3. **`RelativeFacts.building_bus_delta_v_pu`** (new, reused from the comparison).
4. **Check 3** also accepts building-bus nodes as a limiting factor.
5. **`INTERPRET_PROMPT.md` v0.3.0:** the explanation names the bus picked, what was done there, the building bus and, for business Level 2, the wire pairs; the building bus's voltages are in `building_bus_v_pu`.
6. **Worked examples now use `ok_600` and `ok_2400`** (fixtures regenerated): `ok_600` fires only C-1 (required statements R-B2, R-B4, R-TX, R-LIM); `ok_2400` fires V-A1 ("1 new undervoltage(s); worst at ev_bldg_60.1: 0.9491399551275245 pu < 0.95 pu", service level) and C-1. The `ok_3000` examples above (sections 10 and 15) are kept for the record.

## 20. Change 2026-12-07: the writing standard (prompt v0.4.0; approved by Taha)

- **Why:** Agent 6 edited 7 of its 8 live runs, mostly for the same problems in Agent 5's text. Agent 5 now writes to the standard Agent 6 enforces (Agent 6 contract §4), in Agent 6's own wording.
- **`INTERPRET_PROMPT.md` v0.4.0:** a new section, "How the text is written":
  - the reader;
  - no internal language: field names; rule, check and factor IDs only in `factor_id`; no wording about the tool's internal steps, and no point that only describes them;
  - numbers: counts and sums, coarse rounding, an approximate figure beside its data value, drops as positive amounts;
  - F-A5 points always RELATIVE;
  - reasons for the verdict and confidence match the rules that fired;
  - no wording that clashes with the verdict.

  Rule 2 notes the one exception; a new Rule 6 points to the section.
- **R-C1 (`rubric.py`):**
  - template: "The result checker raised N warning(s): <message>; <message>." (no check IDs; a final full stop in a message is dropped);
  - `must_cover`: ["each warning, in plain words"].
- **No change to:** the schema, the checks or the rules. `contract_version` stays 0.2.0 (as in §16 and §19). Agent 6 is unchanged; its R-C1 exception still applies and now matches.
- **Tests:**
  - 836 offline tests pass (a new prompt test; R-C1 assertions updated);
  - Agent 6's planted R-C1 test now plants the check ID in Agent 5's text;
  - stand-in checklist 75/75.
- **Live (Claude Sonnet 5.5), Agent 6 approved both unchanged:**
  - recheck `ok_2400`: bad, limited, $0.14;
  - recheck 8500 `20261123T071035Z_9a1a73`: bad, limited, $0.43.
