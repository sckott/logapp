"""ASGI middleware that records one request line and one response line per
HTTP call.

Request line:   event="HTTP Request",  method, path, headers, request_id
Response line:  event="HTTP Response", method, path, status_code, duration_ms,
                request_id (same as the request's)

Lines are written to the SQLite ``LogStore`` and also emitted as JSON on the
``logapp.access`` logger, so the same data shows up in the terminal.

Handlers that set ``opt={"skip_logging": True}`` are not logged. The
dashboard's own routes use this; otherwise its polling would drown out the
traffic you actually want to look at.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any
from urllib.parse import unquote_plus

from litestar.enums import ScopeType
from litestar.middleware import ASGIMiddleware
from litestar.types import ASGIApp, Message, Receive, Scope, Send

from store import LogStore

access_logger = logging.getLogger("logapp.access")

# Never persist credentials, even in a local demo database. A header or query
# parameter is redacted when its name contains any of these (case-insensitive),
# e.g. Authorization, Cookie, X-Api-Key, X-Auth-Token, ?access_token=, ?apikey=.
SENSITIVE_NAME_PARTS = (
    "auth",
    "cookie",
    "token",
    "secret",
    "key",
    "session",
    "passw",
    "credential",
    "signature",
)
REDACTED = "[redacted]"


def _is_sensitive(name: str) -> bool:
    name = name.lower()
    return any(part in name for part in SENSITIVE_NAME_PARTS)


def _level_for(status_code: int) -> str:
    if status_code >= 500:
        return "error"
    if status_code >= 400:
        return "warning"
    return "info"


def _headers(scope: Scope) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_name, raw_value in scope.get("headers", []):
        name = raw_name.decode("latin-1").lower()
        out[name] = REDACTED if _is_sensitive(name) else raw_value.decode("latin-1")
    return out


def _redact_query(query: str) -> str:
    """Replace the values of sensitive query parameters, leaving everything
    else exactly as the client sent it."""
    parts = []
    for pair in query.split("&"):
        name, sep, _ = pair.partition("=")
        if sep and _is_sensitive(unquote_plus(name)):
            pair = f"{name}={REDACTED}"
        parts.append(pair)
    return "&".join(parts)


class RequestLoggingMiddleware(ASGIMiddleware):
    scopes = (ScopeType.HTTP,)
    exclude_opt_key = "skip_logging"

    def __init__(self, store: LogStore | None = None) -> None:
        # Normally the store is looked up from app state at request time, so
        # the middleware can be built before the app (and its DB) exists.
        self._store = store

    @staticmethod
    def _emit(store: LogStore, entry: dict[str, Any]) -> None:
        store.write(entry)
        access_logger.info(json.dumps(entry, separators=(",", ":")))

    async def handle(
        self, scope: Scope, receive: Receive, send: Send, next_app: ASGIApp
    ) -> None:
        # `scopes` already limits this to HTTP; the check narrows `scope` to
        # HTTPScope so `scope["method"]` type-checks.
        if scope["type"] != ScopeType.HTTP:
            await next_app(scope, receive, send)
            return
        store: LogStore = self._store or scope["app"].state.store
        request_id = str(uuid.uuid4())
        method = scope["method"]
        path = scope["path"]
        headers = _headers(scope)
        content_type = headers.get("content-type")

        request_entry: dict[str, Any] = {
            "level": "info",
            "event": "HTTP Request",
            "request_id": request_id,
            "method": method,
            "path": path,
            "headers": headers,
            "content_type": [content_type, {}] if content_type else None,
        }
        query = scope.get("query_string", b"").decode("latin-1")
        if query:
            request_entry["query"] = _redact_query(query)
        self._emit(store, request_entry)

        started = time.perf_counter()
        status_code: int | None = None
        logged_response = False

        def log_response(code: int) -> None:
            nonlocal logged_response
            if logged_response:
                return
            logged_response = True
            self._emit(
                store,
                {
                    "level": _level_for(code),
                    "event": "HTTP Response",
                    "request_id": request_id,
                    "method": method,
                    "path": path,
                    "status_code": code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)
            # Log once the last body chunk is out, so duration_ms covers the
            # whole response and not only time-to-first-byte.
            if (
                message["type"] == "http.response.body"
                and not message.get("more_body", False)
                and status_code is not None
            ):
                log_response(status_code)

        try:
            await next_app(scope, receive, send_wrapper)
        except Exception:
            # Litestar turns handler errors into 500 responses before they get
            # here. This only fires for failures outside a handler.
            log_response(status_code or 500)
            raise
