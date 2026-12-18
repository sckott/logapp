"""Fill the log database with synthetic past traffic, so the History tab has
something to show on a fresh checkout.

    uv run app/seed.py                 # add 7 days of traffic
    uv run app/seed.py --days 14       # add 14 days
    uv run app/seed.py --reset         # empty the table first

The entries use the same shape the middleware writes. Traffic follows a
daily rhythm (busier in the day), plus a 90-minute incident with slower
responses and more errors, so there is a bump to find in the charts.
"""

from __future__ import annotations

import argparse
import math
import os
import random
import time
import uuid
from pathlib import Path

from store import LogStore
from traffic import ACTIONS, USER_AGENTS

DB_PATH = Path(os.environ.get("LOGAPP_DB") or Path(__file__).parent.parent / "logs.db")

BASE_LATENCY_MS = {
    "/health": 2,
    "/items": 8,
    "/items/1": 6,
    "/items/2": 6,
    "/items/999": 5,
    "/slow": 600,
    "/flaky": 10,
}


def status_for(method: str, path: str, body: dict | None, incident: bool) -> int:
    if path == "/items/999":
        return 404
    if method == "POST":
        return 201 if body and "name" in body else 400
    if path == "/flaky":
        return 500 if random.random() < (0.7 if incident else 0.3) else 200
    if incident and random.random() < 0.25:
        return 500
    return 200


def make_pair(ts: float, incident: bool) -> list[tuple[float, dict]]:
    method, path, _, body = random.choices(ACTIONS, weights=[a[2] for a in ACTIONS])[0]
    agent = random.choices(
        [ua for ua, _ in USER_AGENTS], weights=[w for _, w in USER_AGENTS]
    )[0]
    request_id = str(uuid.uuid4())
    status = status_for(method, path, body, incident)
    base = BASE_LATENCY_MS[path] * (4 if incident else 1)
    duration = round(max(0.5, random.lognormvariate(math.log(base), 0.35)), 1)

    headers = {"user-agent": agent, "accept": "*/*"}
    if body is not None:
        headers["content-type"] = "application/json"
    request = {
        "level": "info",
        "event": "HTTP Request",
        "request_id": request_id,
        "method": method,
        "path": path,
        "headers": headers,
        "content_type": ["application/json", {}] if body is not None else None,
    }
    response = {
        "level": "error" if status >= 500 else "warning" if status >= 400 else "info",
        "event": "HTTP Response",
        "request_id": request_id,
        "method": method,
        "path": path,
        "status_code": status,
        "duration_ms": duration,
    }
    return [(ts, request), (ts + duration / 1000, response)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--days", type=float, default=7)
    parser.add_argument("--reset", action="store_true", help="empty the table first")
    parser.add_argument("--seed", type=int, default=None, help="random seed")
    args = parser.parse_args()

    if args.seed is not None:
        random.seed(args.seed)

    store = LogStore(DB_PATH)
    if args.reset:
        store.clear()

    now = time.time()
    start = now - args.days * 86400
    # Put the incident at 14:00 UTC (near the daily peak) on the third day.
    incident_start = (start // 86400 + 2) * 86400 + 14 * 3600 if args.days > 3 else None
    rows: list[tuple[float, dict]] = []

    # Walk forward in 1-minute steps. Requests per minute follow a daily sine
    # wave (peak mid-afternoon UTC) plus noise.
    ts = start
    while ts < now - 60:
        hour = (ts % 86400) / 3600
        load = 0.55 + 0.45 * math.sin((hour - 9) / 24 * 2 * math.pi)
        in_incident = (
            incident_start is not None and incident_start <= ts < incident_start + 5400
        )
        for _ in range(
            max(0, round(random.gauss(6 * load * (2 if in_incident else 1), 1.5)))
        ):
            rows.extend(make_pair(ts + random.uniform(0, 59), in_incident))
        ts += 60

    rows.sort(key=lambda r: r[0])
    store.write_many(rows)
    store.close()
    print(f"Wrote {len(rows):,} log lines ({len(rows) // 2:,} requests) to {DB_PATH}")


if __name__ == "__main__":
    main()
