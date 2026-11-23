# Web UI and HTTP API: Record

2026-11-22 · Taha Riyaan (with John Lopes) · from Claude Code's UI report (2026-11-22). Updated the same day after the merge: tests confirmed, `ui` merged into `main`.

The user-facing entry point next to the CLI: a web form plus an HTTP API around the Orchestrator. System-wide rules: `claude/EV_Siting_Design_Decisions.md` (protected). The form it sends is the Orchestrator's `EvaluationRequest` (Orchestrator contract §4.1).

---

## 1. What it is and where it lives
- **`front_end/`:** the web form (`index.html`, `script.js`, `styles.css`). **`back_end/`:** the HTTP API, FastAPI (`main.py`), and its tests (`test_main.py`).
- **Start:** `python -m uvicorn back_end.main:app` from the repo root, with the project's `.venv` active. Page at `http://127.0.0.1:8000/`.
- **Dependencies:** `fastapi` and `uvicorn` in `pyproject.toml`; `back_end` in its package list.
- **History:**
  - Iteration 1 built by John Lopes (GitHub `jvdlopes`) on the `ui` branch, 2026-11-16, one commit ("finished front end").
  - Pull request #1 merged `ui` into the **`agent3` branch, not `main`**, so `main` never had the UI.
  - 2026-11-22: `main` merged into `ui` (bringing the Agent 2 removal and Agent 3 v0.3.0–0.3.4), then the UI reworked as below.
- **Branch status:** `ui` merged into `main` (2026-11-22).
- **Scope:** single user, local machine. No login, no job queue, one evaluation per request.

## 2. The HTTP API (`back_end/main.py`)
- **`POST /api/evaluations`** takes `EvaluationRequest` unchanged and answers when the run has finished.
  - `?standin=true` uses the free scripted stand-ins (the same as the CLI's `--standin`).
  - `load_levels: "standard"` runs all three levels in one request (`run_evaluation_levels`); otherwise one run (`run_evaluation`).
- **Response: `EvaluationResponse`** (a wrapper defined in `back_end/`; no agent's models changed):
  - `run_id`; `test_mode` (true for stand-in runs);
  - `runs`: one per run, or per load level, each with `run_id`, `level`, the **`FinalOutput` unchanged**, `error`, `steps` (each history entry with tokens and its cost), `cost_usd`, `run_folder`;
  - `levels_summary` (the code-built summary line); `total_cost_usd`.
- **Cost** from the token counts and `FLOW_LLM_PRICES`. Empty ("–" on the page), never zero, if a model has no price.
- **Status codes:** 422 an invalid form, rejected before anything runs (including the removed `mode` field); 200 the run finished, including a normal stop (e.g. `phase_mismatch`, `bus_not_found`) with its stop reason; 500 an error during the run, as JSON with the message, run ID and run folder.
- **Each evaluation runs on its own worker thread with a fresh event loop.** On Windows, uvicorn 0.54's `--reload` mode uses an event loop that can't start subprocesses, and Agent 3 starts the PowerMCP server as one; without this every run under `--reload` failed. It also keeps the server responsive during long runs.
- **Long runs:** no time limit on the server or the page; standard load levels are three studies in one request. If the connection drops, the run carries on on the server; each run ID is printed to the uvicorn console at the start, and results are saved under `runs/` as usual. Deliberately no job queue for now.

## 3. The form and results page (`front_end/`)
- **Fields:** bus (a text box, so names like `150r` work); station type (`dc_fast`, `level2_commercial`, or `level2_home`, labelled as not evaluated yet and stopping with `not_three_phase`); ports (whole number ≥ 1); kW per port (decimals allowed).
- **"More options":** simultaneity (0–1; blank = 1.0, the worst case); feeder file (a server path; blank = the default feeder); load levels (as modelled, or standard: three studies).
- **Test mode checkbox:** runs the stand-ins. Results carry the banner **"Test mode: scripted results, not a real study"**, so stand-in output can't be mistaken for a real verdict.
- **Results, kept deliberately simple** until the Agent 5 change (more weight on change relative to the baseline; overview §7.2):
  - status; a warning when Agent 4 set `needs_review`;
  - verdict and confidence, saying whether they came from Agent 5 or the rules (with the rules' reason);
  - the summary, or the stop message for a stopped run;
  - the notices in plain words;
  - the steps table with tokens and cost, the total cost, the run folder;
  - a collapsed "Full result (JSON)" section.
  - With load levels: one block per level, then the summary line and total cost.
  - Points, limiting factor and required statements appear only in the JSON section for now.
- **Behaviour:** the button is disabled during a run, with an elapsed timer; clear messages for invalid forms, server errors and a dropped connection; everything inserted as text, never as HTML.

## 4. Configuration: the default feeder
- **In the current `.env`, `FLOW_DEFAULT_MODEL_FILE` points at the IEEE 123-bus**, so by default the UI (and CLI) study the 123-bus. *(The final case is the 8500; overview §7.1.)*
- **Feeder file field:** names another master `.dss` for one run, by its path on the server. It must lie under `FLOW_ALLOWED_ROOTS`, and every file it redirects to must exist; otherwise the run stops at once with `setup_problem`.
- **Bus names belong to the feeder.** `60` and `26` are 123-bus names; on another feeder an unknown bus stops with `bus_not_found` (Agent 3's code preflight, no LLM call).
- **Reference for a real test on the 123-bus:** bus `60`, DC fast, 4 × 150 kW (600 kW): good, limited confidence in the recorded live runs (one early run, 2026-11-09, gave marginal, limited). 20 × 150 kW (3 MW): bad, V-A1, 9 new overvoltages, limiting factor 150r.2.

## 5. Tests
- **`back_end/test_main.py`: 9 offline tests,** all with fake or scripted agents (free): the page is served; the response wrapper and costs; three invalid forms rejected (no bus, the removed `mode` field, 0 ports); test-mode marking; standard load levels going to the multi-level runner; a crash answering 500; the real Orchestrator graph through the endpoint.
- **`python -m pytest -q`** runs every offline test, the UI's included: **553** (544 + 9), all passing (2026-11-22).
- **Manual free check:** start the app, tick Test mode, try bus 60 (a verdict), 26 (`phase_mismatch`), 999 (`bus_not_found`). **Passed (2026-11-22, Taha: "all tests passed").**

## 6. Decisions (2026-11-22, Taha)
- The API returns `FinalOutput` unchanged, inside a `back_end/` wrapper adding history, tokens and cost. No contract between agents changed.
- The stand-in option is in the UI, with the test-mode label.
- **No resume in the UI for now;** the CLI's `--resume` covers it.
- **No cost estimates on the page,** only the measured cost after each run.
- Long runs stay as one request; no job queue; the UI says what happens if the connection drops.
- The results display stays simple until the Agent 5 change lands.

## 7. Next steps
1. **Run on any feeder from the UI** (priority not set). Today the default is the 123-bus, and another feeder needs its server path typed in. Open questions:
   - **Picking a feeder:** a list of feeders found under `FLOW_ALLOWED_ROOTS`, a fixed list in configuration, or an upload (which must stay inside the allowed folders and keep the preflight's path checks).
   - **Picking a bus without knowing its names:** e.g. an API call listing a feeder's buses, or only its three-phase buses (the preflight's `get_buses_records` already reads them).
   - **Large feeders (e.g. the 8500):** run time and cost per run, and how the page shows progress.
   - **Load levels on other feeders:** need `FLOW_DERIVED_MODELS_DIR` set, with the generated masters outside the feeder's own folder.
   - **What a feeder must provide** for a valid study (e.g. the 123-bus line ratings are placeholders, so its thermal results are flagged).
2. ~~**Merge `ui` into `main`**~~ **Done** (2026-11-22).
3. **Rework the results display** after the Agent 5 change.
4. **Later, if needed:** resume in the UI; more detail in the results (points, limiting factor, required statements); running the API beyond the local machine (no login or queue today).

## 8. Docs to update (from the report)
- ~~**Design doc**~~ **Done 2026-11-22** (with Taha's permission): entry points in §2; the human-checkpoint row in §5.
- **Orchestrator contract:** the HTTP API as a second entry point (endpoint, response wrapper, 422/200/500, test mode, load levels in one request); the worker-thread event loop and why. *(Pending; this record holds the detail meanwhile.)*
- **`.claude/CLAUDE.md` (Taha pastes):** `back_end/` and `front_end/` in the Layout; `python -m pytest -q` as the "All offline tests" command; the free UI check.
- **`README.md`** already describes the form and API ("The web form and HTTP API"); the `docs/` copies should match it. This record is also copied to the repo as `docs/ui_record.md`.