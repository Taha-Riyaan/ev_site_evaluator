# EV site evaluator

An agentic tool that evaluates one EV charging site: it checks whether the local distribution grid can take the charger and explains the result. Built on PowerAgent; grid studies go through PowerMCP's OpenDSS tools. Six agents, orchestrated by LangGraph (see `.claude/CLAUDE.md` and `docs/design_decisions.md`).

**Built so far: Agent 3 (Grid Agent), prototype v0.1.0.** An LLM-led agent that runs a baseline-versus-charger study on an OpenDSS feeder through PowerMCP and returns a validated `GridResult`. The design and every decision are recorded in `docs/agent3_record.md`.

## Files
| File | What it is |
|---|---|
| `config.py` | Shared settings (`FLOW_` prefix) and `.env` loading. Nothing machine-specific is hard-coded |
| `mcp_stdio_filter.py` | Keeps OpenDSS's plain-text prints off the MCP channel (they crash the client otherwise) |
| `pyproject.toml` | The project's Python environment: dependencies (`dev` extra adds pytest) and packaging |
| `.env.example` | Every setting, with the `FLOW_` / `AGENT3_` names |
| `docs/` | Read-only copies of the design records |
| `runs/` | Run outputs (git-ignored): `runs/<run_id>/agent3/...` and checklist reports |
| `agent3/SKILL.md` | Agent 3's procedure (Agent Skills format), loaded in full as the system prompt |
| `agent3/models.py` | Pydantic input and output models: `GridRequest`, `AgentSubmission`, `GridResult` |
| `agent3/settings.py` | Agent 3's own settings (`AGENT3_` prefix) on top of the shared ones |
| `agent3/runner.py` | The plain loop: `submit_result`, the 3-attempt counter, one reminder, the 40-call cap, preflight, one stateful PowerMCP session |
| `agent3/compare.py` | Computes the comparison (changes, labels, counts, worst-10 table) from the two snapshots the LLM submits |
| `agent3/run_case.py` | Runs one case from the command line |
| `agent3/testing/checklist.py` | The test checklist: 5 cases plus the reset check, scored against `answer_key.json` |
| `agent3/testing/answer_key.json` | Expected results under the prototype settings, from `reference.py` |
| `agent3/testing/reference.py` | Generates the answer key by calling PowerMCP's functions directly (no LLM) |
| `agent3/testing/test_runner.py` | Offline tests: loop rules, preflight, Anthropic request format, and the checklist catching bad results |
| `agent3/testing/standin.py` | Scripted stand-ins for the LLM (no API key needed) |

## Setup (Windows)

**PowerMCP and the project must be in two separate Python environments.** PowerMCP needs `mcp>=2`, while `langchain-mcp-adapters` (latest, 0.3.2) needs `mcp<2`. The project launches the PowerMCP server as a separate process with *its own* Python, so the two never share an environment.

1. **PowerMCP environment:** use the one that already works with Claude Desktop. Its `command` and `args` for the OpenDSS server are in your Claude Desktop config.
2. **Project environment**, at the repo root:
   ```
   py -m venv .venv
   .venv\Scripts\pip install -e ".[dev]"
   ```
   The editable install (`-e`) points at the source folders, so edits take effect without reinstalling. `.[dev]` adds pytest; drop it for a run-only environment.
3. **Configuration:** copy `.env.example` to `.env` **at the repo root** and fill it in. Shared settings use `FLOW_` (LLM model, PowerMCP command and args, allowed folders, limits); Agent 3's own use `AGENT3_` (test feeder, tool-call cap, attempts). Use forward slashes in paths.

## Run
Run these **from the repo root** with the project's `.venv` active.

| Command | What it does | Cost |
|---|---|---|
| `python -m pytest agent3/testing/test_runner.py -q` | Offline tests (52) | free |
| `python -m agent3.testing.checklist --mode standin` | Full checklist with the scripted stand-in; tests the plumbing on your machine | free |
| `python -m agent3.run_case --bus 60 --kw 600 --standin` | One run with the stand-in | free |
| `python -m agent3.testing.checklist --mode live --cases ok_600` | One real run with Claude | ~$3 |
| `python -m agent3.testing.checklist --mode live` | All 5 cases plus the reset check with Claude | ~$6–7 |
| `python -m agent3.run_case --bus 60 --kw 600` | One run; prints a summary and the run folder | ~$3 |

Each run writes `<run_id>/agent3/transcript.jsonl` (every model turn and tool call); `run_case` also writes `result.json` there. Where runs go:

| Folder | What |
|---|---|
| `runs/<run_id>/` | System runs (`run_case`; later the orchestrator) |
| `runs/tests/checklist_<mode>_<stamp>/` | One checklist session: `report.md`, `report.json` and its case runs |
| `runs/tests/pytest/` | Older runs made by the offline tests. New ones go to pytest's temporary folder and are cleaned up automatically |
| `runs/archive/v0.1.0/` | The v0.1.0 runs from the old `agent3/runs/`, kept for reference |

**Run the free ones first.** If `--mode standin` passes on your machine, the server, the session and the paths are all correct, and any problem in a live run comes from the LLM's behaviour.

## Regenerating the answer key
If the settings or the feeder change, run this from the repo root with the **PowerMCP** Python:
```
<powermcp-python> -m agent3.testing.reference --powermcp <PowerMCP repo> --feeder <IEEE123Master.dss>
```
