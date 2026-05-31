"""Pytest fixtures: a small in-process gRPC server that implements the
locks and KV services with simple in-memory state. Enough to exercise the
client SDK end-to-end without standing up the full Raft cluster.

The state machine semantics are intentionally minimal (no replication, no
leader-stamped time): the goal is to verify the client's RPC translation,
session lifecycle, watch fan-out, and failover behavior. Real Raft semantics
are covered by the Java integration tests."""

from __future__ import annotations

import socket
import threading
import time
import uuid
from concurrent import futures
from typing import Dict, List, Optional

import grpc
import pytest

from aegis_client.proto import (
    kv_pb2,
    kv_pb2_grpc,
    locks_pb2,
    locks_pb2_grpc,
)


# --------------------------------------------------------------------
# Lock service stub
# --------------------------------------------------------------------


class _InMemoryLockService(locks_pb2_grpc.LockServiceServicer):
    """Minimal in-memory lock service for testing the client."""

    def __init__(self):
        self.sessions: Dict[str, float] = {}  # session_id -> expiry_epoch
        self.locks: Dict[str, str] = {}  # name -> holder_session
        self.tokens: Dict[str, int] = {}  # name -> fencing token
        self.session_ttl_ms: Dict[str, int] = {}
        self._counter = 0
        self._lock = threading.Lock()
        self.renew_count = 0

    def _next_token(self) -> int:
        self._counter += 1
        return self._counter

    def _is_alive(self, sid: str) -> bool:
        return sid in self.sessions and self.sessions[sid] > time.time()

    def CreateSession(self, request, context):
        with self._lock:
            sid = str(uuid.uuid4())
            ttl = request.ttl_ms or 15000
            self.sessions[sid] = time.time() + ttl / 1000.0
            self.session_ttl_ms[sid] = ttl
            return locks_pb2.CreateSessionResponse(
                session_id=sid,
                expiry_epoch_ms=int(self.sessions[sid] * 1000),
                ttl_ms=ttl,
            )

    def RenewLease(self, request, context):
        with self._lock:
            self.renew_count += 1
            sid = request.session_id
            if sid not in self.sessions:
                return locks_pb2.RenewLeaseResponse(found=False)
            self.sessions[sid] = time.time() + self.session_ttl_ms[sid] / 1000.0
            return locks_pb2.RenewLeaseResponse(
                found=True, expiry_epoch_ms=int(self.sessions[sid] * 1000)
            )

    def CloseSession(self, request, context):
        with self._lock:
            sid = request.session_id
            released = 0
            for name, holder in list(self.locks.items()):
                if holder == sid:
                    del self.locks[name]
                    released += 1
            existed = self.sessions.pop(sid, None) is not None
            self.session_ttl_ms.pop(sid, None)
            return locks_pb2.CloseSessionResponse(
                closed=existed, locks_released=released
            )

    def AcquireLock(self, request, context):
        with self._lock:
            sid = request.session_id
            name = request.name
            if not self._is_alive(sid):
                return locks_pb2.AcquireLockResponse(outcome=locks_pb2.NO_SESSION)
            holder = self.locks.get(name)
            if holder is None:
                token = self._next_token()
                self.locks[name] = sid
                self.tokens[name] = token
                return locks_pb2.AcquireLockResponse(
                    outcome=locks_pb2.ACQUIRED,
                    holder_session_id=sid,
                    fencing_token=token,
                )
            if holder == sid:
                return locks_pb2.AcquireLockResponse(
                    outcome=locks_pb2.ALREADY_HELD_BY_SESSION,
                    holder_session_id=sid,
                    fencing_token=self.tokens[name],
                )
            return locks_pb2.AcquireLockResponse(
                outcome=locks_pb2.HELD_BY_OTHER,
                holder_session_id=holder,
                fencing_token=self.tokens[name],
            )

    def ReleaseLock(self, request, context):
        with self._lock:
            name = request.name
            sid = request.session_id
            if name not in self.locks:
                return locks_pb2.ReleaseLockResponse(outcome=locks_pb2.NOT_HELD)
            if self.locks[name] != sid:
                return locks_pb2.ReleaseLockResponse(
                    outcome=locks_pb2.NOT_HELD_BY_SESSION
                )
            del self.locks[name]
            self.tokens.pop(name, None)
            return locks_pb2.ReleaseLockResponse(outcome=locks_pb2.RELEASED)


# --------------------------------------------------------------------
# KV service stub
# --------------------------------------------------------------------


class _InMemoryKvService(kv_pb2_grpc.KvServiceServicer):
    def __init__(self):
        self._store: Dict[str, List[kv_pb2.KvEntry]] = {}
        self._rev = 0
        self._subscribers: List[tuple[str, "queue.SimpleQueue[Optional[kv_pb2.KvEvent]]"]] = []
        self._lock = threading.Lock()

    def _next_rev(self) -> int:
        self._rev += 1
        return self._rev

    def _publish(self, event: kv_pb2.KvEvent) -> None:
        for prefix, q in list(self._subscribers):
            if not prefix or event.entry.key.startswith(prefix):
                q.put(event)

    def Put(self, request, context):
        with self._lock:
            history = self._store.setdefault(request.key, [])
            previous: Optional[kv_pb2.KvEntry] = None
            had_prev = False
            if history and not history[-1].deleted:
                previous = history[-1]
                had_prev = True
            next_version = (history[-1].version if history else 0) + 1
            now_ms = int(time.time() * 1000)
            entry = kv_pb2.KvEntry(
                key=request.key,
                value=request.value,
                version=next_version,
                mod_revision=self._next_rev(),
                epoch_ms=now_ms,
                deleted=False,
            )
            history.append(entry)
            resp = kv_pb2.PutResponse(entry=entry, had_previous=had_prev)
            if previous is not None:
                resp.previous.CopyFrom(previous)
            event = kv_pb2.KvEvent(
                type=kv_pb2.PUT_EVENT,
                entry=entry,
                had_previous=had_prev,
            )
            if previous is not None:
                event.previous.CopyFrom(previous)
            self._publish(event)
            return resp

    def Get(self, request, context):
        with self._lock:
            history = self._store.get(request.key)
            if not history:
                return kv_pb2.GetResponse(found=False)
            if request.version > 0:
                for e in history:
                    if e.version == request.version:
                        return kv_pb2.GetResponse(found=True, entry=e)
                return kv_pb2.GetResponse(found=False)
            return kv_pb2.GetResponse(found=True, entry=history[-1])

    def Delete(self, request, context):
        with self._lock:
            history = self._store.get(request.key)
            if not history or history[-1].deleted:
                return kv_pb2.DeleteResponse(deleted=False, had_previous=False)
            previous = history[-1]
            next_version = previous.version + 1
            now_ms = int(time.time() * 1000)
            tombstone = kv_pb2.KvEntry(
                key=request.key,
                value=b"",
                version=next_version,
                mod_revision=self._next_rev(),
                epoch_ms=now_ms,
                deleted=True,
            )
            history.append(tombstone)
            resp = kv_pb2.DeleteResponse(
                deleted=True, had_previous=True, previous=previous, tombstone=tombstone
            )
            event = kv_pb2.KvEvent(
                type=kv_pb2.DELETE_EVENT,
                entry=tombstone,
                previous=previous,
                had_previous=True,
            )
            self._publish(event)
            return resp

    def Range(self, request, context):
        with self._lock:
            entries = []
            for key in sorted(self._store):
                if request.key_prefix and not key.startswith(request.key_prefix):
                    continue
                latest = self._store[key][-1]
                if latest.deleted and not request.include_deleted:
                    continue
                entries.append(latest)
                if request.limit > 0 and len(entries) >= request.limit:
                    break
            return kv_pb2.RangeResponse(entries=entries)

    def History(self, request, context):
        with self._lock:
            history = list(self._store.get(request.key, []))
            history.sort(key=lambda e: e.version, reverse=True)
            if request.limit > 0:
                history = history[: request.limit]
            return kv_pb2.HistoryResponse(entries=history)

    def Watch(self, request, context):
        import queue

        q: "queue.SimpleQueue[Optional[kv_pb2.KvEvent]]" = queue.SimpleQueue()
        entry = (request.key_prefix, q)
        with self._lock:
            self._subscribers.append(entry)

        def _on_cancel():
            with self._lock:
                try:
                    self._subscribers.remove(entry)
                except ValueError:
                    pass
            q.put(None)

        context.add_callback(_on_cancel)
        try:
            while True:
                event = q.get()
                if event is None:
                    return
                yield event
        finally:
            with self._lock:
                try:
                    self._subscribers.remove(entry)
                except ValueError:
                    pass


# --------------------------------------------------------------------
# Pytest fixtures
# --------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _ServerHandle:
    def __init__(self, server: grpc.Server, port: int,
                 lock_svc: _InMemoryLockService, kv_svc: _InMemoryKvService):
        self.server = server
        self.port = port
        self.endpoint = f"127.0.0.1:{port}"
        self.lock = lock_svc
        self.kv = kv_svc

    def stop(self) -> None:
        self.server.stop(grace=1).wait()


def _start_server() -> _ServerHandle:
    lock_svc = _InMemoryLockService()
    kv_svc = _InMemoryKvService()
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))
    locks_pb2_grpc.add_LockServiceServicer_to_server(lock_svc, server)
    kv_pb2_grpc.add_KvServiceServicer_to_server(kv_svc, server)
    port = _free_port()
    server.add_insecure_port(f"127.0.0.1:{port}")
    server.start()
    return _ServerHandle(server, port, lock_svc, kv_svc)


@pytest.fixture
def aegis_server():
    handle = _start_server()
    try:
        yield handle
    finally:
        handle.stop()


@pytest.fixture
def aegis_servers():
    """Three independent in-memory servers, returned as a list. Useful for
    failover tests: stop one and the client should land on a survivor."""
    handles = [_start_server() for _ in range(3)]
    try:
        yield handles
    finally:
        for h in handles:
            h.stop()
