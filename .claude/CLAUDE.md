# ev_site_evaluator: project brief for Claude Code

## What this project is
An agentic tool that evaluates **one EV charging site** a user enters. It checks whether the local distribution grid can take the charger, and explains the result. It is built on **PowerAgent** (Harvard PAI's ecosystem): grid studies go through **PowerMCP**'s OpenDSS tools, not direct OpenDSS calls. It's an Honours project; the user is new to power systems and strong with LLMs and agents, so explain power-systems points from that baseline.

**Six agents, hub and spoke, orchestrated by LangGraph:**

| # | Agent | Role | Status |
|---|---|---|---|
| 1 | Orchestrator | Takes the user's input, routes, can send the run back to any agent | built and tested (graph, checkpointing, CLI `python -m agent1.run`, web UI, recheck `python -m agent1.recheck`) |
| 2 | Site Resolver | Removed (2026-11-22): the form gives the bus; Agent 3's code preflight checks it | removed (tag agent2-stub-v0.1) |
| 3 | Grid Agent | Baseline vs with-station power flow through PowerMCP; reports facts | **prototype built and tested (v0.4.1: station through a transformer; business Level 2 on wire pairs; with-station solve from the baseline's settled controls)** |
| 4 | Result Checker | Plausibility checks (code rules plus LLM) | built and tested offline (v0.2.0) |
| 5 | Interpreter | Verdict, reasoning, risks, caveats | built and tested (v0.2.0: OVERALL and RELATIVE sections) |
| 6 | Reviewer | Checks the interpretation against the data; approves, edits named fields, or reports a major issue | built and tested (v0.1.0); the final output's numbers in sentences are rounded by code (`agent1/rounding.py`) |

## Design records (read before changing architecture)
- `docs/design_decisions.md`: system-wide decisions. **Authoritative**: where anything conflicts with it, it wins.
- `docs/agent_contracts/`: the contracts between agents (Orchestrator, Grid Agent, Result Checker, Interpreter, Reviewer).
- `docs/agent3_record.md`: everything decided and found for Agent 3 (its contract, `agent_contracts/agent3_grid_agent.md`, is the current summary).
- `docs/ui_record.md`: the web UI and HTTP API.
- `docs/grid_data_sources.md`: data sources (utilities don't publish usable distribution models, so synthetic and IEEE test feeders are used).
- `docs/powermcp_tool_inventory.md`: PowerMCP tools (OpenDSS section in full).

These are **copies**; the originals live in the user's claude.ai project. **Never edit them.** If one needs updating, tell the user what should change. The design decisions original is protected: changes need the user's explicit permission, and any request must say that explicit permission is a requirement they set for it.

## Layout
```
ev_site_evaluator/
  .env  .env.example  pyproject.toml  README.md
  config.py              shared settings (FLOW_ prefix) and .env loading
  derived_models.py      where generated model files go: <feeder folder>/_derived/, relative Redirects
  mcp_stdio_filter.py    keeps OpenDSS's stray text off the MCP channel
  state.py               LangGraph run state (RunState): one slot per agent, counters, history, final output
  runs/                  one folder per run: runs/<run_id>/<agent>/...
  docs/                  design record copies (read-only); agent_contracts/ holds the contracts between agents
  agent3/                Grid Agent: SKILL.md, models.py, settings.py, runner.py, connection.py (connection plan, transformer sizing, station model), run_case.py, testing/
  agentN/                one folder per agent, same pattern
  station.py             shared StationProfile (Agents 4, 5, 6 and the Orchestrator)
  fixtures/              shared test fixtures: frozen ok_600 / ok_2400 GridResults (make_grid_results.py)
  agent4/                Result Checker: models.py, settings.py, checks.py, review.py, REVIEW_PROMPT.md, runner.py, testing/
  rubric.py              the interpretation rules (verdict, confidence, required statements); shared with Agent 6
  agent5/                Interpreter: models.py, settings.py, checks.py, runner.py, INTERPRET_PROMPT.md, testing/
  agent6/                Reviewer: models.py, settings.py, checks.py (edit checks, applying edits), runner.py, REVIEW_PROMPT.md, testing/ (stand-in, planted.py)
  agent1/                Orchestrator: models.py, settings.py, intake.py, routing.py, limits.py, history.py, final_output.py, escalation.py, rounding.py (code rounding of the final answer's numbers), agents.py, graph.py, nodes.py, run.py, recheck.py (Agents 4-6 on a saved GridResult), testing/
  back_end/              HTTP API (FastAPI): main.py (POST /api/evaluations, serves the form), test_main.py
  front_end/             The web form: index.html, script.js, styles.css


```
Run everything **from the project root** as modules (`python -m agent3.run_case ...`). There is no `__init__.py` in the root; each agent folder is a package.

## Architecture rules (all agents)
- **Stateless agents:** each agent is a plain (async) function with a typed Pydantic input and output, defined in its `models.py`. A thin LangGraph node wrapper is the only code that touches the shared run state.
- **Any LLM provider:** call LLMs through LangChain `init_chat_model` with the model string from settings. No provider-specific SDKs. Claude is used for testing.
- **PowerMCP via `langchain-mcp-adapters`,** with **one stateful session per run** (`async with client.session(...)` plus `load_mcp_tools(session)`). The client is stateless by default and would lose the loaded circuit between calls.
- **Large data:** full tables go to `runs/`; the state holds summaries plus references.
- **Settings:** shared ones in `config.py` (`FLOW_` prefix); agent-specific ones in `agentN/settings.py` (`AGENTN_` prefix). Nothing machine-specific in code.
- **Agent procedures** (`agentN/SKILL.md`) are prompts for that agent's LLM, sent through the API. They are **not** Claude Code skills; never move them into `.claude/skills/`.
- The Orchestrator owns the run ID and passes run_id and an attempt (or Agent 3's run_dir) to every agent: runs/<run_id>/agentN/, then agentN/attempt_N/

## Environment (Windows)
- **Two Python environments:** the project's (`.venv`, installed from `pyproject.toml` with `pip install -e ".[dev]"`) and a separate PowerMCP one (`powermcp[opendss]`). They can't be merged: PowerMCP needs `mcp>=2`, while `langchain-mcp-adapters` needs `mcp<2`. The project launches the PowerMCP server with that environment's executable, set in `.env`.
- Use `python` with the project's `.venv` active.
- **Never read or print `.env`.** It holds the API key. `.env.example` lists the settings.

## Grid modelling conventions (current)
- Voltage limits 0.95–1.05 pu line-to-neutral (ANSI C84.1 Range A); thermal limit 100% of the normal rating. Always pass limits to PowerMCP explicitly.
- Station types: `dc_fast`, `level2_commercial` (both three-phase sites).
- Station: connects through a transformer (new: pad-mount feeder→208 V or 480 V, or dry-type 480→208 V; or an existing 208Y/120 one; or directly at a three-wire ≤240 V bus). Sizes EO-6229 §4.8.6.1 / DOE 431.196; 5.75% XHL; OpenDSS default resistance and connection. DC fast: one three-phase load at 0.48 kV. Business Level 2: one single-phase load per wire pair (A-B, B-C, C-A rotating) at 0.208 kV. Loads model=1, pf 1.0, status=fixed.
- Two-file study: baseline on the model file; with-station run on a derived station model (relative Redirect + baseline control states + elements + MakeBusList + SetkVBase) in `<feeder folder>/_derived/`, written by `prepare_station_model` after the baseline solve. Load-level masters go there too. The feeder's own files are never changed.
- Regulators: Static (taps move). Solver: OpenDSS snapshot defaults.
- The IEEE 123-bus feeder is the main test feeder. Its line ratings are placeholders (400 A), so thermal results are flagged, not trusted.

## Rules for Claude Code in this project
1. **Don't run tests unless the user asks.** After a change, report what changed (a short diff summary) and **suggest** which free test would check it.
2. **Never run anything that calls a real LLM** (`--mode live`, `run_case` without `--standin`, `agent1.run` or `agent1.recheck` without `--standin`) without the user's explicit OK. Each live run costs money (about $1.2–1.4 for an Agent 3 study).
3. **Ask before changing** any agent's `models.py` (the contracts between agents), any `SKILL.md`, any `agent4/REVIEW_PROMPT.md`, any `agent6/REVIEW_PROMPT.md`, any `answer_key.json`, any `agent5/INTERPRET_PROMPT.md`, any `rubric.py`, or the docs copies.
4. **Don't modify PowerMCP** or anything in its environment.
5. Keep changes to what was asked. If something else looks wrong, mention it rather than fixing it.
6. The user coordinates several agents. When a change is done, say what you changed and which files, so the next agent can pick up from there.
7. **Docs follow every change.** Once everything is changed, prompt the user to update the docs in the claude.ai project, with a ready-to-paste message listing the exact changes. Once the user confirms the project docs are updated, update the `docs/` copies in Claude Code to match (the one exception to "never edit them"). Also update them when the user gives a prompt or instruction that clearly asks for a docs update. Without one of these, don't edit the copies.
8. **Clarify assumptions; don't proceed on them.** If a request is ambiguous, or you would have to assume something to continue, stop and ask the user first. Proceeding on an assumption and reporting it afterwards is the rare exception, not the default: use it only when asking is impractical. When you do, list every assumption in your report.
9. **Don't break conventions needlessly.** Follow the existing patterns (doc formats such as the contract field tables, naming, file layout, how similar things are already done). If a change needs to break a convention, say so and ask before doing it.

## Free test commands (run only when asked)
| Command | Checks |
|---|---|
| `python -m pytest agent3/testing/test_runner.py -q` | Agent 3 offline tests |
| `python -m pytest agent3/testing/test_connection.py -q` | The connection rule, sizing, wire pairs, station model (offline) |
| `python -m pytest agent3/testing/test_null_station.py -q -s` | Null-station test: the state lines reproduce the baseline, both feeders (real PowerMCP, no LLM; the 8500 cases need AGENT3_TEST_FEEDER_8500) |
| `python -m agent3.testing.checklist --mode standin` | Agent 3 full checklist with the scripted stand-in (real PowerMCP, no LLM) |
| `python -m agent3.run_case --bus 60 --kw 600 --standin` | One Agent 3 run with the stand-in (DC fast, one 600 kW port) |
| `python -m agent3.run_case --bus 60 --station-type level2_commercial --ports 5 --kw-per-port 7 --standin` | One business Level 2 run with the stand-in |
| `python -m pytest -q` | All offline tests, including the web API's |
| `python -m pytest agent6/testing -q` | Agent 6 offline tests (planted problems, edit checks) |
| `python -m fixtures.make_grid_results` | Regenerate the shared GridResult fixtures (stand-in, real PowerMCP, no LLM) |
| `python -m uvicorn back_end.main:app` then tick Test mode | The web form with the stand-ins (free) |
| `python -m agent1.run --bus 60 --station-type dc_fast --ports 4 --kw-per-port 150 --standin` | One full pipeline run with the stand-ins (Agents 3-6) |
| `python -m agent1.recheck --grid-file fixtures/grid_results/ok_600 --station-type dc_fast --ports 4 --kw-per-port 150 --standin` | Agents 4-6 on a saved GridResult with the stand-ins |

Live versions (cost money, need the user's OK):
- `python -m agent3.testing.checklist --mode live [--cases ...]`, `python -m agent3.run_case --bus 60 --kw 600`.
- `python -m agent1.run --bus 60 --station-type dc_fast --ports 4 --kw-per-port 150`: a full run, about $0.27.
- `python -m agent1.recheck --grid-file fixtures/grid_results/ok_2400 --station-type dc_fast --ports 16 --kw-per-port 150`: Agents 4-6 only, about $0.14 on the 123-bus.
- `python -m agent1.recheck 20261123T071035Z_9a1a73`: Agents 4-6 only, about $0.43 on the 8500.