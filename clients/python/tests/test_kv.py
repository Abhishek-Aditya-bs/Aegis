"""End-to-end tests of the Python KV client against the in-memory gRPC
fixture."""

from __future__ import annotations

import threading
import time
from typing import List

import pytest

from aegis_client import AegisClient
from aegis_client.kv import KvEventView


def test_put_get_round_trip(aegis_server):
    with AegisClient(kv_endpoints=[aegis_server.endpoint]) as client:
        client.kv.put("/cfg/foo", b"bar")
        entry = client.kv.get("/cfg/foo")
        assert entry is not None
        assert entry.value == b"bar"
        assert entry.version == 1
        assert entry.mod_revision >= 1


def test_get_missing_returns_none(aegis_server):
    with AegisClient(kv_endpoints=[aegis_server.endpoint]) as client:
        assert client.kv.get("/missing") is None


def test_history_returns_newest_first(aegis_server):
    with AegisClient(kv_endpoints=[aegis_server.endpoint]) as client:
        client.kv.put("/k", b"v1")
        client.kv.put("/k", b"v2")
        client.kv.put("/k", b"v3")
        history = client.kv.history("/k")
        assert [e.value for e in history] == [b"v3", b"v2", b"v1"]


def test_get_version_returns_historical_entry(aegis_server):
    with AegisClient(kv_endpoints=[aegis_server.endpoint]) as client:
        client.kv.put("/k", b"v1")
        client.kv.put("/k", b"v2")
        entry = client.kv.get_version("/k", 1)
        assert entry is not None
        assert entry.value == b"v1"


def test_get_version_rejects_non_positive():
    pool_only_client = AegisClient(kv_endpoints=["localhost:1"])
    try:
        with pytest.raises(ValueError):
            pool_only_client.kv.get_version("/k", 0)
    finally:
        pool_only_client.close()


def test_range_returns_prefix_matches(aegis_server):
    with AegisClient(kv_endpoints=[aegis_server.endpoint]) as client:
        client.kv.put("/svc/a", b"1")
        client.kv.put("/svc/b", b"2")
        client.kv.put("/other/c", b"3")
        result = client.kv.range("/svc/")
        assert sorted(e.key for e in result) == ["/svc/a", "/svc/b"]


def test_delete_creates_tombstone(aegis_server):
    with AegisClient(kv_endpoints=[aegis_server.endpoint]) as client:
        client.kv.put("/k", b"v")
        assert client.kv.delete("/k") is True
        entry = client.kv.get("/k")
        assert entry is not None
        assert entry.deleted is True


def test_delete_on_missing_returns_false(aegis_server):
    with AegisClient(kv_endpoints=[aegis_server.endpoint]) as client:
        assert client.kv.delete("/never") is False


def test_watch_yields_events(aegis_server):
    """Watch is a generator; spin one up in a thread and verify events arrive."""
    received: List[KvEventView] = []
    done = threading.Event()

    with AegisClient(kv_endpoints=[aegis_server.endpoint]) as client:
        def _watch():
            try:
                for event in client.kv.watch("/w/"):
                    received.append(event)
                    if len(received) >= 2:
                        done.set()
                        return
            except Exception:
                done.set()

        t = threading.Thread(target=_watch, daemon=True)
        t.start()
        time.sleep(0.2)  # let the watch register

        client.kv.put("/w/a", b"1")
        client.kv.put("/w/b", b"2")
        client.kv.put("/other/c", b"3")  # not under /w/, shouldn't appear

        assert done.wait(timeout=5.0)
        keys = [e.entry.key for e in received[:2]]
        assert keys == ["/w/a", "/w/b"]


def test_failover_to_peer(aegis_servers):
    eps = [h.endpoint for h in aegis_servers]
    with AegisClient(kv_endpoints=eps) as client:
        client.kv.put("/k", b"before")
        aegis_servers[0].stop()
        # Subsequent call goes to a peer; that peer's in-memory state is
        # independent (fixture does not replicate), so writing again works.
        client.kv.put("/k", b"after")
        entry = client.kv.get("/k")
        assert entry is not None
        assert entry.value == b"after"
