"""K-V configuration store client.

Writes (Put/Delete) and reads (Get/Range/History) go through the endpoint
pool's failover routing. ``watch(prefix)`` returns an iterator yielding
:class:`KvEventView` objects until the stream errors or is cancelled.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterator, List, Optional

from .errors import AegisClientError
from .proto import kv_pb2, kv_pb2_grpc

if TYPE_CHECKING:
    from ._pool import EndpointPool

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class KvEntryView:
    """Read-only view over a :proto:`KvEntry`. Bytes ``value`` is exposed
    directly; callers decode based on the schema they wrote."""

    key: str
    value: bytes
    version: int
    mod_revision: int
    epoch_ms: int
    deleted: bool

    @classmethod
    def from_proto(cls, entry: kv_pb2.KvEntry) -> "KvEntryView":
        return cls(
            key=entry.key,
            value=entry.value,
            version=entry.version,
            mod_revision=entry.mod_revision,
            epoch_ms=entry.epoch_ms,
            deleted=entry.deleted,
        )


@dataclass(frozen=True)
class KvEventView:
    """Read-only view over a :proto:`KvEvent`."""

    type: str  # "PUT" | "DELETE"
    entry: KvEntryView
    previous: Optional[KvEntryView]

    @classmethod
    def from_proto(cls, event: kv_pb2.KvEvent) -> "KvEventView":
        prev = KvEntryView.from_proto(event.previous) if event.had_previous else None
        kind = "PUT" if event.type == kv_pb2.PUT_EVENT else "DELETE"
        return cls(type=kind, entry=KvEntryView.from_proto(event.entry), previous=prev)


class KvClient:
    """High-level K-V client."""

    def __init__(self, pool: "EndpointPool"):
        self._pool = pool
        self._closed = False

    # --------------------------------------------------------------
    # Writes
    # --------------------------------------------------------------

    def put(self, key: str, value: bytes) -> KvEntryView:
        """Idempotent put; returns the resulting entry (new version)."""
        self._check_open()

        def _call(channel):
            stub = kv_pb2_grpc.KvServiceStub(channel)
            return stub.Put(kv_pb2.PutRequest(key=key, value=value))

        resp = self._pool.with_failover(_call)
        return KvEntryView.from_proto(resp.entry)

    def delete(self, key: str) -> bool:
        """Tombstones the key. Returns True iff a live value was present."""
        self._check_open()

        def _call(channel):
            stub = kv_pb2_grpc.KvServiceStub(channel)
            return stub.Delete(kv_pb2.DeleteRequest(key=key))

        resp = self._pool.with_failover(_call)
        return resp.deleted

    # --------------------------------------------------------------
    # Reads
    # --------------------------------------------------------------

    def get(self, key: str) -> Optional[KvEntryView]:
        """Latest version, or None if the key was never written."""
        self._check_open()

        def _call(channel):
            stub = kv_pb2_grpc.KvServiceStub(channel)
            return stub.Get(kv_pb2.GetRequest(key=key))

        resp = self._pool.with_failover(_call)
        return KvEntryView.from_proto(resp.entry) if resp.found else None

    def get_version(self, key: str, version: int) -> Optional[KvEntryView]:
        """Historical lookup by per-key version."""
        if version <= 0:
            raise ValueError("version must be > 0; use get() for latest")
        self._check_open()

        def _call(channel):
            stub = kv_pb2_grpc.KvServiceStub(channel)
            return stub.Get(kv_pb2.GetRequest(key=key, version=version))

        resp = self._pool.with_failover(_call)
        return KvEntryView.from_proto(resp.entry) if resp.found else None

    def range(
        self,
        key_prefix: str = "",
        limit: int = 0,
        include_deleted: bool = False,
    ) -> List[KvEntryView]:
        """Prefix range scan. ``limit=0`` returns all matches."""
        self._check_open()

        def _call(channel):
            stub = kv_pb2_grpc.KvServiceStub(channel)
            return stub.Range(
                kv_pb2.RangeRequest(
                    key_prefix=key_prefix,
                    limit=limit,
                    include_deleted=include_deleted,
                )
            )

        resp = self._pool.with_failover(_call)
        return [KvEntryView.from_proto(e) for e in resp.entries]

    def history(self, key: str, limit: int = 0) -> List[KvEntryView]:
        """Newest-first version history."""
        self._check_open()

        def _call(channel):
            stub = kv_pb2_grpc.KvServiceStub(channel)
            return stub.History(kv_pb2.HistoryRequest(key=key, limit=limit))

        resp = self._pool.with_failover(_call)
        return [KvEntryView.from_proto(e) for e in resp.entries]

    # --------------------------------------------------------------
    # Watch
    # --------------------------------------------------------------

    def watch(self, key_prefix: str = "") -> Iterator[KvEventView]:
        """Subscribe to events under ``key_prefix``. Yields until the stream
        closes (cancellation or server error)."""
        self._check_open()
        channel = self._pool.current_channel()
        stub = kv_pb2_grpc.KvServiceStub(channel)
        try:
            for event in stub.Watch(kv_pb2.WatchRequest(key_prefix=key_prefix)):
                yield KvEventView.from_proto(event)
        except Exception as exc:
            # Surface a clean error type to callers and advance the cursor so a
            # follow-up reconnect lands on a peer.
            self._pool.mark_current_failed()
            raise AegisClientError(f"watch stream errored: {exc}") from exc

    def close(self) -> None:
        self._closed = True

    # --------------------------------------------------------------

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("KvClient is closed")
