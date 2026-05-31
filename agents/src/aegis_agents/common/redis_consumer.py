"""Redis Streams consumer for the AEGIS event feed.

Wraps ``XREAD BLOCK`` so the classifier loop reads:

    consumer = RedisStreamConsumer(url, stream_key="aegis.events")
    for sample in consumer.tail(batch_size=64, block_ms=1000):
        ...

Keeps the last-seen id in memory so a restart resumes from
``$`` (latest) by default; pass ``starting_id="0"`` to replay history.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Protocol

from .telemetry import RaftEventSample


class StreamReader(Protocol):
    """Narrow contract the consumer needs from ``redis.Redis``. Lets tests
    inject an in-memory stream without spinning up a real Redis."""

    def xread(self, streams: dict[str, str], count: int | None = ..., block: int | None = ...) -> list:
        ...


@dataclass
class RedisStreamConsumer:
    client: StreamReader
    stream_key: str = "aegis.events"
    starting_id: str = "$"

    def __post_init__(self) -> None:
        self._cursor = self.starting_id

    def tail(self, *, batch_size: int = 64, block_ms: int = 1000) -> Iterator[RaftEventSample]:
        """Block until at least one entry arrives (or the timeout elapses),
        then yield every parsed event. Stops when the underlying client
        returns nothing — caller can re-invoke in a loop."""
        result = self.client.xread({self.stream_key: self._cursor}, count=batch_size, block=block_ms)
        if not result:
            return
        for _, entries in _normalise(result):
            for entry_id, fields in entries:
                self._cursor = _decode(entry_id)
                decoded = {_decode(k): _decode(v) for k, v in fields.items()}
                try:
                    yield RaftEventSample.from_stream_fields(decoded)
                except ValueError:
                    # Skip malformed entries — telemetry must never crash the agent.
                    continue


def from_url(url: str, *, stream_key: str = "aegis.events", starting_id: str = "$") -> RedisStreamConsumer:
    import redis  # local import: importing redis at module load forces it on every test
    client = redis.Redis.from_url(url, decode_responses=False)
    return RedisStreamConsumer(client=client, stream_key=stream_key, starting_id=starting_id)


def _normalise(result) -> list:
    # redis-py returns list of (stream_name, [(entry_id, {field: val, ...}), ...])
    # — both as bytes by default. Already an iterable; just pass through.
    return result


def _decode(v) -> str:
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    return str(v)
