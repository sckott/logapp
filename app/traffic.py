"""Background traffic generator.

Sends a steady, randomized trickle of real HTTP requests to the app's own
sample endpoints, so the Live tab has something to show without anyone
having to click around. Disable it with ``LOGAPP_TRAFFIC=0``.
"""

from __future__ import annotations

import asyncio
import random

import httpx2

USER_AGENTS = [
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) Safari/605.1.15", 5),
    ("Mozilla/5.0 (X11; Linux x86_64) Firefox/128.0", 3),
    ("python-requests/2.32.3", 3),
    ("curl/8.7.1", 2),
    ("healthcheck-bot/1.0", 2),
]

# (method, path, weight, json body). Weights set how often each is picked.
ACTIONS: list[tuple[str, str, int, dict | None]] = [
    ("GET", "/health", 6, None),
    ("GET", "/items", 10, None),
    ("GET", "/items/1", 5, None),
    ("GET", "/items/2", 4, None),
    ("GET", "/items/999", 2, None),  # 404
    ("POST", "/items", 3, {"name": "widget"}),
    ("POST", "/items", 1, {"nope": True}),  # 400 (validation)
    ("GET", "/slow", 2, None),
    ("GET", "/flaky", 3, None),  # sometimes 500
]


async def run(base_url: str) -> None:
    weights = [a[2] for a in ACTIONS]
    async with httpx2.AsyncClient(base_url=base_url, timeout=10) as client:
        while True:
            method, path, _, body = random.choices(ACTIONS, weights=weights)[0]
            agent = random.choices(
                [ua for ua, _ in USER_AGENTS], weights=[w for _, w in USER_AGENTS]
            )[0]
            try:
                await client.request(
                    method, path, json=body, headers={"User-Agent": agent}
                )
            except httpx2.TransportError:
                # Server not accepting connections yet (startup) or shutting down.
                await asyncio.sleep(0.5)
                continue
            await asyncio.sleep(random.uniform(0.15, 1.2))
