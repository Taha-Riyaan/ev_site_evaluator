# EV site evaluator

An agentic tool that evaluates one EV charging site: it checks whether the local distribution grid can take the charger and explains the result. Built on PowerAgent; grid studies go through PowerMCP's OpenDSS tools. Six agents, orchestrated by LangGraph (see `.claude/CLAUDE.md` and `docs/design_decisions.md`).

**Built so far:**
- **Agent 3 (Grid Agent), procedure v0.4.0.** Code first checks the bus and builds the connection plan (how the station connects: directly, through an existing transformer or through a new one) in the run's PowerMCP session, before any LLM call; then an LLM-led agent runs a baseline-versus-station study on an OpenDSS feeder through PowerMCP and returns a validated `GridResult`; code computes the comparison. The design and every decision are recorded in `docs/agent3_record.md`.
- **Agent 4 (Result Checker), v0.1.0.** Code checks plus one LLM review of whether Agent 3's numbers are believable; returns a `CheckResult` (`docs/agent_contracts/agent4_result_checker.md`). Tested offline.
- **Agent 5 (Interpreter), v0.1.0.** Code rules out verdicts the rubric forbids; the LLM picks the verdict and confidence and explains them; code checks every answer. Returns an `InterpretationResult` (`docs/agent_contracts/agent5_interpreter.md`). Tested offline.
- **Agent 6 (Reviewer), v0.1.0.** One LLM review of Agent 5's response for its reader: it approves it (the default), edits named editable fields (code applies the edits to a copy and re-runs Agent 5's checks on it), or reports a major issue, which reruns Agent 5 once. Returns a `ReviewResult` (`docs/agent_contracts/agent6_reviewer.md`). Tested offline.
- **Orchestrator (Agent 1).** Intake (the form takes the bus and, optionally, the feeder; there is no separate site resolver), the routing table, limits, history and cost, the final output and the Agent 5 escalation and the Reviewer's routes, wired into a LangGraph graph with SQLite checkpointing (`docs/agent_contracts/agent1_orchestrator.md`). Tested offline with stand-in agents; run it with `python -m agent1.run` (below).

## Files
| File | What it is |
|---|---|
| `config.py` | Shared settings (`FLOW_` prefix) and `.env` loading. Nothing machine-specific is hard-coded |
| `derived_models.py` | Where generated model files go: a `_derived` folder next to each feeder's master, reached by relative Redirects |
| `mcp_stdio_filter.py` | Keeps OpenDSS's plain-text prints off the MCP channel (they crash the client otherwise) |
| `station.py` | The shared `StationProfile` (used by Agents 4, 5 and 6 and the Orchestrator); `total_kw` and `phases` are derived |
| `fixtures/` | Shared test fixtures: frozen ok_600 / ok_2400 `GridResult`s, made by `python -m fixtures.make_grid_results` (stand-in, free) |
| `pyproject.toml` | The project's Python environment: dependencies (`dev` extra adds pytest) and packaging |
| `.env.example` | Every setting, with the `FLOW_` / `AGENT3_` names |
| `docs/` | Read-only copies of the design records |
| `runs/` | Run outputs (git-ignored): `runs/<run_id>/agent3/...` and checklist reports |
| `agent3/SKILL.md` | Agent 3's procedure (Agent Skills format), loaded in full as the system prompt |
| `agent3/models.py` | Pydantic input and output models: `GridRequest`, `AgentSubmission`, `GridResult` |
| `agent3/settings.py` | Agent 3's own settings (`AGENT3_` prefix) on top of the shared ones |
| `agent3/runner.py` | The plain loop: `submit_result`, the 3-attempt counter, one reminder, the 40-call cap, preflight, one stateful PowerMCP session |
| `agent3/connection.py` | The connection plan (bus rule, transformer sizing, wire pairs) and the station model with its integrity checks |
| `agent3/compare.py` | Computes the comparison (changes, labels, counts, worst-10 table) from the two snapshots the LLM submits |
| `agent3/run_case.py` | Runs one case from the command line |
| `agent3/testing/checklist.py` | The test checklist: 9 cases plus the reset check, scored against `answer_key.json` |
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
| `rubric.py` | The interpretation rubric's rules (verdict, confidence, required statements) as pure functions; shared with the Reviewer |
| `agent5/models.py` | Agent 5 (Interpreter) models: `InterpretRequest`, `InterpretationSubmission` (narrowed per call), `InterpretationResult`, `FailureReport` |
| `agent5/settings.py` | Agent 5's settings (`AGENT5_` prefix): model override, attempts |
| `agent5/checks.py` | The code checks on each submission (allowed choices, limiting factor, no invented numbers, required statements) |
| `agent5/runner.py`, `agent5/INTERPRET_PROMPT.md` | `run_interpreter`: rules, then up to 3 LLM attempts with the errors fed back; and its prompt |
| `agent5/testing/` | Agent 5's offline tests and the scripted LLM stand-in |
| `agent6/models.py` | Agent 6 (Reviewer) models: `ReviewRequest`, `ReviewSubmission` (with `Edit`, `MajorIssue`), `ReviewResult` |
| `agent6/settings.py` | Agent 6's settings (`AGENT6_` prefix): model override, attempts |
| `agent6/checks.py` | The code checks on each review (outcome and fields agree; editable fields only; Agent 5's checks on the edited copy) and applying the edits |
| `agent6/runner.py`, `agent6/REVIEW_PROMPT.md` | `run_reviewer`: up to 3 LLM attempts with the errors fed back; and its prompt |
| `agent6/testing/` | Agent 6's offline tests, the planted-problem fixtures (`planted.py`) and the scripted LLM stand-in |
| `agent1/models.py` | Orchestrator models: `EvaluationRequest` (the form), `Counters`, `HistoryEntry`, `RuleAssignment`, `FinalOutput` |
| `agent1/settings.py` | Orchestrator settings (`AGENT1_` prefix): the limits (Agent 3 reruns 1, Agent 5 reruns 2, reroutes 3) |
| `agent1/intake.py` | Form validation, the Level 2 power warning, the default feeder, and the request for Agent 3 |
| `agent1/routing.py` | The routing table as data (one rule per row of contract §2.4, each with an ID) and `lookup` |
| `agent1/limits.py`, `agent1/history.py` | Counting reruns and reroutes against the limits; cost from tokens and the price table |
| `agent1/final_output.py`, `agent1/escalation.py` | The final output envelope, its notices and user messages; Agent 5 guidance templates (including the review-driven rerun's) and the rule-assigned fallback |
| `agent1/rounding.py` | Code rounding of the numbers in the delivered answer's sentences (pu to 4 decimal places; %, kW, kvar to 1), in the final output and recheck |
| `state.py` | The LangGraph run state (`RunState`): one slot per agent, counters, history, final output; `cleared_after` for reroutes |
| `agent1/agents.py` | The agents the graph calls, as one replaceable bundle (real adapters by default; stand-ins in tests) |
| `agent1/nodes.py` | The node wrappers: the only code that touches the state; routing, limits, escalation, the bounded LLM, token logging |
| `agent1/graph.py` | The LangGraph graph, SQLite checkpointing (`runs/checkpoints.sqlite`), `run_evaluation`, `resume_evaluation` |
| `agent1/run.py` | The command-line entry point: `python -m agent1.run ...` (see "Evaluating a site") |
| `agent1/recheck.py` | `python -m agent1.recheck <run_id> [--standin]`: reruns Agents 4, 5 and 6 on a saved run's `GridResult` (prompt tuning, cents) |
| `agent1/testing/` | Offline tests for the Orchestrator's parts, every route through the graph, and the entry point; `standins.py` holds the stand-in agents (incl. `--standin`) |
| `back_end/main.py` | The HTTP API (FastAPI): `POST /api/evaluations`, `POST /api/evaluations/upload` (with a feeder folder), and it serves the web form |
| `front_end/` | The web form: `index.html`, `script.js`, `styles.css` |
| `back_end/test_main.py` | The API's offline tests (fake and scripted agents, no cost) |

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
| `python -m pytest agent3/testing/test_runner.py -q` | Agent 3 runner and preflight offline tests (72) | free |
| `python -m pytest -q` | All offline tests (835) | free |
| `python -m agent3.testing.checklist --mode standin` | Full checklist with the scripted stand-in; tests the plumbing on your machine | free |
| `python -m agent3.run_case --bus 60 --kw 600 --standin` | One run with the stand-in | free |
| `python -m agent3.testing.checklist --mode live --cases ok_600` | One real run with Claude | ~$1.2–1.4 |
| `python -m agent3.testing.checklist --mode live` | All 9 cases plus the reset check with Claude (4 stop before any LLM call) | not yet measured |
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
`python -m agent1.run` runs intake, Agent 3, Agent 4, Agent 5 and Agent 6 through the Orchestrator's graph, prints the answer (as reviewed by Agent 6) (verdict, confidence, summary, points, limiting factor, required statements, notices), the steps with token use and cost, and the run folder. Run it from the repo root with the project's `.venv` active.

| Command | What it does | Cost |
|---|---|---|
| `python -m agent1.run --bus 60 --station-type dc_fast --ports 4 --kw-per-port 150` | The bus to test. The feeder is `--model-file`, else `FLOW_DEFAULT_MODEL_FILE`. Agent 3 checks in code, before any LLM call, that the bus exists and is three-phase (bus 26 on the IEEE 123-bus stops with `phase_mismatch`, a missing bus with `bus_not_found`). Add `--simultaneity 0.8` for less than the worst case | ~$1.3–1.5 |
| `python -m agent1.run --form site.json` | The form as a JSON file (`bus`, optional `model_file`, `station_profile`, optional `load_levels`) | ~$1.3–1.5 |
| `python -m agent1.run --resume <run_id>` | Resume an interrupted run from its checkpoint (completed steps aren't run or paid for again) | the rest |
| any of the above plus `--standin` | **Free:** Agent 3's scripted stand-in through the real PowerMCP server, Agent 4's scripted reviewer, a code-built Agent 5 answer, and an Agent 6 stand-in that approves it. Tests the plumbing only | free |

Exit code: 0 completed, 2 stopped (no verdict, on purpose), 1 failed. Only three-phase stations (`dc_fast`, `level2_commercial`) are evaluated for now. Each run writes `runs/<run_id>/` with a subfolder per agent (`agentN/`, then `agentN/attempt_N/` on reruns) and `orchestrator/final_output.json` and `history.json`. Checkpoints go to `runs/checkpoints.sqlite`. Costs need prices in `FLOW_LLM_PRICES`; without them the cost shows as `-`.

## The web form and HTTP API
From the repository root with the project's `.venv` active, start the app, then open `http://127.0.0.1:8000/`:
```
to start the app run 'python -m uvicorn back_end.main:app' in the terminal
```

The form needs a **feeder folder** (uploaded; then choose its master `.dss` from the list), the bus (any name, e.g. `60` or `150r`), the station type, ports and kW per port, and under **More options** the simultaneity and the load levels (the multiple load levels study, `standard` in the API and CLI, runs three studies). **Test mode** uses the free scripted stand-ins (like `--standin`); its results are labelled "Test mode: scripted results, not a real study". A real study calls the LLMs and costs money; the page shows the actual cost after each run (from `FLOW_LLM_PRICES`).

`POST /api/evaluations/upload` is the form's route: multipart with `form` (the `EvaluationRequest` as JSON), `master`, `paths` and `files`. It saves the folder in `runs/<run_id>/feeder/` and runs on the chosen master, so the runs folder must be inside `FLOW_ALLOWED_ROOTS` (checked before saving; an unusable upload answers 400). Otherwise it answers like the JSON route.

`POST /api/evaluations` (add `?standin=true` for test mode) takes the form (`EvaluationRequest`) and answers when the run has finished. The answer holds each run's `FinalOutput` unchanged, its steps with token use and cost, and its run folder: one run, or one per load level with the summary line and the total cost.
- Invalid forms answer 422 before anything runs. A run that stops normally (e.g. `phase_mismatch`) answers 200 with its stop reason. An error during the run answers 500 with its message, run ID and run folder.
- A real study takes minutes (a multiple load levels study: three studies in a row, in one request). Neither the server nor the page sets a time limit. If the connection drops anyway, the run carries on on the server: the console shows each run ID when it starts, and the results are saved under `runs/`.
- Each evaluation runs on its own thread with its own event loop, so it also works under `--reload` on Windows (where uvicorn's loop can't start the PowerMCP subprocess).

## Regenerating the answer key
If the settings or the feeder change, run this from the repo root with the **PowerMCP** Python:
```
<powermcp-python> -m agent3.testing.reference --powermcp <PowerMCP repo> --feeder <IEEE123Master.dss>
```
