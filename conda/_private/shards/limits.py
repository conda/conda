# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Per-origin concurrency limits that adapt to HTTP/1.1 or HTTP/2.

The connection pool in httpcore2 only has global limits. ``OriginLimiter``
bounds in-flight requests per origin instead:

- An origin with no known protocol gets one request, a probe. httpcore2 opens a
  new connection for every request made while a handshake is still pending, so
  sending a burst first would waste connections on HTTP/2 servers.
- The probe's ``response.http_version`` raises the limit to ``h2_limit`` for
  HTTP/2, or ``h1_limit`` otherwise.
- Origins already in the ``ProtocolRegistry`` (for example, from the shard
  index fetch) skip the probe.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from conda._private.httpx_session import ProtocolRegistry

HTTP2 = "HTTP/2"


class _Origin:
    def __init__(self, capacity: int):
        self.capacity = capacity
        self.in_flight = 0
        self.decided = capacity > 1
        self.condition = asyncio.Condition()


class OriginLimiter:
    """Limit concurrent requests per origin; must be used on one event loop."""

    def __init__(self, h1_limit: int, h2_limit: int, registry: ProtocolRegistry):
        self.h1_limit = max(1, h1_limit)
        self.h2_limit = max(self.h1_limit, h2_limit)
        self.registry = registry
        self._origins: dict[str, _Origin] = {}

    def _limit_for(self, http_version: str | None) -> int:
        if http_version is None:
            return 1
        return self.h2_limit if http_version == HTTP2 else self.h1_limit

    def _origin(self, origin: str) -> _Origin:
        if (state := self._origins.get(origin)) is None:
            state = self._origins[origin] = _Origin(
                self._limit_for(self.registry.get(origin))
            )
        return state

    def capacity(self, origin: str) -> int:
        return self._origin(origin).capacity

    @asynccontextmanager
    async def slot(self, origin: str) -> AsyncIterator[None]:
        state = self._origin(origin)
        async with state.condition:
            await state.condition.wait_for(lambda: state.in_flight < state.capacity)
            state.in_flight += 1
        try:
            yield
        finally:
            async with state.condition:
                state.in_flight -= 1
                state.condition.notify_all()

    async def observe(self, origin: str, http_version: str) -> None:
        """Set the origin's limit from a response; limits only increase."""
        state = self._origin(origin)
        if state.decided:
            return
        state.decided = True
        self.registry.record(origin, http_version)
        async with state.condition:
            state.capacity = max(state.capacity, self._limit_for(http_version))
            state.condition.notify_all()
