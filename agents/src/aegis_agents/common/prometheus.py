"""Tiny Prometheus exposition-format parser.

We only need the subset Micrometer produces on `/actuator/prometheus`:

- ``# HELP <name> <text>``
- ``# TYPE <name> gauge|counter|summary|histogram``
- ``<name>{labels...} <value>[ <timestamp_ms>]``

No need for a full parser — we just want the metrics the classifier
consumes (gauges + ``_total`` counters + summary quantiles).

Why hand-roll instead of pulling in ``prometheus-client`` parser:
the prometheus-client lib's parsing of summary/histogram is awkward and
we never need histogram bucket counts here. 80 lines is enough.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from .telemetry import MetricSample


def parse_exposition(text: str, *, observed_at: datetime | None = None,
                      default_labels: dict[str, str] | None = None) -> list[MetricSample]:
    """Parse Prometheus text-format into :class:`MetricSample`s.

    ``default_labels`` are merged into every sample (e.g. ``{"node": "node1"}``
    when scraping a single node and the metric itself doesn't carry the label).
    """
    if observed_at is None:
        observed_at = datetime.now(tz=timezone.utc)
    out: list[MetricSample] = []
    extras = dict(default_labels or {})
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            sample = _parse_sample(line, observed_at)
        except ValueError:
            continue
        if extras:
            merged = dict(extras)
            merged.update(sample.labels)
            sample = MetricSample(name=sample.name, labels=merged, value=sample.value, at=sample.at)
        out.append(sample)
    return out


def _parse_sample(line: str, observed_at: datetime) -> MetricSample:
    # name{l="v",l2="v2"} 0.5 [1748293822123]
    brace = line.find("{")
    if brace == -1:
        name, _, rest = line.partition(" ")
        labels: dict[str, str] = {}
    else:
        name = line[:brace]
        rbr = line.find("}", brace)
        if rbr == -1:
            raise ValueError("unterminated label set")
        labels = _parse_labels(line[brace + 1:rbr])
        rest = line[rbr + 1:].strip()
    value_str, _, _ts = rest.partition(" ")
    try:
        value = float(value_str)
    except ValueError as e:
        raise ValueError(f"bad value {value_str!r}") from e
    return MetricSample(name=name, labels=labels, value=value, at=observed_at)


def _parse_labels(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    i = 0
    n = len(body)
    while i < n:
        # key
        eq = body.find("=", i)
        if eq == -1:
            break
        key = body[i:eq].strip()
        if body[eq + 1] != '"':
            raise ValueError("expected quoted label value")
        # find closing quote, handling escaped \\ and \"
        j = eq + 2
        buf: list[str] = []
        while j < n:
            c = body[j]
            if c == "\\" and j + 1 < n:
                buf.append(body[j + 1])
                j += 2
                continue
            if c == '"':
                break
            buf.append(c)
            j += 1
        out[key] = "".join(buf)
        # advance past closing quote + optional comma
        i = j + 1
        if i < n and body[i] == ",":
            i += 1
        while i < n and body[i] == " ":
            i += 1
    return out


def scrape_one(url: str, *, timeout: float = 5.0, default_labels: dict[str, str] | None = None,
               http_get=None) -> list[MetricSample]:
    """Scrape a single ``/actuator/prometheus`` endpoint and return parsed samples.

    ``http_get`` is injectable so tests don't have to monkey-patch ``requests``.
    """
    if http_get is None:
        import requests  # local import keeps the module test-friendly
        http_get = lambda u, t: requests.get(u, timeout=t)  # noqa: E731
    response = http_get(url, timeout)
    if hasattr(response, "raise_for_status"):
        response.raise_for_status()
    text = getattr(response, "text", "") or ""
    return parse_exposition(text, default_labels=default_labels)
