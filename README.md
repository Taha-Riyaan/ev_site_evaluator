# EV Site Evaluator

EV Site Evaluator checks whether a local distribution grid can take a new EV charging station at a given location, and explains the answer in plain language.

You give it a grid model (an OpenDSS feeder), the bus to connect to, and the station's size. It runs a power-flow study with and without the station, checks the results, and returns a verdict (**good**, **marginal** or **bad**) with a confidence level, the reasons behind it and the assumptions it rests on.

The work is done by five cooperating agents, orchestrated with [LangGraph](https://github.com/langchain-ai/langgraph). Grid studies run in OpenDSS through [PowerMCP](https://github.com/Power-Agent/PowerMCP).

- [Example](#example)
- [How it works](#how-it-works)
- [Installation](#installation)
- [Usage](#usage)
- [Limitations](#limitations)
- [Development](#development)
- [Documentation](#documentation)

## Example

A DC fast charging station with four 150 kW ports, at bus `m1047325` of the IEEE 8500-node test feeder:

```
python -m agent1.run --bus m1047325 --station-type dc_fast --ports 4 --kw-per-port 150
```

Output from a real run, shortened:

```
Connection: Bus m1047325 (feeder bus, 12.47 kV): new 750 kVA transformer ev_tx_m1047325 (12.47 to
0.48 kV, 5.75% impedance) to new building bus ev_bldg_m1047325; one three-phase 600 kW load.

Verdict: BAD   Confidence: high

OVERALL
  With the 600 kW DC fast station connected, the feeder's lowest voltage is 0.9154 pu (service
  level, sx2748781a.1) and its highest is 1.0525 pu (primary level, _hvmv_sub_lsb.2). [...] Many of
  these violations already existed before the station.

RELATIVE
  The station creates new violations and makes existing ones worse, so mitigation or upgrades would
  be needed before connecting. It adds 111 new undervoltages (42 at service level, 69 at primary
  level), 7 new primary overvoltages and 21 new thermal violations. [...]
```

This feeder is modelled at heavy load, so it has violations even without the station. That is why the answer has two parts: **OVERALL** describes the grid with the station connected, and **RELATIVE** describes what the station changed.

## How it works

![System diagram: the user sends a request to the Orchestrator, which calls the Grid Agent, Result Checker, Interpreter and Reviewer in turn and returns the final result. The Grid Agent uses the PowerMCP OpenDSS server.](docs/images/architecture.png)

| Agent | Folder | Role |
|---|---|---|
| Orchestrator | `agent1/` | Validates the input, decides which agent runs next, handles retries and builds the final output |
| Grid Agent | `agent3/` | Solves the feeder without the station, then with it, and compares the two |
| Result Checker | `agent4/` | Checks that the numbers are physically believable before anyone interprets them |
| Interpreter | `agent5/` | Chooses the verdict and confidence, and explains them |
| Reviewer | `agent6/` | Checks the explanation against the data, and corrects or returns it |

Agent 2 (Site Resolver), shown dashed in the diagram, would turn a location into a feeder bus. It isn't implemented, so you enter the bus yourself.

**The language models don't produce the grid results.** OpenDSS calculates them, and code reads them from the saved tool outputs and computes the comparison. Code also sets the limits on the verdict: if the station causes a new violation or worsens an existing one, "good" is ruled out before the Interpreter is asked.

**What counts as a violation**
- **Voltage:** outside 0.95–1.05 pu (ANSI C84.1 Range A), at every node below 100 kV.
- **Thermal:** a line or transformer above 100% of its normal rating. Feeders with placeholder line ratings are detected, and their thermal results don't affect the verdict.

**How the station is connected.** The tool plans a realistic connection for the chosen bus: a new transformer sized to the station, an existing service transformer, or a direct connection. The feeder's own files are never changed; generated models go in a `_derived` folder next to them.

## Installation

Developed and tested on Windows. You need:
- Python 3.13 or later
- an API key for a language model (Anthropic by default)
- an OpenDSS feeder model. The IEEE test feeders come with [OpenDSS](https://opendss.epri.com/), in its `IEEETestCases` folder

The project and PowerMCP need **two separate Python environments**, because they depend on incompatible versions of the `mcp` package. The commands below are for PowerShell.

**1. Install the project:**

```powershell
git clone https://github.com/Taha-Riyaan/ev_site_evaluator.git
cd ev_site_evaluator
py -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

**2. Install PowerMCP** in its own environment:

```powershell
py -m venv "$HOME\.venvs\powermcp"
& "$HOME\.venvs\powermcp\Scripts\pip" install "powermcp[opendss]"
```

**3. Copy your feeder** (for example `IEEETestCases\8500-Node`) out of the OpenDSS install folder to a folder you can write to.

**4. Configure.** Copy `.env.example` to `.env` and fill in these settings, using forward slashes in paths:

| Setting | What to put there |
|---|---|
| `ANTHROPIC_API_KEY` | Your API key |
| `FLOW_LLM_MODEL` | The model to use, as a LangChain `provider:model` string |
| `FLOW_MCP_COMMAND`, `FLOW_MCP_ARGS` | How to start PowerMCP: the path to its `powermcp.exe`, and `["run","opendss"]` |
| `FLOW_ALLOWED_ROOTS` | The folders PowerMCP may read. Include your feeder folder and this project's `runs` folder |
| `FLOW_DEFAULT_MODEL_FILE` | The feeder's master `.dss` file, used when a run doesn't name one. For the IEEE 8500-node feeder: `8500-Node/Master.dss` |
| `FLOW_LLM_PRICES` | Optional: model prices, so each run can report its cost |
| `AGENT3_TEST_FEEDER`, `AGENT3_TEST_FEEDER_8500` | For development only: the feeders the tests use, named in `.env.example` |

Every other setting is optional and described in `.env.example`. To use a provider other than Anthropic, install its LangChain package and set its API key too.

**5. Check the setup** with a free run that calls no language model:

```powershell
python -m agent1.run --bus m1047325 --station-type dc_fast --ports 4 --kw-per-port 150 --standin
```

If it finishes with a verdict, PowerMCP, OpenDSS and your paths all work. This assumes `FLOW_DEFAULT_MODEL_FILE` is the IEEE 8500-node feeder.

## Usage

Run everything from the repository root with `.venv` active.

> **Cost:** a real evaluation calls a paid language model. With Claude Sonnet 5.5, evaluating a site on the IEEE 8500-node feeder cost $0.53–0.60 and took about two to three minutes. Test mode (`--standin`) is free, but its verdict is scripted and is not a real study.

### The web form and HTTP API

```powershell
python -m uvicorn back_end.main:app
```

Open http://127.0.0.1:8000, then:
1. Choose the feeder folder and its master `.dss` file.
2. Enter the bus, station type, number of ports and kW per port.
3. Select **Evaluate site** and keep the page open until the results appear, which can take a few minutes.

**More options** holds the simultaneity and load levels described below. Tick **Test mode** for a free scripted run.

The API behind the form:

| Endpoint | Input |
|---|---|
| `POST /api/evaluations` | The evaluation request as JSON |
| `POST /api/evaluations/upload` | Multipart: the same request (`form`), plus the feeder folder (`files`, `paths`) and its `master` file |

```json
{
  "bus": "m1047325",
  "model_file": "C:/feeders/8500-Node/Master.dss",
  "station_profile": {"station_type": "dc_fast", "ports": 4, "kw_per_port": 150, "simultaneity": 1.0},
  "load_levels": "as_modelled"
}
```

- `model_file`, `simultaneity` and `load_levels` are optional. Add `?standin=true` for test mode.
- The response arrives when the evaluation has finished. If the connection drops, the run continues on the server and its results are saved.
- Status codes: `200` finished (including runs that stop without a verdict), `400` unusable upload, `422` invalid request, `500` error during the run.
- Interactive API documentation is at http://127.0.0.1:8000/docs.

The server has no login and is meant for local use.

### Command line

```powershell
python -m agent1.run --bus m1047325 --station-type level2_commercial --ports 5 --kw-per-port 7
```

| Option | Meaning |
|---|---|
| `--bus` | The bus to connect to. It must be three-phase |
| `--station-type` | `dc_fast` or `level2_commercial` |
| `--ports`, `--kw-per-port` | The station's size |
| `--simultaneity` | Share of ports at full power at once, above 0 and up to 1. Default 1.0, the worst case |
| `--model-file` | The feeder's master `.dss` file. Default: `FLOW_DEFAULT_MODEL_FILE` |
| `--load-levels standard` | Runs three studies: the feeder's load as modelled, and scaled to 70% and 40%. A measured run on the IEEE 8500-node feeder cost $1.24 |
| `--form FILE` | Reads the request from a JSON file (same format as the API) instead of the options above |
| `--resume RUN_ID` | Continues an interrupted run without repeating finished steps |
| `--standin` | Test mode: free, scripted, not a real study |

Exit codes: `0` completed, `2` stopped without a verdict, `1` failed.

### When there is no verdict

Some requests stop early with an explanation instead of a verdict. The first five below are caught before any language model is called, so they cost nothing.

| Stop reason | Meaning |
|---|---|
| `bus_not_found` | The feeder has no bus with that name |
| `phase_mismatch` | The bus isn't three-phase |
| `bus_level_not_supported` | The bus's voltage doesn't suit the station, for example above 27 kV |
| `multiple_service_transformers` | The bus feeds several buildings; choose one of the building buses listed |
| `station_too_large` | The station needs a transformer larger than the tool models |
| `base_not_converged` | The feeder can't be solved even without the station |
| `charger_not_converged` | The feeder can't be solved with the station added |

### Output files

Each run is saved in `runs/<run_id>/`:

| Path | Contents |
|---|---|
| `orchestrator/final_output.json` | The verdict, explanation, notices and connection |
| `orchestrator/history.json` | Every step, with its outcome and token use |
| `agent3/` to `agent6/` | Each agent's full transcript, and the Grid Agent's raw OpenDSS results |

## Limitations

- **It isn't an interconnection study.** Utilities generally don't publish solvable models of their networks, so the tool has been tested on public test feeders such as the IEEE 8500-node, not on a real utility's network.
- **Each study is a snapshot** at one load level, not a simulation over time.
- **Only three-phase sites** are supported: DC fast charging and commercial Level 2.
- **Transformer details are assumed** from published standard sizes and impedances. A real site's transformer could differ.
- **Violation counts aren't exact.** On a heavily loaded feeder, many voltages sit close to a limit, so one voltage-regulator step can change the count. Rely on the verdict more than on the number.
- **Only the grid is assessed.** Cost, land, traffic and distance to other stations are not.

## Development

### Project structure

```
agent1/ ... agent6/    one package per agent: models, settings, runner, prompt, tests
back_end/              HTTP API (FastAPI)
front_end/             web form
fixtures/              saved grid results shared by the tests
docs/                  design decisions and agent contracts
config.py              shared settings, read from .env
state.py               LangGraph run state
rubric.py              verdict and confidence rules
station.py             station profile model
derived_models.py      location of generated grid models
mcp_stdio_filter.py    keeps OpenDSS's console text out of the MCP channel
```

Each agent is a stateless function with typed Pydantic input and output. Only the graph's node wrappers read or write the shared run state.

### Tests

These are free and call no language model:

| Command | What it checks |
|---|---|
| `python -m pytest -q` | All offline tests. Tests that need a feeder are skipped if it isn't configured |
| `python -m agent3.testing.checklist --mode standin` | The Grid Agent's full procedure through PowerMCP, against a separately calculated answer key |

To run only the Result Checker, Interpreter and Reviewer on a saved grid result, which is useful when changing their prompts:

```powershell
python -m agent1.recheck <run_id> --standin
```

Without `--standin`, this calls the language model and costs money.

If the test feeder or solver settings change, regenerate the answer key with **PowerMCP's** Python. Use the value of `AGENT3_MAX_CONTROL_ITER` for the last option:

```powershell
<powermcp-python> -m agent3.testing.reference --powermcp <PowerMCP repo> --feeder <test feeder's master .dss> --max-control-iter 100
```

## Documentation

- [Design decisions](docs/design_decisions.md): the system-wide design and the reasons behind it
- Agent contracts: [Orchestrator](docs/agent_contracts/agent1_orchestrator.md), [Grid Agent](docs/agent_contracts/agent3_grid_agent.md), [Result Checker](docs/agent_contracts/agent4_result_checker.md), [Interpreter](docs/agent_contracts/agent5_interpreter.md), [Reviewer](docs/agent_contracts/agent6_reviewer.md)
- [Grid Agent record](docs/agent3_record.md): modelling choices, sources and test results
- [Web UI and API record](docs/ui_record.md)
- [Grid data sources](docs/grid_data_sources.md): why test feeders are used

## Authors

Taha Riyaan and John Lopes. Developed as an Honours project.
