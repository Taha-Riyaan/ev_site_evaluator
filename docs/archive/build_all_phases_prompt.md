# Build the EV Site Evaluator pipeline: phased build prompt

You'll build the rest of the pipeline **in phases.** Do **one phase at a time**, then stop, report and wait. **Don't start the next phase until I write "Go to phase N".**

| Phase | What | Running code |
|---|---|---|
| 0 | Read and plan: no code | no |
| 1 | The shared `StationProfile` + **Agent 4 (Result Checker)** | free code allowed |
| 2 | **Agent 5 (Interpreter)** | free code allowed |
| 3 | **Orchestrator parts in plain code:** intake, the Agent 2 stub, the routing table, limits, history, the final output | free code allowed |
| 4 | **LangGraph wiring:** the run state, node wrappers, routing, escalation, checkpointing | free code allowed |
| 5 | **End to end:** a command-line entry point, a stand-in run, then **one live run only if I approve it** | free code allowed; the live run needs my OK |

---

## Rules for every phase

**What to read:**
- **`.claude/CLAUDE.md`:** the project rules. They apply throughout.
- **The specifications** are in `docs/`:
  - `docs/agent_contracts/agent4_result_checker.md`
  - `docs/agent_contracts/agent5_interpreter.md`
  - `docs/agent_contracts/agent1_orchestrator.md`
  - `docs/agent3_record.md`
  - `docs/design_decisions.md`

  **Build what they say.** Where this prompt and a contract disagree, stop and ask me.
- **Follow the existing patterns in `config.py` and `agent3/`:** settings (`FlowSettings`, per-agent prefixes with `validation_alias`), LangChain `init_chat_model`, transcripts, `runs_root` and the test-run separation, stand-in LLMs, and the JSON round-trip handling with `extra="forbid"`.
- **If anything in this prompt doesn't match the code** (a name, a field, a file), **stop and tell me before guessing.**

**What you may change:**
- **New packages and modules** for the phase you're on, and `README.md` rows for them.
- **Don't change `agent3/`.** Later phases don't change earlier phases' agents either, unless I approve it. If you think a change is needed, stop and explain.
- **Don't edit `docs/` or `.claude/`.** If `CLAUDE.md` should change (e.g. the layout section), tell me the exact lines.
- **Don't touch PowerMCP. Don't read or print `.env`.**

**How to work:**
- **You may run free code whenever you need to, without asking.** "Free" means **nothing that spends money:** pytest, stand-in runs, the Agent 3 stand-in checklist (it uses the local PowerMCP server with a scripted LLM, which costs nothing), small scripts to inspect data or check a schema. Run the tests yourself as you go, and **before reporting, run the full test suite** and include the results.
- **Never make a paid call without my explicit OK:** no live LLM calls (anything that uses an API key), no `--mode live`, no live end-to-end run. The only planned one is in phase 5.
- **Installing packages:** only the ones I approve from your phase 0 list, into the existing environment. Nothing else without asking.
- **No rounding anywhere.** Values pass through exactly as received.
- **No invented thresholds.** Every number comes from a contract or a setting. If you need one that isn't specified, ask.
- **Every phase must keep all earlier tests passing.** Agent 3 has 53 now.

**The report at the end of every phase:**
1. the files created or changed
2. anything in the prompt or contracts you couldn't do as written, and why
3. any choices you made yourself
4. anything you noticed that looks inconsistent between contracts, or between a contract and the code
5. the test results: the commands you ran, pass/fail counts, and the new test count
6. suggested `CLAUDE.md` lines, if any

Then **stop and wait.**

---

## Phase 0: read and plan (no code)

1. **Read** everything listed above, plus the current code: `config.py`, `mcp_stdio_filter.py`, all of `agent3/`, `README.md`, `.env.example`.
2. **Report:**
   - **The file layout you propose** for phases 1–4. At minimum:
     - where the shared `StationProfile` lives (the repo root, alongside `config.py`, since Agents 4 and 5 and the Orchestrator all use it)
     - where Agent 5's rules module lives (it must be importable by a future Reviewer)
     - where the Orchestrator code lives
   - **Any contradictions** between the contracts, or between a contract and Agent 3's actual `GridResult`: field names, types, missing fields.
   - **Dependencies you'd add** to `requirements.txt` (e.g. `langgraph`, a SQLite checkpointer package), with the versions you'd pin and why. **Don't install anything in phase 0;** I'll approve the list first.
   - **Whether LangChain's usage-metadata callback** (e.g. `get_usage_metadata_callback` in `langchain_core`) exists in the installed version. Phase 4 uses it to log token use per step without changing any agent. Check by reading the installed package source, not by running code.
3. **Stop and wait.**

---

## Phase 1: the shared `StationProfile` + Agent 4 (Result Checker)

**Specification:** `docs/agent_contracts/agent4_result_checker.md`, plus `StationProfile` from `docs/agent_contracts/agent1_orchestrator.md` §4.1.

### Phase 1 permissions
- You may create the new `agent4/` package and the shared `StationProfile` module.
- The three-phase check is the Orchestrator's (phase 3), not Agent 4's.

### What to build

#### 1. A shared `StationProfile` model
- **Agents 4 and 5 and the Orchestrator** all take it, so it **doesn't belong in `agent4/`.** Put it in one shared module at the repo root, alongside `config.py`. Tell me the name you chose.
- **Fields,** as in Orchestrator contract §4.1:
  - `station_type`: `Literal["dc_fast", "level2_commercial", "level2_home"]`
  - `ports`: int ≥ 1
  - `kw_per_port`: float > 0
  - `simultaneity`: 0 < x ≤ 1, default 1.0
  - `total_kw`
  - `phases`
- **`total_kw` and `phases` are derived,** not entered:
  - `total_kw = ports × kw_per_port × simultaneity`
  - `phases`: `dc_fast` → 3, `level2_commercial` → 3, `level2_home` → 1
- **They must survive a JSON round-trip** (`model_validate(m.model_dump(mode="json"))`). Agent 3 hit this with `extra="forbid"`; use the same approach that worked there.
- **The three-phase check is the Orchestrator's, not Agent 4's.** Don't add it here.

#### 2. The `agent4/` package
Mirror `agent3/`'s layout and style. Suggested files (adjust if the existing patterns suggest better names):

| File | Contents |
|---|---|
| `agent4/__init__.py` | Package marker, exports |
| `agent4/settings.py` | `Agent4Settings(FlowSettings)`, prefix `AGENT4_`, same `validation_alias` pattern as Agent 3. Fields: `llm_model` (falls back to `FLOW_LLM_MODEL`), `sanity_v_min_pu` (0.9167), `sanity_v_max_pu` (1.0583), `v_rise_tolerance_pu` (0.001). **No effort setting** |
| `agent4/models.py` | `CheckRequest`, `CheckItem`, `LLMReview` (with `answers` and `overall`), `Warning` (avoid shadowing Python's built-in `Warning`; e.g. `CheckWarning`), `BlockInfo`, `CheckResult`. Fields exactly as contract §3 and §9 |
| `agent4/checks.py` | **Layer 1: pure functions,** one per check (C01, C02, C04, C09, C10), each returning a `CheckItem`. No I/O, no LLM |
| `agent4/review.py` | **Layer 2:** builds the LLM input, makes one structured-output call, and returns an `LLMReview` or `None` |
| `agent4/REVIEW_PROMPT.md` | The LLM's instructions, written from contract §7 |
| `agent4/runner.py` | The entry point (below): runs Layer 1, then Layer 2, applies the outcome logic, writes the transcript |
| `agent4/testing/` | Tests and the LLM stand-in |

**The entry point:** `async def run_result_checker(request: CheckRequest, *, runs_root=None) -> CheckResult`.
- **If `request.grid_result.status != "ok"`,** raise `ValueError` with a clear message. Agent 4 only runs on `ok` (contract §2), so this is a calling error.

#### 3. Layer 1: code checks (contract §6)
- **C01 / C02:** `baseline` / `with_charger` present → pass, else fail.
- **C04, over every pu value in both snapshots** (`v_min_pu`, `v_max_pu`, every value in `charger_bus_v_pu`):
  - **fail** if any value isn't finite or is ≤ 0
  - **otherwise warn** if any value is outside `[sanity_v_min_pu, sanity_v_max_pu]`
  - **otherwise pass**
- **C09, per snapshot,** using the limits in `grid_result.request.limits`:
  - `v_max_pu > v_max` **if and only if** at least one `voltage_violations` entry has kind `overvoltage`
  - `v_min_pu < v_min` **if and only if** at least one entry has kind `undervoltage`
  - **A value exactly at a limit isn't a violation.**
  - Any mismatch is a **fail**, naming the snapshot and the values.
- **C10:**
  - **skipped** (with the reason) if `comparison.tap_changes` or `comparison.capacitor_changes` isn't empty
  - **otherwise warn** if any value in `comparison.charger_bus_delta_v_pu` is greater than `v_rise_tolerance_pu`
  - **otherwise pass**
- **Every `CheckItem`** carries a one-line `detail` with the numbers, and `values` with the exact numbers used. **No rounding anywhere.**
- **Don't re-check** anything in contract §5 (owned by Agent 3's validators).
- **C06 and C03 don't exist in v0.1.0.** C06 is deferred; C03 moved to Agent 3. Don't create stubs.

#### 4. Layer 2: the LLM review (contract §7)
- **The model:** LangChain `init_chat_model` with `settings.llm_model`, and `with_structured_output` for `LLMReview`, the same provider-neutral way Agent 3 builds its model. **Not async-blocking:** use the async call.
- **What the LLM gets:**
  - the station profile and charger kW
  - both snapshots
  - the computed `comparison` (including the worst-10 table)
  - the caveats
  - the Layer 1 results
- **What it doesn't get:** Agent 3's transcript, or anything else.
- **The answers:** Q1–Q3 each rated `plausible` / `unsure` / `implausible` with a one-line reason, plus an `overall` rating and reason.
- **The rules, all in the prompt:**
  - no verdict on the site
  - no numbers that aren't in the input
  - thermal violations under `placeholder_line_ratings` are data artifacts, not implausibility
- **If the call fails** (any exception, or invalid structured output): `llm_review = None`, plus a `CheckWarning` with `check_id = "llm_unavailable"` and the error in `message`. **Never raise.**
- **`llm_model`** in `LLMReview` is the model actually used.

#### 5. The outcome logic (contract §8)
1. Any Layer 1 `fail` → `blocked`.
2. Otherwise, any `warn`, any LLM `unsure` or `implausible`, or the LLM unavailable → `proceed_with_warnings`.
3. Otherwise → `proceed`.

**Also:**
- **`needs_review = True`** if any LLM rating (Q1–Q3 or overall) is `implausible`. **The LLM never blocks.**
- **Each warn, and each `unsure` / `implausible` rating,** adds a `CheckWarning` (`source` `code` or `llm`).
- **`BlockInfo`** only when blocked: `failed_checks`, `reason`, and `suggested_next = "rerun_grid_agent"` for C01, C02, C04 or C09.
- **`checker_version = "0.1.0"`,** and `settings_used` holds the settings values in force.
- **`CheckResult` references the grid data; it doesn't copy it.** It has no copy of the snapshots or comparison.

#### 6. Tracing (contract §11)
- **Write `runs/<run_id>/agent4/transcript.jsonl`,** holding the Layer 1 results, the LLM prompt and reply (or the error), and the final `CheckResult`.
- **Respect `runs_root`** the same way Agent 3's runner does, including the test-run separation already in place (`runs/tests/...`; pytest uses its temporary folder).

#### 7. Tests (contract §12), all offline and free
- **Fixtures:** valid `GridResult`s for **ok_600** and **ok_3000**, built from Agent 3's existing test helpers (the stand-in submissions plus `agent3.compare.build_comparison`) or from `agent3/testing/answer_key.json`. **Reuse; don't modify `agent3/testing/`.**
- **Layer 1, each check:**
  - a passing case on both fixtures
  - plus one deliberately broken copy per failure mode:
    - C01 / C02: a missing snapshot. *If `GridResult`'s validators make an `ok` result without a snapshot impossible to build, test the check function directly on a constructed object, and say so in your report*
    - C04: a NaN, a ≤ 0 value, and an out-of-range value
    - C09: max > 1.05 with no overvoltage listed, and an overvoltage listed with max ≤ 1.05
    - C10: a charger-bus rise with no tap changes (warn), and the same rise with tap changes (skipped)
- **Expected results on the real fixtures,** from contract §10:
  - **ok_600:** C01, C02, C04, C09 pass. Check what C10 gives with the real numbers and report it.
  - **ok_3000:** C04 passes (max 1.0562 ≤ 1.0583), C09 passes, C10 is skipped (6 tap changes).
- **Layer 2, with a scripted LLM stand-in** (same idea as `agent3/testing/standin.py`), cases:
  - all plausible → `proceed`
  - one `unsure` → `proceed_with_warnings`
  - one `implausible` → `proceed_with_warnings` and `needs_review = True`
  - the call raises → `llm_review = None`, an `llm_unavailable` warning, `proceed_with_warnings`
- **The outcome logic:** a Layer 1 fail plus all-plausible LLM ratings → still `blocked`, with the right `BlockInfo`.
- **Models:** a `CheckResult` and a `StationProfile` JSON round-trip; the derived `total_kw` and `phases`.
- **The entry point:** a non-`ok` `GridResult` raises `ValueError`.
- **The transcript** is written to the right folder.


**Phase 1 is out of scope for:** C06, C03, rerunning Agent 3 on `implausible`, deciding which missing values are acceptable (all deferred in the contract), and any Agent 5, Orchestrator or LangGraph code.

**The extra report items for phase 1:** the name of the shared `StationProfile` module, and the C10 result on ok_600.

**Run before reporting:** `python -m pytest agent3/testing agent4/testing -q` (Agent 3's 53 unchanged), plus Agent 3's stand-in checklist.

**Stop and wait.**

---

## Phase 2: Agent 5 (Interpreter)

**Specification:** `docs/agent_contracts/agent5_interpreter.md`. It's long; **sections 3–9 are the build spec.**

### What to build
- **An `agent5/` package,** mirroring `agent3/` and `agent4/`:
  - `settings.py`: `Agent5Settings(FlowSettings)`, prefix `AGENT5_`, with `llm_model` (falls back to `FLOW_LLM_MODEL`) and `max_attempts` (3). No effort setting.
  - `models.py`: every model in the contract:
    - `InterpretRequest`
    - `RuleEvaluation`, `FiredRule`, `RequiredStatement`
    - `InterpretationSubmission`, `Point`, `LimitingFactor`
    - `InterpretationResult`, `FailureReport`
  - the rules module, at the location agreed in phase 0
  - `checks.py` (the section 8 checks)
  - `runner.py`
  - the prompt file
  - `testing/`
- **It imports `StationProfile`** from the shared module. **It's no longer "provisional":** the Orchestrator contract §4.1 now defines it.
- **The entry point:** `async def run_interpreter(request: InterpretRequest, *, runs_root=None) -> InterpretationResult`.
  - **Raise `ValueError`** if `grid_result.status != "ok"`, or if `check_result.outcome` is `blocked` (contract D5).

### The rules module (contract §4)
- **Pure functions, no I/O:**
  - **Verdict rules** V-A1, V-A2, V-A3, V-A4, V-C2, V-C3.
  - **Confidence rules** C-1 to C-5.
  - **The required statements** R-B2, R-B3, R-B4, R-C1, R-C2, R-C6, R-LIM, each with its **template text** and `must_cover` list. Write the templates from contract §4.5. They're fixed text that code supplies.
- **V-A3 and V-A4 only fire** when there's **no** `placeholder_line_ratings` caveat.
- **The limits** come from `grid_result.request.limits`. **Feeder facts** come from Agent 3's caveats. **Nothing feeder-specific is hard-coded.**
- **Evaluating the rules gives a `RuleEvaluation`.** Enforce the invariants: `bad` is never ruled out, and `low` is never ruled out.
- **Each `FiredRule`** has a one-line `reason` with the exact numbers, and `values`.

### The LLM call (contract §3, §7)
- **Code evaluates the rules first,** then tells the LLM the allowed verdicts and confidence levels, and why each other option was ruled out.
- **The structured-output schema limits `verdict` and `confidence` to the allowed values for this call.** E.g. build the submission model per call with `Literal[...]` of the allowed values. Tell me how you did it.
- **The prompt also includes:**
  - the rubric's factors (§4.4)
  - the severity reference tiers (F-A7)
  - the verdict meanings (§4.1)
  - the required statements with their templates. **The LLM may reword them but must cover every item.**
  - the `guidance` note, if present
- **The model:** `request.llm_model` if given, else the settings model. The same provider-neutral pattern as Agent 3; async.

### The code checks on each submission (contract §8): all problems reported in one message, sent back to the LLM
1. `verdict` and `confidence` are within the allowed sets.
2. `limiting_factor` is present when the verdict is marginal or bad.
3. `limiting_factor.element` exists in the input data: a node or element in either snapshot's violation lists, a charger-bus node, or the largest-drop node.
4. **Every number** in `Point.values` and `limiting_factor.value` **equals a number found anywhere in the input** (`grid_result`, `check_result`, `station_profile`). Use a recursive walk over the JSON form. **Exact equality, no tolerance.**
5. **Every required `statement_id` is present,** with non-empty text.
6. At least one `Point`, and a non-empty `summary`.

### Attempts and failure (contract §3.4–3.5, §9)
- **Up to `max_attempts` (3).** Each retry gets the exact errors from the previous attempt.
- **Service versus output:**
  - an exception from the model call (API, rate limit, network, timeout) is a **service** error
  - a schema or check failure is an **output** error
  - `failure_type = "service"` **only if every attempt failed with a service error,** otherwise `"output"`
- **If all attempts fail:** return `InterpretationResult(status="failed", failure=FailureReport(...))`. **Never raise for an LLM problem.**
- **On success:** `status = "ok"`, plus everything code fills in:
  - `rules_applied`, `allowed_verdicts`, `allowed_confidence`
  - `attempts`, `guidance_used`, `llm_model`, `contract_version = "0.1.0"`
  - `followup_request` and `nearest_station` **always empty**, with field descriptions saying "reserved for later; always empty"

### Tracing (contract §11)
- **`runs/<run_id>/agent5/transcript.jsonl`:** the `RuleEvaluation`, every prompt and reply, every check result.
- **Respect `runs_root`** and the test separation.

### Tests (contract §12), all offline
- **Fixtures:** the phase 1 fixtures (ok_600, ok_3000 `GridResult`s, plus `CheckResult`s from Agent 4 run with its LLM stand-in).
- **The rules:**
  - one firing case and one non-firing case per rule
  - the invariants
  - the required statements per case
  - **the worked examples, contract §10:**
    - **ok_600:** only C-1 fires; all verdicts allowed; limited or low confidence; R-B2, R-B4, R-LIM
    - **ok_3000:** V-A1 and C-1 fire; marginal or bad; limited or low
- **The checks:** one rejecting and one accepting case per check 1–6.
- **The LLM stand-in:**
  - a valid pick
  - a forbidden pick, then a valid one (2 attempts)
  - a missing limiting factor
  - an invented number
  - a missing statement
  - service errors on all attempts (`failure_type = "service"`)
  - mixed errors (`"output"`)
- **Guidance and the model override** are passed through, and `guidance_used` is recorded.
- **Calling errors:** a non-`ok` `GridResult`, or a blocked `CheckResult`, raises `ValueError`.
- **An `InterpretationResult` JSON round-trip.**

**Phase 2 is out of scope for:** the Reviewer, follow-ups, and any Orchestrator code.

**Run before reporting:** pytest over `agent3`, `agent4` and `agent5`.

**Stop and wait.**

---

## Phase 3: Orchestrator parts in plain code (no LangGraph yet)

**Specification:** `docs/agent_contracts/agent1_orchestrator.md` sections 2 and 4. **Everything in this phase is plain, testable Python.** Phase 4 wires it together.

### What to build, in the Orchestrator package from phase 0
1. **Intake:**
   - **`EvaluationRequest`** (§4.1): developer mode needs `bus`; demo mode needs `demo_location`.
   - **Validation, and the three-phase check:** `station_profile.phases != 3` → stop reason `not_three_phase`, before any agent runs. An invalid form → `invalid_input`.
   - **The default feeder setting:** a `FLOW_`-prefixed setting for the default model file (e.g. `FLOW_DEFAULT_MODEL_FILE`), added to `FlowSettings`. Tell me the name. **Show me the `.env.example` lines to add; don't edit it,** since the deny rule blocks you.
   - **Building Agent 3's `GridRequest` / `ChargerSpec`** from the profile: `kw = total_kw`. Limits come from configuration, as Agent 3 does now.
2. **The Agent 2 stub** (§4.2, §4.3): `SiteRequest` → `SiteResult`.
   - **Developer mode:** pass the bus through; `match_confidence = "exact"`, `source = "developer_input"`.
   - **Demo mode:** look the name up in the demo table; `match_confidence = "illustrative"`, `source = "demo_table"`. An unknown name → `outside_coverage`. Missing or empty input → `cannot_parse`.
   - **The demo table entries** (confirmed): `demo_site_a` → bus 60 and `demo_site_b` → bus 26, both on the IEEE 123-bus feeder. The model file comes from configuration (e.g. a setting for the 123-bus path), **not a hard-coded path.**
   - **`coordinates` is always empty.**
3. **The routing table** (§2.4): **as data,** one rule per row, each with an ID, e.g. `R-A3-CHARGER-NOT-CONVERGED`.
   - **Each rule maps** (agent, outcome) to an action: `next_agent`, `rerun`, `back_to`, `stop(stop_reason)`, `escalate`, `wait_and_retry`.
   - **A lookup function** returns the matching rule, or "no match", which is phase 4's bounded LLM.
   - **The routing is the same for both modes,** except `bus_not_found`: back to Agent 2 in demo mode, back to the user in developer mode.
4. **Limits and counters** (§2.6): Agent 3 reruns ≤ 1, Agent 5 reruns ≤ 2, total reroutes ≤ 3, as settings with those defaults. **Reaching a limit gives `limit_reached`.**
5. **The history log** (§4.5): `HistoryEntry`, and **cost from tokens** with a price table in configuration. **The price values aren't specified, so leave them for me to fill in** and show me the shape you used. If a price is missing, the cost is empty, not zero.
6. **The final output builder** (§4.6): `FinalOutput` from the run's results.
   - **`notices`:** `not_reviewed` always; `illustrative_mapping` in demo mode; `needs_review` when Agent 4 set it; `rule_assigned_verdict` when the verdict is rule-assigned.
   - **`user_message`:** one fixed template per `stop_reason`. Plain language: what happened and what the user can do next. **No causes stated.** For `charger_not_converged`, say only that the feeder couldn't be solved with this charger.
7. **The Agent 5 escalation pieces** (§2.5), as pure functions:
   - **Guidance templates** for known output failures, e.g. a forbidden verdict: *"Your verdict 'good' isn't allowed: rule V-A1 fired (...). Choose marginal or bad, and explain why."* **The guidance only points to data already in the run; no new numbers.**
   - **The rule-assigned fallback:** if any verdict rule fired, the most severe verdict still allowed, marked `rule_assigned`. If none fired, no verdict (`interpretation_failed`).

### Tests, all offline
- **Intake:** both modes; invalid forms; the three-phase rejection for `level2_home`; the derived `total_kw` and `phases`.
- **The Agent 2 stub:** every status, both demo entries.
- **The routing table:** **every row** of §2.4 returns the right rule and action, and an unknown outcome returns "no match".
- **Limits:** each limit, at and over its value.
- **The final output:** every `stop_reason` produces a message; the notices for each case; a completed run keeps `interpretation` **unchanged** (an equality check).
- **The escalation pieces:** the guidance templates, and the fallback with and without fired rules.

**Phase 3 is out of scope for:** LangGraph, the run state, node wrappers and checkpointing (all phase 4).

**Stop and wait.**

---

## Phase 4: LangGraph wiring

**Specification:** Orchestrator contract §2.3–2.10 and §4.4.

### What to build
1. **`RunState`** (§4.4): the typed slots, `counters`, `history`, `final_output`.
   - **`review` and `followups` exist but are always empty.**
2. **Node wrappers:** one per agent (Agent 2 stub, 3, 4, 5).
   - **A wrapper is the only code that touches the state.** It reads what its agent needs, builds the agent's input, calls the agent, writes the output to **that agent's own slot**, and appends a `HistoryEntry`.
   - **The agents stay stateless.**
   - **The Agent 3 node is async.** Call `run_grid_agent` with the run's `run_id` and `runs_root`.
3. **Token logging:** wrap each agent call in LangChain's usage-metadata callback (as checked in phase 0) to fill in `input_tokens` / `output_tokens`. **Don't change any agent for this.** If the callback can't capture an agent's usage, leave the fields empty and tell me.
4. **The run ID and folders:** the Orchestrator creates the run ID (same format as Agent 3's) and passes it to every agent, giving one folder per run with a subfolder per agent.
5. **Routing:** conditional edges that use phase 3's routing table.
   - **Counters are checked on every rerun or reroute.**
   - **Reaching a limit** → stop with `limit_reached`.
   - **No rule matches** → **the bounded LLM** (§2.7). It gets the outcome and the history, and must pick from a **fixed list of allowed actions** (rerun the last agent, go back to a named earlier agent, stop and report), via structured output with a `Literal` of the actions. **Its pick still counts against the limits. If its call fails, stop and report.**
6. **Clearing on a reroute** (§2.8): when the run goes back to an earlier agent, **clear every later slot.** Clearing only ever goes downstream. The files on disk are never touched.
7. **The Agent 5 escalation** (§2.5):
   - **failure report `service`:** wait (a setting, e.g. a few seconds in tests) and rerun Agent 5
   - **`output`:** rerun with a guidance template, and/or a model override if one is configured for escalation (a setting; empty means none)
   - **then the rule-assigned fallback**

   All within the Agent 5 rerun limit.
8. **Checkpointing:** LangGraph's SQLite checkpointer, keyed by run ID, so a run can resume. **The SQLite file's path comes from configuration**, under the runs folder.
9. **The end of the run:** build the `FinalOutput` (phase 3) and put it in the state.
10. **The human checkpoint** (§2.10) is a setting, **off by default.** With no free-text intake yet, it has nothing to confirm. Just add the setting and leave a clearly marked place for it.

### Tests, all offline, with stand-in agents: no LLM, no grid
- **Stand-in agents** that return scripted outputs for each outcome.
- **Every route in §2.4,** end to end through the graph: the final `run_status`, `stop_reason`, the history entries, and the counters.
- **The limits:** an Agent 3 that keeps failing stops at the limit; Agent 5 reruns stop at 2; total reroutes stop at 3.
- **Clearing:** going back to Agent 3 clears the `check_result` and `interpretation` slots; an Agent 5 rerun leaves Agent 3's and Agent 4's slots alone.
- **Escalation:** a service failure, then success; an output failure with guidance, then success; all failing with a fired rule (rule-assigned) and without one (`interpretation_failed`).
- **The bounded LLM:** a stand-in picking each allowed action; a pick outside the list is rejected; a failed call → stop.
- **Checkpointing:** a run interrupted after Agent 3 resumes **without calling Agent 3 again.**
- **Agent 3's real runner** is called with the right `run_id` (mock it; don't run it).

**Stop and wait.**

---

## Phase 5: end to end

1. **A command-line entry point** (e.g. `python -m <orchestrator package>.run`) that takes the form as a JSON file or arguments, runs the graph, prints the `FinalOutput` in readable form, and gives the run folder.
2. **`README.md`:** how to run it, in developer mode and demo mode.
3. **A stand-in end-to-end test** through the entry point, with stand-in agents (free).
4. **Report, then stop and wait.**
5. **Only after my explicit OK: one live run.**
   - **Demo mode, `demo_site_a`, a 4 × 150 kW `dc_fast` station** (600 kW). That's about $3 for Agent 3, plus cents for Agents 4 and 5.
   - **Expected:** `completed`; verdict **good** with **limited** confidence is the expected (not guaranteed) result; the `not_reviewed` and `illustrative_mapping` notices.
   - **Report:** the `FinalOutput`, the history with token use, and anything unexpected.
   - **Don't run any other live case** (e.g. `demo_site_b`, which costs a full Agent 3 run) unless I ask.

---

## Out of scope for the whole build
- Agent 6 (the Reviewer) and the real Agent 2
- follow-up studies (option D): the reserved fields stay empty
- the free-text intake
- C06; rerunning on `implausible`
- the wrapper stage and prompt caching
- any change to `agent3/`, `docs/`, `.claude/` or PowerMCP without my approval
