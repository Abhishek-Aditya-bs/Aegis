"""CLI runner — tails Redis Streams + scrapes Prometheus, prints Anomaly JSON.

Designed for the demo loop:

    aegis-classifier \\
        --redis-url redis://localhost:6379 \\
        --prometheus-url http://localhost:8081/actuator/prometheus \\
        --window-seconds 30

Each tick (every ``--window-seconds``) the runner:

1. Drains pending Redis Streams entries into a :class:`TelemetryWindow`.
2. Scrapes one Prometheus endpoint and merges samples into the same window.
3. Runs :class:`ClassifierGraph`.
4. Emits the resulting Anomaly as one-line JSON to stdout.

This is the surface the config proposer and the dashboard read from.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Iterable

from ..common.prometheus import scrape_one
from ..common.redis_consumer import RedisStreamConsumer
from ..common.telemetry import TelemetryWindow, utcnow
from .graph import ClassifierGraph


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="aegis-classifier",
                                description="Tails AEGIS telemetry + emits anomalies.")
    p.add_argument("--redis-url", default=os.environ.get("AEGIS_AGENT_REDIS_URL"),
                   help="Redis Streams URL. Omit to skip stream ingestion.")
    p.add_argument("--stream", default=os.environ.get("AEGIS_AGENT_STREAM", "aegis.events"))
    p.add_argument("--prometheus-url", action="append", default=None,
                   help="One or more Prometheus scrape URLs. Repeat to add more.")
    p.add_argument("--window-seconds", type=float, default=30.0)
    p.add_argument("--once", action="store_true", help="Emit one anomaly and exit.")
    p.add_argument("--starting-id", default="$", help="Redis stream start id (default $ = tail).")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    prom_urls: list[str] = list(args.prometheus_url or [])
    if not prom_urls and os.environ.get("AEGIS_AGENT_PROM_URL"):
        prom_urls.append(os.environ["AEGIS_AGENT_PROM_URL"])

    consumer = None
    if args.redis_url:
        consumer = _connect_redis(args.redis_url, args.stream, args.starting_id)

    graph = ClassifierGraph()

    while True:
        window = TelemetryWindow.empty(observed_at=utcnow(), window_seconds=args.window_seconds)
        if consumer is not None:
            for sample in consumer.tail(batch_size=256, block_ms=int(args.window_seconds * 1000)):
                window.events.append(sample)
        for url in prom_urls:
            try:
                window.metrics.extend(scrape_one(url, default_labels=_default_labels(url)))
            except Exception as e:
                print(json.dumps({"level": "warn", "msg": "prom scrape failed",
                                   "url": url, "error": str(e)}), file=sys.stderr)

        window.ended_at = utcnow()
        anomaly = graph.classify(window)
        sys.stdout.write(json.dumps(anomaly.to_dict(), default=_json_default) + "\n")
        sys.stdout.flush()

        if args.once:
            return 0


def _default_labels(url: str) -> dict[str, str]:
    """Best-effort: pull a ``node=hostname`` label from the URL host.

    The Prometheus exposition itself doesn't tag metrics by node when only
    one node is being scraped (Spring Boot Actuator omits the label), so we
    inject one here based on the host:port the agent is dialling. This is
    what makes per-node aggregation work in :func:`check_split_brain`.
    """
    try:
        from urllib.parse import urlparse
        u = urlparse(url)
        host = u.hostname or "unknown"
        port = u.port or 0
        return {"node": f"{host}:{port}" if port else host}
    except Exception:
        return {}


def _json_default(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    raise TypeError(f"unserialisable {type(value)!r}")


def _connect_redis(url: str, stream_key: str, starting_id: str) -> RedisStreamConsumer:
    import redis
    client = redis.Redis.from_url(url)
    return RedisStreamConsumer(client=client, stream_key=stream_key, starting_id=starting_id)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
