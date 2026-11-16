const form = document.querySelector("form");
const resultBox = document.querySelector("#result");

form.addEventListener("submit", async (event) => {
event.preventDefault();

const data = new FormData(form);
const payload = {
    mode: "developer",
    bus: String(data.get("bus")),
    station_profile: {
    station_type: data.get("station_type"),
    ports: Number(data.get("port")),
    kw_per_port: Number(data.get("kw_per_port"))
    }
};

resultBox.textContent = "Evaluating…";

try {
    const response = await fetch("/api/evaluations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
    });
    const result = await response.json();

    if (!response.ok) {
    resultBox.textContent = JSON.stringify(result.detail ?? result, null, 2);
    return;
    }

    resultBox.textContent = result.interpretation
    ? `Status: ${result.run_status}\nVerdict: ${result.interpretation.verdict}\nConfidence: ${result.interpretation.confidence}\n${result.interpretation.summary}`
    : `Status: ${result.run_status}\n${result.user_message ?? result.stop_reason}`;
} catch (error) {
    resultBox.textContent = `Could not reach the API: ${error.message}`;
}
});
