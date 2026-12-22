# EV Charging Siting Agent: System Design Decisions

2026-11-01 · Taha Riyaan (with John Lopes) · last edited 2026-12-16 with Taha's permission

> **🔒 PROTECTED DOCUMENT: READ THIS BEFORE DOING ANYTHING WITH IT**
>
> - **No chat may edit, rewrite, append to, reformat or replace this document without explicit permission from Taha** given in that chat for that specific change.
> - It does not count as permission if a change seems helpful, a decision is made during a chat, another doc or chat suggests an update, or Taha approves related work.
> - **When asking for permission, the chat must say that explicit permission is a requirement Taha set for this document.** For example: *"This doc is protected: you've required explicit permission before any edit. May I update section X with Y?"*
> - **⚠ An edit request for this document is not a routine question.** The chat must ask in its own clearly marked block, separate from other content, starting with **"🔒 PROTECTED DOC: permission needed"**, then: *"This doc is protected: you've required explicit permission before any edit. May I update [sections] with [exact changes]?"* It must list exactly what will change, and wait for an explicit yes before editing.
> - Reading and citing this document is always allowed. It is the **authoritative source** for system-wide design decisions. Where any other project doc conflicts with it, this document wins.

Living record of system-wide design decisions.

---

## 1. Project goal (changed)

- **Previous goal:** produce ranked candidate sites.
- **Current goal:** a tool for a user to put in a site, which is then evaluated.
- **Effect on the architecture:** one site per run. No fan-out over many candidates and no ranking step in the graph.

## 2. Agent structure

Hub and spoke. Agent 1 routes everything. The other agents never talk to each other directly.

| # | Agent | Role |
|---|---|---|
| 1 | Orchestrator | Takes the user's input, makes sure the required data is present, handles the charger profile, decides what runs next, and can send the run back to any agent |
| 2 | Site Resolver | **Removed 2026-11-22.** The user gives the bus; Agent 3's code preflight checks it exists and is three-phase *(updated 2026-11-22 with Taha's permission)* |
| 3 | Grid Agent | Loads the model, solves the base case, solves again with the station (a code-written station model, §3.10), returns the comparison *(updated 2026-12-06 with Taha's permission)* |
| 4 | Result Checker | Checks the grid results for plausibility (code rules plus LLM) |
| 5 | Interpreter | Turns the checked results into a verdict, reasoning, risks and caveats |
| 6 | Reviewer | Checks that Agent 5's response is clear to the reader and matches the data. Approves by default; edits wording, never the verdict, confidence, limiting factor or values; on a major issue, sends the run back to Agent 5 once (§3.11) *(built 2026-12-07, with Taha's permission)* |

- **Settled:** there is no Agent 2. Agent 3's code preflight checks the bus before any LLM call. *(Updated 2026-11-22 with Taha's permission; was "location validity is Agent 2's job". Agent 2's last version is at git tag `agent2-stub-v0.1`; `claude/Agent2_Removal_Plan.md`.)*
- **Agent 3 is built and live-tested** (v0.3.0, 2026-11-16, with the tool-result wrapper; v0.2.0 on 2026-11-08) as an **LLM-led agent**: it follows a written procedure (`SKILL.md`) using PowerMCP's tools and ends with a typed `submit_result`; code fills the result's numbers from the saved tool results and computes the comparison. The full record is in `agent3_record.md`. *(Updated 2026-11-16 with Taha's permission; path updated 2026-12-06 with Taha's permission.)*
- **Entry points:** the CLI and a web form with an HTTP API (`back_end/`, `front_end/`). The user gives a bus and optionally a feeder file. The API returns `FinalOutput` unchanged inside a wrapper with history and cost; it offers test mode with stand-ins, shows no cost estimates, and has no job queue or resume for now. Details: `ui_record.md`. *(Added 2026-11-22 with Taha's permission; path updated 2026-12-06 with Taha's permission.)*

## 3. Decisions made

### 3.1 Orchestration: LangGraph
- LangGraph runs the agents.
- **Built** (2026-11-09): the Orchestrator's graph (`agent1/graph.py`) with SQLite checkpointing. See `agent1_orchestrator.md`. *(Updated 2026-11-15 with Taha's permission; path updated 2026-12-06 with Taha's permission.)*

### 3.2 Messages: Pydantic
- Each agent's input and output is defined as a Pydantic model.
- Data passed between agents is JSON. Pydantic checks it whenever a message is created.
- Pydantic generates JSON Schema automatically, which can be used to make LLM agents return valid typed objects.

### 3.3 State: mixed style (stateful run, stateless agents)
- **One shared run state** (LangGraph's graph memory), divided into **typed slots, one per agent's output**, plus a `history` log.
- **Agents are stateless.** Each is a plain function with its own typed input and output (e.g. `run_grid_agent(GridRequest) -> GridResult`). Agents never see the run state, so each can be tested on its own. *(Example updated 2026-11-22 with Taha's permission.)*
- **A thin node wrapper** is the only code that touches the state. It reads just what its agent needs, builds the agent's input, calls the agent, and writes the output back to that agent's own slot.
- Routing reads the state to decide which agent runs next.
- **Consequence:** when the run is sent back to an earlier agent, every slot after it holds stale results. **Resolved:** every later slot is cleared, and the full history stays on disk in `attempt_N/` folders (§5; Orchestrator contract §2.8). *(Updated 2026-11-15 with Taha's permission.)*

### 3.4 Tools: PowerMCP and an agent are mandatory
- Grid access goes through PowerMCP (MCP), not by importing OpenDSS directly.
- The system must include at least one real agent. **Current split:** Agent 3 is LLM-led; Agents 4 and 5 are code checks plus an LLM; the Orchestrator uses a coded routing table with a bounded LLM fallback; the Reviewer is an LLM whose edits are checked in code. *(Updated 2026-11-15 with Taha's permission; Agent 2 dropped 2026-11-22 with Taha's permission; Reviewer updated 2026-12-07 with Taha's permission.)*

### 3.5 LLMs: the system must work with any provider
- No agent may depend on one provider's SDK.
- Claude is used during testing.
- **Decided and built:** LangChain's `init_chat_model`. Agents 4 and 5 and the Orchestrator's fallback use `with_structured_output(..., method="json_schema", include_raw=True)`; Agent 3 ends with a typed `submit_result` tool call. One system-wide model (`FLOW_LLM_MODEL`) with optional per-agent overrides (`AGENTn_LLM_MODEL`). *(Updated 2026-11-15 with Taha's permission.)*

### 3.6 Environment and portability
- The main development machine is Taha's Windows system.
- **No hard-coded paths.** Model files, allowed folders and output folders come from configuration, so the system adapts to different machines. It must not be tied to `C:\Users\Taha Riyaan\Documents\OpenDSS`.

### 3.7 Large data: option C (summary in the state, full data on disk)
The general direction is adopted. The exact shape may change.
- Each slot holds a **summary** (what downstream decisions need) plus **references** to the full data on disk:
  ```python
  class ArtifactRef(BaseModel):
      path: str          # relative to the run folder
      kind: Literal["table", "figure", "json", "model"]
      description: str
      rows: int | None = None
  ```
- **One folder per run** (`runs/<run_id>/`) under a root set in configuration. Paths are stored relative to that folder, so runs can be moved between machines.
- **Files are never overwritten.** An agent that runs again after a reroute writes to a new subfolder (`attempt_2/`), so the evidence from every attempt survives.
- **Formats:** CSV for tables, JSON for structured data, HTML for Plotly figures. Parquet only if size becomes a problem.
- The agent that produces the data writes its summary.
- **Idea:** a `read_artifact(ref, filter)` tool so LLM agents can look further into a file (e.g. "rows where V < 0.95") without the full data entering the state. *(Built for Agent 3 in v0.3.0, 2026-11-16.)*
- **MCP catch:** PowerMCP tools return their full data in the tool response. If an LLM calls them directly, the full tables enter its context no matter what the state policy says. Intended rule: large MCP outputs are written to disk before an LLM sees them, and the LLM gets a summary plus an `ArtifactRef`. *(Done for Agent 3 in v0.3.0, 2026-11-16.)*
- **Built for Agent 3** (v0.3.0, 2026-11-16): every PowerMCP result is saved in full under `runs/<run_id>/agent3/artifacts/`; results over 8,000 characters reach the LLM as a short view plus an artifact ID; `read_artifact` exists. Details: Agent 3 record. *(Added 2026-11-16 with Taha's permission.)*

### 3.8 Routing: hybrid (decided)
- **A coded routing table** (22 rules at first; more since, e.g. Agent 6's) for every known outcome, with **a bounded LLM** consulted only when no rule matches; it picks from a fixed list (rerun, go back, stop). Details: Orchestrator contract §2.4–2.7. *(Updated 2026-11-15 with Taha's permission; rule count updated 2026-12-07 with Taha's permission.)*

### 3.9 Study setup for large feeders (decided 2026-11-16)
- **Voltage levels,** from ANSI C84.1's system-voltage classes: **service** (≤ 1 kV line-to-line) and **primary** (> 1 kV and < 100 kV) are both checked against the ANSI C84.1 Range A limits (0.95–1.05 pu), applied at every node as in the Sandia hosting-capacity study (SAND2013-7058C); **≥ 100 kV is not assessed**. Violations carry their level, and counts are reported per level.
- **The station's loads use `status=fixed`,** so load scaling doesn't scale them. *(Updated 2026-12-06 with Taha's permission.)*
- **Optional load levels** (`--load-levels standard`): the case is run as modelled, at 0.7 and at 0.4, each as its own child run; the results are combined. Agent 5's limitation statement names the load level.
- **Control-iteration limit 100** (a placeholder; precedent: the IEEE 9500 master's `maxcontroliter=100`).
- **Thermal:** from the loading table, every phase on every terminal, strictly over 100% of the normal rating. The neutral is not assessed.
- Details: Agent 3 record §14. *(Added 2026-11-16 with Taha's permission.)*

### 3.10 Business Level 2 and service transformers (decided 2026-12-06)
- **Station types:** `dc_fast` and `level2_commercial`. `level2_home` was removed (a homeowner installs it; there's no siting decision). The Orchestrator's three-phase intake check (`not_three_phase`) was removed with it: no remaining type could fail it.
- **Every station connects to a low-voltage building bus:**
  - through a **new transformer**: pad-mount from the feeder to 208 V (Level 2) or 480 V (DC fast), or dry-type 480 → 208 V for Level 2 on a 480 V bus;
  - through an **existing** 208Y/120 transformer on the chosen bus;
  - or **directly**, at a three-wire bus up to 240 V.

  New transformers are the smallest standard size ≥ the full station load (Con Edison EO-6229 §4.8.6.1; US DOE 10 CFR 431.196), with 5.75% impedance (EO-5015 Appendix D).
- **Loads:** DC fast is one three-phase load. Business Level 2 is one single-phase load per wire pair, with ports rotating A-B, B-C, C-A (utilities require load to be balanced across phases). Simultaneity is applied per port.
- **Code plans the connection and makes every stop,** in Agent 3's preflight, before any LLM call:
  - `bus_level_not_supported`: bus above 27 kV (the highest primary rating of Con Edison's pad-mounted transformers, EO-6229 §3.2), DC fast on a low-voltage bus, or a Level 2 step-down above 600 V; *(limit changed from 33 kV 2026-12-21 with Taha's permission)*
  - `multiple_service_transformers`: several suitable transformers (the user is asked to pick the building bus);
  - `station_too_large`: above the largest listed size (this tool's modelling limit, not a utility maximum). *(Updated 2026-12-21 with Taha's permission.)*
- **Two-file study:** the baseline solves the feeder's own model; the with-station run compiles a code-written station model (relative Redirect, the baseline's settled control states (regulator taps, capacitor states), the station's elements, `MakeBusList`, `SetkVBase`). The LLM no longer adds elements. Reason: PowerMCP can't set a new bus's voltage base, so a bus added with `add_element` reports volts as if they were per unit. **Since v0.4.1 (Option B, decided 2026-12-14):** code writes the station model after the baseline solve, so the with-station solve starts from where the baseline settled, as on a running grid. On the 8500, violation counts can change by one or two regulator tap steps, so the verdict is what to trust, not the exact count. Details: `agent3_record.md` §18. *(Updated 2026-12-16 with Taha's permission.)*
- **Generated model files** (station models, load-level masters) go in a `_derived` folder next to each feeder's master, reached by relative Redirects. `FLOW_DERIVED_MODELS_DIR` was removed. The feeder's own files are never changed.
- **Level 2 power warning:** above 16.64 kW per port (80 A × 208 V), the run continues with a notice.
- Details and sources: `agent3_record.md` §17; Orchestrator contract §7. *(Added 2026-12-06 with Taha's permission.)*

### 3.11 The Reviewer and the delivered response (decided 2026-12-07)
- **The normal path ends with Agent 6:** intake → Agent 3 → Agent 4 → Agent 5 → Agent 6 → the final output.
- **Agent 6's outcomes:** approve (the default), edit, or major issue. A major issue sends the run back to Agent 5 once, with the reason as guidance; after that, the response is delivered with a notice rather than rerun again.
- **Notices:** `not_reviewed` is replaced by `review_flagged_issue` and `review_unavailable`.
- **Numbers in the delivered response's sentences are rounded by code** when the final output is built, not by an LLM: pu to 4 decimal places; %, kW and kvar to 1. Only data values are rounded; numbers from code's statement templates (e.g. 5.75%) are kept, and the exact values stay in the data fields.
- Details: `agent6_reviewer.md`; Orchestrator contract §2.4, §2.11, §4.6. *(Added 2026-12-07 with Taha's permission.)*

## 4. Data sources (summary of research)

*(Shortened 2026-11-15 with Taha's permission; the full detail moved to the reference doc below.)*
- **The original brief started from New York City.** Research on 2026-11-01 found that utilities, including Con Edison, publish capacity and GIS data but **no distribution model that can be solved in OpenDSS** (topology, impedances, ratings). Transmission models are restricted as CEII.
- **So the power-flow check uses test or synthetic feeders.** The IEEE 123-bus is the working feeder. The IEEE 8500-node is the final case (chosen 2026-11-22); NREL SMART-DS is benched. *(Added 2026-11-22 with Taha's permission.)*
- **Full research record** (Con Ed services and fields, other capacity sources, candidate synthetic and test feeders, and how the Con Ed data could still serve as a screening layer): `claude/REFERENCE — Grid data sources research (NYC, synthetic).md`.

## 5. Open questions (parked)

| Topic | Question / status (updated 2026-11-15 with Taha's permission) |
|---|---|
| Agent 3 | ~~Pure Python or an AI agent?~~ **Resolved 2026-11-08: an LLM-led agent** (see §2 and `agent3_record.md`). The layer that diverts MCP output to disk (§3.7) is therefore needed. Built as Agent 3's wrapper (v0.3.0, 2026-11-16). *(Updated 2026-11-16 with Taha's permission; path updated 2026-12-06 with Taha's permission.)* |
| Routing | **Resolved:** coded table plus a bounded LLM (§3.8; Orchestrator contract §2.4–2.7) |
| LLM per agent | **Resolved:** one system-wide model with optional per-agent overrides (§3.5) |
| Failure handling | **Resolved:** each agent returns a status field with a reason; limits of 1 Agent 3 rerun, 2 Agent 5 reruns, 3 reroutes in total, plus at most one review-driven Agent 5 rerun, counted in those limits (Orchestrator contract §2.4–2.6) *(review rerun added 2026-12-07 with Taha's permission)* |
| Reroute invalidation | **Resolved:** every later slot is cleared; the full history stays on disk in `attempt_N/` folders (Orchestrator contract §2.8) |
| Configuration | **Resolved:** settings read from `.env`, with `FLOW_` (shared) and `AGENTn_` (per agent) prefixes; see `.env.example` in the repo |
| Shared rules and units | **Resolved:** the rules module is `rubric.py`, used by Agent 5 and shared with the Reviewer (Agent 5 contract §3) *(updated 2026-12-07 with Taha's permission)*. Units: kW, per-unit voltage, % loading |
| Logging and tracing | **Resolved:** SQLite checkpointing, a per-step history log, and a transcript per agent (Orchestrator contract §2.9, §4.5) |
| Human checkpoints | **Resolved:** one checkpoint (confirm parsed input) once a free-text front end exists; a setting, off by default (Orchestrator contract §2.10). The front end that exists is a structured form; free text is benched. *(Added 2026-11-22 with Taha's permission.)* |
| Evaluation | **Partly resolved:** offline tests, Agent 3's checklist against an independently generated answer key (37/37 live, 2026-11-15), and live 600 kW / 3 MW cases matching the expected verdicts in the contracts. On the IEEE 8500-node (2026-11-16), independent reference code matched every number the wrapper extracted, and live Agent 3 and full-pipeline runs completed. Case studies on other test systems are still to do. *(Added 2026-11-16 with Taha's permission.)* |
| Objective function | Open. The supervisor's objective was for ranking; it may not be needed for evaluating one site (not confirmed) |
| Data source | **Resolved 2026-11-22: the IEEE 8500-node is the final case and the thermal case.** It has real line ratings (156–580 A) and runs end to end (2026-11-16). Research: §4 and the reference doc. *(Updated 2026-11-22 with Taha's permission.)* |

## 6. Other relevant points

### PowerMCP OpenDSS
- The feasibility check can be built entirely from existing tools: `compile_opendss_file` → `solve_snapshot` → compile a code-written station model (§3.10) → `solve_snapshot` → `get_violation_voltage_*_records` and `get_current_loading_percent_records`. *(Updated 2026-11-16 with Taha's permission; station step updated 2026-12-06 with Taha's permission.)*
- **Gotchas:**
  - `compile_opendss_file` skips a file that is already loaded unless `force_recompile=true`.
  - The violation tools default to **0.95 / 1.05** pu in the current source (`_DEFAULT_VIOLATION_V_MAX_PU = 1.05`, commit `20a9178`, 2026-10-30). Their docstrings still say 1.04, which earlier docs repeated. Pass the limits explicitly anyway, so the band is set by configuration rather than by the tool. *(Corrected 2026-11-02 with Taha's permission.)*
  - `solve_snapshot` lets regulators move their taps by default (Static control).
  - File access is limited by `POWERIO_MCP_ALLOWED_ROOTS`, which matters for portability (§3.6).
  - A server instance holds **one circuit in memory at a time**.
  - The current-violation tool returns % loading and checks only Terminal1 on transformers, so a secondary-only overload is missed. Agent 3 takes thermal violations from the loading table, which rates each winding separately (py-dss-toolkit 0.20.0). *(Added 2026-11-16 with Taha's permission.)*
  - When controls don't settle within the iteration limit, OpenDSS error 485 opens a modal pop-up in PowerMCP's engine that stalls the run. Agent 3 sets the limit explicitly (§3.9). *(Added 2026-11-16 with Taha's permission.)*
- The PowerSkills `opendss` skill lists **tool names that no longer exist** (`compile_and_solve`, `set_load_multiplier`, ...). Use the real names from the PowerMCP source.

### Test feeders
- **IEEE 13-bus:** no real line ratings (every line defaults to 400 A), so its thermal results are meaningless.
- **IEEE 123-bus:** the working feeder for the pipeline. Its line ratings are also OpenDSS defaults (400 A), so its thermal results are placeholders too. *(Updated 2026-11-15 with Taha's permission.)*
- **IEEE 8500-node:** real line ratings and 120 V secondaries; tested end to end 2026-11-16. Its base case is a heavy peak (193 voltage and 61 thermal violations before any charger). Final case and thermal case (2026-11-22). *(Added 2026-11-16 with Taha's permission; updated 2026-11-22 with Taha's permission.)*
- **IEEE 9500-node:** parked; its storage elements make the solve diverge in PowerMCP's OpenDSS. *(Added 2026-11-16 with Taha's permission.)*

### Precedent
- **PowerWF "Grid Impact Evaluation":** a working LangGraph app for a large new load at a candidate bus (baseline → add load → re-solve → contingency → LLM summary). Useful as a template for the graph's shape and tool calling, not to reuse directly.

### Project docs
- Older docs were archived, turned into reference docs, or removed in the 2026-11-15 cleanup. The current doc map is in `claude/Project_Overview_and_Status.md`. *(Updated 2026-11-15 with Taha's permission.)*