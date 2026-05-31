"""M7 — config-diff proposer.

Public surface:

- :class:`ConfigPatch` — the proposed delta (per-key before/after pairs).
- :func:`propose_patch` — given an Anomaly + current YAML, returns a patch.
- :class:`PullRequestPayload` — what would be submitted to GitHub.
- :class:`GithubProposer` — production publisher (PyGithub-backed).
- :class:`DryRunProposer` — test / demo publisher; returns the payload.
- :func:`validate_config` / :class:`SafetyVerdict` — M12 safety envelope.
"""

from .diff import ConfigPatch, propose_patch, apply_patch, render_patch_yaml
from .policies import PolicyDecision, decide_policy
from .pr_body import PullRequestPayload, build_pr_payload
from .github_publisher import GithubProposer, DryRunProposer, ProposerResult, BLOCKED_UNSAFE, Verifier
from .safety import (
    SafetyVerdict,
    Violation,
    validate_config,
    validate_merged,
    deep_merge,
    HEARTBEAT_RATIO_K,
    LEASE_TICK_K,
)

__all__ = [
    "ConfigPatch",
    "propose_patch",
    "apply_patch",
    "render_patch_yaml",
    "PolicyDecision",
    "decide_policy",
    "PullRequestPayload",
    "build_pr_payload",
    "GithubProposer",
    "DryRunProposer",
    "ProposerResult",
    "BLOCKED_UNSAFE",
    "Verifier",
    "SafetyVerdict",
    "Violation",
    "validate_config",
    "validate_merged",
    "deep_merge",
    "HEARTBEAT_RATIO_K",
    "LEASE_TICK_K",
]
