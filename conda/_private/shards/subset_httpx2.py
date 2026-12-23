# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Fetch shards with the async httpx2 client, using HTTP/2 when servers offer it.

A single thread runs an asyncio loop. Shard requests received on ``in_queue``
start as tasks right away, so newly discovered dependencies are requested while
others are still in flight. ``OriginLimiter`` bounds concurrency per origin:
one probe request until the protocol is known, then ``h1_limit`` for HTTP/1.1
or ``h2_limit`` for HTTP/2.
"""

from __future__ import annotations

import asyncio
import logging
import queue
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import httpx2
import msgpack

from conda._private.httpx_session import (
    build_async_client,
    httpx_http_errors,
    origin_of,
    protocol_registry,
)

from .cache import AnnotatedRawShard
from .decompression import decompress_shard
from .limits import OriginLimiter
from .misc import _shards_connections, ensure_hex_hashes, exception_to_queue
from .shards import Shards

if TYPE_CHECKING:
    from collections.abc import Sequence
    from queue import SimpleQueue as Queue

    from .cache import ShardCache
    from .shards import ShardBase
    from .subset import NodeId
    from .typing import ShardDict

log = logging.getLogger(__name__)

# Same multiplier as the niquests HTTP/2 prototype: HTTP/2 origins may have
# this many times more requests in flight than HTTP/1.1 origins.
H2_MULTIPLIER = 10


def _limits(shardlikes: Sequence[Shards]) -> tuple[int, int, httpx2.Limits]:
    h1_limit = _shards_connections()
    origins = {origin_of(s.shards_base_url) for s in shardlikes} or {""}
    # Large enough that OriginLimiter, not the pool, decides concurrency.
    pool_size = h1_limit * len(origins)
    return (
        h1_limit,
        h1_limit * H2_MULTIPLIER,
        httpx2.Limits(max_connections=pool_size, max_keepalive_connections=pool_size),
    )


def _network_shardlikes(shardlikes: Sequence[ShardBase]) -> list[Shards]:
    """Return the sharded (network) channels; others are served from memory."""
    network = [s for s in shardlikes if isinstance(s, Shards)]
    for shardlike in network:
        if not shardlike.shards_base_url.startswith(("http://", "https://")):
            raise ValueError(
                f"The httpx2 shard fetcher only supports http(s): {shardlike.url}"
            )
    return network


async def _fetch_loop(
    in_queue: Queue[Sequence[NodeId] | None],
    shard_out_queue: Queue[list[tuple[NodeId, ShardDict]] | Exception],
    cache: ShardCache,
    shardlikes: Sequence[Shards],
    transport: httpx2.AsyncBaseTransport | None = None,
) -> None:
    shardlikes_by_url = {s.url: s for s in shardlikes}
    h1_limit, h2_limit, limits = _limits(shardlikes)
    limiter = OriginLimiter(h1_limit, h2_limit, protocol_registry)
    loop = asyncio.get_running_loop()

    def handle(url: str, node_id: NodeId, data: bytes) -> None:
        log.debug("httpx2 fetch got %s (%s bytes)", url, len(data))
        shard: ShardDict = ensure_hex_hashes(
            msgpack.loads(
                decompress_shard(data, url=node_id.channel, package=node_id.package)
            )
        )  # type: ignore[assignment]
        cache.insert(AnnotatedRawShard(url, node_id.package, data))
        shard_out_queue.put([(node_id, shard)])

    async def fetch(client: httpx2.AsyncClient, node_id: NodeId) -> None:
        if (shardlike := shardlikes_by_url.get(node_id.channel)) is None:
            raise TypeError(
                f"network_fetch_thread_httpx2 got non-network channel {node_id.channel}"
            )
        url = shardlike.shard_url(node_id.package)
        origin = origin_of(url)
        with httpx_http_errors(url):
            async with limiter.slot(origin):
                response = await client.get(url)
                await limiter.observe(origin, response.http_version)
            response.raise_for_status()
        handle(url, node_id, response.content)

    def get_batch() -> list[NodeId] | None:
        """Block for the next batch; combine any others already queued."""
        while True:
            try:
                batch = in_queue.get(timeout=5)
                break
            except queue.Empty:
                continue
        if batch is None:
            return None
        node_ids = list(batch)
        try:
            while (more := in_queue.get_nowait()) is not None:
                node_ids.extend(more)
            # Sentinel after this batch: put it back for the next call.
            in_queue.put(None)
        except queue.Empty:
            pass
        return node_ids

    tasks: set[asyncio.Task] = set()
    errors: list[BaseException] = []

    def task_done(task: asyncio.Task) -> None:
        tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            if not errors:
                # Wake the reader, which may be blocked on in_queue.
                in_queue.put(None)
            errors.append(error)

    with ThreadPoolExecutor(max_workers=1) as reader:
        async with build_async_client(transport=transport, limits=limits) as client:
            try:
                while (
                    not errors
                    and (batch := await loop.run_in_executor(reader, get_batch))
                    is not None
                ):
                    for node_id in batch:
                        task = asyncio.create_task(fetch(client, node_id))
                        tasks.add(task)
                        task.add_done_callback(task_done)
                while tasks and not errors:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            finally:
                for task in tasks:
                    task.cancel()
    if errors:
        raise errors[0]


@exception_to_queue
def network_fetch_thread_httpx2(
    in_queue: Queue[Sequence[NodeId] | None],
    shard_out_queue: Queue[list[tuple[NodeId, ShardDict]] | Exception],
    cache: ShardCache,
    shardlikes: Sequence[ShardBase],
    transport: httpx2.AsyncBaseTransport | None = None,
):
    """
    Fetch shards received on in_queue with httpx2 until we see None.

    Fetched shards go to shard_out_queue; raw shards go to ``cache.insert()``.
    Unhandled exceptions, translated to conda exceptions, propagate via
    ``exception_to_queue``.

    Args:
        in_queue: NodeId (URLs) to fetch.
        shard_out_queue: fetched shards sent to queue.
        cache: once shards are decoded they are stored in cache.
        shardlikes: list of (network-only) shard index objects.
        transport: Replaces the network transport; for tests.
    """
    checked = _network_shardlikes(shardlikes)
    with cache.copy() as cache_copy:
        asyncio.run(
            _fetch_loop(in_queue, shard_out_queue, cache_copy, checked, transport)
        )
