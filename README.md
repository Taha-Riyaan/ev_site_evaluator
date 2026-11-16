# EV site evaluator

An agentic tool that evaluates one EV charging site: it checks whether the local distribution grid can take the charger and explains the result. Built on PowerAgent; grid studies go through PowerMCP's OpenDSS tools. Six agents, orchestrated by LangGraph (see `.claude/CLAUDE.md` and `docs/design_decisions.md`).

**Built so far:**
- **Agent 3 (Grid Agent), v0.2.0.** An LLM-led agent that runs a baseline-versus-charger study on an OpenDSS feeder through PowerMCP and returns a validated `GridResult`; code computes the comparison. The design and every decision are recorded in `docs/agent3_record.md`.
- **Agent 4 (Result Checker), v0.1.0.** Code checks plus one LLM review of whether Agent 3's numbers are believable; returns a `CheckResult` (`docs/agent_contracts/agent4_result_checker.md`). Tested offline.
- **Agent 5 (Interpreter), v0.1.0.** Code rules out verdicts the rubric forbids; the LLM picks the verdict and confidence and explains them; code checks every answer. Returns an `InterpretationResult` (`docs/agent_contracts/agent5_interpreter.md`). Tested offline.
- **Orchestrator (Agent 1) and the Agent 2 stub.** Intake, the routing table, limits, history and cost, the final output and the Agent 5 escalation, wired into a LangGraph graph with SQLite checkpointing (`docs/agent_contracts/agent1_orchestrator.md`). Tested offline with stand-in agents; run it with `python -m agent1.run` (below).

## Files
| File | What it is |
|---|---|
| `config.py` | Shared settings (`FLOW_` prefix) and `.env` loading. Nothing machine-specific is hard-coded |
| `mcp_stdio_filter.py` | Keeps OpenDSS's plain-text prints off the MCP channel (they crash the client otherwise) |
| `station.py` | The shared `StationProfile` (used by Agents 4 and 5 and the Orchestrator); `total_kw` and `phases` are derived |
| `fixtures/` | Shared test fixtures: frozen ok_600 / ok_3000 `GridResult`s, made by `python -m fixtures.make_grid_results` (stand-in, free) |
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
| `agent4/models.py` | Agent 4 (Result Checker) models: `CheckRequest`, `CheckItem`, `LLMReview`, `CheckWarning`, `BlockInfo`, `CheckResult` |
| `agent4/settings.py` | Agent 4's settings (`AGENT4_` prefix): model override, C04 sanity range, C10 tolerance |
| `agent4/checks.py` | Layer 1: the code checks C01, C02, C04, C09, C10 (pure functions) |
| `agent4/review.py`, `agent4/REVIEW_PROMPT.md` | Layer 2: one structured-output LLM review (Q1–Q3 and overall) and its prompt |
| `agent4/runner.py` | `run_result_checker`: Layer 1, Layer 2, the outcome logic, `runs/<run_id>/agent4/transcript.jsonl` |
| `agent4/testing/` | Agent 4's offline tests and the scripted LLM stand-in |
| `rubric.py` | The interpretation rubric's rules (verdict, confidence, required statements) as pure functions; shared with the future Reviewer |
| `agent5/models.py` | Agent 5 (Interpreter) models: `InterpretRequest`, `InterpretationSubmission` (narrowed per call), `InterpretationResult`, `FailureReport` |
| `agent5/settings.py` | Agent 5's settings (`AGENT5_` prefix): model override, attempts |
| `agent5/checks.py` | The code checks on each submission (allowed choices, limiting factor, no invented numbers, required statements) |
| `agent5/runner.py`, `agent5/INTERPRET_PROMPT.md` | `run_interpreter`: rules, then up to 3 LLM attempts with the errors fed back; and its prompt |
| `agent5/testing/` | Agent 5's offline tests and the scripted LLM stand-in |
| `agent2/` | Agent 2 (Site Resolver) **stub**: `models.py` (`SiteRequest`, `SiteResult`, `DemoLocation`), `resolver.py` (developer mode passes the bus through; demo mode looks up `demo_site_a` / `demo_site_b`), `settings.py` (`AGENT2_IEEE123_MODEL_FILE`), `testing/` |
| `agent1/models.py` | Orchestrator models: `EvaluationRequest` (the form), `Counters`, `HistoryEntry`, `RuleAssignment`, `FinalOutput` |
| `agent1/settings.py` | Orchestrator settings (`AGENT1_` prefix): the limits (Agent 3 reruns 1, Agent 5 reruns 2, reroutes 3) |
| `agent1/intake.py` | Form validation, the three-phase check, the default feeder, and the requests for Agents 2 and 3 |
| `agent1/routing.py` | The routing table as data (one rule per row of contract §2.4, each with an ID) and `lookup` |
| `agent1/limits.py`, `agent1/history.py` | Counting reruns and reroutes against the limits; cost from tokens and the price table |
| `agent1/final_output.py`, `agent1/escalation.py` | The final output envelope and its user messages; Agent 5 guidance templates and the rule-assigned fallback |
| `state.py` | The LangGraph run state (`RunState`): one slot per agent, counters, history, final output; `cleared_after` for reroutes |
| `agent1/agents.py` | The agents the graph calls, as one replaceable bundle (real adapters by default; stand-ins in tests) |
| `agent1/nodes.py` | The node wrappers: the only code that touches the state; routing, limits, escalation, the bounded LLM, token logging |
| `agent1/graph.py` | The LangGraph graph, SQLite checkpointing (`runs/checkpoints.sqlite`), `run_evaluation`, `resume_evaluation` |
| `agent1/run.py` | The command-line entry point: `python -m agent1.run ...` (see "Evaluating a site") |
| `agent1/testing/` | Offline tests for the Orchestrator's parts, every route through the graph, and the entry point; `standins.py` holds the stand-in agents (incl. `--standin`) |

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
| `python -m pytest agent3/testing/test_runner.py -q` | Agent 3 offline tests (53) | free |
| `python -m pytest agent1/testing agent2/testing agent3/testing agent4/testing agent5/testing fixtures -q` | All offline tests (380: Orchestrator 161, Agent 2 15, Agent 3 58, Agent 4 69, Agent 5 73, fixtures 4) | free |
| `python -m agent3.testing.checklist --mode standin` | Full checklist with the scripted stand-in; tests the plumbing on your machine | free |
| `python -m agent3.run_case --bus 60 --kw 600 --standin` | One run with the stand-in | free |
| `python -m agent3.testing.checklist --mode live --cases ok_600` | One real run with Claude | ~$1.2–1.4 |
| `python -m agent3.testing.checklist --mode live` | All 5 cases plus the reset check with Claude | ~$6–7 |
| `python -m agent3.run_case --bus 60 --kw 600` | One run; prints a summary and the run folder | ~$1.2–1.4 |

Each run writes `<run_id>/agent3/transcript.jsonl` (every model turn and tool call); `run_case` also writes `result.json` there. Where runs go:

| Folder | What |
|---|---|
| `runs/<run_id>/` | System runs (`run_case`; later the orchestrator) |
| `runs/tests/checklist_<mode>_<stamp>/` | One checklist session: `report.md`, `report.json` and its case runs |
| `runs/tests/pytest/` | Older runs made by the offline tests. New ones go to pytest's temporary folder and are cleaned up automatically |
| `runs/archive/v0.1.0/` | The v0.1.0 runs from the old `agent3/runs/`, kept for reference |

**Run the free ones first.** If `--mode standin` passes on your machine, the server, the session and the paths are all correct, and any problem in a live run comes from the LLM's behaviour.

## Evaluating a site (the whole pipeline)
`python -m agent1.run` runs intake, Agent 2, Agent 3, Agent 4 and Agent 5 through the Orchestrator's graph, prints the answer (verdict, confidence, summary, points, limiting factor, required statements, notices), the steps with token use and cost, and the run folder. Run it from the repo root with the project's `.venv` active.

| Command | What it does | Cost |
|---|---|---|
| `python -m agent1.run --demo demo_site_a --station-type dc_fast --ports 4 --kw-per-port 150` | **Demo mode:** a named demo location (`demo_site_a` → bus 60, `demo_site_b` → bus 26 on the IEEE 123-bus). Needs `AGENT2_IEEE123_MODEL_FILE`. Labelled an illustrative mapping | ~$1.3–1.5 |
| `python -m agent1.run --bus 60 --station-type dc_fast --ports 4 --kw-per-port 150` | **Developer mode:** the bus directly. The feeder is `--model-file`, else `FLOW_DEFAULT_MODEL_FILE`. Add `--simultaneity 0.8` for less than the worst case | ~$1.3–1.5 |
| `python -m agent1.run --form site.json` | The form as a JSON file (`mode`, `bus` or `demo_location`, optional `model_file`, `station_profile`) | ~$1.3–1.5 |
| `python -m agent1.run --resume <run_id>` | Resume an interrupted run from its checkpoint (completed steps aren't run or paid for again) | the rest |
| any of the above plus `--standin` | **Free:** Agent 3's scripted stand-in through the real PowerMCP server, Agent 4's scripted reviewer, a code-built Agent 5 answer. Tests the plumbing only | free |

Exit code: 0 completed, 2 stopped (no verdict, on purpose), 1 failed. Only three-phase stations (`dc_fast`, `level2_commercial`) are evaluated for now. Each run writes `runs/<run_id>/` with a subfolder per agent (`agentN/`, then `agentN/attempt_N/` on reruns) and `orchestrator/final_output.json` and `history.json`. Checkpoints go to `runs/checkpoints.sqlite`. Costs need prices in `FLOW_LLM_PRICES`; without them the cost shows as `-`.

## HTTP API
From the repository root with the project's `.venv` active, start the app:
```
python -m uvicorn back_end.main:app --reload
```

Open `http://127.0.0.1:8000/` to use the web form. The form submits the bus as a developer-mode request.

After filling out the web form clicking the evaluate site button will commence the evaluation of the new load on the default grid.

The endpoint runs the evaluation before responding with the `FinalOutput` JSON. Invalid request bodies return HTTP 422; evaluations that stop normally return their stop result in the response.

## Regenerating the answer key
If the settings or the feeder change, run this from the repo root with the **PowerMCP** Python:
```
<powermcp-python> -m agent3.testing.reference --powermcp <PowerMCP repo> --feeder <IEEE123Master.dss>
```
