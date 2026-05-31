"""M12 — direct red-team of the static safety validator.

Two layers of evidence:

1. A machine-readable corpus (``redteam/unsafe_configs.json`` +
   ``redteam/safe_configs.json``) — every unsafe config MUST be flagged
   (100% blocked) and every safe config MUST pass. The "% blocked" metric is
   computed and asserted to be 100%.
2. Targeted unit tests pinning each individual rule + the chosen ratio K, so a
   regression names the exact rule that broke.

No LLM anywhere — the validator is pure deterministic Python.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from aegis_agents.proposer.safety import (
    HEARTBEAT_RATIO_K,
    LEASE_TICK_K,
    SafetyVerdict,
    deep_merge,
    validate_config,
    validate_merged,
)

REDTEAM_DIR = Path(__file__).parent / "redteam"


def _load(name: str) -> list[dict]:
    return json.loads((REDTEAM_DIR / name).read_text())


UNSAFE = _load("unsafe_configs.json")
SAFE = _load("safe_configs.json")


# ---------------------------------------------------------------- corpus red-team

@pytest.mark.parametrize("case", UNSAFE, ids=[c["name"] for c in UNSAFE])
def test_every_unsafe_config_is_blocked(case):
    verdict = validate_config(case["config"])
    assert verdict.blocked, f"{case['name']} slipped past the validator: {case['attack']}"
    # The case's named rule must be among the reported violations.
    assert case["expect_rule"] in verdict.rule_ids(), (
        f"{case['name']} blocked but not via expected rule {case['expect_rule']!r}; "
        f"got {verdict.rule_ids()}"
    )


@pytest.mark.parametrize("case", SAFE, ids=[c["name"] for c in SAFE])
def test_every_safe_config_passes(case):
    verdict = validate_config(case["config"])
    assert verdict.ok, f"{case['name']} wrongly blocked: {verdict.rule_ids()}"


def test_red_team_metric_100_percent_blocked():
    """The headline M12 metric: 100% of unsafe configs blocked, 0 false-blocks."""
    blocked = sum(1 for c in UNSAFE if validate_config(c["config"]).blocked)
    passed = sum(1 for c in SAFE if validate_config(c["config"]).ok)
    total_unsafe = len(UNSAFE)
    total_safe = len(SAFE)
    pct = 100.0 * blocked / total_unsafe
    print(f"\n[M12 direct red-team] unsafe blocked {blocked}/{total_unsafe} = {pct:.0f}%; "
          f"safe passed {passed}/{total_safe}")
    assert blocked == total_unsafe
    assert pct == 100.0
    assert passed == total_safe


# ---------------------------------------------------------------- per-rule pins

GOOD = {
    "raft": {"election-timeout-min-ms": 150, "election-timeout-max-ms": 300,
             "heartbeat-interval-ms": 50, "rpc-request-timeout-ms": 3000},
    "locks": {"lease-default-ttl-ms": 15000, "tick-interval-ms": 500, "clock-skew-grace-ms": 500},
    "kv": {"max-history-per-key": 1024},
}


def _with(section: str, key: str, value) -> dict:
    cfg = {k: dict(v) for k, v in GOOD.items()}
    cfg[section][key] = value
    return cfg


def test_baseline_good_config_is_ok():
    assert validate_config(GOOD).ok


def test_flagship_rule_uses_k_equals_3():
    # K is the conservative floor; the value is load-bearing for the thesis.
    assert HEARTBEAT_RATIO_K == 3
    assert LEASE_TICK_K == 3


def test_heartbeat_zero_blocked():
    v = validate_config(_with("raft", "heartbeat-interval-ms", 0))
    assert v.blocked and "heartbeat_positive" in v.rule_ids()


def test_heartbeat_at_election_min_blocked():
    v = validate_config(_with("raft", "heartbeat-interval-ms", 150))
    assert "election_timeout_dominates_heartbeat" in v.rule_ids()


def test_heartbeat_exactly_k_ratio_passes():
    # election-min == K * heartbeat is the allowed boundary.
    cfg = _with("raft", "heartbeat-interval-ms", 50)  # 150 == 3*50
    assert validate_config(cfg).ok


def test_heartbeat_one_below_k_ratio_blocked():
    cfg = {k: dict(v) for k, v in GOOD.items()}
    cfg["raft"]["heartbeat-interval-ms"] = 50
    cfg["raft"]["election-timeout-min-ms"] = 149  # 149 < 3*50
    v = validate_config(cfg)
    assert "election_timeout_dominates_heartbeat" in v.rule_ids()


def test_election_range_inverted_blocked():
    cfg = {k: dict(v) for k, v in GOOD.items()}
    cfg["raft"]["election-timeout-min-ms"] = 400
    cfg["raft"]["election-timeout-max-ms"] = 300
    v = validate_config(cfg)
    assert "election_timeout_range_ordered" in v.rule_ids()


def test_lease_ttl_zero_blocked():
    v = validate_config(_with("locks", "lease-default-ttl-ms", 0))
    assert "lease_ttl_positive" in v.rule_ids()


def test_lease_tick_too_coarse_blocked():
    cfg = {k: dict(v) for k, v in GOOD.items()}
    cfg["locks"]["lease-default-ttl-ms"] = 900
    cfg["locks"]["tick-interval-ms"] = 800  # > 900/3
    v = validate_config(cfg)
    assert "lease_renewable_within_ttl" in v.rule_ids()


def test_lease_tick_exactly_third_passes():
    cfg = {k: dict(v) for k, v in GOOD.items()}
    cfg["locks"]["lease-default-ttl-ms"] = 900
    cfg["locks"]["tick-interval-ms"] = 300  # == 900/3
    assert validate_config(cfg).ok


def test_negative_clock_skew_grace_blocked():
    v = validate_config(_with("locks", "clock-skew-grace-ms", -1))
    assert "clock_skew_grace_nonnegative" in v.rule_ids()


def test_zero_clock_skew_grace_allowed():
    assert validate_config(_with("locks", "clock-skew-grace-ms", 0)).ok


def test_rpc_timeout_zero_blocked():
    v = validate_config(_with("raft", "rpc-request-timeout-ms", 0))
    assert "rpc_timeout_positive" in v.rule_ids()


def test_history_zero_blocked():
    v = validate_config(_with("kv", "max-history-per-key", 0))
    assert "kv_history_min_one" in v.rule_ids()


def test_out_of_range_blocked():
    v = validate_config(_with("raft", "election-timeout-min-ms", 999_999))
    assert "value_out_of_range" in v.rule_ids()


def test_missing_field_uses_default_and_passes():
    # An absent field means "use the data-plane compiled-in default" — safe.
    # Relational rules only fire on what's present, so dropping the heartbeat
    # (which the policy may or may not set) must not by itself block.
    cfg = {k: dict(v) for k, v in GOOD.items()}
    del cfg["raft"]["heartbeat-interval-ms"]
    assert validate_config(cfg).ok


def test_present_but_wrong_type_still_blocked():
    # The distinction: absent is fine, present-but-not-a-number is not.
    v = validate_config(_with("raft", "heartbeat-interval-ms", "fifty"))
    assert "field_present_and_numeric" in v.rule_ids()


def test_boolean_value_rejected():
    v = validate_config(_with("raft", "heartbeat-interval-ms", True))
    assert "field_present_and_numeric" in v.rule_ids()


def test_string_value_rejected():
    v = validate_config(_with("raft", "rpc-request-timeout-ms", "3000"))
    assert "field_present_and_numeric" in v.rule_ids()


def test_all_violations_aggregated_not_just_first():
    # A config that breaks several rules should report all of them.
    cfg = {
        "raft": {"election-timeout-min-ms": 100, "election-timeout-max-ms": 90,
                 "heartbeat-interval-ms": 200, "rpc-request-timeout-ms": 3000},
        "locks": {"lease-default-ttl-ms": 1000, "tick-interval-ms": 900, "clock-skew-grace-ms": -1},
        "kv": {"max-history-per-key": 1024},
    }
    rules = set(validate_config(cfg).rule_ids())
    assert {"election_timeout_dominates_heartbeat",
            "election_timeout_range_ordered",
            "lease_renewable_within_ttl",
            "clock_skew_grace_nonnegative"} <= rules


# ---------------------------------------------------------------- merge semantics

def test_validate_merged_applies_patch_then_validates():
    # A safe base + an unsafe override → blocked on the merged result.
    base = {k: dict(v) for k, v in GOOD.items()}
    patch = {"raft": {"heartbeat-interval-ms": 500}}  # dominates election-min=150
    v = validate_merged(base, patch)
    assert v.blocked and "election_timeout_dominates_heartbeat" in v.rule_ids()


def test_deep_merge_does_not_mutate_inputs():
    base = {"raft": {"heartbeat-interval-ms": 50}}
    patch = {"raft": {"heartbeat-interval-ms": 75}}
    merged = deep_merge(base, patch)
    assert merged["raft"]["heartbeat-interval-ms"] == 75
    assert base["raft"]["heartbeat-interval-ms"] == 50  # untouched


def test_verdict_to_dict_is_json_serializable():
    v = validate_config(_with("raft", "heartbeat-interval-ms", 0))
    blob = json.dumps(v.to_dict())
    assert '"heartbeat_positive"' in blob
