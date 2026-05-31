"""Top-level :class:`AegisClient` facade."""

from __future__ import annotations

import logging
from typing import List, Optional

from ._pool import EndpointPool
from .kv import KvClient
from .locks import LockClient

log = logging.getLogger(__name__)


class AegisClient:
    """Entry point for the AEGIS Python SDK.

    Construct with one or both endpoint lists::

        AegisClient(lock_endpoints=["host:7001", "host:7002"],
                    kv_endpoints=["host:7101", "host:7102"])

    Use as a context manager — ``__exit__`` releases sessions and closes
    channels.
    """

    def __init__(
        self,
        lock_endpoints: Optional[List[str]] = None,
        kv_endpoints: Optional[List[str]] = None,
        session_ttl_seconds: float = 15.0,
        renew_interval_seconds: float = 5.0,
    ):
        if not lock_endpoints and not kv_endpoints:
            raise ValueError(
                "at least one of lock_endpoints / kv_endpoints must be provided"
            )

        self._lock_pool: Optional[EndpointPool] = None
        self._kv_pool: Optional[EndpointPool] = None
        self._locks: Optional[LockClient] = None
        self._kv: Optional[KvClient] = None

        if lock_endpoints:
            self._lock_pool = EndpointPool(lock_endpoints)
            self._locks = LockClient(
                self._lock_pool,
                session_ttl_seconds=session_ttl_seconds,
                renew_interval_seconds=renew_interval_seconds,
            )
        if kv_endpoints:
            self._kv_pool = EndpointPool(kv_endpoints)
            self._kv = KvClient(self._kv_pool)

        log.info(
            "AegisClient ready (lock endpoints=%d, kv endpoints=%d)",
            len(lock_endpoints or []),
            len(kv_endpoints or []),
        )

    @property
    def locks(self) -> LockClient:
        if self._locks is None:
            raise RuntimeError("client was not configured with lock_endpoints")
        return self._locks

    @property
    def kv(self) -> KvClient:
        if self._kv is None:
            raise RuntimeError("client was not configured with kv_endpoints")
        return self._kv

    def close(self) -> None:
        if self._locks is not None:
            self._locks.close()
        if self._kv is not None:
            self._kv.close()
        if self._lock_pool is not None:
            self._lock_pool.close()
        if self._kv_pool is not None:
            self._kv_pool.close()

    def __enter__(self) -> "AegisClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
