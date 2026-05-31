"""Labelled incident corpus — the seed for root-cause diagnosis evaluation
and the ``ConsensusOps-Bench`` benchmark.

Each corpus entry is a self-contained JSON document with the *same* shape
as the chaos traces (``observed_at`` / ``window_seconds`` / ``events`` /
``metrics``) plus a **ground-truth root-cause label** that the diagnoser is
scored against.

Why a separate root-cause taxonomy (not just the classifier ``kind``)
-------------------------------------------------------------------
The deterministic classifier answers *"what anomaly signal fired?"*
(``slow_follower``, ``split_brain_risk`` …). Root-cause diagnosis answers
the harder operational question *"what actually caused it?"* — the thing an
SRE writes in the Root Cause section of a postmortem. A single classifier
kind can map to several root causes (a lagging follower may be a slow disk,
a saturated link, or a GC pause), and a single root cause can light up
several classifier signals (a network partition shows up as split-brain
*and* election churn). So the corpus labels root causes, not anomaly kinds.

ROOT_CAUSES
-----------
- ``slow_follower_disk``  — one follower's append pipeline can't keep up
  (disk / IO / GC pressure on that host). Sustained single-follower lag,
  no leadership churn.
- ``network_partition``   — a link or node isolation: concurrent leaders,
  partition-heal signatures, or lag that co-occurs with leader changes.
- ``clock_drift``         — a node's wall clock diverged (NTP/chrony broke);
  shows up as cross-node timestamp spread / future-stamped events.
- ``election_storm``      — rapid, repeated term changes; no node holds
  leadership long enough to commit.
- ``lease_starvation``    — lease expirations spike relative to renewals
  (tick-scheduler starvation or a congested renew apply path).
- ``healthy``             — no anomaly; baseline operation.

Schema (one JSON object per ``*.json`` file in the corpus dir)
--------------------------------------------------------------
::

    {
      "id":            "slow_follower_disk-0003",   # unique, stable
      "root_cause":    "slow_follower_disk",        # ground-truth label (REQUIRED)
      "classifier_label": "slow_follower",          # the kind the classifier should fire (informational)
      "severity":      "warning" | "critical" | "info",
      "synthetic":     true,                         # generated vs. hand-authored fixture
      "notes":         "free-text provenance",
      "observed_at":   "2026-05-26T12:00:30Z",       # ISO-8601 UTC
      "window_seconds": 30,
      "events":  [ { "type": ..., "node": ..., "at": ..., ... }, ... ],
      "metrics": [ { "name": ..., "labels": {...}, "value": ... }, ... ]
    }

The ``events`` / ``metrics`` arrays are byte-compatible with
:mod:`aegis_agents.classifier.replay` and
:class:`aegis_agents.postmortem.telemetry_source.CannedTelemetrySource`, so a
corpus entry can be replayed through the classifier *and* drafted into a
postmortem with zero translation.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

# The six ground-truth root causes the diagnoser ranks over.
ROOT_CAUSES: tuple[str, ...] = (
    "slow_follower_disk",
    "network_partition",
    "clock_drift",
    "election_storm",
    "lease_starvation",
    "healthy",
)

# Map a classifier anomaly kind → its *most common* root cause. Used to
# derive labels for the seed fixtures and as a heuristic prior. This is a
# many-to-one default, not a bijection (see module docstring).
KIND_TO_ROOT_CAUSE: dict[str, str] = {
    "slow_follower": "slow_follower_disk",
    "split_brain_risk": "network_partition",
    "clock_skew": "clock_drift",
    "election_churn": "election_storm",
    "lease_starvation": "lease_starvation",
    "none": "healthy",
}

# Default corpus directory: agents/incidents/ (two levels up from src/.../postmortem).
DEFAULT_CORPUS_DIR = (
    Path(__file__).resolve().parents[3] / "incidents"
)


@dataclass(frozen=True)
class IncidentRecord:
    """One labelled corpus entry, parsed and validated."""

    id: str
    root_cause: str
    classifier_label: str
    severity: str
    observed_at: datetime
    window_seconds: float
    events: list[dict[str, Any]]
    metrics: list[dict[str, Any]]
    synthetic: bool = False
    notes: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "IncidentRecord":
        root_cause = payload.get("root_cause")
        if root_cause not in ROOT_CAUSES:
            raise ValueError(
                f"incident {payload.get('id')!r}: root_cause {root_cause!r} "
                f"not one of {ROOT_CAUSES}"
            )
        return cls(
            id=str(payload["id"]),
            root_cause=str(root_cause),
            classifier_label=str(payload.get("classifier_label", "")),
            severity=str(payload.get("severity", "warning")),
            observed_at=_parse_dt(payload["observed_at"]),
            window_seconds=float(payload.get("window_seconds", 30.0)),
            events=list(payload.get("events") or []),
            metrics=list(payload.get("metrics") or []),
            synthetic=bool(payload.get("synthetic", False)),
            notes=str(payload.get("notes", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "root_cause": self.root_cause,
            "classifier_label": self.classifier_label,
            "severity": self.severity,
            "synthetic": self.synthetic,
            "notes": self.notes,
            "observed_at": self.observed_at.astimezone(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "window_seconds": self.window_seconds,
            "events": self.events,
            "metrics": self.metrics,
        }

    def to_trace_dict(self) -> dict[str, Any]:
        """Project to the chaos/replay trace shape (``label`` = classifier kind).

        Lets a corpus entry be fed straight into
        :meth:`aegis_agents.classifier.replay.Trace.from_dict`.
        """
        return {
            "label": self.classifier_label,
            "observed_at": self.observed_at.astimezone(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "window_seconds": self.window_seconds,
            "events": self.events,
            "metrics": self.metrics,
        }


def load_corpus(corpus_dir: str | Path | None = None) -> list[IncidentRecord]:
    """Load + validate every ``*.json`` incident in ``corpus_dir``.

    Sorted by id for deterministic iteration. Raises if any entry is missing
    a valid ``root_cause`` (the eval harness depends on a labelled corpus).
    """
    directory = Path(corpus_dir) if corpus_dir is not None else DEFAULT_CORPUS_DIR
    records: list[IncidentRecord] = []
    for path in sorted(directory.glob("*.json")):
        payload = json.loads(path.read_text())
        records.append(IncidentRecord.from_dict(payload))
    records.sort(key=lambda r: r.id)
    return records


# --------------------------------------------------------------------------- #
# Corpus generation                                                           #
# --------------------------------------------------------------------------- #
def generate_corpus(seed_fixtures: Iterable[Path]) -> list[IncidentRecord]:
    """Build the labelled corpus from the 7 seed fixtures + synthetic variants.

    Strategy: each seed fixture becomes a labelled "anchor" incident, then we
    fan out parameterised variants (vary lag magnitude, churn count, skew
    offset, expiration counts, and a few cross-signal *combinations*) so the
    diagnoser is scored on more than the 7 hand-authored cases. The generation
    is fully deterministic (no RNG) so the corpus is reproducible in CI.
    """
    records: list[IncidentRecord] = []

    # 1. Anchor each seed fixture as a labelled record.
    for path in sorted(seed_fixtures):
        payload = json.loads(path.read_text())
        kind = str(payload.get("label", "none"))
        root_cause = KIND_TO_ROOT_CAUSE.get(kind, "healthy")
        records.append(
            IncidentRecord(
                id=f"seed-{path.stem}",
                root_cause=root_cause,
                classifier_label=kind,
                severity=str(payload.get("severity", "warning")),
                observed_at=_parse_dt(payload["observed_at"]),
                window_seconds=float(payload.get("window_seconds", 30.0)),
                events=list(payload.get("events") or []),
                metrics=list(payload.get("metrics") or []),
                synthetic=False,
                notes=f"hand-authored seed fixture {path.name}",
            )
        )

    # 2. Synthetic variants — one family per root cause.
    records.extend(_gen_slow_follower_disk())
    records.extend(_gen_network_partition())
    records.extend(_gen_clock_drift())
    records.extend(_gen_election_storm())
    records.extend(_gen_lease_starvation())
    records.extend(_gen_healthy())

    return records


_BASE = datetime(2026, 6, 1, 9, 0, 0, tzinfo=timezone.utc)


def _gen_slow_follower_disk() -> list[IncidentRecord]:
    out: list[IncidentRecord] = []
    for i, lag in enumerate((80.0, 150.0, 240.0, 380.0, 520.0, 900.0)):
        follower = f"node{2 + (i % 3)}"
        severity = "critical" if lag >= 200.0 else "warning"
        lags = [
            {"id": "node2", "match_index": 50000, "lag": 1},
            {"id": "node3", "match_index": 50000, "lag": 0},
            {"id": "node4", "match_index": 50000, "lag": 2},
            {"id": "node5", "match_index": 50000, "lag": 1},
        ]
        for entry in lags:
            if entry["id"] == follower:
                entry["lag"] = int(lag)
        observed = _BASE + timedelta(minutes=i)
        out.append(
            IncidentRecord(
                id=f"slow_follower_disk-{i:04d}",
                root_cause="slow_follower_disk",
                classifier_label="slow_follower",
                severity=severity,
                observed_at=observed,
                window_seconds=30.0,
                events=[
                    {
                        "type": "log_lag_sampled",
                        "node": "node1",
                        "at": _iso(observed - timedelta(seconds=10)),
                        "commit_index": "50100",
                        "follower_lags": json.dumps(lags),
                    }
                ],
                metrics=[
                    {"name": "aegis_raft_is_leader", "labels": {"node": "node1"}, "value": 1.0},
                    {
                        "name": "aegis_raft_log_lag",
                        "labels": {"node": "node1", "follower": follower},
                        "value": lag,
                    },
                ],
                synthetic=True,
                notes=f"single follower {follower} disk-bound, lag={lag:.0f}",
            )
        )
    return out


def _gen_network_partition() -> list[IncidentRecord]:
    out: list[IncidentRecord] = []
    # Concurrent-leader (split-brain) variants of varying term gaps.
    for i, (t_a, t_b) in enumerate(((17, 18), (30, 31), (44, 46), (8, 9))):
        observed = _BASE + timedelta(hours=1, minutes=i)
        out.append(
            IncidentRecord(
                id=f"network_partition-{i:04d}",
                root_cause="network_partition",
                classifier_label="split_brain_risk",
                severity="critical",
                observed_at=observed,
                window_seconds=30.0,
                events=[
                    {
                        "type": "leader_changed",
                        "node": "node1",
                        "at": _iso(observed - timedelta(seconds=8)),
                        "term": str(t_a),
                        "previous_leader": "node1",
                        "new_leader": "node1",
                    },
                    {
                        "type": "leader_changed",
                        "node": "node3",
                        "at": _iso(observed - timedelta(seconds=4)),
                        "term": str(t_b),
                        "previous_leader": "node1",
                        "new_leader": "node3",
                    },
                ],
                metrics=[
                    {"name": "aegis_raft_is_leader", "labels": {"node": "node1"}, "value": 1.0},
                    {"name": "aegis_raft_is_leader", "labels": {"node": "node3"}, "value": 1.0},
                    {"name": "aegis_raft_term", "labels": {"node": "node1"}, "value": float(t_a)},
                    {"name": "aegis_raft_term", "labels": {"node": "node3"}, "value": float(t_b)},
                ],
                synthetic=True,
                notes=f"two leaders node1(t={t_a}) + node3(t={t_b}) after partition",
            )
        )
    return out


def _gen_clock_drift() -> list[IncidentRecord]:
    out: list[IncidentRecord] = []
    for i, skew_ms in enumerate((900, 1400, 2200, 3500)):
        observed = _BASE + timedelta(hours=2, minutes=i)
        severity = "critical" if skew_ms >= 2000 else "warning"
        # node3's events are stamped skew_ms into the future relative to the window end.
        future_at = observed + timedelta(milliseconds=skew_ms)
        out.append(
            IncidentRecord(
                id=f"clock_drift-{i:04d}",
                root_cause="clock_drift",
                classifier_label="clock_skew",
                severity=severity,
                observed_at=observed,
                window_seconds=30.0,
                events=[
                    {
                        "type": "role_changed",
                        "node": "node1",
                        "at": _iso(observed - timedelta(seconds=8)),
                        "term": "12",
                        "previous_role": "FOLLOWER",
                        "new_role": "FOLLOWER",
                    },
                    {
                        "type": "role_changed",
                        "node": "node3",
                        "at": _iso(future_at),
                        "term": "12",
                        "previous_role": "FOLLOWER",
                        "new_role": "FOLLOWER",
                    },
                ],
                metrics=[
                    {"name": "aegis_raft_is_leader", "labels": {"node": "node1"}, "value": 1.0},
                    {"name": "aegis_raft_is_leader", "labels": {"node": "node3"}, "value": 0.0},
                ],
                synthetic=True,
                notes=f"node3 clock {skew_ms}ms ahead",
            )
        )
    return out


def _gen_election_storm() -> list[IncidentRecord]:
    out: list[IncidentRecord] = []
    for i, churn in enumerate((4, 6, 9, 12)):
        observed = _BASE + timedelta(hours=3, minutes=i)
        severity = "critical" if churn >= 6 else "warning"
        events = []
        base_term = 20
        start = observed - timedelta(seconds=28)
        for k in range(churn):
            at = start + timedelta(seconds=k * (28.0 / max(churn, 1)))
            node = f"node{1 + (k % 3)}"
            events.append(
                {
                    "type": "term_changed",
                    "node": node,
                    "at": _iso(at),
                    "previous_term": str(base_term + k),
                    "new_term": str(base_term + k + 1),
                }
            )
        out.append(
            IncidentRecord(
                id=f"election_storm-{i:04d}",
                root_cause="election_storm",
                classifier_label="election_churn",
                severity=severity,
                observed_at=observed,
                window_seconds=30.0,
                events=events,
                metrics=[
                    {"name": "aegis_raft_is_leader", "labels": {"node": "node1"}, "value": 0.0},
                    {"name": "aegis_raft_is_leader", "labels": {"node": "node2"}, "value": 0.0},
                    {
                        "name": "aegis_raft_term",
                        "labels": {"node": "node1"},
                        "value": float(base_term + churn + 1),
                    },
                ],
                synthetic=True,
                notes=f"{churn} term changes in 28s",
            )
        )
    return out


def _gen_lease_starvation() -> list[IncidentRecord]:
    out: list[IncidentRecord] = []
    for i, (exp, ren) in enumerate(((40, 38), (84, 38), (120, 20), (200, 10))):
        observed = _BASE + timedelta(hours=4, minutes=i)
        rate = exp / 30.0
        severity = "critical" if (rate >= 2.0 or exp / max(ren, 1) >= 0.5) else "warning"
        out.append(
            IncidentRecord(
                id=f"lease_starvation-{i:04d}",
                root_cause="lease_starvation",
                classifier_label="lease_starvation",
                severity=severity,
                observed_at=observed,
                window_seconds=30.0,
                events=[],
                metrics=[
                    {"name": "aegis_raft_is_leader", "labels": {"node": "node1"}, "value": 1.0},
                    {
                        "name": "aegis_lease_renewals_total",
                        "labels": {"node": "node1"},
                        "value": float(ren),
                    },
                    {
                        "name": "aegis_lease_expirations_total",
                        "labels": {"node": "node1"},
                        "value": float(exp),
                    },
                    {
                        "name": "aegis_lock_releases_by_expiry_total",
                        "labels": {"node": "node1"},
                        "value": float(exp),
                    },
                ],
                synthetic=True,
                notes=f"{exp} expirations vs {ren} renewals in 30s",
            )
        )
    return out


def _gen_healthy() -> list[IncidentRecord]:
    out: list[IncidentRecord] = []
    for i in range(4):
        observed = _BASE + timedelta(hours=5, minutes=i)
        lags = [
            {"id": f"node{n}", "match_index": 90000, "lag": (i + n) % 2}
            for n in range(2, 6)
        ]
        out.append(
            IncidentRecord(
                id=f"healthy-{i:04d}",
                root_cause="healthy",
                classifier_label="none",
                severity="info",
                observed_at=observed,
                window_seconds=30.0,
                events=[
                    {
                        "type": "log_lag_sampled",
                        "node": "node1",
                        "at": _iso(observed - timedelta(seconds=10)),
                        "commit_index": "90100",
                        "follower_lags": json.dumps(lags),
                    }
                ],
                metrics=[
                    {"name": "aegis_raft_is_leader", "labels": {"node": "node1"}, "value": 1.0},
                    {
                        "name": "aegis_raft_log_lag",
                        "labels": {"node": "node1", "follower": "node2"},
                        "value": float((i + 2) % 2),
                    },
                    {
                        "name": "aegis_lease_renewals_total",
                        "labels": {"node": "node1"},
                        "value": float(1000 + i * 10),
                    },
                    {
                        "name": "aegis_lease_expirations_total",
                        "labels": {"node": "node1"},
                        "value": 0.0,
                    },
                ],
                synthetic=True,
                notes="baseline healthy operation",
            )
        )
    return out


# --------------------------------------------------------------------------- #
# helpers                                                                      #
# --------------------------------------------------------------------------- #
def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def write_corpus(records: Iterable[IncidentRecord], corpus_dir: str | Path) -> int:
    """Write each record as ``<id>.json`` into ``corpus_dir``. Returns count."""
    directory = Path(corpus_dir)
    directory.mkdir(parents=True, exist_ok=True)
    n = 0
    for record in records:
        path = directory / f"{record.id}.json"
        path.write_text(json.dumps(record.to_dict(), indent=2) + "\n")
        n += 1
    return n


def _seed_fixture_dir() -> Path:
    """Locate ``agents/tests/fixtures`` relative to this module."""
    return Path(__file__).resolve().parents[3] / "tests" / "fixtures"


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI glue
    """Regenerate the labelled corpus into ``agents/incidents/``.

    Deterministic: re-running overwrites with identical bytes. Run with
    ``python -m aegis_agents.postmortem.corpus``.
    """
    import argparse

    p = argparse.ArgumentParser(prog="aegis-corpus",
                                description="Regenerate the M13 labelled incident corpus.")
    p.add_argument("--out", type=Path, default=DEFAULT_CORPUS_DIR)
    p.add_argument("--fixtures", type=Path, default=_seed_fixture_dir())
    args = p.parse_args(argv)

    seed = sorted(Path(args.fixtures).glob("*.json"))
    records = generate_corpus(seed)
    n = write_corpus(records, args.out)
    by_cause: dict[str, int] = {}
    for r in records:
        by_cause[r.root_cause] = by_cause.get(r.root_cause, 0) + 1
    print(json.dumps({"written": n, "dir": str(args.out), "by_root_cause": by_cause}, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
