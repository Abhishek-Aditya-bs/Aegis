"""Counterfactual Config Verification ("propose *and prove*").

Before the proposer opens a PR for a (safety-passed) config patch, a verifier
replays the *exact* chaos trace that triggered the anomaly under both the current
config and the proposed config in a throwaway sandbox, captures the same telemetry the
classifier consumes, computes a before/after delta on the target metric, and
embeds the empirical result in the PR. If the proposed config does not improve
the metric, the PR is opened as a **draft** / labelled ``no-improvement`` rather
than silently passed off as a win.

Public surface:

- :func:`extract_metrics` / :data:`METRIC_NAMES` — target-metric extraction.
- :class:`SandboxRunner` (protocol), :class:`RecordedSandboxRunner` (offline
  test path), :class:`DockerSandboxRunner` (live demo path).
- :func:`verify_proposal` → :class:`VerificationReport`.

The data-plane invariant is untouched: replay runs in a throwaway sandbox, never
production, and no LLM lives anywhere in this path.
"""

from .metrics import (
    LOWER_IS_BETTER,
    METRIC_NAMES,
    TelemetryCapture,
    client_p99_ms,
    extract_metrics,
    follower_lag_recovery_ms,
    lease_expirations,
    spurious_election_count,
)
from .runners import (
    CHAOS_SCRIPT_FOR_KIND,
    SOURCE_MEASURED,
    SOURCE_RECORDED,
    CaptureResult,
    DockerPlan,
    DockerSandboxRunner,
    RecordedSandboxRunner,
    SandboxRunner,
    chaos_script_for,
)
from .verifier import (
    MARGIN,
    TARGET_METRIC_FOR_KIND,
    MetricDelta,
    VerificationReport,
    target_metric_for,
    verify_proposal,
)

__all__ = [
    # metrics
    "LOWER_IS_BETTER",
    "METRIC_NAMES",
    "TelemetryCapture",
    "extract_metrics",
    "follower_lag_recovery_ms",
    "spurious_election_count",
    "client_p99_ms",
    "lease_expirations",
    # runners
    "SandboxRunner",
    "RecordedSandboxRunner",
    "DockerSandboxRunner",
    "DockerPlan",
    "CaptureResult",
    "SOURCE_MEASURED",
    "SOURCE_RECORDED",
    "CHAOS_SCRIPT_FOR_KIND",
    "chaos_script_for",
    # verifier
    "verify_proposal",
    "VerificationReport",
    "MetricDelta",
    "TARGET_METRIC_FOR_KIND",
    "target_metric_for",
    "MARGIN",
]
