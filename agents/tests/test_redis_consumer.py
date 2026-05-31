from aegis_agents.common.redis_consumer import RedisStreamConsumer


class FakeRedis:
    def __init__(self, entries):
        # entries is list of (id, fields_dict)
        self._entries = list(entries)
        self._idx = 0

    def xread(self, streams, count=None, block=None):
        if self._idx >= len(self._entries):
            return []
        cur = self._entries[self._idx:self._idx + (count or 64)]
        self._idx += len(cur)
        # Mimic redis-py's bytes return shape.
        out = [(b"aegis.events", [
            (str(eid).encode(), {k.encode(): v.encode() for k, v in fields.items()})
            for eid, fields in cur
        ])]
        return out


def test_tail_yields_parsed_events():
    fake = FakeRedis([
        ("1700-0", {"type": "term_changed", "node": "node1",
                    "at": "2026-05-26T12:00:01Z",
                    "previous_term": "12", "new_term": "13"}),
        ("1701-0", {"type": "leader_changed", "node": "node1",
                    "at": "2026-05-26T12:00:02Z",
                    "term": "13", "previous_leader": "node2", "new_leader": "node1"}),
    ])
    consumer = RedisStreamConsumer(client=fake, stream_key="aegis.events")
    events = list(consumer.tail(batch_size=32, block_ms=100))
    assert [e.type for e in events] == ["term_changed", "leader_changed"]
    assert events[1].fields["new_leader"] == "node1"


def test_tail_skips_malformed_entries():
    fake = FakeRedis([
        ("1700-0", {"type": "term_changed", "node": "node1",
                    "at": "2026-05-26T12:00:01Z"}),
        # Missing required ``node`` field — should be skipped, not crash.
        ("1701-0", {"type": "broken", "at": "2026-05-26T12:00:02Z"}),
    ])
    consumer = RedisStreamConsumer(client=fake, stream_key="aegis.events")
    events = list(consumer.tail())
    assert len(events) == 1
    assert events[0].type == "term_changed"
