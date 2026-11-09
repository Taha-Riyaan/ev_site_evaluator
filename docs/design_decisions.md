> **Copy for Claude Code.** Source of truth: the claude.ai project doc `claude/EV_Siting_Design_Decisions.md` (copied 2026-11-08). Do not edit this copy; ask the user to update the original, then refresh this file.

# EV Charging Siting Agent: System Design Decisions

2026-11-01 · Taha Riyaan (with John Lopes)

> **🔒 PROTECTED DOCUMENT: READ THIS BEFORE DOING ANYTHING WITH IT**
>
> - **No chat may edit, rewrite, append to, reformat or replace this document without explicit permission from Taha** given in that chat for that specific change.
> - It does not count as permission if a change seems helpful, a decision is made during a chat, another doc or chat suggests an update, or Taha approves related work.
> - **When asking for permission, the chat must say that explicit permission is a requirement Taha set for this document.** For example: *"This doc is protected: you've required explicit permission before any edit. May I update section X with Y?"*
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
| 2 | Site Resolver | Maps the input location to a grid bus. Will eventually also check that the location is valid |
| 3 | Grid Agent | Loads the model, solves the base case, adds the charger, solves again, returns the comparison |
| 4 | Result Checker | Checks the grid results for plausibility (code rules plus LLM) |
| 5 | Interpreter | Turns the checked results into a verdict, reasoning, risks and caveats |
| 6 | Reviewer | Checks the interpretation against the data and fixed rules |

- **Settled:** location validity is Agent 2's job. Agent 3 does not concern itself with it and assumes it receives a valid, resolved bus.
- **Agent 3 is designed and built** (prototype v0.1.0, 2026-11-02) as an **LLM-led agent**: it follows a written procedure (`SKILL.md`) using PowerMCP's tools and ends with a typed `submit_result`. The full record is in `claude/Agent3_Grid_Agent_Record.md`. *(Updated 2026-11-08 with Taha's permission.)*

## 3. Decisions made

### 3.1 Orchestration: LangGraph
- LangGraph runs the agents.
- The graph will not be built until it is needed. The models and agents can be built before it.

### 3.2 Messages: Pydantic
- Each agent's input and output is defined as a Pydantic model.
- Data passed between agents is JSON. Pydantic checks it whenever a message is created.
- Pydantic generates JSON Schema automatically, which can be used to make LLM agents return valid typed objects.

### 3.3 State: mixed style (stateful run, stateless agents)
- **One shared run state** (LangGraph's graph memory), divided into **typed slots, one per agent's output**, plus a `history` log.
- **Agents are stateless.** Each is a plain function with its own typed input and output (e.g. `resolve_site(SiteRequest) -> SiteResult`). Agents never see the run state, so each can be tested on its own.
- **A thin node wrapper** is the only code that touches the state. It reads just what its agent needs, builds the agent's input, calls the agent, and writes the output back to that agent's own slot.
- Routing reads the state to decide which agent runs next.
- **Consequence:** when the run is sent back to an earlier agent, every slot after it holds stale results. The policy for this is open (see §5).

### 3.4 Tools: PowerMCP and an agent are mandatory
- Grid access goes through PowerMCP (MCP), not by importing OpenDSS directly.
- The system must include at least one real agent. Exactly which agents use an LLM is still partly open (see §5).

### 3.5 LLMs: the system must work with any provider
- No agent may depend on one provider's SDK.
- Claude is used during testing.
- Likely approach: LangChain's generic chat-model interface, with `with_structured_output(...)` for Pydantic outputs.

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
- **Idea:** a `read_artifact(ref, filter)` tool so LLM agents can look further into a file (e.g. "rows where V < 0.95") without the full data entering the state.
- **MCP catch:** PowerMCP tools return their full data in the tool response. If an LLM calls them directly, the full tables enter its context no matter what the state policy says. Intended rule: large MCP outputs are written to disk before an LLM sees them, and the LLM gets a summary plus an `ArtifactRef`.

### 3.8 Routing: hybrid (tentative)
- Likely approach: a coded path for the normal flow, with the LLM consulted for cases the rules don't cover.
- Still to be investigated.

## 4. Data sources

### What was found
- **NYC is served by Con Edison.** Con Ed publishes **capacity data, not a network model**, through public ArcGIS services (anonymous, no key):
  - feeder summer load capacity and EV headroom per 3-phase feeder (about 83,000 segments)
  - capacity of 460 V transformers
  - network load capacity polygons (89 networks, with 8760-hour forecast load curves)
  - 33 kV feeders and PV hosting capacity layers
- Caveats on the Con Ed data:
  - it is indicative only and no substitute for an interconnection review
  - it contains no impedances and no topology
  - underground network feeder routes are not shown
  - about 87% of Con Ed load is on underground meshed low-voltage networks, not radial feeders
- **Other sources:** NY IEDR (iedr.nyserda.ny.gov) gathers hosting and EV load capacity from all NY utilities. The DOE's U.S. Atlas of Hosting Capacity Maps covers other states.
- **Transmission models** (NYISO / FERC 715) are restricted as critical energy infrastructure information (CEII), so access requires an NDA and an approved request.

### Main finding
**Cities and utilities do not share a distribution model file (topology, impedances, ratings) that could be loaded into OpenDSS.** What they publish is GIS and capacity data only.

### Direction
**A synthetic dataset or test feeder is likely the way forward** for the power-flow check. Candidates:
- **IEEE 342-node LV Network Test System:** urban meshed network, the closest structural match to Manhattan
- **NREL SMART-DS:** full-scale synthetic feeders built on real building footprints (Bay Area, Austin, Greensboro, Santa Fe; no NYC)
- **EPRI test circuits:** J1, K1, M1, Ckt5, Ckt7, Ckt24
- **IEEE 13 / 34 / 37 / 123 / 8500:** radial feeders. The 13-bus and 123-bus are already in use

The real Con Ed capacity data could still serve as a screening layer or cross-check. This is a possibility, not a decision.

## 5. Open questions (parked)

| Topic | Question |
|---|---|
| Agent 3 | ~~Pure Python or an AI agent?~~ **Resolved 2026-11-08: an LLM-led agent** (see §2 and `claude/Agent3_Grid_Agent_Record.md`). The layer that diverts MCP output to disk (§3.7) is therefore needed. It's planned as Agent 3's wrapper stage and not built yet. *(Updated with Taha's permission.)* |
| Routing | Details of the hybrid approach: which paths are coded and when the LLM is consulted |
| LLM per agent | Same model for every agent, or different models by task? |
| Failure handling | How agents report failure (a status field or exceptions); how many reroutes are allowed before the run stops |
| Reroute invalidation | Clear every later slot when the run is sent back, or keep the ones still valid? |
| Configuration | The mechanism (e.g. `pydantic-settings` plus `.env`). The requirement itself (no hard-coded paths) is decided |
| Shared rules and units | One rules module shared by Agents 4 and 6; a units convention (kW or MW, per-unit voltage) |
| Logging and tracing | LangGraph checkpointing (e.g. SQLite) for replaying runs; LangSmith optional |
| Human checkpoints | Whether the user approves anything partway through a run |
| Evaluation | Test cases with expected verdicts, deliberately bad inputs, possibly PowerAgentBench |
| Objective function | The supervisor's objective was for ranking. Is it still needed now that the goal is evaluating one site? |
| Data source | Which synthetic or test feeder to use, and whether the Con Ed data plays a role |

## 6. Other relevant points

### PowerMCP OpenDSS
- The feasibility check can be built entirely from existing tools: `compile_opendss_file` → `solve_snapshot` → `add_element` (new charger load) → `solve_snapshot` → `get_violation_voltage_*_records` and `get_violation_currents_elements_records`.
- **Gotchas:**
  - `compile_opendss_file` skips a file that is already loaded unless `force_recompile=true`.
  - The violation tools default to **0.95 / 1.05** pu in the current source (`_DEFAULT_VIOLATION_V_MAX_PU = 1.05`, commit `20a9178`, 2026-10-30). Their docstrings still say 1.04, which earlier docs repeated. Pass the limits explicitly anyway, so the band is set by configuration rather than by the tool. *(Corrected 2026-11-02 with Taha's permission.)*
  - `solve_snapshot` lets regulators move their taps by default (Static control).
  - File access is limited by `POWERIO_MCP_ALLOWED_ROOTS`, which matters for portability (§3.6).
  - A server instance holds **one circuit in memory at a time**.
- The PowerSkills `opendss` skill lists **tool names that no longer exist** (`compile_and_solve`, `set_load_multiplier`, ...). Use the real names from the PowerMCP source.

### Test feeders
- **IEEE 13-bus:** no real line ratings (every line defaults to 400 A), so its thermal results are meaningless.
- **IEEE 123-bus:** available and already run once.

### Precedent
- **PowerWF "Grid Impact Evaluation":** a working LangGraph app for a large new load at a candidate bus (baseline → add load → re-solve → contingency → LLM summary). Useful as a template for the graph's shape and tool calling, not to reuse directly.

### Other project docs that are now out of date
- The week-by-week schedule and the Sep 27 context handoff PDF still describe ranked candidate sites as the end goal. §1 replaces that.
