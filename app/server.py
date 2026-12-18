"""logapp: a small web app that logs its own traffic and serves a dashboard
for looking at those logs.

Everything runs in this one process and no remote services are involved:

    sample routes   /health, /items, /items/{id}, /slow, /flaky
    middleware      writes a request line and a response line per call
                    into a local SQLite file (``logs.db``)
    dashboard       GET /            the Live and History views
                    GET /api/entries and GET /api/stats (JSON)
    traffic         a background task sends itself random requests so there
                    is always something to look at (LOGAPP_TRAFFIC=0 to stop)

Run it with:

    uv run app/server.py

then open http://127.0.0.1:8000. Environment variables:

    PORT             port to listen on (default 8000)
    LOGAPP_DB        path of the SQLite file (default ./logs.db)
    LOGAPP_TRAFFIC   set to 0 to disable the built-in traffic generator
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
from pathlib import Path
from typing import Any

from litestar import Litestar, get, post
from litestar.datastructures import State
from litestar.exceptions import NotFoundException
from litestar.params import FromPath, JSONBody
from litestar.response import File
from litestar.static_files import create_static_files_router

import traffic
from dashboard_api import get_entries, get_stats
from logging_middleware import RequestLoggingMiddleware
from store import LogStore

ROOT_DIR = Path(__file__).parent.parent
STATIC_DIR = ROOT_DIR / "static"
DB_PATH = Path(os.environ.get("LOGAPP_DB") or ROOT_DIR / "logs.db")
PORT = int(os.environ.get("PORT", "8000"))
RETENTION_DAYS = 30  # the History tab's widest range

# --------------------------------------------------------------------------
# Sample application: a tiny in-memory "items" API
# --------------------------------------------------------------------------

ITEMS: dict[int, dict[str, Any]] = {
    1: {"id": 1, "name": "sprocket"},
    2: {"id": 2, "name": "gear"},
    3: {"id": 3, "name": "flange"},
}


@get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@get("/items")
async def list_items() -> list[dict[str, Any]]:
    return list(ITEMS.values())


@get("/items/{item_id:int}")
async def get_item(item_id: FromPath[int]) -> dict[str, Any]:
    try:
        return ITEMS[item_id]
    except KeyError:
        raise NotFoundException(f"item {item_id} not found") from None


@post("/items")
async def create_item(data: JSONBody[dict[str, str]]) -> dict[str, Any]:
    item = {"id": max(ITEMS, default=0) + 1, "name": data["name"]}
    ITEMS[item["id"]] = item
    return item


@get("/slow")
async def slow() -> dict[str, str]:
    await asyncio.sleep(random.uniform(0.2, 1.0))
    return {"status": "finally"}


@get("/flaky")
async def flaky() -> dict[str, str]:
    if random.random() < 0.3:
        raise RuntimeError("simulated failure")
    return {"status": "ok"}


# --------------------------------------------------------------------------
# Dashboard (static page). Marked skip_logging so viewing it doesn't add noise.
# --------------------------------------------------------------------------


@get("/", sync_to_thread=False, opt={"skip_logging": True})
def index() -> File:
    return File(
        path=STATIC_DIR / "index.html",
        media_type="text/html",
        content_disposition_type="inline",
    )


static_router = create_static_files_router(
    path="/static", directories=[STATIC_DIR], opt={"skip_logging": True}
)

# --------------------------------------------------------------------------
# App wiring
# --------------------------------------------------------------------------


async def startup(app: Litestar) -> None:
    app.state.store = LogStore(DB_PATH)
    app.state.store.prune(RETENTION_DAYS)
    if os.environ.get("LOGAPP_TRAFFIC", "1") != "0":
        app.state.traffic_task = asyncio.create_task(
            traffic.run(f"http://127.0.0.1:{PORT}")
        )


async def shutdown(app: Litestar) -> None:
    task: asyncio.Task | None = getattr(app.state, "traffic_task", None)
    if task is not None:
        task.cancel()
    store: LogStore | None = getattr(app.state, "store", None)
    if store is not None:
        store.close()


# Print each log line to the terminal as JSON, as well as saving it.
logging.basicConfig(level=logging.INFO, format="%(message)s")
logging.getLogger("httpx2").setLevel(logging.WARNING)

app = Litestar(
    route_handlers=[
        health,
        list_items,
        get_item,
        create_item,
        slow,
        flaky,
        index,
        get_entries,
        get_stats,
        static_router,
    ],
    middleware=[RequestLoggingMiddleware()],
    logging_config=None,  # keep Litestar from reformatting the JSON log lines
    state=State({}),
    on_startup=[startup],
    on_shutdown=[shutdown],
)


if __name__ == "__main__":
    import uvicorn

    # uvicorn's own access log is turned off: the middleware already logs
    # every request, in a structured form.
    uvicorn.run(app, host="127.0.0.1", port=PORT, access_log=False)
