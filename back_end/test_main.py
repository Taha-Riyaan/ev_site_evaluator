from types import SimpleNamespace

from fastapi.testclient import TestClient

from agent1.models import FinalOutput
from back_end.main import app


def test_frontend_is_served_from_root():
    client = TestClient(app)
    response = client.get("/")

    assert response.status_code == 200
    assert "<title>EV Site Evaluator</title>" in response.text
    assert client.get("/styles.css").status_code == 200
    assert client.get("/script.js").status_code == 200


def test_create_evaluation_returns_final_output(monkeypatch):
    received = []
    final_output = FinalOutput(
        run_id="api-test",
        run_status="stopped",
        needs_review=False,
        notices=["not_reviewed"],
        stop_reason="not_three_phase",
        user_message="Only three-phase stations are supported.",
        run_folder="api-test",
        steps=1,
    )

    async def fake_run_evaluation(request):
        received.append(request)
        return SimpleNamespace(final_output=final_output)

    monkeypatch.setattr("back_end.main.run_evaluation", fake_run_evaluation)
    response = TestClient(app).post(
        "/api/evaluations",
        json={
            "mode": "developer",
            "bus": "60",
            "station_profile": {
                "station_type": "dc_fast",
                "ports": 4,
                "kw_per_port": 150,
            },
        },
    )

    assert response.status_code == 200
    assert response.json()["run_id"] == "api-test"
    assert response.json()["stop_reason"] == "not_three_phase"
    assert received[0].bus == "60"
    assert received[0].station_profile.total_kw == 600


def test_create_evaluation_rejects_invalid_request_without_running(monkeypatch):
    async def unexpected_run(_request):
        raise AssertionError("Invalid requests must not start an evaluation")

    monkeypatch.setattr("back_end.main.run_evaluation", unexpected_run)
    response = TestClient(app).post(
        "/api/evaluations",
        json={
            "mode": "developer",
            "station_profile": {
                "station_type": "dc_fast",
                "ports": 4,
                "kw_per_port": 150,
            },
        },
    )

    assert response.status_code == 422
