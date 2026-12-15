from pathlib import Path

from fastapi.testclient import TestClient

from demo.services.alert_sink import build

PAYLOAD = {
    "status": "firing",
    "alerts": [{"labels": {"alertname": "HighErrorRate", "service": "payments"}}],
}


def test_stores_lists_and_clears_alerts(tmp_path: Path) -> None:
    log = tmp_path / "alerts.jsonl"
    client = TestClient(build(log))

    assert client.post("/alerts", json=PAYLOAD).status_code == 202
    stored = client.get("/alerts").json()
    assert stored[0]["payload"] == PAYLOAD
    assert log.read_text().count("\n") == 1

    assert client.delete("/alerts").status_code == 204
    assert client.get("/alerts").json() == []


def test_health() -> None:
    assert TestClient(build()).get("/health").json()["status"] == "ok"
