"""End-to-end tests of the Python lock client against the in-memory gRPC
fixture."""

from __future__ import annotations

import time

import pytest

from aegis_client import AegisClient, LockHeldByOther
from aegis_client.errors import AllEndpointsUnavailable


def test_acquire_returns_scoped_lock(aegis_server):
    with AegisClient(lock_endpoints=[aegis_server.endpoint]) as client:
        with client.locks.acquire("/db/leader") as lock:
            assert lock.name == "/db/leader"
            assert lock.fencing_token > 0
            assert not lock.closed
        # After scope exit, lock is released and re-acquirable.
        with client.locks.acquire("/db/leader") as second:
            assert second.fencing_token > 0


def test_contention_raises_lock_held_by_other(aegis_server):
    eps = [aegis_server.endpoint]
    with AegisClient(lock_endpoints=eps) as holder, \
            AegisClient(lock_endpoints=eps) as contender:
        with holder.locks.acquire("/contended"):
            with pytest.raises(LockHeldByOther) as excinfo:
                contender.locks.acquire("/contended")
            assert excinfo.value.fencing_token > 0


def test_close_releases_session_and_lock(aegis_server):
    eps = [aegis_server.endpoint]
    with AegisClient(lock_endpoints=eps) as outer:
        # Acquire without exiting the lock context.
        outer.locks.acquire("/auto-released")
        assert outer.locks.current_session_id is not None

    # After client close, the same lock can be acquired again.
    assert len(aegis_server.lock.sessions) == 0
    assert len(aegis_server.lock.locks) == 0


def test_renewer_extends_lease(aegis_server):
    """Without renewal, our in-memory fixture would expire the session after
    its TTL. With renewal, the session stays alive past the TTL window."""
    with AegisClient(
            lock_endpoints=[aegis_server.endpoint],
            session_ttl_seconds=1.0,
            renew_interval_seconds=0.2,
    ) as client:
        with client.locks.acquire("/long-running") as lock:
            initial_expiry = aegis_server.lock.sessions[lock.session_id]
            time.sleep(1.0)
            # After 1s the renewer must have refreshed the expiry beyond the
            # original TTL.
            new_expiry = aegis_server.lock.sessions[lock.session_id]
            assert new_expiry > initial_expiry
            assert aegis_server.lock.renew_count >= 3


def test_failover_to_surviving_endpoint(aegis_servers):
    """The first configured endpoint is dead at startup. The client's
    ``with_failover`` loop must skip it and bind to a survivor.

    Note: this fixture's in-memory servers don't replicate session state
    between them, so we can only test the failover *mechanism* here (the next
    RPC lands on a live peer). The full "acquire on A, fail over to B, see
    same session" path is covered by the Java client integration test against
    a real Raft cluster."""
    eps = [h.endpoint for h in aegis_servers]
    aegis_servers[0].stop()
    with AegisClient(lock_endpoints=eps) as client:
        with client.locks.acquire("/after-failover") as lock:
            assert lock.fencing_token > 0
        # The session was created on one of the surviving servers (1 or 2).
        survivor_sessions = (
                len(aegis_servers[1].lock.sessions)
                + len(aegis_servers[2].lock.sessions)
        )
        assert survivor_sessions == 1


def test_raises_when_all_endpoints_dead(aegis_servers):
    eps = [h.endpoint for h in aegis_servers]
    for h in aegis_servers:
        h.stop()
    with AegisClient(lock_endpoints=eps) as client:
        with pytest.raises(AllEndpointsUnavailable):
            client.locks.acquire("/will-fail")


def test_invalid_construction_raises():
    with pytest.raises(ValueError):
        AegisClient()
