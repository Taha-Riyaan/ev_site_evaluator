// The web form: builds the EvaluationRequest, calls POST /api/evaluations and shows the answer.
// Everything from the server is inserted as text, never as HTML.

const form = document.querySelector("form");
const button = form.querySelector("button[type=submit]");
const resultBox = document.querySelector("#result");

const NOTICES = {
  review_flagged_issue: "An automatic review found a problem with this explanation that could not be fixed. The verdict follows the rules, but check the explanation against the results.",
  review_unavailable: "The explanation could not be reviewed automatically.",
  needs_review: "The result checker flagged these numbers for review.",
  rule_assigned_verdict: "The verdict was assigned by the rules, not by the interpreter.",
  level2_power_above_208v: "kW per port is above what Level 2 can deliver at 208 V (80 A x 208 V = 16.64 kW). "
    + "The study used the kW entered.",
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

function payloadFrom(data) {
  const profile = {
    station_type: data.get("station_type"),
    ports: Number(data.get("ports")),
    kw_per_port: Number(data.get("kw_per_port")),
  };
  const simultaneity = data.get("simultaneity").trim();
  if (simultaneity) profile.simultaneity = Number(simultaneity);
  const payload = { bus: data.get("bus").trim(), station_profile: profile, load_levels: data.get("load_levels") };
  const modelFile = data.get("model_file").trim();
  if (modelFile) payload.model_file = modelFile;
  return payload;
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

function runBlock(run) {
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
    if (fo.connection_summary) block.append(el("p", "muted", `Connection: ${fo.connection_summary}`));
    block.append(verdictBlock(fo));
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
  resultBox.append(...response.runs.map(runBlock));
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
  const payload = payloadFrom(data);
  const url = data.get("standin") ? "/api/evaluations?standin=true" : "/api/evaluations";

  const started = Date.now();
  const tick = () => showMessage(`Evaluating… ${minutes(Date.now() - started)} elapsed.`,
    "A real study takes a few minutes. Keep this page open.");
  tick();
  const timer = setInterval(tick, 1000);
  button.disabled = true;

  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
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
