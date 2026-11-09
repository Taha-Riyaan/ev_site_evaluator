> **Copy for Claude Code.** Source of truth: the claude.ai project doc `claude/agent_contracts/agent1_orchestrator.md` (copied 2026-11-09). Do not edit this copy; ask the user to update the original, then refresh this file.

# Agent 1 (Orchestrator): Contract

2026-11-09 · Taha Riyaan (with John Lopes) · contract v0.1.0 (draft, not built yet)

This contract records what the Orchestrator takes in, how it routes the run and what it returns.
- **System-wide rules:** `claude/EV_Siting_Design_Decisions.md` (protected, authoritative).
- **The agents it calls:** Agent 3 (`claude/Agent3_Grid_Agent_Record.md`), Agent 4 (`claude/agent_contracts/agent4_result_checker.md`), Agent 5 (`claude/agent_contracts/agent5_interpreter.md`).

**Format.** Field tables use the same layout as the Agent 4 and 5 contracts: name, type, whether it's required, meaning, example. Every field is meant to map one-to-one onto a Pydantic model.

---

## 1. Role (from the design doc)
- **It takes the user's input** and makes sure the required data is present.
- **It handles the charger profile.**
- **It decides what runs next,** and can send the run back to any agent.
- **Hub and spoke:** agents never talk to each other directly.

## 2. Decisions (2026-11-09)

### 2.1 Intake: form input for now
- **A structured form** with fixed fields is the input for now (section 4.1).
- **A free-text front end is wanted, but deferred.** When it's added: an LLM turns the text into the form's fields and shows them back to the user for confirmation before anything runs (2.10).
- **The Orchestrator builds Agent 3's `ChargerSpec`** from the station profile. Agents 4 and 5 also take the profile.
- **Presets per station type** (typical kW per port) are possible later. They must be **sourced**, e.g. the AFDC ranges, and shown as editable, never applied silently.
- **The three-phase check before the grid run: "is this a three-phase connection?"**
  - Only three-phase stations are supported for now.
  - A station type that needs any other connection (single-phase, e.g. `level2_home`; or two-phase) is rejected **before** Agent 3 runs, with a clear reason.
  - Separately, a bus that isn't three-phase is already caught by Agent 3 (`phase_mismatch`).

### 2.2 Agent 2 (Site Resolver) for now: two input modes
- **Developer mode:** the user gives the bus directly.
- **Demo mode:** a stub resolver maps a small table of named demo locations to buses (4.3). **Every response in this mode is labelled "illustrative mapping, not real geography".**
- **Agent 2's output is defined now** (4.2), even though Agent 2 is parked, so the real one drops in without changing the Orchestrator.

### 2.3 The normal path
- **Intake → resolve the bus → Agent 3 → Agent 4 → Agent 5 → the final output.**
- **The Reviewer (Agent 6) is skipped until it's built.** Until then, every final output carries an **"explanation not independently reviewed"** note.
- **Nothing runs in parallel,** since distance is parked.

### 2.4 Routing on every outcome (one coded table)

| Outcome | Route |
|---|---|
| Intake fails the three-phase check, or a field is invalid | Stop before any agent runs. Tell the user why |
| Agent 2 `cannot_parse` / `outside_coverage` | Stop. Tell the user why |
| Agent 3 `model_not_found`, `compile_failed` | Stop: a setup problem. Tell the user |
| Agent 3 `bus_not_found` | Back to Agent 2 (demo mode), or to the user (developer mode) |
| Agent 3 `phase_mismatch` | Back to the user, with the reason. **Never pick another bus automatically:** that would silently change the user's site. Later, Agent 2 may *suggest* one, clearly marked as a different location |
| Agent 3 `charger_add_failed`, `step_limit_reached` | Rerun Agent 3 **once**, then stop |
| Agent 3 `base_not_converged` | Stop: the feeder itself doesn't solve, and Agent 3 already retried |
| Agent 3 `charger_not_converged` | **Report to the user that the feeder couldn't be solved with this charger, with no verdict and no stated cause.** The cause is unknown until it's investigated: it could be a real "load too large" result or purely numerical. A natural case for follow-up studies (D) later |
| Agent 3 `unexpected_error` | A service problem: wait and retry. Otherwise stop |
| Agent 4 `proceed` / `proceed_with_warnings` | On to Agent 5. `needs_review` must appear in the final output |
| Agent 4 `blocked` | Rerun Agent 3 **once** (most likely a copying slip), then stop. Agent 4's `suggested_next` is advice only |
| Agent 5 failure | The escalation ladder (2.5) |
| Anything not in this table | The bounded LLM picks from the allowed actions (2.7) |

**Later:** rerunning Agent 3 once when Agent 4's LLM rates a result `implausible`, instead of only flagging it (Agent 4 contract §13).

### 2.5 Agent 5 escalation
- **Agent 5 makes up to 3 attempts itself.** If they all fail, it returns a failure report: the type of failure (service or output), the error from each attempt, its last output, and which rules fired.
- **The Orchestrator then decides:**
  - **A service problem** (API, rate limit, network): hold off and rerun Agent 5 later. That's cheap, since the grid results are kept.
  - **An output problem:** rerun Agent 5 with a **different model** and/or a **corrective note** (`guidance`), e.g. *"Your verdict 'good' isn't allowed: rule V-A1 fired (new overvoltage at 150r). Choose marginal or bad, and explain why."*
  - **A problem upstream** (data missing or inconsistent): reroute to Agent 4 or Agent 3.
  - **Last resort:** the rule-based verdict if a rule fired, clearly marked as rule-assigned (e.g. "bad, because a new overvoltage was found at 150r"). Otherwise, report the failure.
- **Guardrails:**
  1. The guidance can't override the rules; Agent 5's rule check applies on every rerun.
  2. The guidance must not add new facts or numbers.
  3. Who writes the note: a code template for known failures, the Orchestrator's LLM only for unusual ones (2.7).

### 2.6 Limits
- **Conventions, not sourced numbers:**
  - Agent 3 reruns: at most 1 per run
  - Orchestrator-driven Agent 5 reruns: at most 2
  - total reroutes: at most 3
- **Reaching a limit stops the run,** with the stop reason `limit_reached`.
- **A cost ceiling per run is deferred** until real costs are measured. The Orchestrator **logs the token use of every step from the start** (4.5), so the ceiling can come from real data.

### 2.7 Code first, with a bounded LLM
- **Code handles every known outcome:** the routing table, the form intake, the template notes.
- **The LLM is consulted only when no rule matches an outcome,** and **it picks from a fixed list of allowed actions:**
  - rerun the agent that just ran
  - go back to an earlier agent
  - stop and report

  It's the same "LLM chooses within bounds" pattern as Agent 5. Its pick still counts against the limits (2.6).
- **The LLM also writes unusual corrective notes,** and later the free-text intake.

### 2.8 Reroute invalidation
- **When the run goes back to an earlier agent, every later slot in the state is cleared.**
- **The full history stays on disk** (`attempt_N/` folders are never overwritten).
- **Clearing only ever goes downstream:** a cheap Agent 5 rerun never clears Agent 3's or Agent 4's results.

### 2.9 Run bookkeeping
- **The Orchestrator creates the run ID** (the current format, `<UTC stamp>_<hex>`) and passes it to every agent. Agent 3 already accepts one.
- **One folder per run,** with a subfolder per agent.
- **A history log entry per step** (4.5).
- **LangGraph checkpointing to SQLite,** so a run can resume after a service failure without paying for Agent 3 again. Agent 3 is async and must run as an async node.

### 2.10 Human checkpoints
- **One checkpoint:** confirm the parsed input before the grid run. It only applies once the free-text front end exists.
- **A setting:** on for interactive use, off for tests and batch runs.

### 2.11 The final output
- **The final output is Agent 5's output.** `InterpretationResult` is designed to be the answer the user gets; later it also passes the Reviewer.
- **The Orchestrator adds an envelope** around it (4.6), without rewriting it.
- **When there's no verdict** (a stop, a failure, `charger_not_converged`): the envelope carries a plain-language statement of what happened and what the user can do next, with no invented cause.

## 3. Reserved for later: follow-up studies (option D)
- **A route Interpreter → Orchestrator → grid study,** allowed but unused for now. Agent 5's output has a reserved `followup_request` field, always empty for now.
- **Follow-up results are stored separately** from the original study: their own state slot (`followups`, 4.4) and their own run folder (e.g. `runs/<id>/followup_1/`).
- **The full write-up** is in `claude/Pipeline_Future_Options_FollowUps_and_Code_Paths.md` (locked).

## 4. Field tables

### 4.1 The form: `EvaluationRequest`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `mode` | one of `developer` / `demo` | yes | How the site is given (2.2) | `developer` |
| `bus` | text | when `developer` | The bus to test | `60` |
| `model_file` | text | no (`developer` only) | The feeder's master `.dss` file, under the allowed folders. Without it, the configured default feeder is used | `.../123Bus/IEEE123Master.dss` |
| `demo_location` | text | when `demo` | A name from the demo table (4.3) | `demo_site_a` |
| `station_profile` | `StationProfile` | yes | The station to test | — |

**`StationProfile`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `station_type` | one of `dc_fast` / `level2_commercial` / `level2_home` | yes | The kind of station (confirmed 2026-11-09) | `dc_fast` |
| `ports` | whole number ≥ 1 | yes | The number of ports | `4` |
| `kw_per_port` | number > 0 | yes | The power per port, in kW | `150` |
| `simultaneity` | number, above 0 and up to 1 | no (default 1.0) | The share of ports drawing full power at once. 1.0 is the worst case | `1.0` |
| `total_kw` | number | **computed by the Orchestrator, not entered** | `ports × kw_per_port × simultaneity`. Computed so it can never disagree with the other fields | `600` |
| `phases` | 3 or 1 | **set by the Orchestrator from `station_type`, not entered** | `dc_fast` → 3, `level2_commercial` → 3, `level2_home` → 1. **Basis:** the station-type phase notes in the Agent 3 record §6.1, an assumption from earlier work. Anything other than 3 fails the three-phase check | `3` |

**The configured default feeder** is a setting (e.g. `FLOW_DEFAULT_MODEL_FILE`). Its exact name is left to the builder, following the `FLOW_` pattern.

### 4.2 Agent 2 (Site Resolver): `SiteRequest` → `SiteResult`

**`SiteRequest`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `run_id` | text | yes | The run | `20261109T090000Z_1a2b3c` |
| `mode` | `developer` / `demo` | yes | From the form | `demo` |
| `bus`, `model_file` | text | in `developer` mode | Passed straight through | `60` |
| `demo_location` | text | in `demo` mode | Looked up in the demo table | `demo_site_a` |

**`SiteResult`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `status` | one of `ok` / `cannot_parse` / `outside_coverage` | yes | The reason code | `ok` |
| `bus` | text | when `ok` | The resolved bus | `60` |
| `model_file` | text | when `ok` | The feeder the bus belongs to | `.../IEEE123Master.dss` |
| `match_confidence` | one of `exact` / `illustrative` | when `ok` | `exact` in developer mode (the bus was given); `illustrative` for the demo table. A real resolver will add more levels | `illustrative` |
| `source` | one of `developer_input` / `demo_table` | yes | Where the answer came from. The real Agent 2 adds its own value | `demo_table` |
| `reason` | text | when not `ok` | One line | `demo_site_z is not in the demo table` |
| `coordinates` | empty | yes | **Reserved for later; always empty.** For the nearest-station distance once real geography exists | empty |

### 4.3 The demo table: `DemoLocation`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `name` | text | yes | A **deliberately invented** name, so it can't be mistaken for a real place | `demo_site_a` |
| `model_file` | text | yes | The feeder | `.../IEEE123Master.dss` |
| `bus` | text | yes | The bus it maps to | `60` |
| `note` | text | yes | What the entry demonstrates | `three-phase bus, the reference test case` |

**Entries (confirmed 2026-11-09),** both on the IEEE 123-bus feeder (`IEEE123Master.dss`), mirroring Agent 3's existing test cases:
- `demo_site_a` → bus 60: a three-phase bus, the reference case
- `demo_site_b` → bus 26: two-phase, which shows `phase_mismatch`

Entries for other feeders can be added later; each entry names its own model file.

### 4.4 The run state: `RunState`

| Field | Type | Required | Meaning |
|---|---|---|---|
| `run_id` | text | yes | Created at intake |
| `created_at` | timestamp | yes | — |
| `request` | `EvaluationRequest` | yes | As entered |
| `station_profile` | `StationProfile` | after intake | Validated, with `total_kw` and `phases` filled in |
| `site_result` | `SiteResult`, or empty | slot | Agent 2's output |
| `grid_result` | Agent 3's `GridResult`, or empty | slot | Agent 3's output |
| `check_result` | Agent 4's `CheckResult`, or empty | slot | Agent 4's output |
| `interpretation` | Agent 5's `InterpretationResult`, or empty | slot | Agent 5's output |
| `review` | empty | slot | **Reserved for Agent 6; always empty for now** |
| `followups` | empty list | slot | **Reserved for follow-up studies (D); always empty for now** |
| `counters` | `{agent3_reruns, agent5_reruns, reroutes}` | yes | Checked against the limits (2.6) |
| `history` | list of `HistoryEntry` | yes | One entry per step |
| `final_output` | `FinalOutput`, or empty | at the end | The envelope (4.6) |

Each slot is written only by its agent's node wrapper. Going back to an earlier agent clears every later slot (2.8).

### 4.5 The history log: `HistoryEntry`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `step` | whole number | yes | Order in the run | `3` |
| `agent` | one of `orchestrator` / `agent2` … `agent6` | yes | Who ran | `agent3` |
| `attempt` | whole number | yes | 1 for the first run of that agent, 2 for a rerun… | `1` |
| `started_at`, `ended_at` | timestamps | yes | — | — |
| `outcome` | text | yes | The agent's status or outcome | `ok` |
| `route` | text | yes | Where the run went next, and the rule that sent it there (a table row, or `llm_choice`) | `→ agent4 (normal path)` |
| `input_tokens`, `output_tokens` | whole numbers, or empty | no | Token use, from LangChain's usage report. Empty for steps without an LLM | `1400000`, `9000` |
| `note` | text | no | e.g. the guidance used for an Agent 5 rerun | — |

**Cost is worked out from the tokens** with a price table in configuration, so a price change doesn't change the logs.

### 4.6 The final output: `FinalOutput` (the envelope)

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `run_id` | text | yes | — | `20261109T090000Z_1a2b3c` |
| `run_status` | one of `completed` / `stopped` / `failed` | yes | `completed`: a verdict was given. `stopped`: the run ended early on purpose (a table route or a limit). `failed`: something broke | `completed` |
| `interpretation` | Agent 5's `InterpretationResult`, or empty | when `completed` | **The answer itself, unchanged** | — |
| `verdict_source` | one of `agent5` / `rule_assigned` | when `completed` | `rule_assigned` only for the escalation's last resort (2.5) | `agent5` |
| `needs_review` | true / false | yes | From Agent 4 | `false` |
| `notices` | list of `not_reviewed` / `illustrative_mapping` / `needs_review` / `rule_assigned_verdict` | yes | Fixed notices to show. `not_reviewed` is always present until Agent 6 exists | `["not_reviewed"]` |
| `stop_reason` | one of `invalid_input` / `not_three_phase` / `site_not_resolved` / `setup_problem` / `bus_not_found` / `phase_mismatch` / `charger_not_converged` / `base_not_converged` / `blocked_by_checker` / `limit_reached` / `service_unavailable` / `interpretation_failed` | when not `completed` | Why there's no verdict | `charger_not_converged` |
| `user_message` | text | when not `completed` | **Plain language:** what happened and what the user can do next. **No cause is stated** unless one is known | `The feeder could not be solved with this charger, so no verdict could be given. You could try a smaller station.` |
| `run_folder` | text | yes | Relative to the runs folder | `20261109T090000Z_1a2b3c/` |
| `steps` | whole number | yes | The number of history entries | `5` |

## 5. Still to do
1. **The routing table as code:** each row of 2.4 becomes a rule with an ID, so `HistoryEntry.route` can name it.
2. **The test plan:** every route in 2.4 driven by stand-in agents (no LLM, no grid), plus the limits and the clearing rule.
