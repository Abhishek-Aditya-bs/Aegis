"""Lock + lease client. Mirrors the Java SDK's contract:

* lazy session creation on first ``acquire``
* daemon thread that renews the lease at ``renew_interval``
* ``with client.locks.acquire("...") as lock:`` releases on scope exit
* close releases all held locks via :rpc:`CloseSession`
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional

from .errors import AegisClientError, LockHeldByOther
from .proto import locks_pb2, locks_pb2_grpc

if TYPE_CHECKING:
    from ._pool import EndpointPool

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScopedLock:
    """An acquired AEGIS lock. Use as a context manager — exit releases it.

    Holds the ``fencing_token`` (Raft log index of the acquire) for downstream
    systems that need to fence stale leaders.
    """

    name: str
    session_id: str
    fencing_token: int
    _owner: "LockClient"
    _state: dict  # mutable holder for ``closed`` flag

    def close(self) -> None:
        if self._state.get("closed"):
            return
        self._state["closed"] = True
        self._owner._release_internal(self)

    @property
    def closed(self) -> bool:
        return bool(self._state.get("closed"))

    # Context manager hooks
    def __enter__(self) -> "ScopedLock":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class LockClient:
    """High-level lock + lease client.

    All RPCs go through the parent :class:`AegisClient`'s endpoint pool so any
    transport failure transparently rolls over to a peer.
    """

    def __init__(
        self,
        pool: "EndpointPool",
        session_ttl_seconds: float = 15.0,
        renew_interval_seconds: float = 5.0,
    ):
        self._pool = pool
        self._session_ttl_ms = int(session_ttl_seconds * 1000)
        self._renew_interval = renew_interval_seconds
        self._session_id: Optional[str] = None
        self._session_lock = threading.Lock()
        self._renewer: Optional[threading.Thread] = None
        self._renewer_stop = threading.Event()
        self._closed = False

    # --------------------------------------------------------------
    # Public API
    # --------------------------------------------------------------

    def acquire(self, lock_name: str) -> ScopedLock:
        """Acquire ``lock_name``. Raises :class:`LockHeldByOther` on contention."""
        if self._closed:
            raise RuntimeError("LockClient is closed")
        session_id = self._ensure_session()

        def _call(channel):
            stub = locks_pb2_grpc.LockServiceStub(channel)
            return stub.AcquireLock(
                locks_pb2.AcquireLockRequest(name=lock_name, session_id=session_id)
            )

        resp = self._pool.with_failover(_call)
        outcome = resp.outcome
        if outcome == locks_pb2.ACQUIRED or outcome == locks_pb2.ALREADY_HELD_BY_SESSION:
            return ScopedLock(
                name=lock_name,
                session_id=session_id,
                fencing_token=resp.fencing_token,
                _owner=self,
                _state={"closed": False},
            )
        if outcome == locks_pb2.HELD_BY_OTHER:
            raise LockHeldByOther(lock_name, resp.holder_session_id, resp.fencing_token)
        if outcome == locks_pb2.NO_SESSION:
            raise AegisClientError(
                f"session {session_id} unknown to server (expired?); reconnect required"
            )
        raise AegisClientError("server returned UNSPECIFIED acquire outcome")

    @property
    def current_session_id(self) -> Optional[str]:
        return self._session_id

    def close(self) -> None:
        """Stop the renewer and close the server-side session (releases all
        held locks). Idempotent."""
        if self._closed:
            return
        self._closed = True
        self._renewer_stop.set()
        if self._renewer is not None:
            self._renewer.join(timeout=2.0)

        sid = self._session_id
        self._session_id = None
        if sid is None:
            return
        try:
            def _call(channel):
                stub = locks_pb2_grpc.LockServiceStub(channel)
                return stub.CloseSession(locks_pb2.CloseSessionRequest(session_id=sid))

            self._pool.with_failover(_call)
        except Exception as exc:  # pragma: no cover - server still reaps via TTL
            log.warning("close_session %s failed: %s", sid, exc)

    # --------------------------------------------------------------
    # Internal
    # --------------------------------------------------------------

    def _ensure_session(self) -> str:
        if self._session_id is not None:
            return self._session_id
        with self._session_lock:
            if self._session_id is not None:
                return self._session_id

            def _call(channel):
                stub = locks_pb2_grpc.LockServiceStub(channel)
                return stub.CreateSession(
                    locks_pb2.CreateSessionRequest(ttl_ms=self._session_ttl_ms)
                )

            resp = self._pool.with_failover(_call)
            self._session_id = resp.session_id
            log.info("session created id=%s ttl=%dms", resp.session_id, resp.ttl_ms)
            self._start_renewer()
            return resp.session_id

    def _start_renewer(self) -> None:
        if self._renewer is not None:
            return
        self._renewer_stop.clear()
        self._renewer = threading.Thread(
            target=self._renew_loop,
            name=f"aegis-lock-renewer-{uuid.uuid4().hex[:6]}",
            daemon=True,
        )
        self._renewer.start()

    def _renew_loop(self) -> None:
        while not self._renewer_stop.wait(self._renew_interval):
            sid = self._session_id
            if sid is None or self._closed:
                return
            try:
                def _call(channel):
                    stub = locks_pb2_grpc.LockServiceStub(channel)
                    return stub.RenewLease(locks_pb2.RenewLeaseRequest(session_id=sid))

                self._pool.with_failover(_call)
            except Exception as exc:
                log.warning("lease renewal failed for %s: %s", sid, exc)

    def _release_internal(self, lock: ScopedLock) -> None:
        if self._closed:
            return
        try:
            def _call(channel):
                stub = locks_pb2_grpc.LockServiceStub(channel)
                return stub.ReleaseLock(
                    locks_pb2.ReleaseLockRequest(
                        name=lock.name, session_id=lock.session_id
                    )
                )

            resp = self._pool.with_failover(_call)
            if resp.outcome != locks_pb2.RELEASED:
                log.warning(
                    "release %s returned %s (lock may have expired)",
                    lock.name,
                    locks_pb2.ReleaseOutcome.Name(resp.outcome),
                )
        except Exception as exc:
            log.warning("release %s failed: %s", lock.name, exc)


# Keep ``time`` import used (Python lint) — it's referenced for callers that
# want to inspect timing externally; not used directly inside.
_ = time
