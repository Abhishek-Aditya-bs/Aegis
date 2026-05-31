"""Multi-endpoint gRPC channel pool with simple round-robin failover.

Mirrors the Java client's :class:`EndpointPool`. A call ``with_failover(call)``
runs the lambda against the current endpoint, advances the cursor on transport
failure, and retries up to N times (one per endpoint). Application-level
failures (FAILED_PRECONDITION etc.) propagate unchanged.
"""

from __future__ import annotations

import threading
from typing import Callable, List, TypeVar

import grpc

from .errors import AllEndpointsUnavailable

T = TypeVar("T")

_RETRYABLE = {
    grpc.StatusCode.UNAVAILABLE,
    grpc.StatusCode.DEADLINE_EXCEEDED,
}


class EndpointPool:
    """Owns one channel per configured ``host:port`` endpoint."""

    def __init__(self, endpoints: List[str]):
        if not endpoints:
            raise ValueError("at least one endpoint is required")
        self._endpoints = list(endpoints)
        self._channels = [grpc.insecure_channel(e) for e in endpoints]
        self._cursor = 0
        self._lock = threading.Lock()

    @property
    def endpoints(self) -> List[str]:
        return list(self._endpoints)

    @property
    def size(self) -> int:
        return len(self._endpoints)

    def current_channel(self) -> grpc.Channel:
        with self._lock:
            return self._channels[self._cursor % self.size]

    def mark_current_failed(self) -> None:
        with self._lock:
            self._cursor = (self._cursor + 1) % self.size

    def with_failover(self, call: Callable[[grpc.Channel], T]) -> T:
        last: grpc.RpcError | None = None
        for _ in range(self.size):
            channel = self.current_channel()
            try:
                return call(channel)
            except grpc.RpcError as exc:
                if not isinstance(exc, grpc.Call):
                    raise
                if exc.code() not in _RETRYABLE:
                    raise
                last = exc
                self.mark_current_failed()
        raise AllEndpointsUnavailable(
            f"all endpoints unavailable: {self._endpoints}"
        ) from last

    def close(self) -> None:
        for ch in self._channels:
            ch.close()
