"""AEGIS client exceptions."""

from __future__ import annotations


class AegisClientError(Exception):
    """Base class for AEGIS client failures."""


class LockHeldByOther(AegisClientError):
    """Raised by :meth:`LockClient.acquire` when the lock is held elsewhere."""

    def __init__(self, lock_name: str, holder_session_id: str, fencing_token: int):
        super().__init__(
            f"lock {lock_name!r} is held by session {holder_session_id} "
            f"(fencing_token={fencing_token})"
        )
        self.lock_name = lock_name
        self.holder_session_id = holder_session_id
        self.fencing_token = fencing_token


class AllEndpointsUnavailable(AegisClientError):
    """Raised after the client has tried every configured endpoint and each
    returned a transport-level failure."""
