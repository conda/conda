# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Time `python -m conda` vs `python -m nconda` dry-run creates with a cold package cache.

nconda runs with CONDA_SHARDS_STRATEGY=http2 (multiplexed niquests shard fetch).
"""

import os
import subprocess
import sys
import tempfile
import time

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 3


def run(module: str) -> float:
    with tempfile.TemporaryDirectory() as pkgs, tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "CONDA_PKGS_DIRS": pkgs}
        env.pop("CONDA_SHARDS_STRATEGY", None)
        if module == "nconda":
            env["CONDA_SHARDS_STRATEGY"] = "http2"
        cmd = [
            sys.executable,
            "-m",
            module,
            "create",
            "--dry-run",
            "--yes",
            "-p",
            os.path.join(tmp, "env"),
            "-c",
            "conda-forge",
            "-O",
            "vaex",
        ]
        start = time.perf_counter()
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
        elapsed = time.perf_counter() - start
        if proc.returncode:
            print(f"{module} failed ({proc.returncode}): {proc.stderr[-500:]}")
        return elapsed


results = {"conda": [], "nconda": []}
for i in range(RUNS):
    for module in results:  # interleave to reduce drift
        t = run(module)
        results[module].append(t)
        print(f"run {i + 1} {module:7s} {t:.2f}s")

for module, times in results.items():
    print(f"{module:7s} min {min(times):.2f}s  mean {sum(times) / len(times):.2f}s")
