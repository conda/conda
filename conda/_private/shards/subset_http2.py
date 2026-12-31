# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
HTTP/2 multiplexed network fetching of shards, proof of concept.

Requires ``niquests`` to be patched in place of ``requests`` (see ``nconda.py``).
Instead of a thread pool with one connection per in-flight request, a single
thread issues lazy requests on a multiplexed ``CondaSession`` and collects
responses as they complete with ``Session.gather(max_fetch=1)``. This avoids a
per-batch barrier: each completed shard is handed to the traversal immediately,
and newly discovered dependencies are requested while others are in flight.
"""

from __future__ import annotations

import logging
import queue
from typing import TYPE_CHECKING

import msgpack

from conda.base.context import context
from conda.gateways.connection.download import download_http_errors
from conda.gateways.connection.session import get_session
from conda.models.channel import Channel

from .cache import AnnotatedRawShard
from .decompression import decompress_shard
from .misc import _shards_connections, ensure_hex_hashes, exception_to_queue
from .shards import Shards

if TYPE_CHECKING:
    from collections.abc import Sequence
    from queue import SimpleQueue as Queue

    from conda.gateways.connection import Response, Session

    from .cache import ShardCache
    from .shards import ShardBase
    from .subset import NodeId
    from .typing import ShardDict

log = logging.getLogger(__name__)

# Upper bound on in-flight requests. HTTP/2 servers advertise their own stream
# limit per connection; this also bounds connections if the server falls back
# to HTTP/1.1.
MAX_IN_FLIGHT_MULTIPLIER = 10


def _multiplexed_session(shardlike: Shards) -> Session:
    """
    Return this thread's CondaSession for the channel, switched to multiplexed
    mode. CondaSession is cached per thread, so this does not affect sessions
    used by other threads.
    """
    session = get_session(Channel(shardlike.shards_base_url).base_url)
    if not hasattr(session, "gather"):
        raise RuntimeError(
            "The 'http2' shard traversal strategy requires niquests in place of requests."
        )
    session.multiplexed = True
    return session


@exception_to_queue
def network_fetch_thread_http2(
    in_queue: Queue[Sequence[NodeId] | None],
    shard_out_queue: Queue[list[tuple[NodeId, ShardDict]] | Exception],
    cache: ShardCache,
    shardlikes: Sequence[ShardBase],
):
    """
    Fetch shards received on in_queue over multiplexed HTTP/2 until we see None.

    Fetched shards go to shard_out_queue; raw shards go to ``cache.insert()``
    (a QueueCache, so sqlite writes happen on the cache thread). Unhandled
    exceptions, including HTTP errors, propagate via ``exception_to_queue``.

    Args:
        in_queue: NodeId (URLs) to fetch.
        shard_out_queue: fetched shards sent to queue.
        cache: once shards are decoded they are stored in cache.
        shardlikes: list of (network-only) shard index objects.
    """
    shardlikes_by_url = {s.url: s for s in shardlikes}
    sessions: dict[str, Session] = {}
    timeout = (context.remote_connect_timeout_secs, context.remote_read_timeout_secs)
    max_in_flight = _shards_connections() * MAX_IN_FLIGHT_MULTIPLIER

    waiting: list[NodeId] = []  # received, not yet requested (over the cap)
    in_flight: dict[int, tuple[Response, NodeId, Session]] = {}
    running = True

    def session_for(shardlike: ShardBase) -> Session:
        if not isinstance(shardlike, Shards):
            raise TypeError("network_fetch_thread_http2 got non-network shardlike")
        if shardlike.url not in sessions:
            sessions[shardlike.url] = _multiplexed_session(shardlike)
        return sessions[shardlike.url]

    def accept(batch: Sequence[NodeId] | None):
        nonlocal running
        if batch is None:
            running = False
        else:
            waiting.extend(batch)

    def submit():
        while waiting and len(in_flight) < max_in_flight:
            node_id = waiting.pop()
            shardlike = shardlikes_by_url[node_id.channel]
            session = session_for(shardlike)
            url = shardlike.shard_url(node_id.package)
            with download_http_errors(url):
                response = session.get(url, timeout=timeout)
            in_flight[id(response)] = (response, node_id, session)

    def handle(response: Response, node_id: NodeId):
        url = response.url
        with download_http_errors(url):
            response.raise_for_status()
            data = response.content
        log.debug("HTTP/2 fetch got %s (%s bytes)", url, len(data))
        shard: ShardDict = ensure_hex_hashes(
            msgpack.loads(
                decompress_shard(data, url=node_id.channel, package=node_id.package)
            )
        )  # type: ignore[assignment]
        cache.insert(AnnotatedRawShard(url, node_id.package, data))
        shard_out_queue.put([(node_id, shard)])

    def collect():
        """Wait for at least one in-flight response; handle all completed ones."""
        # gather(max_fetch=1) returns once one response resolves, rather than
        # waiting for the whole batch.
        for session in {id(s): s for _, _, s in in_flight.values()}.values():
            session.gather(max_fetch=1)
        for key, (response, node_id, _) in list(in_flight.items()):
            if not response.lazy:
                del in_flight[key]
                handle(response, node_id)

    while running or waiting or in_flight:
        if in_flight or waiting:
            # Don't block on in_queue while work is outstanding.
            try:
                while True:
                    accept(in_queue.get_nowait())
            except queue.Empty:
                pass
        else:
            try:
                accept(in_queue.get(timeout=5))
            except queue.Empty:
                continue

        submit()
        if in_flight:
            collect()
