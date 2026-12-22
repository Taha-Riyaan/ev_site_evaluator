# Agent 1 (Orchestrator): Contract

2026-11-09 · Taha Riyaan (with John Lopes) · contract v0.1.0 (phases 0, 3, 4 and 5 folded in; built, tested offline, first live run passed 2026-11-09) · live runs added 2026-11-15 and 2026-11-16 · optional load levels added 2026-11-16 (§2.12) · **Agent 2 and demo mode removed 2026-11-22 (§2.2)**; live load-level run added (§6) · **2026-11-23: cache-aware cost logging (§4.5); live runs with Agent 3 prompt caching (§6, item 8)** · **2026-11-29: the HTTP API recorded as a second entry point (§2.13)** · **2026-12-06: business Level 2 and service transformers (§7)** · **2026-12-07: Agent 6 (Reviewer) wired in (§2.3, §2.4, §2.6–2.8, §2.11, §4.4, §4.6, §6); code rounding of the final answer's numbers (§4.6)**

This contract records what the Orchestrator takes in, how it routes the run and what it returns.
- **System-wide rules:** `claude/EV_Siting_Design_Decisions.md` (protected, authoritative).
- **The agents it calls:** Agent 3 (`claude/agent_contracts/agent3_grid_agent.md`; history in `claude/Agent3_Grid_Agent_Record.md`), Agent 4 (`claude/agent_contracts/agent4_result_checker.md`), Agent 5 (`claude/agent_contracts/agent5_interpreter.md`), Agent 6 (`claude/agent_contracts/agent6_reviewer.md`).
- **The web form and HTTP API around it:** `claude/UI_Record.md` (summary in §2.13).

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
- **A free-text front end was wanted, but is benched** (2026-11-22; a working UI exists). Had it been built: an LLM turns the text into the form's fields and shows them back to the user for confirmation before anything runs (2.10).
- **The Orchestrator builds Agent 3's `ChargerSpec`** from the station profile *(since 2026-11-30 with `station_type`, `ports`, `kw_per_port` and `simultaneity` as well as `kw`: Agent 3 builds the connection from them, §7)*. Agents 4 and 5 also take the profile.
- **Presets per station type** (typical kW per port) are possible later (low priority). They must be **sourced**, e.g. the AFDC ranges, and shown as editable, never applied silently.
- ~~**The three-phase check before the grid run: "is this a three-phase connection?"**~~ **Removed 2026-12-06 (§7):** both station types (`dc_fast`, `level2_commercial`) are three-phase, and `level2_home` (the only single-phase one) was removed, so the check could never fire. An unknown station type fails form validation (`invalid_input`).
  - Only three-phase stations are supported for now.
  - Separately, a bus that isn't three-phase is caught by **Agent 3's code preflight** (`phase_mismatch`), before any LLM call *(since 2026-11-22; previously by Agent 3's LLM)*.

### 2.2 Agent 2 (Site Resolver): removed (2026-11-22)
- **Removed together with demo mode.** Without real geography, Agent 2 only passed the bus through (developer mode) or looked up two invented names (demo mode: `demo_site_a` → bus 60, `demo_site_b` → bus 26), which gave the same results as `--bus 60` / `--bus 26`.
- **The form now gives the bus** (and optionally the model file) directly; intake passes them to Agent 3.
- **Checking the bus** (exists, three-phase) moved to **Agent 3's code preflight** (Agent 3 record §15).
- **The last version of Agent 2, demo mode, `SiteRequest` / `SiteResult` and Agent 5's `nearest_station`** is kept at git tag **`agent2-stub-v0.1`**. Plan and build notes: `claude/Agent2_Removal_Plan.md`.
- **Removed:** the Agent 2 node, its routing rules and history step; `agent2` in `HistoryEntry.agent`; `SiteRequest`, `SiteResult` and the `site_result` slot; the `site_not_resolved` stop reason; the fallback LLM's `back_to_agent2`; the planned "on `bus_not_found` in demo mode, go back to Agent 2" rule; the demo table and `AGENT2_IEEE123_MODEL_FILE`; `--demo`, the form's `mode` and `demo_location` fields; the `illustrative_mapping` notice.
- **Future work** (out of scope; overview §7.7): real address → bus mapping, match confidence, coordinates and nearest-station distance, suggesting a nearby three-phase bus.

### 2.3 The normal path
- **Intake → Agent 3 → Agent 4 → Agent 5 → Agent 6 → the final output** *(Agent 6 since 2026-12-07; until then it was skipped and every final output carried the `not_reviewed` note, now removed)*.
- **A rule-assigned verdict (2.5) and any stop never reach Agent 6:** there is no Agent 5 text to review.
- **Nothing runs in parallel.**

### 2.4 Routing on every outcome (one coded table)

| Outcome | Route |
|---|---|
| A field is invalid (including a blank `bus` or `model_file`, or an unknown station type) | Stop before any agent runs. Tell the user why *(the three-phase intake check was removed 2026-12-06, §7)* |
| Agent 3 `model_not_found`, `compile_failed` | Stop: a setup problem. Tell the user |
| Agent 3 `bus_not_found` | **Stop with `bus_not_found`.** Since 2026-11-22 Agent 3's code preflight finds it before any LLM call ($0) |
| Agent 3 `phase_mismatch` | Back to the user, with the reason. **Never pick another bus automatically:** that would silently change the user's site. (Suggesting a nearby three-phase bus was an Agent 2 idea; out of scope.) Since 2026-11-22 found in Agent 3's code preflight ($0) |
| Agent 3 `multiple_service_transformers` *(2026-11-30)* | **Stop** (`R-A3-MULTIPLE-TRANSFORMERS`): the bus feeds several buildings; the message lists their building buses. Never pick one automatically. Found in Agent 3's code preflight ($0) |
| Agent 3 `bus_level_not_supported` *(2026-11-30)* | **Stop** (`R-A3-BUS-LEVEL`): the bus's voltage doesn't suit the station (DC fast on a low-voltage bus, any bus above 27 kV, a Level 2 step-down above 600 V). Preflight, $0 |
| Agent 3 `station_too_large` *(2026-11-30)* | **Stop** (`R-A3-STATION-TOO-LARGE`): above the largest listed transformer size (outside what this tool models). Preflight, $0 |
| Agent 3 `charger_add_failed`, `step_limit_reached` | Reroute to Agent 3 **once**, then stop |
| Agent 3 `base_not_converged` | Stop: the feeder itself doesn't solve, and Agent 3 already retried |
| Agent 3 `charger_not_converged` | **Report to the user that the feeder couldn't be solved with this charger, with no verdict and no stated cause.** The cause is unknown until it's investigated: it could be a real "load too large" result or purely numerical. A natural case for follow-up studies (D) later |
| Agent 3 `unexpected_error` | It also covers non-service failures: three invalid submissions, no submission, a bad server command, missing tools, and (since 2026-11-22) the preflight's buses table failing twice. **Retry once, after a wait, only when the LLM call itself failed** (a service problem), which Agent 3 marks with **`GridResult.llm_call_failed`** (set by its runner, never by the LLM; added in phase 4, replacing a match on the reason text). Otherwise stop without a retry, with stop reason `grid_study_failed`, since a reroute to Agent 3 costs about $1.2–1.4 (measured v0.2.0, §6; about $0.4–0.5 since v0.3; **about $0.12–0.16 with prompt caching since 2026-11-23**) and can't help *(decided in phase 0; marker phase 4; cost updated 2026-11-15)* |
| Agent 4 `proceed` / `proceed_with_warnings` | On to Agent 5. `needs_review` must appear in the final output |
| Agent 4 `blocked` | Reroute to Agent 3 **once** (most likely a copying slip). **If the new result is blocked again, stop with `blocked_by_checker`** (not `limit_reached`) *(phase 3)*. Agent 4's `suggested_next` is advice only |
| Agent 5 `ok` *(2026-12-07)* | On to Agent 6, pass 1 (`R-A5-OK`) |
| Agent 5 failure | The escalation ladder (2.5) |
| The review-driven reroute to Agent 5 fails (all its attempts), after a **major issue** *(2026-12-07)* | The final output with the response Agent 6 flagged on pass 1 and the notice `review_flagged_issue`. No escalation, no further reroutes (`R-A5-REVIEW-RERUN-FAILED`) |
| The review-driven reroute to Agent 5 fails, after a **failed review** *(2026-12-07)* | The final output with the pass-1 response and the notice `review_unavailable` (`R-A5-REVIEW-RERUN-FAILED-NO-REVIEW`) |
| Agent 6 `approved` / `edited`, either pass *(2026-12-07)* | The final output, with `ReviewResult.interpretation` (`R-A6-APPROVED`, `R-A6-EDITED`) |
| Agent 6 `major_issue`, pass 1 *(2026-12-07)* | Back to Agent 5 once, with the issue's reason as guidance (after the number check, 2.7), then Agent 6 pass 2 (`R-A6-ISSUE-PASS1`). Past a limit: the pass-1 response with `review_flagged_issue` |
| Agent 6 `failed`, pass 1 *(2026-12-07)* | Back to Agent 5 once, with the template note "Agent 6 could not produce a valid review of this response; write it again, clearly and checked against the data." (not number-checked), then Agent 6 pass 2 (`R-A6-FAILED-PASS1`). Past a limit: the pass-1 response with `review_unavailable` |
| Agent 6 `major_issue`, pass 2 *(2026-12-07)* | The final output with Agent 5's reply and `review_flagged_issue` (`R-A6-ISSUE-PASS2`) |
| Agent 6 `failed`, pass 2 *(2026-12-07)* | The final output with Agent 5's reply and `review_unavailable` (`R-A6-FAILED-PASS2`) |
| Anything not in this table | The bounded LLM picks from the allowed actions (2.7) |

**As built:** 22 rules originally, each with an ID (e.g. `R-A3-UNEXPECTED-LLM-CALL`, `R-A4-BLOCKED`) that `HistoryEntry.route` names; the Agent 2 rules (`R-A2-*`) were removed 2026-11-22, and intake now routes straight to Agent 3. Each rule also has an **`on_limit`** stop reason, used when its move would pass a limit: `blocked_by_checker` for `R-A4-BLOCKED`, `limit_reached` for every other rule *(phase 4)*.

**Agent 6 rules (2026-12-07)** add two fields to a rule:
- **`notice`:** the notice the rule adds to the final output when it ends the run;
- **`on_limit_notice`:** when set, a move past a limit doesn't stop the run; it ends with the pass-1 response and this notice.

`review_flagged_issue` only follows a real major issue; a failed review always gives `review_unavailable` (Taha, 2026-12-07). When the review-driven reroute to Agent 5 fails, the rule is chosen from the last Agent 6 history entry, since the review slot is cleared by then.

**Later (medium priority):** a reroute to Agent 3 when Agent 4's LLM rates a result `implausible`, instead of only flagging it (Agent 4 contract §13).

### 2.5 Agent 5 escalation
- **Agent 5 makes up to 3 attempts itself.** If they all fail, it returns a failure report: the type of failure (service or output), the error from each attempt, its last output, and which rules fired.
- **The Orchestrator then decides:**
  - **A service problem** (API, rate limit, network): wait, then reroute to Agent 5. That's cheap, since the grid results are kept. **The wait is `AGENT1_RETRY_WAIT_SECONDS`, default 10 s:** the builder's choice, a convention rather than a sourced number.
  - **An output problem:** reroute to Agent 5 with a **different model** (`AGENT1_ESCALATION_MODEL`, optional) and/or a **corrective note** (`guidance`), e.g. *"Your verdict 'good' isn't allowed: rule V-A1 fired (new overvoltage at 150r). Choose marginal or bad, and explain why."*
  - **A problem upstream** (data missing or inconsistent): reroute to Agent 4 or Agent 3. **No code rule detects this,** since Agent 5's failure report has no "upstream" field. **It's left to the bounded LLM** (2.7), which may pick `back_to_agent3/4` when Agent 5 fails *(phase 3; `back_to_agent2` removed 2026-11-22)*.
  - **No template fits and no escalation model is set:** the bounded LLM decides.
  - **Last resort** *(refined in phase 0)*:
    - **Only if a violation rule (V-A1 to V-A4) fired:** the rule-assigned verdict **bad**, with **low** confidence (our assumption: no analysis was done), clearly marked as rule-assigned (e.g. "bad, because a new overvoltage was found at 150r").
    - **If only V-C2 or V-C3 fired, or none:** no verdict. Stop with `interpretation_failed` (or `service_unavailable` if the failures were service ones). V-C2 and V-C3 aren't violations, so they can't justify "bad".
    - **A stopped run keeps Agent 5's failure report in the `interpretation` slot,** for tracing *(phase 3)*.
- **Guardrails:**
  1. The guidance can't override the rules; Agent 5's rule check applies after every reroute to it.
  2. The guidance must not add new facts or numbers.
  3. Who writes the note: a code template for known failures, the Orchestrator's LLM only for unusual ones (2.7). When the bounded LLM reroutes to Agent 5, its optional `note` becomes the guidance. The note is checked in code for new numbers before use (2.7; closed in phase 5).

### 2.6 Limits
- **A reroute** is any move off the normal path: running the agent that just ran again, going back to an earlier agent, or waiting and retrying. All three are handled the same way. **"Rerun" means the same thing as reroute;** the code still uses it in names (`rerun_<agent>`, `agent3_reruns`, `agent5_reruns`, `AGENT1_MAX_AGENT3_RERUNS`, `AGENT1_MAX_AGENT5_RERUNS`).
- **Limits per run** (settings with the `AGENT1_` prefix; conventions, not sourced numbers):
  - reroutes in total: at most 3
  - reroutes to Agent 3: at most 1
  - reroutes to Agent 5: at most 2 (Agent 5's own attempts aren't counted)
- **Counting** *(decided in phase 0)*: each reroute adds 1 to the total, and 1 to its target's limit if the target is Agent 3 or 5. Agents 4 and 6 have no limit of their own, so only the total caps reroutes to them. Forward moves and stops aren't counted.
- **Reaching a limit stops the run,** with the stop reason `limit_reached`. **The `user_message` names the last underlying failure,** so the real reason isn't hidden. A failed reroute to Agent 3 also ends in `limit_reached`, **except a second Agent 4 block, which ends in `blocked_by_checker`** (2.4).
- **The review-driven reroute to Agent 5** *(2026-12-07)*: at most one per run. It counts against the Agent 5 limit (2) and the total (3). **Past a limit it doesn't stop the run:** the pass-1 response goes to the user with its notice (`on_limit_notice`, 2.4).
- **A cost ceiling per run is deferred** (low priority). The Orchestrator **logs the token use of every step from the start** (4.5), so the ceiling can come from real data.

### 2.7 Code first, with a bounded LLM
- **Code handles every known outcome:** the routing table, the form intake, the template notes.
- **The LLM is consulted only when no rule matches an outcome,** and **it picks from a fixed list of allowed actions:**
  - reroute to the agent that just ran
  - go back to an earlier agent
  - stop and report

  It's the same "LLM chooses within bounds" pattern as Agent 5. Its pick still counts against the limits (2.6).
- **As built** *(phase 4)*:
  - The choices are `rerun_<agent>`, `back_to_<earlier agent>` and `stop`, limited per call in the schema. Agent 3 has no earlier agent since 2026-11-22.
  - **A pick outside the list, or a failed call, stops the run.**
  - When it stops a run, the stop reason depends on which agent just ran: Agent 3 → `grid_study_failed`, Agent 4 → `blocked_by_checker`, Agent 5 → `interpretation_failed`.
  - Its model is `AGENT1_LLM_MODEL` (default: `FLOW_LLM_MODEL`).
  - **Its note is checked in code before Agent 5 sees it** *(phase 5)*: any number not found in Agent 5's failure report or the `GridResult` rejects the note, and the reroute to Agent 5 goes ahead without guidance. This closes the guardrail 2 gap (2.5).
- **Agent 6's major-issue reason gets the same check, with two differences** *(2026-12-07)*:
  - checked against Agent 5's whole input (`GridResult`, `CheckResult`, station profile and `RelativeFacts`);
  - a number passes if it equals a data value or its magnitude (sign dropped), exactly or rounded to the digits shown;
  - digits inside identifiers don't count: agent names ("Agent 4"), rule and check IDs (V-A1, C04, Q2), and element or node names in the input.
  - A rejected reason means the reroute to Agent 5 goes ahead without guidance; the route says so. The bounded LLM's note check stays exact.
- **The LLM also writes unusual corrective notes.**

### 2.8 Reroute invalidation
- **When the run goes back to an earlier agent, every later slot in the state is cleared.**
- **The full history stays on disk** (`attempt_N/` folders are never overwritten).
- **Clearing only ever goes downstream:** a cheap reroute to Agent 5 never clears Agent 3's or Agent 4's results.
- **The target's own slot stays until the reroute's new result replaces it** *(phase 4)*.
- **The review-driven reroute to Agent 5** clears the `review` slot. The pass-1 response is kept in `flagged_interpretation` (4.4), outside the cleared slots; the pass-1 review stays on disk (`agent6/`, pass 2 in `agent6/attempt_2/`) *(2026-12-07)*.

### 2.9 Run bookkeeping
- **The Orchestrator creates the run ID** (the current format, `<UTC stamp>_<hex>`) and passes it to every agent. Agent 3 already accepts one.
- **One folder per run,** with a subfolder per agent: `agentN/` on the first run, `agentN/attempt_N/` after a reroute to it *(decided in phase 0)*.
  - **Agents 4 and 5** take an optional `attempt` argument for this.
  - **Agent 3** takes an optional `run_dir` argument (approved; added in phase 4; default behaviour unchanged).
- **A history log entry per step** (4.5).
- **LangGraph checkpointing to SQLite,** so a run can resume after a service failure without paying for Agent 3 again. Agent 3 is async and must run as an async node.
  - **As built** *(phase 4)*: the file is `<runs_dir>/checkpoints.sqlite`, with the run ID as the thread ID.
  - **Only the project's own model classes** (`RunState` included) may be loaded from a checkpoint; anything else is refused. Each model is rebuilt with validation on load.
  - **Checkpoints and run files from before 2026-11-22** (with Agent 2, demo-mode or `site_result` data) don't load or resume; no compatibility code (Taha's rule).
- **Each run writes `runs/<run_id>/orchestrator/final_output.json` and `history.json`** *(phase 4)*.

### 2.10 Human checkpoints
- **One checkpoint:** confirm the parsed input before the grid run. It only applies to a free-text front end, which is benched (2.1).
- **A setting:** on for interactive use, off for tests and batch runs. **As built, it's off by default,** with a marked empty place in the intake node (`agent1/nodes.py`).

### 2.11 The final output
- **The final output is the delivered response** (4.6), **reviewed and rounded** *(2026-12-07; until then it was Agent 5's output, unchanged)*:
  - **reviewed:** Agent 6's approved or edited response; or, when the review couldn't settle it, the flagged pass-1 response or Agent 5's reply, with a review notice;
  - **rounded:** code rounds the numbers in its sentences (`agent1/rounding.py`, 4.6). Agent 5's and Agent 6's own results keep the exact text.
- **The Orchestrator adds an envelope** around it (4.6). Apart from the rounding, it doesn't rewrite the response.
- **When there's no verdict** (a stop, a failure, `charger_not_converged`): the envelope carries a plain-language statement of what happened and what the user can do next, with no invented cause.

### 2.12 Optional load levels (decided and built 2026-11-16)
- **Off by default.** `load_levels = "as_modelled"` runs one study at the model's own load, so behaviour and cost are unchanged.
- **Opt-in: `load_levels = "standard"`,** or `--load-levels standard` on the CLI. It runs **three independent studies:** as modelled, load multiplier **0.7** and **0.4**. The levels are the user's choice, not a planning standard. They're defined in one place (`LEVEL_SETS` in `agent1/load_levels.py`).
- **How a level is applied:**
  - code writes a two-line master (`Redirect "<model>"` and `Set loadmult=<m>`) into ~~**`FLOW_DERIVED_MODELS_DIR`**~~ **`<feeder folder>/_derived/`, with a relative Redirect (since 2026-12-06, §7)**, which must be under the allowed roots, or the run stops with `invalid_input`;
  - it's never written next to the model's files, and it's rewritten only if its content differs;
  - Agent 3 adds the charger with `status=fixed`, so the multiplier doesn't scale it.
- **Each level is a complete normal run** (Agents 3–5) with its own run ID (`<run_id>_L100`, `_L070`, `_L040`), folder and checkpoint, so each stays resumable. They run one after another.
  - **Combined output:** `runs/<run_id>/levels.json` (per level: the child run ID, status, verdict, confidence, stop reason, cost and, since 2026-11-23, `cost_notes`; plus `total_cost_notes` on the record) plus a summary line built by code, e.g. "as modelled: bad (high); 0.7: bad (low); 0.4: good (high)". There's no extra LLM call.
  - **A stop or failure at one level doesn't stop the others.**
- **Agent 3's request carries `load_level`** (`as_modelled`, `0.7`, `0.4`), echoed in its result. Agent 5's R-LIM names it.
- **Cost:** about 3× a single run. Estimated about $2.30 on the 8500; **measured $1.96** (§6, item 6), before Agent 3's prompt caching.
- **Tested** with stand-ins on the 8500 (Agent 3 record §14), and **live on the 8500 on 2026-11-22** (§6, item 6).

### 2.13 Entry points: the CLI and the HTTP API (built 2026-11-22; recorded here 2026-11-29)
- **Two entry points call the same graph:** the CLI, `python -m agent1.run` (§6, item 3), and an **HTTP API** (FastAPI, `back_end/main.py`) with a web form (`front_end/`). Start: `python -m uvicorn back_end.main:app` from the repo root. Full detail: `claude/UI_Record.md` §2–3.
- **Endpoint: `POST /api/evaluations`** takes `EvaluationRequest` (4.1) **unchanged** and answers when the run has finished.
  - **Test mode:** `?standin=true` runs the free scripted stand-ins (the CLI's `--standin`). The response carries `test_mode: true`, and the page shows "Test mode: scripted results, not a real study".
  - **Load levels in one request:** `load_levels: "standard"` runs all three levels (`run_evaluation_levels`, 2.12); otherwise one run (`run_evaluation`).
- **Response: `EvaluationResponse`,** a wrapper defined in `back_end/`; **no agent's models changed** and the `FinalOutput` (4.6) is passed through unchanged.
  - `run_id`; `test_mode`;
  - `runs`: one per run, or per load level, each with `run_id`, `level`, the `FinalOutput`, `error`, `steps` (each history entry with tokens, its cost and `cost_notes`), `cost_usd`, `cost_notes`, `run_folder`;
  - `levels_summary` (the code-built summary line, 2.12); `total_cost_usd`; `total_cost_notes`.
  - Cost is worked out as in 4.5; a missing price leaves the cost empty, with a note, never zero.
- **Status codes:**
  - **422:** an invalid form, rejected before anything runs (including the removed `mode` field);
  - **200:** the run finished, including a normal stop (e.g. `phase_mismatch`, `bus_not_found`) with its stop reason in the `FinalOutput`;
  - **500:** an error during the run, as JSON with the message, run ID and run folder.
- **Each evaluation runs on its own worker thread with a fresh event loop.** Why: on Windows, uvicorn 0.54's `--reload` mode uses an event loop that can't start subprocesses, and Agent 3 starts the PowerMCP server as one; without this, every run under `--reload` failed. It also keeps the server responsive during long runs.
- **Scope (decided 2026-11-22, Taha):** single user, local machine; no login, no job queue, no time limit, one evaluation per request. **No resume over the API** (the CLI's `--resume` covers it). If the connection drops, the run carries on on the server; its run ID is printed to the uvicorn console at the start and its results are saved under `runs/` as usual.

## 3. Reserved for later: follow-up studies (option D)
- **A route Interpreter → Orchestrator → grid study,** allowed but unused for now. Agent 5's output has a reserved `followup_request` field, always empty for now.
- **Follow-up results are stored separately** from the original study: their own state slot (`followups`, 4.4) and their own run folder (e.g. `runs/<id>/followup_1/`).
- **The full write-up** is in `claude/Pipeline_Future_Options_FollowUps_and_Code_Paths.md` (locked).

## 4. Field tables

### 4.1 The form: `EvaluationRequest`
*(Changed 2026-11-22: the `mode` and `demo_location` fields are removed; `bus` is always required.)*

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `bus` | text | yes | The bus to test. Spaces are stripped; a blank value is rejected (`invalid_input`) | `60` |
| `model_file` | text | no | The feeder's master `.dss` file, under the allowed folders. Without it, the configured default feeder is used. Spaces are stripped; a blank value is rejected | `.../123Bus/IEEE123Master.dss` |
| `station_profile` | `StationProfile` | yes | The station to test | — |
| `load_levels` | one of `as_modelled` / `standard` | no (default `as_modelled`) | One study, or the three load levels (§2.12) *(added 2026-11-16)* | `as_modelled` |

**`StationProfile`**

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `station_type` | one of `dc_fast` / `level2_commercial` *(`level2_home` removed 2026-11-30)* | yes | The kind of station (confirmed 2026-11-09) | `dc_fast` |
| `ports` | whole number ≥ 1 | yes | The number of ports | `4` |
| `kw_per_port` | number > 0 | yes | The power per port, in kW | `150` |
| `simultaneity` | number, above 0 and up to 1 | no (default 1.0) | The share of ports drawing full power at once. 1.0 is the worst case | `1.0` |
| `total_kw` | number | **computed by the Orchestrator, not entered** | `ports × kw_per_port × simultaneity`. Computed so it can never disagree with the other fields | `600` |
| `phases` | 3 | **set by the Orchestrator from `station_type`, not entered** | `dc_fast` → 3, `level2_commercial` → 3. **Basis:** the station-type phase notes in the Agent 3 record §6.1, an assumption from earlier work | `3` |

**Settings** *(phase 3)*:
- **The default feeder:** `FLOW_DEFAULT_MODEL_FILE`, used when the form gives no `model_file`. A form without `model_file` when this isn't set fails with `invalid_input`.

**Validation is strict:** unknown fields are rejected (e.g. the removed `mode` field; a request that still sends it gets an error).

~~**Setting for load levels** *(2026-11-16)*: `FLOW_DERIVED_MODELS_DIR`, the folder for the generated load-level masters. It must be under the allowed roots, and it's required only for `standard`.~~ **Removed 2026-12-06 (§7):** generated files go in `<feeder folder>/_derived/`.

### 4.2 Agent 2 (Site Resolver): removed 2026-11-22
`SiteRequest` and `SiteResult` no longer exist. Their last definitions are at tag `agent2-stub-v0.1` (2.2).

### 4.3 The demo table: removed 2026-11-22
`DemoLocation` and its two entries (`demo_site_a` → bus 60, `demo_site_b` → bus 26 on the 123-bus) no longer exist. Kept at tag `agent2-stub-v0.1`.

### 4.4 The run state: `RunState`

| Field | Type | Required | Meaning |
|---|---|---|---|
| `run_id` | text | yes | Created at intake |
| `created_at` | timestamp | yes | — |
| `request` | `EvaluationRequest` | yes | As entered |
| `station_profile` | `StationProfile` | after intake | Validated, with `total_kw` and `phases` filled in |
| `grid_result` | Agent 3's `GridResult`, or empty | slot | Agent 3's output |
| `check_result` | Agent 4's `CheckResult`, or empty | slot | Agent 4's output |
| `interpretation` | Agent 5's `InterpretationResult`, or empty | slot | Agent 5's output. A stopped run keeps Agent 5's failed result here, for tracing |
| `review` | Agent 6's `ReviewResult`, or empty | slot | Agent 6's output *(since 2026-12-07; reserved and always empty before)* |
| `followups` | empty list | slot | **Reserved for follow-up studies (D); always empty for now** |
| `counters` | `{agent3_reruns, agent5_reruns, reroutes}` | yes | Checked against the limits (2.6) |
| `history` | list of `HistoryEntry` | yes | One entry per step |
| `final_output` | `FinalOutput`, or empty | at the end | The envelope (4.6) |

*(The `site_result` slot was removed 2026-11-22.)*

Each slot is written only by its agent's node wrapper. Going back to an earlier agent clears every later slot (2.8).

**Extra fields added by the builder** *(phase 4)*:
- `form`: the form as entered, which may be invalid;
- routing bookkeeping: `next_node`, `attempts`, `stop` (`StopInfo`), `assignment` (the rule-assigned verdict), `pending_choice` (`PendingChoice`, the bounded LLM's question), `agent5_guidance`, `agent5_model`.
- *(2026-12-07, Agent 6)*:
  - `review_pass`: 1 or 2, the pass of the next review; 2 once the review-driven reroute to Agent 5 has been ordered;
  - `flagged_interpretation`: the pass-1 response, kept outside the cleared slots, delivered if the review-driven reroute fails;
  - `review_notice`: the review notice for the final output, set by the rule that ends the run.

### 4.5 The history log: `HistoryEntry`

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `step` | whole number | yes | Order in the run | `3` |
| `agent` | one of `orchestrator` / `agent3` … `agent6` *(`agent2` removed 2026-11-22)* | yes | Who ran | `agent3` |
| `attempt` | whole number | yes | 1 for the first run of that agent, 2 after a reroute to it… | `1` |
| `started_at`, `ended_at` | timestamps | yes | — | — |
| `outcome` | text | yes | The agent's status or outcome | `ok` |
| `route` | text | yes | Where the run went next, and the rule that sent it there (a table row, or `llm_choice`) | `→ agent4 (normal path)` |
| `llm_model` | text, or empty | no | The model that used the tokens, needed to price them *(added in phase 3)*. Several models in one step are joined, e.g. `a+b`. A run stopped in Agent 3's preflight still carries the configured model, though no LLM ran | `claude-sonnet-5-5` |
| `input_tokens`, `output_tokens` | whole numbers, or empty | no | Token use, from LangChain's usage report. Empty for steps without an LLM. **`input_tokens` is the total, including cache reads and writes** | `1400000`, `9000` |
| `tokens_by_model` | `{model: {input_tokens, output_tokens, cache_read_tokens, cache_write_tokens}}`, or empty | no | Token use per model, as the provider names it. **Prices are matched on these keys** (not on `llm_model`), and a step with several models is priced per model and summed *(phase 5)*. **The cache fields** *(2026-11-23)* come from LangChain's `input_token_details`: `cache_read_tokens` = `cache_read`; `cache_write_tokens` = `ephemeral_5m_input_tokens` if present, otherwise `cache_creation` (1-hour writes are never requested). Default 0, so older logs still load and price as before | `{"claude-sonnet-5-5": {...}}` |
| `note` | text | no | e.g. the guidance used for a reroute to Agent 5 | — |

**Cost is worked out from the tokens** with a price table in configuration, so a price change doesn't change the logs.
- **The price table is the setting `FLOW_LLM_PRICES`:** `{"<model name>": {"input_usd_per_mtok": …, "output_usd_per_mtok": …, "cache_read_usd_per_mtok": …, "cache_write_usd_per_mtok": …}}`. The two cache fields are optional *(added 2026-11-23)*; `cache_write_usd_per_mtok` is the **5-minute** write price.
- **The formula** (per model, all / 1e6):
  ```
  uncached = input_tokens − cache_read_tokens − cache_write_tokens
  cost = uncached × input + cache_read_tokens × cache_read
       + cache_write_tokens × cache_write + output_tokens × output
  ```
- **Missing prices never stop a run** *(Taha, 2026-11-23)*.
  - A price field is needed only if the step used those tokens (this applies to input and output too: a model with no output price but 0 output tokens is still priced).
  - If a needed field is missing, or the model has no entry, **that step's cost is left empty** (not a partial number), with a note: `No <field> in FLOW_LLM_PRICES for <model>.` or `No entry in FLOW_LLM_PRICES for <model>.`
  - **The run total is then also empty,** with the same note(s).
  - **Where the notes appear:** the CLI (`Cost note:` lines under the totals, and under the all-levels total), `agent1.recheck` ("Tokens and cost"), `levels.json` (`cost_notes` per row, `total_cost_notes`), and the HTTP API and web form (2.13; UI record §2–3).
  - In code: `agent1/history.py` (`_price`, `step_cost_detail`, `run_cost_detail`; `step_cost` and `run_cost` keep their old signatures).
- **Claude Sonnet 5.5 list prices,** per million tokens: input $2, output $10 (Claude API pricing page: https://platform.claude.com/docs/en/about-claude/pricing; confirmed again 2026-11-09); **cache read $0.10, 5-minute cache write $2.50** (Sonnet 5.5 model page: https://platform.claude.com/docs/en/models/sonnet-5-5/overview; confirmed by Taha 2026-11-23). Prices change, so check before relying on them.
- **The cache read and write counts are not shown** in the CLI or web steps tables (total in/out only); they're in `history.json`.

### 4.6 The final output: `FinalOutput` (the envelope)

| Field | Type | Required | Meaning | Example |
|---|---|---|---|---|
| `run_id` | text | yes | — | `20261109T090000Z_1a2b3c` |
| `run_status` | one of `completed` / `stopped` / `failed` | yes | `completed`: a verdict was given. `failed`: the stop reasons `setup_problem`, `service_unavailable`, `interpretation_failed` and `grid_study_failed`. `stopped`: every other stop reason (an early end on purpose, or a limit) | `completed` |
| `interpretation` | an `InterpretationResult`, or empty | when `completed` | **The delivered answer** *(2026-12-07; before, Agent 5's output unchanged)*: Agent 6's approved or edited response; or the flagged pass-1 response or Agent 5's reply, with a review notice. **Its sentence numbers are rounded by code** (below). For a rule-assigned verdict or a stop, Agent 5's failed result, unchanged | — |
| `verdict_source` | one of `agent5` / `rule_assigned` | when `completed` | `rule_assigned` only for the escalation's last resort (2.5) | `agent5` |
| `assigned_verdict` | `bad`, or empty | when `rule_assigned` | The rule-assigned verdict. `interpretation` stays unchanged (status `failed`), so the verdict needs its own field *(added in phase 0)* | empty |
| `assigned_reason` | text, or empty | when `rule_assigned` | One line naming the violation rule(s) and the numbers | `V-A1: new overvoltage at 150r (1.0562 pu > 1.05)` |
| `assigned_confidence` | `low`, or empty | when `rule_assigned` | Always `low` | `low` |
| `needs_review` | true / false | yes | From Agent 4 | `false` |
| `notices` | list of `review_flagged_issue` / `review_unavailable` / `needs_review` / `rule_assigned_verdict` / `level2_power_above_208v` *(`illustrative_mapping` removed 2026-11-22; `level2_power_above_208v` added 2026-11-30, §7; `not_reviewed` removed and the two review notices added 2026-12-07)* | yes | Fixed notices to show. The review notice, if any, comes first | `[]` |
| `connection_summary` *(2026-11-30)* | text, or empty | no | One line from Agent 3's connection plan: the bus, what was done there, the building bus, any new transformer, the loads (wire pairs for Level 2). Empty when no plan was built (e.g. a stop at the bus check) | `Bus 60 (feeder bus, 4.16 kV): new 750 kVA transformer ev_tx_60 (4.16 to 0.48 kV, 5.75% impedance) to new building bus ev_bldg_60; one three-phase 600 kW load.` |
| `stop_reason` | one of `invalid_input` / `setup_problem` / `bus_not_found` / `phase_mismatch` / `multiple_service_transformers` / `bus_level_not_supported` / `station_too_large` / `charger_not_converged` / `base_not_converged` / `blocked_by_checker` / `limit_reached` / `service_unavailable` / `interpretation_failed` / `grid_study_failed` *(`site_not_resolved` removed 2026-11-22)* | when not `completed` | Why there's no verdict | `charger_not_converged` |
| `user_message` | text | when not `completed` | **Plain language:** what happened and what the user can do next. **No cause is stated** unless one is known | `The feeder could not be solved with this charger, so no verdict could be given. You could try a smaller station.` |
| `run_folder` | text | yes | Relative to the runs folder | `20261109T090000Z_1a2b3c/` |
| `steps` | whole number | yes | The number of history entries | `5` |

**The review notices** *(Taha, 2026-12-07)*:
- `review_flagged_issue`: "An automatic review found a problem with this explanation that could not be fixed. The verdict follows the rules, but check the explanation against the results."
- `review_unavailable`: "The explanation could not be reviewed automatically."

**Code rounding of the delivered answer** *(Taha, 2026-12-07; `agent1/rounding.py`)*. Applied when the final output is built, to a `completed` answer from Agent 5 (whichever response is delivered), and by `agent1.recheck`:
- **Fields:** `summary`, `relative_summary`, `points[].text`, `limiting_factor.description`, `required_statements[].text`. Never the `values` fields or the limiting factor's value.
- **What is rounded:** a number followed by pu, %, "percent", kW or kvar (a space or none between), or a list or range of numbers ending in one ("a, b and c pu", "from x to y pu", "a, b or c pu"; the unit applies to each). Each number must be a data value or its magnitude, exactly or rounded; any other number stays as written.
- **Places:** pu to at most 4 decimal places; %, kW and kvar to at most 1. Shorter numbers aren't padded; the sign stays as written; a rounded number keeps its trailing zeros (1.0499879… → 1.0500).
- **Left alone:** digits inside identifiers (as in the number check, 2.7), and a number written exactly as in code's required-statement templates (e.g. R-TX's 5.75% transformer impedance) *(Taha, 2026-12-07)*.
- **Not covered:** hyphen ranges ("0.92-0.94 pu") and lists separated by ";".
- Agent 5's and Agent 6's own results, and their transcripts, keep the exact text.

## 5. Build notes (phase 0, 2026-11-09)
- **Layout:**
  - `station.py`: the shared `StationProfile`
  - `rubric.py`: Agent 5's rules module, at the root so the Reviewer can share it
  - `state.py`: `RunState`
  - `agent1/`: the Orchestrator
  - `agent3/`, `agent4/`, `agent5/`, `agent6/` *(2026-12-07)*
  - `fixtures/`: shared frozen `GridResult`s for ok_600 and ok_2400 *(ok_3000 replaced 2026-11-30: 3 MW is now above the largest 480 V pad-mount and stops)*, plus a freshness test
  - `back_end/`, `front_end/`: the HTTP API and web form (2.13) *(merged into `main` 2026-11-22)*
  - *(`agent2/`, the Agent 2 stub, was removed 2026-11-22; kept at tag `agent2-stub-v0.1`)*
- **Dependencies** (in `pyproject.toml`, which replaced `requirements.txt`): `langgraph >=1.2.20,<2`, `langgraph-checkpoint-sqlite >=3.1.3,<4`; for the HTTP API, `fastapi` and `uvicorn`.
- **Every agent entry point** takes optional `settings` and `llm` arguments for stand-ins, as Agent 3 does.
- **Token use** is logged with LangChain's usage-metadata callback, around every agent call, without changing any agent. Stand-in runs log empty token fields.
- **Phase 3** built the plain-code parts of `agent1/` (`models`, `settings`, `intake`, `routing`, `limits`, `history`, `final_output`, `escalation`) and the `agent2/` stub (since removed).
- **Phase 4** built the graph:
  - `state.py`: `RunState`, `StopInfo`, `PendingChoice` and `cleared_after`
  - `agent1/agents.py`: the agents the graph calls, as one replaceable bundle, plus the bounded LLM's question and per-call schema
  - `agent1/nodes.py`: the node wrappers
  - `agent1/graph.py`: the graph, the SQLite checkpointer, `run_evaluation` and `resume_evaluation`
  - **Tests:** 353 offline tests pass (the Orchestrator's own: 143). Agent 3's stand-in checklist: 37/37.
- **Orchestrator settings:** the `AGENT1_` limits, `AGENT1_RETRY_WAIT_SECONDS`, `AGENT1_ESCALATION_MODEL`, the checkpoint path and the human-checkpoint switch.

## 6. Still to do, and live runs
1. ~~**The routing table as code**~~ **Done** (phases 3–4; 2.4).
2. ~~**The test plan**~~ **Done offline** (phase 4): every route in 2.4 run through the graph with stand-in agents, plus the limits, clearing, escalation, the bounded LLM and resuming from a checkpoint.
3. ~~**Phase 5**~~ **Done.** The entry point is `python -m agent1.run` (`--bus`, `--model-file`, the station options e.g. `--station-type dc_fast --ports 4 --kw-per-port 150`, `--form`, `--resume`, `--load-levels standard`, `--standin` for a free full run; exit codes 0 completed, 2 stopped, 1 failed). *(`--demo` removed 2026-11-22.)* 368 offline tests passed at the time. *(The second entry point, the HTTP API, came 2026-11-22: 2.13.)*
   - **First live run** (2026-11-09, run `20261109T111420Z_46a68d`, `demo_site_a`, 4 × 150 kW `dc_fast`): `completed` on the first attempt, no reroutes. **Marginal, limited confidence** (only C-1 fired). Notices `not_reviewed`, `illustrative_mapping`.
   - **Tokens and cost** (at $2 / $10 per million): Agent 3 634,432 in / 4,992 out, $1.32; Agent 4 $0.02; Agent 5 $0.04; **total $1.38**.
   - **Fixed after that run** (Agent 5 contract §15): placeholder thermal results no longer drive the verdict; Agent 5's check 7 (rule IDs must have fired); no calculated numbers in sentences; `method="json_schema"` everywhere, with `Point.values` as a list. **Live recheck of Agents 4–5** (`python -m agent1.recheck`, run `20261109T112913Z_aecbe6`): good, limited confidence, no warnings, $0.056. 389 offline tests pass.
4. **Live runs, 2026-11-15** (Toronto time; the run IDs are UTC, so they read 2026-11-16. All on the IEEE 123-bus, `dc_fast` at 150 kW per port; costs at $2 / $10 per million). Every run took the expected route with no reroutes. *(History: demo mode and the LLM bus check have since been removed; see item 7.)*

| Run | Site | Load | Result | Agent 3 (in / out tokens, cost) | Agent 4 | Agent 5 | Total |
|---|---|---|---|---|---|---|---|
| `20261116T002931Z_1c652a` | `demo_site_a` (bus 60) | 600 kW | `completed`: good, limited (C-1). Notices `not_reviewed`, `illustrative_mapping` | 564,852 / 7,544, $1.2051 | $0.0165 | $0.0425 | $1.2642 |
| `20261116T012717Z_9a4eb4` | `--bus 60` | 600 kW | `completed`: good, limited (C-1) | 644,349 / 7,519, $1.3639 | $0.0222 | $0.0410 | $1.4272 |
| `20261116T005330Z_110742` | `--bus 60` | 480 kW (simultaneity 0.8) | `completed`: good, limited (C-1); R-B3 stated | 638,134 / 5,811, $1.3344 | $0.0158 | $0.0411 | $1.3912 |
| `20261116T012517Z_986c68` | `--bus 60` | 3 MW (20 ports) | `completed`: **bad**, limited (V-A1, C-1). Limiting factor 150r.2, 1.0562380800731714 pu (9 new overvoltages; 6 regulators tapped) | 656,998 / 10,089, $1.4149 | $0.0201 | $0.0465 | $1.4815 |
| `20261116T005248Z_37182c` | `demo_site_b` (bus 26) | 600 kW | `stopped`: `phase_mismatch` (`R-A3-PHASE-MISMATCH`). Asks for a three-phase bus and picks none | 87,296 / 688, $0.1815 | — | — | $0.1815 |
| `20261116T012954Z_c00df5` | `--bus 26` | 600 kW | `stopped`: `phase_mismatch` | 87,281 / 681, $0.1814 | — | — | $0.1814 |
| `20261116T013027Z_0cd7ed` | `--bus 999` | 600 kW | `stopped`: `bus_not_found` (`R-A3-BUS-NOT-FOUND`) | 87,294 / 591, $0.1805 | — | — | $0.1805 |
| `20261116T013055Z_66e420` | `--bus 60`, missing model file | 600 kW | `failed`: `setup_problem` (`R-A3-MODEL-NOT-FOUND`). Agent 3's preflight stopped it before any LLM call | — | — | — | $0.0000 |

   Notices: `not_reviewed` on every run, plus `illustrative_mapping` on the two demo-mode runs. All the expected verdicts in the contracts held (600 kW good, 3 MW bad on 150r.2).
   - **Measured cost:** a completed run costs **$1.26–1.48** (five runs, including 2026-11-09), and Agent 3 is about 95% of it: $1.21–1.36 at 480–600 kW, $1.41 at 3 MW. Agents 4 and 5 together cost $0.06–0.07. A stop at Agent 3's bus check cost **$0.18** (three runs; **$0 since 2026-11-22**, when the check moved to the code preflight). A missing model file costs **$0**.
5. **First full run on a large feeder** (2026-11-16, run `20261116T090135Z_3d4b23`, Agent 3 v0.3.1): IEEE 8500-node, `--bus m1047325 --model-file …\8500-Node\Master.dss`, `dc_fast` 4 × 150 kW.
   - **Outcome:** `completed` on the first attempt, no reroutes. Route: R-A3-OK → R-A4-PROCEED-WITH-WARNINGS (C04) → R-A5-OK.
   - **Verdict:** **bad, limited**. V-A1 to V-A4 and C-2 fired. Limiting factor `sx2748781a.1` (undervoltage, 0.9158 pu). Notice `not_reviewed`.
   - **Cost:** $0.7697 (Agent 3 251,254 / 4,066 tokens, $0.5432; Agent 4 41,713 / 1,726, $0.1007; Agent 5 50,317 / 2,520, $0.1258). Agents 4 and 5 cost more than on the 123-bus because they receive the full violation lists. Findings: Agent 3 record §13.
6. **First live run at `--load-levels standard`** (2026-11-22, run `20261122T182118Z_1a033f`, Agent 3 v0.3.3): IEEE 8500-node, 600 kW `dc_fast` at `m1047325`. Every level `completed` on the first attempt, no reroutes; notice `not_reviewed` on each.

| Level | Child run | Route | Verdict | Agent 3 (in / out, cost) | Agent 4 | Agent 5 | Total |
|---|---|---|---|---|---|---|---|
| as modelled | `_L100` | R-A3-OK → R-A4-PROCEED → R-A5-OK | **bad, high** (V-A1–V-A4) | 256,103 / 4,140, $0.5536 | 48,900 / 1,745, $0.1153 | 57,645 / 3,098, $0.1463 | $0.8151 |
| 0.7 | `_L070` | R-A3-OK → R-A4-PROCEED-WITH-WARNINGS → R-A5-OK | **bad, low** (V-A3, C-2) | 231,772 / 4,064, $0.5042 | 10,104 / 3,212, $0.0523 | 19,107 / 2,647, $0.0647 | $0.6212 |
| 0.4 | `_L040` | R-A3-OK → R-A4-PROCEED → R-A5-OK | **good, high** | 199,885 / 3,769, $0.4375 | 10,194 / 1,251, $0.0329 | 18,475 / 1,944, $0.0564 | $0.5267 |

   - **Summary line:** "as modelled: bad (high); 0.7: bad (low); 0.4: good (high)". **Total $1.9631** (estimate was about $2.30). `levels.json` in `runs/20261122T182118Z_1a033f/`.
   - **Findings** (details: Agent 3 record §14; overview §2): the 0.7 verdict rests only on 26 near-identical thermal loadings that Agent 4 rated "unsure" (a medium-priority check); as modelled came back high where the earlier v0.3.3 live run gave limited.
7. **Agent 2 and demo mode removed** (2026-11-22, built by Claude Code from `claude/Agent2_Removal_Plan.md`; git by Taha). Intake routes straight to Agent 3; Agent 3's code preflight checks the bus (Agent 3 record §15).
   - **Tests:** 544 offline tests pass (558 before: the Agent 2, demo, site and buses-view "not found" tests went; 13 new Agent 3 preflight tests came in). Stand-in checklist **37/37**.
   - **Stand-in pipeline runs** (`--station-type dc_fast --ports 4 --kw-per-port 150 --standin`): bus 60 completed (good, limited, 4 steps); bus 26 stopped with `phase_mismatch` (exit 2); bus 999 stopped with `bus_not_found` (exit 2).
   - **Choices made in the build:** `bus` and `model_file` are stripped and must not be blank (blank bus → `invalid_input`, where Agent 2 used to give `site_not_resolved`); the "bounded LLM goes back to an earlier agent" test now uses Agent 5 → Agent 3; a run stopped in the preflight keeps `llm_model` set to the configured model (as existing preflight stops already did).
   - **Follow-up:** the UI (branch `origin/ui`) still sends `mode: "developer"`, which the form now rejects (every request fails with a 422). Fix: delete the `mode` line from `front_end/script.js` and from both payloads in `back_end/test_main.py`, and remove `"agent2", "agent2.testing"` from the UI's `pyproject.toml` package list. *(Done in the UI rework, 2026-11-22; UI record.)*
8. **Agent 3 prompt caching and cache-aware cost logging** (2026-11-23; built by Claude Code; Agent 3 record §16). 568 offline tests pass (553 before); stand-in checklist 37/37. **Live runs, Agent 3 v0.3.4 with caching** (`dc_fast` 4 × 150 kW; no reroutes; notice `not_reviewed`):

| Run | Feeder, bus | Result | Agent 3 (in / out, cost) | Agent 4 | Agent 5 | Total |
|---|---|---|---|---|---|---|
| `20261123T070802Z_f41498` | 123-bus, `60` | `completed`: good, limited (C-1) | 198,917 / 2,999, **$0.1202** | 6,028 / 416, $0.0162 | 12,968 / 1,933, $0.0453 | **$0.1817** |
| `20261123T071035Z_9a1a73` | 8500, `m1047325` | `completed`: **bad, high** (V-A1–V-A4); limiting factor `sx2748781a.1`, 0.9157734695299958 pu | 255,862 / 4,372, **$0.1639** | 48,926 / 1,616, $0.1140 | 57,558 / 2,567, $0.1408 | **$0.4187** |

   - **Agent 3 cost −70% on both feeders** (123-bus $0.4053 → $0.1202, Agent 3 alone, v0.3.0; 8500 $0.5536 → $0.1639). The 8500 run total fell from $0.8151 to $0.4187 (−49%). `input_tokens` is the total including cached tokens, so the token counts are similar to before; the cost is lower because most of them were billed at the cache rates.
   - **Results unchanged:** the 8500 run matches `_L100` (139 new undervoltages, 70 service and 69 primary; 188 worse; 21 lines newly over 100%, 61 worse; `line.ln6291242-1` 138.58% → 148.42%; 7 new primary overvoltages, 5 resolved; `vreg3_a` at maxtap). The 123-bus run matches the earlier ones (0.9706–1.0436 pu; placeholder thermal results as context).
   - **On the 8500, Agents 4 and 5 now cost more than Agent 3** ($0.25 of $0.42), because they receive the full violation lists (overview §7.3: counts plus worst-10 tables).
9. **Agent 6 (Reviewer) wired in** (2026-12-07, built by Claude Code from `claude/agent_contracts/agent6_reviewer.md`; git by Taha). Routes 2.4, limits 2.6, number check 2.7, clearing 2.8, final output 2.11 and 4.6, state 4.4. Agent 6's own build notes and its live rechecks: Agent 6 contract §16.
   - **Tests:** 835 offline tests pass (710 before; Agent 6's own and the review routes through the graph among the new ones). Stand-in checklist **75/75**. Stand-in pipeline runs complete (5 steps, `R-A6-APPROVED`), plain and with `--load-levels standard`.
   - **First full live run with Agent 6** (`dc_fast` 4 × 150 kW; no reroutes; no notices):

| Run | Feeder, bus | Result | Agent 3 (in / out, cost) | Agent 4 | Agent 5 | Agent 6 | Total |
|---|---|---|---|---|---|---|---|
| `20261207T130401Z_364161` | 123-bus, `60` | `completed`: good, limited (C-1). Agent 6 `edited` (`R-A6-EDITED`), 4 edits: a calculated "8 thermal violations", "thermal rows", a wrong "not caused by the site", a wrong confidence reason | 208,146 / 2,253, $0.1164 | 7,323 / 1,487, $0.0295 | 16,650 / 2,903, $0.0623 | 19,483 / 1,859, $0.0576 | **$0.2658** |

   - **Agent 6 adds about $0.06 per 123-bus run** (the run cost $0.18 without it on 2026-11-23, item 8) and about $0.14–0.16 on the 8500 (Agent 6 contract §16). About 60 s end to end.

## 7. Changes 2026-11-30 to 2026-12-06: business Level 2 and service transformers (approved by Taha)

Built on branch `business-l2-and-transformer`. Agent 3's side is in the Agent 3 record §17.

- **Station types:** `dc_fast`, `level2_commercial`. **`level2_home` removed** everywhere: an unknown type, so the form fails validation (`invalid_input`).
- **The three-phase intake check is removed** (2026-12-06): no station type can fail it. Removed with it: the stop reason `not_three_phase`, the rule `R-INTAKE-NOT-THREE-PHASE` and its user message.
- **The Level 2 power warning** (intake, code): `LEVEL2_MAX_KW_PER_PORT_208V = 16.64` kW (80 A Level 2 maximum, SAE J1772 per NREL, × 208 V three-phase business service, Con Edison and NREL). Above it, for `level2_commercial`, the notice `level2_power_above_208v` is added; **the run continues** with the kW entered. Text: "kW per port is above what Level 2 can deliver at 208 V (80 A x 208 V = 16.64 kW). The study used the kW entered."
- **Agent 3's request:** `ChargerSpec` carries `station_type`, `ports`, `kw_per_port` and `simultaneity` as well as `kw`. Agent 3 builds the connection plan from them in its code preflight.
- **Three new stops**, all found in Agent 3's preflight before any LLM call ($0), each routed to a stop:

| Stop reason | Rule | User message |
|---|---|---|
| `multiple_service_transformers` | `R-A3-MULTIPLE-TRANSFORMERS` | "{detail} The tool won't choose a building for you, so no study was run." (the detail lists the building buses to pick from) |
| `bus_level_not_supported` | `R-A3-BUS-LEVEL` | "The station can't be connected at bus '{bus}', so no study was run: {detail}. Choose a bus at a suitable voltage and try again." |
| `station_too_large` | `R-A3-STATION-TOO-LARGE` | "The station is too large to study as one site, so no study was run: {detail}. Sites this large are served by several transformers or at high voltage, which this tool doesn't model; you could study a smaller station." |

- **`FinalOutput.connection_summary`** (new): one line, built by code from Agent 3's connection plan.
- **Generated model files** (2026-12-06): load-level masters and Agent 3's station models go in a `_derived` folder next to each feeder's master (`derived_models.py`), created automatically and reached by a **relative** Redirect (e.g. `Redirect "../Master.dss"`). Checked: `FLOW_ALLOWED_ROOTS` is set and holds the folder, and the folder is writable. **`FLOW_DERIVED_MODELS_DIR` was removed.** Why: feeders with the same file name (`Master.dss`) shared one folder and overwrote each other's files; and absolute paths made the files machine-specific. No reason for the old "never next to the model" rule was recorded; the feeder's own files are still never changed.
- **Fixtures:** `ok_600` regenerated; `ok_3000` replaced by `ok_2400` (2,400 kW DC fast, 16 × 150 kW).
- **Tests (free, 2026-12-06):** 710 offline tests pass; the stand-in checklist 75/75; a full pipeline run and a three-level load-level run (Level 2) complete with the stand-ins.
