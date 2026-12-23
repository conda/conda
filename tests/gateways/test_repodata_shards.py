# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Test bytes cache used for sharded repodata.
"""

from pathlib import Path

import pytest

from conda.base.context import reset_context
from conda.gateways.repodata import FORMAT_JSON, FORMAT_SHARDS, RepodataCache


def test_bytes_cache(tmp_path: Path):
    """
    Test caching bytes in a separate ".msgpack.zst" file.
    """
    test_data = tmp_path / "test_data"
    test_data.write_bytes(b"abc123")

    assert test_data.exists()
    base = tmp_path / "bytes"
    cache = RepodataCache(base, "repodata_shards.msgpack.zst")
    cache.save(test_data.read_bytes())

    data = cache.load(binary=True)
    # also re-reads cache.state from disk
    assert isinstance(cache.state["mtime_ns"], int)
    assert data == test_data.read_bytes()


def test_load_state_preserves_state_without_classic_json(tmp_path: Path):
    """load_state keeps format flags when only the shard cache file exists."""
    cache = RepodataCache(tmp_path / "cache", "repodata.json")
    cache.state.set_has_format(FORMAT_SHARDS, True)
    cache.state.set_has_format(FORMAT_JSON, False)
    cache.save(b"fake-shard-index")

    assert not cache.cache_path_json.exists()
    assert cache.cache_path_shards.exists()

    reloaded = RepodataCache(tmp_path / "cache", "repodata.json")
    state = reloaded.load_state()

    # assert state is preserved after reload
    assert state.has_format(FORMAT_SHARDS)[0] is True
    assert state.has_format(FORMAT_JSON)[0] is False


@pytest.mark.parametrize("ttl", (1, 1200))
@pytest.mark.parametrize(
    "old,new,binary",
    [
        pytest.param("{}", b"index", False, id="json"),
        pytest.param(b"index", "{}", True, id="shards"),
    ],
)
def test_stale_if_state_describes_other_file(
    tmp_path: Path, monkeypatch, old, new, binary, ttl
):
    """Saving one format must not make the other look fresh."""
    monkeypatch.setenv("CONDA_LOCAL_REPODATA_TTL", str(ttl))
    reset_context()
    cache = RepodataCache(tmp_path / "cache", "repodata.json")
    cache.state.cache_control = "max-age=1200"
    cache.save(old)
    cache.save(new)

    cache.load_state(binary=not binary)
    assert not cache.stale()

    cache.load_state(binary=binary)
    assert cache.stale()
