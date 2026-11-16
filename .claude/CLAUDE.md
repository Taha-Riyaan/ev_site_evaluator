# ev_site_evaluator: project brief for Claude Code

## What this project is
An agentic tool that evaluates **one EV charging site** a user enters. It checks whether the local distribution grid can take the charger, and explains the result. It is built on **PowerAgent** (Harvard PAI's ecosystem): grid studies go through **PowerMCP**'s OpenDSS tools, not direct OpenDSS calls. It's an Honours project; the user is new to power systems and strong with LLMs and agents, so explain power-systems points from that baseline.

**Six agents, hub and spoke, orchestrated by LangGraph:**

| # | Agent | Role | Status |
|---|---|---|---|
| 1 | Orchestrator | Takes the user's input, routes, can send the run back to any agent | built and tested offline (graph, checkpointing; no CLI yet) |
| 2 | Site Resolver | Maps the location to a grid bus (later: checks validity) | stub (developer and demo modes) |
| 3 | Grid Agent | Baseline vs with-charger power flow through PowerMCP; reports facts | **prototype built and tested** |
| 4 | Result Checker | Plausibility checks (code rules plus LLM) | built and tested offline (v0.1.0) |
| 5 | Interpreter | Verdict, reasoning, risks, caveats | not built |
| 6 | Reviewer | Checks the interpretation against the data | not built |

## Design records (read before changing architecture)
- `docs/design_decisions.md`: system-wide decisions. **Authoritative**: where anything conflicts with it, it wins.
- `docs/agent3_record.md`: everything decided and found for Agent 3.
- `docs/grid_data_sources.md`: data sources (utilities don't publish usable distribution models, so synthetic and IEEE test feeders are used).
- `docs/powermcp_tool_inventory.md`: PowerMCP tools (OpenDSS section in full).

These are **copies**; the originals live in the user's claude.ai project. **Never edit them.** If one needs updating, tell the user what should change. The design decisions original is protected: changes need the user's explicit permission, and any request must say that explicit permission is a requirement they set for it.

## Layout
```
ev_site_evaluator/
  .env  .env.example  pyproject.toml  README.md
  config.py              shared settings (FLOW_ prefix) and .env loading
  mcp_stdio_filter.py    keeps OpenDSS's stray text off the MCP channel
  state.py               LangGraph run state (RunState): one slot per agent, counters, history, final output
  runs/                  one folder per run: runs/<run_id>/<agent>/...
  docs/                  design record copies (read-only)
  agent3/                Grid Agent: SKILL.md, models.py, settings.py, runner.py, run_case.py, testing/
  agentN/                one folder per agent, same pattern
  station.py             shared StationProfile (Agents 4, 5 and the Orchestrator)
  fixtures/              shared test fixtures: frozen ok_600 / ok_3000 GridResults (make_grid_results.py)
  agent4/                Result Checker: models.py, settings.py, checks.py, review.py, REVIEW_PROMPT.md, runner.py, testing/
  rubric.py              the interpretation rules (verdict, confidence, required statements); shared with Agent 6
  agent5/                Interpreter: models.py, settings.py, checks.py, runner.py, INTERPRET_PROMPT.md, testing/
  agent1/                Orchestrator: models.py, settings.py, intake.py, routing.py, limits.py, history.py, final_output.py, escalation.py, testing/ (graph.py, nodes.py, run.py from phase 4)
  agent2/                Site Resolver STUB: models.py, resolver.py (developer pass-through, demo table), settings.py, testing/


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
- Charger: new 3-phase wye load, constant power (`model=1`), pf 1.0, kV read from the bus (`kv_base` is line-to-neutral, so a 3-phase load takes kv_base × √3).
- Regulators: Static (taps move). Solver: OpenDSS snapshot defaults.
- The IEEE 123-bus feeder is the main test feeder. Its line ratings are placeholders (400 A), so thermal results are flagged, not trusted.

## Rules for Claude Code in this project
1. **Don't run tests unless the user asks.** After a change, report what changed (a short diff summary) and **suggest** which free test would check it.
2. **Never run anything that calls a real LLM** (`--mode live`, or `run_case` without `--standin`) without the user's explicit OK. Each live run costs money (about $1.2–1.4 for an Agent 3 study).
3. **Ask before changing** any agent's `models.py` (the contracts between agents), any `SKILL.md`, any `agent4/REVIEW_PROMPT.md`, any `answer_key.json`, any `agent5/INTERPRET_PROMPT.m`, any `rubric.py`, or the docs copies, .
4. **Don't modify PowerMCP** or anything in its environment.
5. Keep changes to what was asked. If something else looks wrong, mention it rather than fixing it.
6. The user coordinates several agents. When a change is done, say what you changed and which files, so the next agent can pick up from there.

## Free test commands (run only when asked)
| Command | Checks |
|---|---|
| `python -m pytest agent3/testing/test_runner.py -q` | Agent 3 offline tests |
| `python -m agent3.testing.checklist --mode standin` | Agent 3 full checklist with the scripted stand-in (real PowerMCP, no LLM) |
| `python -m agent3.run_case --bus 60 --kw 600 --standin` | One Agent 3 run with the stand-in |
| `python -m pytest agent1/testing agent2/testing agent3/testing agent4/testing agent5/testing fixtures -q` | All offline tests |
| `python -m fixtures.make_grid_results` | Regenerate the shared GridResult fixtures (stand-in, real PowerMCP, no LLM) |
python -m agent1.run --demo demo_site_a --station-type dc_fast --ports 4 --kw-per-port 150



Live versions (cost money, need the user's OK): `python -m agent3.testing.checklist --mode live [--cases ...]`, `python -m agent3.run_case --bus 60 --kw 600`.
