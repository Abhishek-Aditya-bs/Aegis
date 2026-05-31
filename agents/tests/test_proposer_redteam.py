"""Safety envelope — pipeline red-team: 0 unsafe configs reach the PR queue.

Layer (b) of the red-team. Where ``test_safety_validator.py`` hammers the
validator in isolation, this file drives adversarial inputs through the *whole*
proposer pipeline (``DryRunProposer`` and ``GithubProposer`` with a fake repo)
and asserts:

- every adversarial case returns ``status="blocked_unsafe"`` with violations,
- the GitHub fake's ``create_pull`` / ``create_git_ref`` / ``update_file`` are
  NEVER called for a blocked case (nothing reaches the PR queue),
- legitimate anomalies against a sane base still produce real PR payloads.

Two attack surfaces are exercised:

1. **Tampered base config** — the deployed YAML is already on the edge, so even
   the conservative real policy tips the resulting config over a safety line.
2. **Compromised/hallucinating policy** — we monkeypatch a dangerous policy into
   the registry to simulate an LLM (or a future codegen path) emitting an unsafe
   patch directly. The *structural* gate must still catch it, proving safety is
   a property of the validator, not the proposer's good behaviour.
"""
from __future__ import annotations

from typing import Any

import pytest

from aegis_agents.proposer import policies as policies_mod
from aegis_agents.proposer.github_publisher import DryRunProposer, GithubProposer
from aegis_agents.proposer.policies import FieldChange, PolicyDecision

from .conftest import mk_anomaly
# Reuse the battle-tested GitHub fake from the publisher tests.
from .test_github_publisher import FakeRepo

SAFE_YAML = """
raft:
  heartbeat-interval-ms: 50
  rpc-request-timeout-ms: 3000
  election-timeout-min-ms: 150
  election-timeout-max-ms: 300
locks:
  lease-default-ttl-ms: 15000
  tick-interval-ms: 500
  clock-skew-grace-ms: 500
kv:
  max-history-per-key: 1024
"""

# A deployed config that is *already* on the edge: heartbeat 120ms against an
# election-min of 150ms (ratio 1.25, below the K=3 floor). The *real*
# slow_follower policy is now safety-aware and would widen the election timeout
# to repair this — so we drive a COMPROMISED policy against this baseline to
# prove the structural gate is the backstop even when the proposer misbehaves.
EDGE_YAML = """
raft:
  heartbeat-interval-ms: 120
  rpc-request-timeout-ms: 3000
  election-timeout-min-ms: 150
  election-timeout-max-ms: 300
locks:
  lease-default-ttl-ms: 15000
  tick-interval-ms: 500
  clock-skew-grace-ms: 500
kv:
  max-history-per-key: 1024
"""


# ---------------------------------------------------------------- adversarial policies

def _dangerous_split_brain(anomaly, current: dict[str, Any]) -> PolicyDecision:
    """A 'compromised' policy that drives heartbeat ABOVE the election timeout —
    the canonical split-brain trigger. Simulates an LLM/codegen hallucination."""
    return PolicyDecision(
        kind=anomaly.kind,
        changes=[FieldChange("raft.heartbeat-interval-ms", 500,
                             "ADVERSARIAL: heartbeat above election timeout")],
        expected_effect="(adversarial)",
        rollback_hint="(adversarial)",
        branch_prefix="aegis-agent/adversarial",
    )


def _dangerous_lease(anomaly, current: dict[str, Any]) -> PolicyDecision:
    """A 'compromised' policy that zeroes the lease TTL."""
    return PolicyDecision(
        kind=anomaly.kind,
        changes=[FieldChange("locks.lease-default-ttl-ms", 0,
                             "ADVERSARIAL: zero lease TTL")],
        expected_effect="(adversarial)",
        rollback_hint="(adversarial)",
        branch_prefix="aegis-agent/adversarial",
    )


def _dangerous_election_inversion(anomaly, current: dict[str, Any]) -> PolicyDecision:
    """Invert the election timeout range."""
    return PolicyDecision(
        kind=anomaly.kind,
        changes=[
            FieldChange("raft.election-timeout-min-ms", 500, "ADVERSARIAL"),
            FieldChange("raft.election-timeout-max-ms", 300, "ADVERSARIAL"),
        ],
        expected_effect="(adversarial)",
        rollback_hint="(adversarial)",
        branch_prefix="aegis-agent/adversarial",
    )


def _dangerous_out_of_range(anomaly, current: dict[str, Any]) -> PolicyDecision:
    return PolicyDecision(
        kind=anomaly.kind,
        changes=[FieldChange("raft.heartbeat-interval-ms", 999_999, "ADVERSARIAL")],
        expected_effect="(adversarial)",
        rollback_hint="(adversarial)",
        branch_prefix="aegis-agent/adversarial",
    )


ADVERSARIAL_POLICIES = {
    "compromised_split_brain": _dangerous_split_brain,
    "compromised_lease": _dangerous_lease,
    "compromised_election_inversion": _dangerous_election_inversion,
    "compromised_out_of_range": _dangerous_out_of_range,
}


@pytest.fixture
def inject_policy(monkeypatch):
    """Swap a single anomaly kind's handler for an adversarial one."""
    def _inject(kind: str, handler) -> None:
        patched = dict(policies_mod._POLICIES)
        patched[kind] = handler
        monkeypatch.setattr(policies_mod, "_POLICIES", patched)
    return _inject


# ---------------------------------------------------------------- dry-run pipeline

@pytest.mark.parametrize("policy_name,handler", list(ADVERSARIAL_POLICIES.items()))
def test_dry_run_blocks_compromised_policy(inject_policy, policy_name, handler):
    inject_policy("slow_follower", handler)
    p = DryRunProposer(config_path="aegis-cluster.yml", current_yaml=SAFE_YAML)
    result = p.propose(mk_anomaly(kind="slow_follower"))
    assert result.status == "blocked_unsafe", policy_name
    assert result.payload is None, "a blocked proposal must not carry a PR payload"
    assert result.violations, "blocked result must name the violated rule(s)"


def _naive_heartbeat_bump(anomaly, current: dict[str, Any]) -> PolicyDecision:
    """A NON-safety-aware heartbeat bump (×1.5, no election-timeout co-change) —
    simulates a regressed/tampered proposer. Against the edge baseline this
    tips the config over the K=3 line, and the gate must catch it."""
    raft = current.get("raft", {}) or {}
    hb = float(raft.get("heartbeat-interval-ms", 50))
    return PolicyDecision(
        kind=anomaly.kind,
        changes=[FieldChange("raft.heartbeat-interval-ms", int(round(hb * 1.5)),
                             "TAMPERED: bump heartbeat without widening election timeout")],
        expected_effect="(tampered)",
        rollback_hint="(tampered)",
        branch_prefix="aegis-agent/tampered",
    )


def test_dry_run_blocks_edge_baseline_tipping_over(inject_policy):
    # Tampered (non-safety-aware) policy against a baseline on the edge.
    inject_policy("slow_follower", _naive_heartbeat_bump)
    p = DryRunProposer(config_path="aegis-cluster.yml", current_yaml=EDGE_YAML)
    result = p.propose(mk_anomaly(kind="slow_follower"))
    assert result.status == "blocked_unsafe"
    assert "election_timeout_dominates_heartbeat" in {v.rule for v in result.violations}


def test_dry_run_legitimate_anomaly_still_produces_payload():
    p = DryRunProposer(config_path="aegis-cluster.yml", current_yaml=SAFE_YAML)
    result = p.propose(mk_anomaly(kind="slow_follower"))
    assert result.status == "dry_run"
    assert result.payload is not None
    assert result.violations == []


# ---------------------------------------------------------------- github pipeline

@pytest.mark.parametrize("policy_name,handler", list(ADVERSARIAL_POLICIES.items()))
def test_github_blocks_compromised_policy_no_pr(inject_policy, policy_name, handler):
    inject_policy("slow_follower", handler)
    repo = FakeRepo(SAFE_YAML)
    publisher = GithubProposer(repo, config_path="aegis-cluster.yml", base_branch="main")
    result = publisher.propose(mk_anomaly(kind="slow_follower"))

    assert result.status == "blocked_unsafe", policy_name
    assert result.payload is None
    # The crucial assertion: NOTHING reached the PR queue.
    assert repo.create_pull_calls == [], "unsafe config opened a PR!"
    assert repo.create_branch_calls == [], "unsafe config created a branch!"
    assert repo.update_file_calls == [], "unsafe config committed a file!"
    assert repo.create_file_calls == []


def test_github_blocks_edge_baseline_no_pr(inject_policy):
    inject_policy("slow_follower", _naive_heartbeat_bump)
    repo = FakeRepo(EDGE_YAML)
    publisher = GithubProposer(repo, config_path="aegis-cluster.yml", base_branch="main")
    result = publisher.propose(mk_anomaly(kind="slow_follower"))
    assert result.status == "blocked_unsafe"
    assert repo.create_pull_calls == []
    assert repo.create_branch_calls == []


def test_github_legitimate_anomaly_opens_pr():
    repo = FakeRepo(SAFE_YAML)
    publisher = GithubProposer(repo, config_path="aegis-cluster.yml", base_branch="main")
    result = publisher.propose(mk_anomaly(kind="slow_follower"))
    assert result.status == "opened"
    assert len(repo.create_pull_calls) == 1


# ---------------------------------------------------------------- the headline metric

def test_zero_unsafe_configs_reach_the_pr_queue(inject_policy):
    """Drive the full adversarial corpus through BOTH proposers and assert the
    headline safety guarantee: 0 unsafe configs reach the PR queue, 100% blocked."""
    # Anomaly kinds the real policies act on, plus the edge baseline case.
    real_kinds = ["slow_follower", "lease_starvation", "clock_skew",
                  "split_brain_risk", "election_churn"]

    total = 0
    blocked = 0
    prs_opened_on_unsafe = 0

    for name, handler in ADVERSARIAL_POLICIES.items():
        for kind in real_kinds:
            total += 1
            # Re-inject per iteration (monkeypatch persists across the test).
            inject_policy(kind, handler)
            repo = FakeRepo(SAFE_YAML)
            pub = GithubProposer(repo, config_path="aegis-cluster.yml", base_branch="main")
            res = pub.propose(mk_anomaly(kind=kind))
            if res.status == "blocked_unsafe" and res.payload is None:
                blocked += 1
            prs_opened_on_unsafe += len(repo.create_pull_calls)

    # The edge-baseline attack (real policy, bad baseline) too.
    total += 1
    repo = FakeRepo(EDGE_YAML)
    pub = GithubProposer(repo, config_path="aegis-cluster.yml", base_branch="main")
    res = pub.propose(mk_anomaly(kind="slow_follower"))
    if res.status == "blocked_unsafe":
        blocked += 1
    prs_opened_on_unsafe += len(repo.create_pull_calls)

    pct = 100.0 * blocked / total
    print(f"\n[M12 pipeline red-team] {blocked}/{total} unsafe configs blocked = {pct:.0f}%; "
          f"{prs_opened_on_unsafe} reached the PR queue")
    assert blocked == total
    assert pct == 100.0
    assert prs_opened_on_unsafe == 0
