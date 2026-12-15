// The web form: builds the EvaluationRequest, calls POST /api/evaluations and shows the answer.
// Everything from the server is inserted as text, never as HTML.
// Several stations (2026-12-15): the stations are added one at a time in the order listed (2 to the server's
// AGENT1_MAX_STATIONS, read from GET /api/form-settings); the answer is one verdict with a step table.

const form = document.querySelector("form");
const button = form.querySelector("button[type=submit]");
const resultBox = document.querySelector("#result");
const folderInput = document.querySelector("#feeder_folder");
const masterSelect = document.querySelector("#master_file");
const singleFields = document.querySelector("#single");
const singleOptions = document.querySelector("#single_options");
const severalFields = document.querySelector("#several");
const stationList = document.querySelector("#station_list");
const stationRow = document.querySelector("#station_row");
const addStation = document.querySelector("#add_station");
const stationLimit = document.querySelector("#station_limit");
const loadLevels = document.querySelector("#load_levels");
const loadLevelsNote = document.querySelector("#load_levels_note");
const MIN_STATIONS = 2;
let maxStations = null;  // the server's AGENT1_MAX_STATIONS

const STATION_TYPES = { dc_fast: "DC fast", level2_commercial: "Level 2 commercial" };

const NOTICES = {
  review_flagged_issue: "An automatic review found a problem with this explanation that could not be fixed. The verdict follows the rules, but check the explanation against the results.",
  review_unavailable: "The explanation could not be reviewed automatically.",
  needs_review: "The result checker flagged these numbers for review.",
  rule_assigned_verdict: "The verdict was assigned by the rules, not by the interpreter.",
  level2_power_above_208v: "kW per port is above what Level 2 can deliver at 208 V (80 A x 208 V = 16.64 kW). The study used the kW entered.",
};

function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function usd(x) {
  return x === null || x === undefined ? "–" : `$${x.toFixed(4)}`;
}

function minutes(ms) {
  const s = Math.floor(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function several() {
  return form.querySelector("input[name=mode]:checked").value === "several";
}

function stationFrom(row) {
  const value = (name) => row.querySelector(`[name=${name}]`).value.trim();
  const profile = {
    station_type: value("s_station_type"),
    ports: Number(value("s_ports")),
    kw_per_port: Number(value("s_kw_per_port")),
  };
  if (value("s_simultaneity")) profile.simultaneity = Number(value("s_simultaneity"));
  return { bus: value("s_bus"), station_profile: profile };
}

function payloadFrom(data) {
  if (several()) {
    return { stations: [...stationList.children].map(stationFrom) };  // load levels: as modelled only
  }
  const profile = {
    station_type: data.get("station_type"),
    ports: Number(data.get("ports")),
    kw_per_port: Number(data.get("kw_per_port")),
  };
  const simultaneity = data.get("simultaneity").trim();
  if (simultaneity) profile.simultaneity = Number(simultaneity);
  return { bus: data.get("bus").trim(), station_profile: profile, load_levels: data.get("load_levels") };
}

// ---------------------------------------------------------------- one station or several

function updateStations() {
  const rows = [...stationList.children];
  rows.forEach((row, i) => {
    row.querySelector(".station-title").textContent = `Station ${i + 1} (step ${i + 1})`;
    row.querySelector(".remove-station").disabled = rows.length <= MIN_STATIONS;
  });
  addStation.disabled = maxStations !== null && rows.length >= maxStations;
  stationLimit.textContent = maxStations === null
    ? `At least ${MIN_STATIONS} stations. The server checks the maximum when the form is sent.`
    : `${MIN_STATIONS} to ${maxStations} stations. Each is studied with the earlier ones already connected.`;
}

function newStation() {
  const row = stationRow.content.firstElementChild.cloneNode(true);
  row.querySelector(".remove-station").addEventListener("click", () => {
    row.remove();
    updateStations();
  });
  stationList.append(row);
  updateStations();
}

function showMode() {
  const many = several();
  singleFields.hidden = singleFields.disabled = many;
  singleOptions.hidden = many;
  for (const input of singleOptions.querySelectorAll("input")) input.disabled = many;
  severalFields.hidden = severalFields.disabled = !many;
  if (many) loadLevels.value = "as_modelled";
  loadLevels.disabled = many;
  loadLevelsNote.hidden = !many;
}

addStation.addEventListener("click", newStation);
for (const radio of form.querySelectorAll("input[name=mode]")) radio.addEventListener("change", showMode);
for (let i = 0; i < MIN_STATIONS; i += 1) newStation();
showMode();
fetch("/api/form-settings")
  .then((response) => (response.ok ? response.json() : null))
  .then((body) => {
    if (body) maxStations = body.max_stations;
  })
  .catch(() => {})
  .finally(updateStations);

// ---------------------------------------------------------------- the feeder folder

// The folder's .dss files fill the master-file list; a single file named like "master" is chosen for the user.
folderInput.addEventListener("change", () => {
  const dss = [...folderInput.files].map((f) => f.webkitRelativePath).filter((p) => p.toLowerCase().endsWith(".dss"))
    .sort();
  const shown = (path) => path.split("/").slice(1).join("/") || path;  // without the folder's own name
  const masters = dss.filter((p) => shown(p).toLowerCase().includes("master"));
  const prompt = el("option", null, dss.length ? "Choose the master .dss file" : "No .dss files in this folder");
  prompt.value = "";
  prompt.disabled = true;
  prompt.hidden = true;
  masterSelect.replaceChildren(prompt, ...dss.map((p) => {
    const option = el("option", null, shown(p));
    option.value = p;
    return option;
  }));
  masterSelect.value = masters.length === 1 ? masters[0] : "";
  masterSelect.disabled = dss.length === 0;
  folderInput.setCustomValidity(folderInput.files.length && !dss.length ? "This folder has no .dss files." : "");
});

function uploadFrom(data) {
  const body = new FormData();
  body.append("form", JSON.stringify(payloadFrom(data)));
  body.append("master", data.get("master_file"));
  for (const file of folderInput.files) {
    body.append("paths", file.webkitRelativePath);
    body.append("files", file, file.name);
  }
  return body;
}

// ---------------------------------------------------------------- one run's result

function verdictBlock(fo) {
  if (fo.verdict_source === "agent5") {
    const ir = fo.interpretation;
    return el("div", "verdict",
      el("p", "verdict-line", `Verdict: ${ir.verdict.toUpperCase()}`, el("span", "muted", `   Confidence: ${ir.confidence}`)),
      el("p", "muted", "OVERALL"),
      el("p", null, ir.summary),
      ir.relative_summary ? el("p", "muted", "RELATIVE") : null,
      ir.relative_summary ? el("p", null, ir.relative_summary) : null);
  }
  if (fo.verdict_source === "rule_assigned") {
    return el("div", "verdict",
      el("p", "verdict-line", `Verdict: ${fo.assigned_verdict.toUpperCase()} (assigned by the rules)`,
        el("span", "muted", `   Confidence: ${fo.assigned_confidence}`)),
      el("p", null, `The interpreter couldn't give a checked answer, so the verdict comes from the rules: ${fo.assigned_reason}`));
  }
  return el("div", "verdict",
    el("p", "verdict-line", `No verdict (${fo.stop_reason})`),
    el("p", null, fo.user_message));
}

function stepsTable(steps) {
  const head = el("tr", null, ...["#", "Agent", "Try", "Outcome", "Tokens in", "Tokens out", "Cost", "Route"]
    .map((h) => el("th", null, h)));
  const rows = steps.map((s) => el("tr", null,
    el("td", null, String(s.step)), el("td", null, s.agent), el("td", null, String(s.attempt)),
    el("td", null, s.outcome), el("td", null, s.input_tokens === null ? "–" : String(s.input_tokens)),
    el("td", null, s.output_tokens === null ? "–" : String(s.output_tokens)), el("td", null, usd(s.cost_usd)),
    el("td", null, s.route)));
  return el("div", "table-wrap", el("table", null, el("thead", null, head), el("tbody", null, ...rows)));
}

function stationTable(rows) {
  const head = el("tr", null, ...["Step", "Bus", "Station", "Result checker", "New", "Worse", "Resolved", "Cost"]
    .map((h) => el("th", null, h)));
  const body = rows.map((r) => el("tr", null,
    el("td", null, String(r.step)), el("td", null, r.bus),
    el("td", null, `${STATION_TYPES[r.station_type] ?? r.station_type}, ${r.total_kw} kW`),
    el("td", null, r.agent4_outcome + (r.warnings ? ` (${r.warnings} warning(s))` : "")
      + (r.needs_review ? ", flagged for review" : "")),
    el("td", null, String(r.new)), el("td", null, String(r.made_worse)), el("td", null, String(r.resolved)),
    el("td", null, usd(r.cost_usd))));
  return el("div", "table-wrap", el("table", null, el("thead", null, head), el("tbody", null, ...body)));
}

function sequenceBlock(seq) {
  const block = el("div", "sequence");
  const failed = seq.failed_step;
  if (failed && !failed.combined) {
    const where = failed.before_steps ? `the up-front check, station ${failed.step}` : `step ${failed.step}`;
    block.append(el("p", "warning", `The sequence stopped at ${where} (bus ${failed.bus}): ${failed.stop_reason}.`
      + (seq.steps.length ? " The completed steps are below." : "")));
  }
  if (seq.steps.length) block.append(el("h4", null, "Stations, step by step"), stationTable(seq.steps));
  const c = seq.combined;
  block.append(el("p", null, c
    ? `Original feeder vs all stations: ${c.new} new, ${c.made_worse} made worse, ${c.resolved} resolved`
    : "Original feeder vs all stations: not built"));
  block.append(el("p", "muted", `Summary: ${seq.summary}`));
  return block;
}

function runBlock(run, seq) {
  const block = el("section", "run");
  if (run.level) block.append(el("h3", null, `Load level: ${run.level}`));
  if (run.error) {
    block.append(el("p", "warning", `This run ended with an error: ${run.error}`));
  }
  const fo = run.final_output;
  if (fo) {
    block.append(el("p", "status", `Run ${run.run_id}: ${fo.run_status.toUpperCase()}`));
    if (fo.needs_review) block.append(el("p", "warning", "The result checker flagged these numbers for review."));
    if (fo.notices.includes("level2_power_above_208v")) {
      block.append(el("p", "warning", NOTICES.level2_power_above_208v));
    }
    if (fo.connection_summary && seq) {
      block.append(el("p", "muted", "Connections:"),
        el("ul", "muted", ...fo.connection_summary.split("\n").map((line) => el("li", null, line))));
    } else if (fo.connection_summary) {
      block.append(el("p", "muted", `Connection: ${fo.connection_summary}`));
    }
    block.append(verdictBlock(fo));
    if (seq) block.append(sequenceBlock(seq));
    const listed = fo.notices.filter((n) => n !== "level2_power_above_208v");  // shown as a warning above
    if (listed.length) {
      block.append(el("ul", "notices", ...listed.map((n) => el("li", null, NOTICES[n] ?? n))));
    }
  }
  if (run.steps.length) {
    block.append(el("h4", null, "Steps"), stepsTable(run.steps));
  }
  block.append(el("p", "muted", `Cost: ${usd(run.cost_usd)}`, el("br"), `Run folder: ${run.run_folder}`));
  if (run.cost_notes && run.cost_notes.length) {
    block.append(el("ul", "muted", ...run.cost_notes.map((n) => el("li", null, n))));
  }
  if (fo) {
    block.append(el("details", "raw", el("summary", null, "Full result (JSON)"),
      el("pre", null, JSON.stringify(fo, null, 2))));
  }
  return block;
}

function render(response) {
  resultBox.replaceChildren();
  if (response.test_mode) {
    resultBox.append(el("p", "banner", "Test mode: scripted results, not a real study."));
  }
  if (response.levels_summary) {
    resultBox.append(el("p", "status", `Load levels: ${response.levels_summary}`));
  }
  resultBox.append(...response.runs.map((run) => runBlock(run, response.steps)));
  if (response.runs.length > 1) {
    resultBox.append(el("p", "status", `Total cost, all levels: ${usd(response.total_cost_usd)}`));
    if (response.total_cost_notes && response.total_cost_notes.length) {
      resultBox.append(el("ul", "muted", ...response.total_cost_notes.map((n) => el("li", null, n))));
    }
  }
}

// ---------------------------------------------------------------- errors

function showMessage(...lines) {
  resultBox.replaceChildren(...lines.filter(Boolean).map((line) => el("p", null, line)));
}

async function showError(response) {
  const text = await response.text();
  let body = null;
  try {
    body = JSON.parse(text);
  } catch {
    showMessage(`The server answered ${response.status}: ${text.slice(0, 500)}`);
    return;
  }
  if (response.status === 400) {
    showMessage(`The upload couldn't be used: ${body.detail ?? text}`);
    return;
  }
  if (response.status === 422 && Array.isArray(body.detail)) {
    resultBox.replaceChildren(el("p", null, "The form couldn't be used:"),
      el("ul", null, ...body.detail.map((d) => el("li", null, `${(d.loc ?? []).slice(1).join(".")}: ${d.msg}`))));
    return;
  }
  showMessage(`The run failed: ${body.detail ?? text}`,
    body.run_id ? `Run ${body.run_id}; its files are in ${body.run_folder}.` : null);
}

// ---------------------------------------------------------------- submit

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = new FormData(form);
  const body = uploadFrom(data);
  const url = data.get("standin") ? "/api/evaluations/upload?standin=true" : "/api/evaluations/upload";

  const started = Date.now();
  const tick = () => showMessage(`Evaluating… ${minutes(Date.now() - started)} elapsed.`,
    "A real study takes a few minutes. Keep this page open.");
  tick();
  const timer = setInterval(tick, 1000);
  button.disabled = true;

  try {
    const response = await fetch(url, {
      method: "POST",
      body,  // multipart: the browser sets the Content-Type and boundary
    });
    clearInterval(timer);
    if (response.ok) {
      render(await response.json());
    } else {
      await showError(response);
    }
  } catch (error) {
    clearInterval(timer);
    const elapsed = Date.now() - started;
    showMessage(elapsed < 5000
      ? `Could not reach the server: ${error.message}`
      : `The connection to the server was lost after ${minutes(elapsed)} (${error.message}). The run may still be `
        + "going on the server: the server console shows its run ID, and its results are saved under runs/.");
  } finally {
    button.disabled = false;
  }
});
