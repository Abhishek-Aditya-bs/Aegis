"""Idiomatic Python client for AEGIS — distributed coordination service.

Public surface lives in :class:`AegisClient`; sub-clients on
``client.locks`` and ``client.kv``.
"""

from .client import AegisClient
from .errors import AegisClientError, LockHeldByOther
from .locks import ScopedLock
from .kv import KvEntryView

__all__ = [
    "AegisClient",
    "AegisClientError",
    "LockHeldByOther",
    "ScopedLock",
    "KvEntryView",
]
