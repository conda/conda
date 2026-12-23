# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import hashlib
import threading
from queue import SimpleQueue
from typing import TYPE_CHECKING

import msgpack
import pytest

from conda._private.shards.cache import ShardCache
from conda._private.shards.shards import ShardLike, Shards
from conda._private.shards.subset import NodeId
from conda._private.zstd import compress
from conda.exceptions import CondaHTTPError

httpx2 = pytest.importorskip("httpx2")
subset_httpx2 = pytest.importorskip("conda._private.shards.subset_httpx2")

if TYPE_CHECKING:
    from pathlib import Path

INDEX_URL = "https://repo.example.invalid/chan/noarch/repodata_shards.msgpack.zst"
PACKAGES = ("foo", "bar", "baz")


def raw_shard(package: str) -> bytes:
    record = {"name": package, "version": "1", "build": "0", "depends": []}
    return compress(
        msgpack.dumps(
            {"packages": {f"{package}-1-0.tar.bz2": record}, "packages.conda": {}}
        )
    )


@pytest.fixture
def shards() -> Shards:
    index = {
        "info": {"base_url": "", "shards_base_url": "", "subdir": "noarch"},
        "shards": {p: hashlib.sha256(raw_shard(p)).digest() for p in PACKAGES},
    }
    return Shards(index, INDEX_URL)  # type: ignore[arg-type]


def run_worker(tmp_path: Path, shardlikes, node_ids, handler) -> list:
    """Run the worker over node_ids; return everything it put on the out queue."""
    in_queue: SimpleQueue = SimpleQueue()
    out_queue: SimpleQueue = SimpleQueue()
    in_queue.put(node_ids)
    in_queue.put(None)
    transport = httpx2.MockTransport(handler)
    with ShardCache(tmp_path) as cache:
        thread = threading.Thread(
            target=subset_httpx2.network_fetch_thread_httpx2,
            args=(in_queue, out_queue, cache, shardlikes),
            kwargs={"transport": transport},
        )
        thread.start()
        thread.join(10)
        assert not thread.is_alive()
    results = []
    while not out_queue.empty():
        results.append(out_queue.get())
    return results


def serve_shards(shards: Shards):
    by_url = {shards.shard_url(p): raw_shard(p) for p in PACKAGES}

    async def handler(request):
        return httpx2.Response(200, content=by_url[str(request.url)])

    return handler


def test_worker_fetches_and_caches_shards(tmp_path, shards):
    node_ids = [NodeId(p, shards.url) for p in PACKAGES]
    results = run_worker(tmp_path, [shards], node_ids, serve_shards(shards))
    received = {node_id.package: shard for [(node_id, shard)] in results}
    assert set(received) == set(PACKAGES)
    assert received["foo"]["packages"]["foo-1-0.tar.bz2"]["name"] == "foo"
    with ShardCache(tmp_path) as cache:
        assert all(cache.retrieve(shards.shard_url(p)) for p in PACKAGES)


def test_worker_http_error_goes_to_queue(tmp_path, shards):
    async def handler(request):
        return httpx2.Response(404)

    results = run_worker(tmp_path, [shards], [NodeId("foo", shards.url)], handler)
    assert len(results) == 1
    assert isinstance(results[0], CondaHTTPError)
    assert results[0]._kwargs["status_code"] == 404


def test_worker_ignores_non_network_shardlikes(tmp_path, shards):
    local = ShardLike(
        {"info": {}, "packages": {}, "packages.conda": {}}, "file:///x/repodata.json"
    )  # type: ignore[arg-type]
    node_ids = [NodeId(p, shards.url) for p in PACKAGES]
    results = run_worker(tmp_path, [shards, local], node_ids, serve_shards(shards))
    assert {node_id.package for [(node_id, _)] in results} == set(PACKAGES)


def test_worker_rejects_node_for_non_network_shardlike(tmp_path, shards):
    local = ShardLike(
        {"info": {}, "packages": {}, "packages.conda": {}}, "file:///x/repodata.json"
    )  # type: ignore[arg-type]
    node_ids = [NodeId("nope", local.url)]
    results = run_worker(tmp_path, [shards, local], node_ids, serve_shards(shards))
    assert isinstance(results[0], TypeError)


def test_worker_rejects_non_http_shards(tmp_path):
    index = {"info": {"base_url": "", "shards_base_url": ""}, "shards": {}}
    local = Shards(index, "file:///x/noarch/repodata_shards.msgpack.zst")  # type: ignore[arg-type]
    results = run_worker(tmp_path, [local], [], lambda r: httpx2.Response(200))
    assert isinstance(results[0], ValueError)


@pytest.fixture
def index_client(mocker):
    """Route httpx_session.get_client() to a MockTransport; yield the response setter."""
    from conda._private import httpx_session

    response = {"status": 200, "content": b"index", "headers": {"Etag": '"e1"'}}

    def handler(request):
        return httpx2.Response(
            response["status"],
            content=response["content"],
            headers=response["headers"],
            extensions={"http_version": b"HTTP/2"},
        )

    client = httpx_session.build_client(transport=httpx2.MockTransport(handler))
    mocker.patch.object(httpx_session, "get_client", return_value=client)
    httpx_session.protocol_registry.clear()
    yield response
    httpx_session.protocol_registry.clear()


def repodata_cache(mocker, tmp_path):
    cache = mocker.MagicMock()
    cache.state.etag = '"e0"'
    cache.state.mod = ""
    cache.cache_path_shards = tmp_path / "cached.msgpack.zst"
    cache.cache_path_shards.write_bytes(b"cached")
    return cache


def test_repodata_shards_httpx2_records_protocol(index_client, mocker, tmp_path):
    from conda._private import httpx_session
    from conda._private.shards.shards import _repodata_shards

    cache = repodata_cache(mocker, tmp_path)
    assert _repodata_shards(INDEX_URL, cache, use_httpx2=True) == b"index"
    assert (
        httpx_session.protocol_registry.get(httpx_session.origin_of(INDEX_URL))
        == "HTTP/2"
    )
    saved = cache.state.update.call_args.args[0]
    assert '"e1"' in saved.values()


def test_repodata_shards_httpx2_not_modified(index_client, mocker, tmp_path):
    from conda._private.shards.shards import _repodata_shards

    index_client.update(status=304, content=b"", headers={})
    cache = repodata_cache(mocker, tmp_path)
    assert _repodata_shards(INDEX_URL, cache, use_httpx2=True) == b"cached"


def test_repodata_shards_httpx2_missing(index_client, mocker, tmp_path):
    from conda._private.shards.shards import _repodata_shards
    from conda.gateways.repodata import RepodataIsEmpty

    index_client.update(status=404, content=b"", headers={})
    with pytest.raises(RepodataIsEmpty):
        _repodata_shards(INDEX_URL, repodata_cache(mocker, tmp_path), use_httpx2=True)
