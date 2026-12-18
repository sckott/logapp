import importlib
import json
import sys
from pathlib import Path

import pytest
from litestar.testing import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "app"))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LOGAPP_DB", str(tmp_path / "logs.db"))
    monkeypatch.setenv("LOGAPP_TRAFFIC", "0")
    import server

    importlib.reload(server)
    with TestClient(server.app) as c:
        yield c


def entries(client, **params):
    r = client.get("/api/entries", params={"limit": 500, **params})
    assert r.status_code == 200
    return r.json()["entries"]


def test_requests_are_logged_as_pairs(client):
    assert client.get("/items", headers={"User-Agent": "tester/1"}).status_code == 200
    assert client.get("/items/999").status_code == 404

    rows = entries(client)
    assert [e["event"] for e in rows] == [
        "HTTP Request",
        "HTTP Response",
        "HTTP Request",
        "HTTP Response",
    ]
    first_resp = rows[1]
    assert first_resp["request_id"] == rows[0]["request_id"]
    assert first_resp["status_code"] == 200
    assert first_resp["user_agent"] == "tester/1"  # borrowed from the request
    assert first_resp["duration_ms"] >= 0
    assert rows[3]["status_code"] == 404


def test_dashboard_traffic_is_not_logged(client):
    client.get("/")
    client.get("/static/app.js")
    client.get("/api/stats")
    assert entries(client) == []


def test_chart_js_is_served_locally(client):
    assert "https://" not in client.get("/").text
    r = client.get("/static/vendor/chartjs/chart.umd.js")
    assert r.status_code == 200
    assert "Chart.js v4.4.7" in r.text


def test_server_errors_are_logged(client):
    for _ in range(40):  # /flaky fails ~30% of the time
        client.get("/flaky")
    assert any(e["status_code"] == 500 for e in entries(client, event="response"))


def test_sensitive_headers_and_query_params_are_redacted(client):
    client.get(
        "/health?access_token=q-hidden&page=2&API_KEY=k-hidden",
        headers={
            "Authorization": "Bearer h-hidden",
            "X-Api-Key": "x-hidden",
            "X-Auth-Token": "t-hidden",
            "User-Agent": "tester/1",
        },
    )
    rows = client.app.state.store.query("SELECT log FROM log_entries")
    assert all("hidden" not in raw for (raw,) in rows)

    request = json.loads(rows[0][0])
    assert request["headers"]["x-api-key"] == "[redacted]"
    assert request["headers"]["user-agent"] == "tester/1"
    assert request["query"] == "access_token=[redacted]&page=2&API_KEY=[redacted]"


def test_filters_and_stats(client):
    client.get("/items", headers={"User-Agent": "alpha"})
    client.get("/items/999", headers={"User-Agent": "beta"})
    client.get("/items/999", headers={"User-Agent": "beta"})

    only_404 = entries(client, event="response", status="404")
    assert len(only_404) == 2

    stats = client.get("/api/stats", params={"window_minutes": 5}).json()
    assert stats["total"] == 3
    assert stats["error_total"] == 2
    assert stats["status_breakdown"] == {"2xx": 1, "4xx": 2}
    assert sum(b["count"] for b in stats["buckets"]) == 3
    assert stats["latency_percentiles"]["p50"] is not None

    beta = client.get("/api/stats", params={"user_agent": "beta"}).json()
    assert beta["total"] == 2
    assert beta["top_user_agents"][0]["user_agent"] == "beta"


def test_bad_filter_is_a_400(client):
    assert client.get("/api/stats", params={"status": "oops"}).status_code == 400
    assert client.get("/api/entries", params={"start": "nope"}).status_code == 400


def test_history_range(client):
    client.get("/health")
    r = client.get(
        "/api/entries",
        params={"start": "2000-01-01T00:00:00Z", "end": "2000-01-02T00:00:00Z"},
    )
    assert r.json()["entries"] == []
