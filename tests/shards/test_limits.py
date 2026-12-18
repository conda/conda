# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import asyncio

import pytest

from conda._private.httpx_session import ProtocolRegistry
from conda._private.shards.limits import OriginLimiter

ORIGIN = "https://repo.example.invalid"


async def peak_concurrency(limiter, origin, n, http_version=None):
    """Run n requests through the limiter; return the most seen at once."""
    active = peak = 0

    async def request():
        nonlocal active, peak
        async with limiter.slot(origin):
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            if http_version:
                await limiter.observe(origin, http_version)
            active -= 1

    await asyncio.gather(*(request() for _ in range(n)))
    return peak


@pytest.mark.parametrize(
    "http_version,expected", [("HTTP/2", 20), ("HTTP/1.1", 4), (None, 1)]
)
def test_capacity_from_observed_protocol(http_version, expected):
    limiter = OriginLimiter(4, 20, ProtocolRegistry())
    peak = asyncio.run(peak_concurrency(limiter, ORIGIN, 50, http_version))
    # the probe runs alone, then everything else up to the limit
    assert peak == expected
    assert limiter.capacity(ORIGIN) == expected


def test_known_origin_skips_probe():
    registry = ProtocolRegistry()
    registry.record(ORIGIN, "HTTP/2")
    limiter = OriginLimiter(4, 20, registry)
    assert limiter.capacity(ORIGIN) == 20
    assert limiter.capacity("https://other.invalid") == 1


def test_observe_records_protocol_once():
    registry = ProtocolRegistry()
    limiter = OriginLimiter(4, 20, registry)

    async def main():
        await limiter.observe(ORIGIN, "HTTP/1.1")
        await limiter.observe(ORIGIN, "HTTP/2")

    asyncio.run(main())
    assert registry.get(ORIGIN) == "HTTP/1.1"
    assert limiter.capacity(ORIGIN) == 4


def test_failed_probe_lets_next_request_probe():
    limiter = OriginLimiter(4, 20, ProtocolRegistry())

    async def main():
        with pytest.raises(OSError):
            async with limiter.slot(ORIGIN):
                raise OSError("connect failed")
        return await peak_concurrency(limiter, ORIGIN, 10, "HTTP/2")

    assert asyncio.run(main()) == 9
