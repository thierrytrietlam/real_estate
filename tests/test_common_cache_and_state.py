"""Snapshot cache integrity and source-state concurrency (finding B4).

download() writes a sha256 sidecar so a build is reproducible, which only holds if the
sidecar is actually compared. update_source_state is a read-modify-write and thread_map
exists to run the loaders concurrently, so it has to be locked and published atomically.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from ingestion.common import (
    Paths,
    download,
    file_sha256,
    read_source_state,
    thread_map,
    update_source_state,
)


def _cached(tmp_path, body: bytes, sidecar: str):
    dest = tmp_path / "feed.zip"
    dest.write_bytes(body)
    dest.with_suffix(".zip.sha256").write_text(sidecar, encoding="utf-8")
    return dest


def test_cache_hit_requires_a_matching_digest(tmp_path):
    body = b"PK\x03\x04 a real snapshot"
    dest = _cached(tmp_path, body, hashlib.sha256(body).hexdigest())

    # honest cache: served without touching the network (the url would fail to resolve)
    assert download("https://example.invalid/feed.zip", dest) == dest
    assert dest.read_bytes() == body


def test_corrupt_cache_is_not_served(tmp_path):
    # a truncated snapshot with a plausible looking sidecar: what a killed run leaves behind
    dest = _cached(tmp_path, b"not a zip", "deadbeef")

    with pytest.raises(Exception):  # noqa: B017 - re-fetch is attempted, the host does not resolve
        download("https://example.invalid/feed.zip", dest)


def test_file_sha256_matches_hashlib(tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(b"0123456789" * 1000)
    assert file_sha256(p) == hashlib.sha256(p.read_bytes()).hexdigest()


def test_concurrent_state_writes_lose_nothing(tmp_path):
    paths = Paths(root=tmp_path).ensure()

    thread_map(lambda i: update_source_state(paths, f"src{i:02d}", n=i), range(40), workers=16)

    state = read_source_state(paths)
    assert len(state) == 40
    assert all(state[f"src{i:02d}"]["n"] == i for i in range(40))
    assert all("last_update_utc" in e for e in state.values())


def test_reader_tolerates_a_truncated_state_file(tmp_path):
    paths = Paths(root=tmp_path).ensure()
    (paths.meta / "source_state.json").write_text('{"dvf": {"n": 1', encoding="utf-8")

    # export reads this to render freshness badges: it degrades, it does not abort
    assert read_source_state(paths) == {}

    update_source_state(paths, "dvf", n=1)
    assert json.loads((paths.meta / "source_state.json").read_text(encoding="utf-8"))["dvf"]["n"] == 1
