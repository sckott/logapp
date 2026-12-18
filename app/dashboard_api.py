"""JSON endpoints behind the dashboard (``static/index.html``).

    GET /api/entries   - most recent log lines (optionally after a given id,
                         or within a start/end time range)
    GET /api/stats     - bucketed counts, latency and top-N breakdowns

These are the same endpoints, query parameters and response shapes as the
original Postgres-backed dashboard, so ``static/app.js`` is unchanged apart
from the page title. Only the data source differs: a local SQLite file.
"""

from __future__ import annotations

import json
import operator
import re
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from litestar import get
from litestar.datastructures import State
from litestar.exceptions import ValidationException
from litestar.params import FromQuery

from store import LogStore

STATUS_OPS: dict[str, Callable[[int, int], bool]] = {
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
    "==": operator.eq,
    "=": operator.eq,
}

EVENT_ALIASES = {
    "request": "http request",
    "req": "http request",
    "response": "http response",
    "resp": "http response",
}

STATUS_CATEGORIES = ["2xx", "3xx", "4xx", "5xx", "other", "pending"]


# --------------------------------------------------------------------------
# Parsing and filtering helpers
# --------------------------------------------------------------------------


def parse_status_filter(token: str) -> Callable[[Any], bool]:
    token = token.strip()
    m = re.fullmatch(r"([1-5])xx", token, re.IGNORECASE)
    if m:
        digit = m.group(1)
        return lambda code: code is not None and str(code)[0] == digit
    m = re.fullmatch(r"(>=|<=|>|<|==|=)?\s*(\d{3})", token)
    if m:
        op = STATUS_OPS[m.group(1) or "=="]
        num = int(m.group(2))
        return lambda code: code is not None and op(int(code), num)
    raise ValidationException(
        f"invalid status filter {token!r}; use e.g. 200, 4xx, >=400, <500"
    )


def parse_iso_timestamp(value: str) -> float:
    """Parse an ISO 8601 timestamp (as sent by the browser) to epoch seconds.
    Naive timestamps are treated as UTC."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValidationException(f"invalid ISO 8601 timestamp {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def parse_log(raw: str) -> dict | None:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def status_bucket(status_code: Any) -> str:
    try:
        code = int(status_code)
    except (TypeError, ValueError):
        return "other"
    if 200 <= code < 300:
        return "2xx"
    if 300 <= code < 400:
        return "3xx"
    if 400 <= code < 500:
        return "4xx"
    if 500 <= code < 600:
        return "5xx"
    return "other"


def matches_event(event: str | None, wanted: str | None) -> bool:
    if not wanted:
        return True
    wanted = EVENT_ALIASES.get(wanted.strip().lower(), wanted.strip().lower())
    return (event or "").lower() == wanted


def get_header(entry: dict, name: str) -> Any:
    return (entry.get("headers") or {}).get(name.lower())


def get_content_type(entry: dict) -> Any:
    ct = get_header(entry, "content-type")
    if ct:
        return ct
    raw = entry.get("content_type")
    if isinstance(raw, (list, tuple)) and raw and raw[0]:
        return raw[0]
    return None


def get_user_agent(entry: dict) -> Any:
    return get_header(entry, "user-agent")


def entry_matches(
    entry: dict,
    *,
    method: str | None,
    path_contains: str | None,
    level: str | None,
    event: str | None,
    status_filter: Callable[[Any], bool] | None,
    request_id: str | None,
) -> bool:
    if request_id and entry.get("request_id") != request_id:
        return False
    if method and (entry.get("method") or "").upper() != method.upper():
        return False
    if path_contains and path_contains not in (entry.get("path") or ""):
        return False
    if level and (entry.get("level") or "").lower() != level.lower():
        return False
    if not matches_event(entry.get("event"), event):
        return False
    if status_filter:
        return bool(status_filter(entry.get("status_code")))
    return True


def stats_entry_matches(
    entry: dict,
    *,
    path_contains: str | None,
    status_filter: Callable[[Any], bool] | None,
    user_agent_contains: str | None,
) -> bool:
    """Per-entry filter for /api/stats. Applied to each side of a
    request/response pair; the pair is kept if either side matches (see the
    pairing logic in ``get_stats``)."""
    if path_contains and path_contains not in (entry.get("path") or ""):
        return False
    if status_filter and not status_filter(entry.get("status_code")):
        return False
    if user_agent_contains:
        ua = get_user_agent(entry) or ""
        if user_agent_contains.lower() not in ua.lower():
            return False
    return True


def percentile(sorted_values: list[float], pct: float) -> float | None:
    """Linear-interpolated percentile of an already-sorted list."""
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return round(sorted_values[0], 1)
    rank = (pct / 100) * (len(sorted_values) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_values) - 1)
    value = sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (rank - lo)
    return round(value, 1)


def iso_from_epoch(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()


# --------------------------------------------------------------------------
# /api/entries
# --------------------------------------------------------------------------


@get("/api/entries", sync_to_thread=True, opt={"skip_logging": True})
def get_entries(
    state: State,
    since_id: FromQuery[int] = 0,
    limit: FromQuery[int] = 100,
    method: FromQuery[str | None] = None,
    path: FromQuery[str | None] = None,
    level: FromQuery[str | None] = None,
    event: FromQuery[str | None] = None,
    status: FromQuery[str | None] = None,
    request_id: FromQuery[str | None] = None,
    user_agent: FromQuery[str | None] = None,
    start: FromQuery[str | None] = None,
    end: FromQuery[str | None] = None,
) -> dict[str, Any]:
    """Most recent matching log lines, oldest first.

    Live polling uses ``since_id`` (incremental) or the default "latest N".
    Historical browsing uses ``start``/``end`` (ISO 8601) and takes
    precedence over ``since_id``.
    """
    store: LogStore = state.store
    limit = max(1, min(limit, 1000))
    since_id = max(0, since_id)
    status_filter = parse_status_filter(status) if status else None

    if start or end:
        where, params = [], []
        if start:
            where.append("log_time >= ?")
            params.append(parse_iso_timestamp(start))
        if end:
            where.append("log_time <= ?")
            params.append(parse_iso_timestamp(end))
        rows = store.query(
            "SELECT id, log_time, log FROM ("
            "  SELECT id, log_time, log FROM log_entries"
            f"  WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?"
            ") ORDER BY id ASC",
            [*params, limit],
        )
    elif since_id > 0:
        rows = store.query(
            "SELECT id, log_time, log FROM log_entries "
            "WHERE id > ? ORDER BY id ASC LIMIT ?",
            [since_id, limit],
        )
    else:
        rows = store.query(
            "SELECT id, log_time, log FROM ("
            "  SELECT id, log_time, log FROM log_entries ORDER BY id DESC LIMIT ?"
            ") ORDER BY id ASC",
            [limit],
        )
    max_id = store.query("SELECT COALESCE(MAX(id), 0) FROM log_entries")[0][0]

    # Responses don't carry a User-Agent header; only the request line does.
    # Rows are id-ascending and a request always precedes its response, so one
    # forward pass lets each response borrow its request's user agent when
    # both are in this batch.
    parsed: list[tuple[int, float, dict]] = []
    request_user_agents: dict[str, Any] = {}
    for row_id, log_time, raw in rows:
        entry = parse_log(raw)
        if entry is None:
            continue
        parsed.append((row_id, log_time, entry))
        rid = entry.get("request_id")
        if rid and (entry.get("event") or "").lower() != "http response":
            ua = get_user_agent(entry)
            if ua:
                request_user_agents[rid] = ua

    entries = []
    for row_id, log_time, entry in parsed:
        if not entry_matches(
            entry,
            method=method,
            path_contains=path,
            level=level,
            event=event,
            status_filter=status_filter,
            request_id=request_id,
        ):
            continue
        rid = entry.get("request_id")
        effective_ua = get_user_agent(entry) or (
            request_user_agents.get(rid) if rid else None
        )
        if user_agent and (
            not effective_ua or user_agent.lower() not in effective_ua.lower()
        ):
            continue
        entries.append(
            {
                "id": row_id,
                "time": iso_from_epoch(log_time),
                "level": entry.get("level"),
                "event": entry.get("event"),
                "method": entry.get("method"),
                "path": entry.get("path"),
                "status_code": entry.get("status_code"),
                "request_id": rid,
                "content_type": get_content_type(entry),
                "user_agent": effective_ua,
                "duration_ms": entry.get("duration_ms"),
            }
        )

    return {"entries": entries, "max_id": max_id}


# --------------------------------------------------------------------------
# /api/stats
# --------------------------------------------------------------------------


@get("/api/stats", sync_to_thread=True, opt={"skip_logging": True})
def get_stats(
    state: State,
    window_minutes: FromQuery[int] = 15,
    bucket_seconds: FromQuery[int] = 30,
    max_rows: FromQuery[int] = 20000,
    path: FromQuery[str | None] = None,
    status: FromQuery[str | None] = None,
    user_agent: FromQuery[str | None] = None,
) -> dict[str, Any]:
    # Bounds cover the History tab (up to 30 days, day-sized buckets) as well
    # as the Live tab's small defaults.
    window_minutes = max(1, min(window_minutes, 30 * 24 * 60))
    bucket_seconds = max(5, min(bucket_seconds, 24 * 3600))
    max_rows = max(100, min(max_rows, 300000))
    status_filter = parse_status_filter(status) if status else None
    window_seconds = window_minutes * 60

    store: LogStore = state.store
    now = time.time()
    rows = store.query(
        "SELECT id, log_time, log FROM log_entries "
        "WHERE log_time >= ? ORDER BY id ASC LIMIT ?",
        [now - window_seconds, max_rows],
    )

    window_start = now - window_seconds
    bucket_count = max(1, int(window_seconds / bucket_seconds))
    buckets: list[dict[str, Any]] = [
        {
            "t": iso_from_epoch(window_start + i * bucket_seconds),
            "count": 0,
            "status": {key: 0 for key in STATUS_CATEGORIES},
            "latency_total": 0.0,
            "latency_count": 0,
        }
        for i in range(bucket_count)
    ]

    def bucket_index(log_time: float) -> int | None:
        idx = int((log_time - window_start) // bucket_seconds)
        return idx if 0 <= idx < bucket_count else None

    # Pair each request with its response by request_id, so filtering on a
    # response-only field (status code) keeps the request's user agent, and
    # filtering on a request-only field (user agent) keeps the response's
    # status and latency.
    pairs: dict[str, dict[str, Any]] = {}
    for row_id, log_time, raw in rows:
        entry = parse_log(raw)
        if entry is None:
            continue
        request_id = entry.get("request_id") or f"__solo_{row_id}"
        slot = pairs.setdefault(request_id, {"req": None, "resp": None})
        is_response = (entry.get("event") or "").lower() == "http response"
        slot["resp" if is_response else "req"] = (entry, log_time)

    status_breakdown: Counter[str] = Counter()
    method_breakdown: Counter[str] = Counter()
    level_breakdown: Counter[str] = Counter()
    total = 0
    error_total = 0
    latency_sum = 0.0
    latencies: list[float] = []
    path_stats: dict[str, dict[str, Any]] = {}
    ua_stats: dict[str, dict[str, Any]] = {}

    for slot in pairs.values():
        req_entry, req_time = slot["req"] or (None, None)
        resp_entry, resp_time = slot["resp"] or (None, None)

        def matches(e: dict | None) -> bool:
            return e is not None and stats_entry_matches(
                e,
                path_contains=path,
                status_filter=status_filter,
                user_agent_contains=user_agent,
            )

        if not (matches(req_entry) or matches(resp_entry)):
            continue

        base = req_entry or resp_entry
        if base is None:
            continue
        level_breakdown[(base.get("level") or "unknown").lower()] += 1
        effective_path = base.get("path")
        effective_ua = (get_user_agent(req_entry) if req_entry else None) or (
            get_user_agent(resp_entry) if resp_entry else None
        )
        primary_time = req_time if req_time is not None else resp_time
        idx = bucket_index(primary_time) if primary_time is not None else None

        total += 1
        if idx is not None:
            buckets[idx]["count"] += 1
        if req_entry:
            method_breakdown[(req_entry.get("method") or "?").upper()] += 1

        bucket_key = (
            status_bucket(resp_entry.get("status_code")) if resp_entry else "pending"
        )
        status_breakdown[bucket_key] += 1
        is_error = bucket_key in ("4xx", "5xx")
        if is_error:
            error_total += 1
        if idx is not None:
            buckets[idx]["status"][bucket_key] += 1

        ps = None
        if effective_path:
            ps = path_stats.setdefault(
                effective_path,
                {
                    "count": 0,
                    "error_count": 0,
                    "latency_total": 0.0,
                    "latency_count": 0,
                },
            )
            ps["count"] += 1
            ps["error_count"] += is_error
        if effective_ua:
            us = ua_stats.setdefault(effective_ua, {"count": 0, "error_count": 0})
            us["count"] += 1
            us["error_count"] += is_error

        if resp_entry is not None:
            duration_ms = resp_entry.get("duration_ms")
            if isinstance(duration_ms, (int, float)) and duration_ms >= 0:
                latency_sum += duration_ms
                latencies.append(duration_ms)
                if idx is not None:
                    buckets[idx]["latency_total"] += duration_ms
                    buckets[idx]["latency_count"] += 1
                if ps is not None:
                    ps["latency_total"] += duration_ms
                    ps["latency_count"] += 1

    for b in buckets:
        b["avg_latency_ms"] = (
            round(b["latency_total"] / b["latency_count"], 1)
            if b["latency_count"]
            else None
        )
        del b["latency_total"]
        del b["latency_count"]

    latencies.sort()

    def rate(errors: int, count: int) -> float:
        return round(100 * errors / count, 1) if count else 0.0

    top_paths = [
        {
            "path": p,
            "count": v["count"],
            "error_count": v["error_count"],
            "error_rate": rate(v["error_count"], v["count"]),
            "avg_latency_ms": (
                round(v["latency_total"] / v["latency_count"], 1)
                if v["latency_count"]
                else None
            ),
        }
        for p, v in sorted(
            path_stats.items(), key=lambda kv: kv[1]["count"], reverse=True
        )[:15]
    ]

    top_user_agents = sorted(
        (
            {
                "user_agent": ua,
                "count": v["count"],
                "error_count": v["error_count"],
                "error_rate": rate(v["error_count"], v["count"]),
            }
            for ua, v in ua_stats.items()
        ),
        key=lambda x: x["count"],
        reverse=True,
    )[:15]

    return {
        "window_minutes": window_minutes,
        "bucket_seconds": bucket_seconds,
        "generated_at": iso_from_epoch(now),
        "buckets": buckets,
        "status_breakdown": dict(status_breakdown),
        "method_breakdown": dict(method_breakdown),
        "level_breakdown": dict(level_breakdown),
        "total": total,
        "error_total": error_total,
        "avg_latency_ms": round(latency_sum / len(latencies), 1) if latencies else None,
        "latency_percentiles": {
            "p50": percentile(latencies, 50),
            "p95": percentile(latencies, 95),
            "p99": percentile(latencies, 99),
        },
        "top_paths": top_paths,
        "top_user_agents": top_user_agents,
    }
