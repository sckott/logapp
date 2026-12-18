# logapp

A small [Litestar](https://litestar.dev/) based web app that logs its own traffic and serves a dashboard for looking at those logs. It needs no database server, credentials, or network access.

The purpose of this app is to demonstrate a vibe coded app for viewing logs from other apps/services.

Everything runs in one process:

- **Sample API** (`/health`, `/items`, `/items/{id}`, `/slow`, `/flaky`) that produces logs, including 404s, 400s, 500s, and slow responses.
- **Logging middleware** that writes a structured request line and response line for every call to a local SQLite file (`logs.db`) and to the terminal.
- **Dashboard** at `/` with a Live tab (recent window, auto-refresh) and a History tab (up to 30 days, percentiles, top paths and user agents).
- **Traffic generator** that sends the app random requests in the background, so the Live tab has data right away.

## Run it

Dependencies are managed with [`uv`](https://docs.astral.sh/uv/).

```sh
make run
```

Open http://127.0.0.1:8000. The Live tab fills in within a few seconds.

To also fill the History tab with a week of synthetic traffic (including a 90-minute incident to find in the charts):

```sh
make demo
```

`make demo` empties `logs.db` before seeding. `uv run app/seed.py --days 14` adds data without emptying it.

### Configuration

| Variable         | Default                       | Purpose                                      |
| ---------------- | ----------------------------- | -------------------------------------------- |
| `PORT`           | `8000`                        | Port to listen on                            |
| `LOGAPP_DB`      | `logs.db` in the project root | SQLite file for log entries                  |
| `LOGAPP_TRAFFIC` | `1`                           | Set to `0` to turn off the traffic generator |

With the generator off, send your own requests and watch them appear:

```sh
LOGAPP_TRAFFIC=0 uv run app/server.py
# in another terminal:
uv run python -c "import httpx2; print(httpx2.get('http://127.0.0.1:8000/items/999').status_code)"
```

## How it works

| File                        | Role                                                       |
| --------------------------- | ---------------------------------------------------------- |
| `app/server.py`             | Sample routes, dashboard page, and app wiring              |
| `app/logging_middleware.py` | ASGI middleware that writes the request and response lines |
| `app/store.py`              | SQLite table of `(id, log_time, log JSON)`                 |
| `app/dashboard_api.py`      | `/api/entries` and `/api/stats`                            |
| `app/traffic.py`            | Background random-request generator                        |
| `app/seed.py`               | Synthetic history for the History tab                      |
| `static/`                   | Dashboard HTML, CSS, and JS                                |
| `static/vendor/chartjs/`    | Chart.js 4.4.7 (MIT), so the dashboard works offline       |
| `tests/`                    | pytest suite                                               |

Each request produces two JSON lines that share a `request_id`:

```json
{"level":"info","event":"HTTP Request","request_id":"…","method":"GET","path":"/items","headers":{"user-agent":"curl/8.7.1"},"content_type":null}
{"level":"info","event":"HTTP Response","request_id":"…","method":"GET","path":"/items","status_code":200,"duration_ms":0.4}
```

The response line is written after the last body chunk is sent, so `duration_ms` covers the whole response. Status 4xx logs at `warning` and 5xx at `error`.

Things worth knowing:

- The dashboard's own routes (`/`, `/static/*`, `/api/*`) are marked `opt={"skip_logging": True}`. Otherwise its polling would dominate the log.
- A header or query parameter is stored as `[redacted]` when its name contains `auth`, `cookie`, `token`, `secret`, `key`, `session`, `passw`, `credential`, or `signature` (case-insensitive). That covers `Authorization`, `Cookie`, `X-Api-Key`, `?access_token=` and the like, but a secret under some other name is stored as sent. Adjust `SENSITIVE_NAME_PARTS` in `app/logging_middleware.py` to fit your app.
- The middleware writes to SQLite synchronously on the event loop. That takes well under a millisecond for a demo, but a high-traffic service should use a queue and a writer thread.
- On startup, entries older than 30 days (the History tab's widest range) are deleted.
- Litestar's own logging config is disabled so the terminal shows plain JSON lines. uvicorn's access log is off because the middleware already logs each request.

## Using it in your own app

> [!WARNING]
> The dashboard (`/`) and its API (`/api/entries`, `/api/stats`) have no authentication. That is fine for the demo, which only listens on `127.0.0.1`, so only your machine can reach it. If you do anything other than run it locally, such as deploying it, binding it to another address, or adding the dashboard to your own app, put authentication in front of those routes first. Otherwise anyone who can reach the server can read your traffic logs.

Copy `app/store.py` and `app/logging_middleware.py`, create a `LogStore` in your app's startup hook as `app.state.store`, and add `RequestLoggingMiddleware()` to `middleware=[...]`. Add `app/dashboard_api.py` and `static/` to get the dashboard.

## Development

```sh
make test
make lint-check
make format-check
```

## API

- `GET /api/entries` returns recent log lines, oldest first. Filters: `method`, `path`, `level`, `event` (`request` or `response`), `status` (`200`, `4xx`, `>=400`), `request_id`, `user_agent`. Use `since_id` and `limit` for incremental polling, or `start` and `end` (ISO 8601) for a time range.
- `GET /api/stats` returns bucketed counts by status category, average latency per bucket, p50/p95/p99, status/method/level breakdowns, and top paths and user agents. Parameters: `window_minutes` (up to 30 days), `bucket_seconds`, `max_rows`, and the `path`, `status`, `user_agent` filters.

Invalid filter values return `400`.
