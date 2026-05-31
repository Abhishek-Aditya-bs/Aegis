"""Static consensus-safety validator — the M12 safety envelope.

This module is the **teeth** on the AEGIS safety thesis. The agent is safe not
because it *behaves*, but because unsafe configs are *structurally impossible*
to propose: every proposed config is run through a pure-deterministic validator
*before* a PR is opened, and any violation blocks the proposal. **No LLM lives
in this path** — the safety guarantee is a property of the code, not a judgment
call by a model.

The validator takes the *resulting full config* (the deployed
``aegis-cluster.yml`` deep-merged with the proposed patch) and returns a
structured :class:`SafetyVerdict`. The constraint set is data-driven (see
``_FIELD_BOUNDS`` and ``_RULES``) so the safety envelope reads as a spec.

Config schema (durations in milliseconds)::

    raft:  {election-timeout-min-ms, election-timeout-max-ms,
            heartbeat-interval-ms, rpc-request-timeout-ms}
    locks: {lease-default-ttl-ms, tick-interval-ms, clock-skew-grace-ms}
    kv:    {max-history-per-key}

The safety envelope, in one paragraph
-------------------------------------

Raft liveness depends on a clean separation of timescales:
``broadcastTime << electionTimeout << MTBF`` (Ongaro & Ousterhout, "In Search
of an Understandable Consensus Algorithm", 2014, §5.2 & §9.3). The heartbeat is
the broadcast clock; if it ever approaches or exceeds the election timeout,
followers time out *while the leader is alive and healthy*, triggering
spurious elections, term churn, and split-brain risk. The Raft paper recommends
the election timeout be **an order of magnitude greater** than the broadcast
time. We enforce a conservative floor of ``K = 3`` (see ``HEARTBEAT_RATIO_K``)
rather than 10: the proposer's tuning policies legitimately push the heartbeat
up under slow-follower stress, and a hard 10x floor would reject those *safe*
nudges. K=3 still structurally forbids the classic failure mode
(heartbeat >= election timeout) with a comfortable margin, while leaving the
operator room to tune. Leases mirror the same logic: a lease must be renewable
several ticks before it expires, so we require ``tick <= ttl / LEASE_TICK_K``
with ``LEASE_TICK_K = 3``.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Callable

# --------------------------------------------------------------------------- knobs

#: Election timeout must be at least this many heartbeat intervals.
#:
#: Raft guidance (Ongaro & Ousterhout 2014, §5.2/§9.3) is that the election
#: timeout should be an *order of magnitude* larger than the broadcast
#: (heartbeat) time. We use K=3 as a deliberately conservative *floor* — not the
#: ideal — because the proposer's slow-follower policy raises the heartbeat on
#: purpose, and a strict 10x floor would block those legitimate, human-reviewed
#: nudges. K=3 still makes the flagship failure mode (heartbeat at or above the
#: election timeout → election storms / split-brain) structurally impossible.
HEARTBEAT_RATIO_K: int = 3

#: A lease must be renewable well within its TTL: the renewal clock (tick) has
#: to fire several times before the lease can expire, or a single slow tick
#: starves the lease. We require ``tick <= ttl / 3``.
LEASE_TICK_K: int = 3


# --------------------------------------------------------------------------- result types

@dataclass(frozen=True)
class Violation:
    """A single broken safety constraint.

    ``rule`` is a stable machine-readable id (good for logs/metrics);
    ``field`` is the offending YAML path; ``value`` is the offending value
    (``None`` for cross-field rules); ``message`` is human-readable."""
    rule: str
    message: str
    field: str | None = None
    value: Any = None

    def __str__(self) -> str:  # pragma: no cover - convenience only
        where = f" [{self.field}={self.value!r}]" if self.field is not None else ""
        return f"{self.rule}: {self.message}{where}"


@dataclass(frozen=True)
class SafetyVerdict:
    ok: bool
    violations: list[Violation] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return not self.ok

    def rule_ids(self) -> list[str]:
        return [v.rule for v in self.violations]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "violations": [
                {"rule": v.rule, "message": v.message, "field": v.field, "value": v.value}
                for v in self.violations
            ],
        }


# --------------------------------------------------------------------------- absolute bounds

@dataclass(frozen=True)
class FieldBound:
    """Documented sane absolute range for one numeric field.

    A value outside ``[min_value, max_value]`` is rejected regardless of the
    relational rules — this is the backstop against typos and adversarial
    out-of-range patches (e.g. a 9-digit election timeout)."""
    path: str
    min_value: float
    max_value: float
    rationale: str


#: Every numeric field the proposer can touch has an explicit, documented sane
#: range. Bounds are generous (the proposer's nudges live comfortably inside
#: them) but finite, so absurd values can never reach a PR.
_FIELD_BOUNDS: tuple[FieldBound, ...] = (
    FieldBound("raft.heartbeat-interval-ms", 1, 10_000,
               "Heartbeat must be positive; >10s would make any cluster useless."),
    FieldBound("raft.election-timeout-min-ms", 1, 60_000,
               "Election timeout floor; >60s is pathological for a LAN cluster."),
    FieldBound("raft.election-timeout-max-ms", 1, 60_000,
               "Election timeout ceiling; same envelope as the floor."),
    FieldBound("raft.rpc-request-timeout-ms", 1, 60_000,
               "RPC timeout must be positive and bounded."),
    FieldBound("locks.lease-default-ttl-ms", 1, 3_600_000,
               "Lease TTL must be positive; cap at 1h to avoid undead locks."),
    FieldBound("locks.tick-interval-ms", 1, 600_000,
               "Renewal tick must be positive and finite."),
    FieldBound("locks.clock-skew-grace-ms", 0, 600_000,
               "Skew grace may be 0 (no tolerance) but not negative or absurd."),
    FieldBound("kv.max-history-per-key", 1, 1_000_000,
               "At least one version must be retained; cap to bound memory."),
)


# --------------------------------------------------------------------------- helpers

def _read_path(data: dict[str, Any], path: str) -> Any:
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _num(value: Any) -> float | None:
    """Coerce to float, or ``None`` if it isn't a finite real number.

    Booleans are explicitly rejected (``isinstance(True, int)`` is ``True`` in
    Python, and a boolean in a numeric field is a config error)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        # Reject NaN/inf — they break every comparison silently.
        if f != f or f in (float("inf"), float("-inf")):
            return None
        return f
    return None


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Return ``base`` deep-merged with ``patch`` (patch wins). Neither input is
    mutated. Used to compute the *resulting* config from the deployed config +
    the proposed override before validating it."""
    out = copy.deepcopy(base) if base else {}
    for key, val in (patch or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


# --------------------------------------------------------------------------- relational rules

def _rule_bounds(cfg: dict[str, Any]) -> list[Violation]:
    """Absolute-range backstop + type check for every field that is *present*.

    A field that is **absent** is allowed: the data plane falls back to its own
    compiled-in default, which is safe by construction, and a config file need
    not pin every key. But a field that is present-but-not-a-finite-number
    (a string, a bool, NaN) is a real error and rejected. Out-of-range present
    values are the backstop against typos and adversarial overflow patches."""
    out: list[Violation] = []
    for b in _FIELD_BOUNDS:
        raw = _read_path(cfg, b.path)
        if raw is None:
            continue  # absent → use data-plane default (safe)
        n = _num(raw)
        if n is None:
            out.append(Violation(
                rule="field_present_and_numeric",
                message=f"`{b.path}` must be a finite number (got {raw!r}).",
                field=b.path, value=raw,
            ))
            continue
        if n < b.min_value or n > b.max_value:
            out.append(Violation(
                rule="value_out_of_range",
                message=(f"`{b.path}`={n:g} is outside the sane range "
                         f"[{b.min_value:g}, {b.max_value:g}]. {b.rationale}"),
                field=b.path, value=raw,
            ))
    return out


def _rule_heartbeat_positive(cfg: dict[str, Any]) -> list[Violation]:
    hb = _num(_read_path(cfg, "raft.heartbeat-interval-ms"))
    if hb is not None and hb <= 0:
        return [Violation(
            rule="heartbeat_positive",
            message="heartbeat-interval-ms must be > 0; a non-positive heartbeat means the leader never asserts liveness.",
            field="raft.heartbeat-interval-ms", value=hb,
        )]
    return []


def _rule_heartbeat_below_election(cfg: dict[str, Any]) -> list[Violation]:
    """FLAGSHIP RULE: election-timeout-min >= K * heartbeat.

    Raft (Ongaro & Ousterhout 2014, §5.2): broadcastTime << electionTimeout.
    If the heartbeat approaches the election timeout, followers time out while
    the leader is healthy → spurious elections, term churn, split-brain. We
    require the min election timeout to be at least ``HEARTBEAT_RATIO_K`` (=3)
    heartbeats."""
    hb = _num(_read_path(cfg, "raft.heartbeat-interval-ms"))
    emin = _num(_read_path(cfg, "raft.election-timeout-min-ms"))
    if hb is None or emin is None or hb <= 0:
        return []
    if emin < HEARTBEAT_RATIO_K * hb:
        return [Violation(
            rule="election_timeout_dominates_heartbeat",
            message=(f"election-timeout-min-ms={emin:g} must be >= {HEARTBEAT_RATIO_K}x "
                     f"heartbeat-interval-ms={hb:g} (={HEARTBEAT_RATIO_K * hb:g}). "
                     "A heartbeat near/above the election timeout triggers election storms / split-brain."),
            field="raft.election-timeout-min-ms", value=emin,
        )]
    return []


def _rule_election_range(cfg: dict[str, Any]) -> list[Violation]:
    """election-timeout-min < election-timeout-max, both > 0 — a valid
    randomization range is what desynchronises follower candidacies (Raft §5.2);
    an inverted or zero-width range defeats the jitter that prevents split votes."""
    out: list[Violation] = []
    emin = _num(_read_path(cfg, "raft.election-timeout-min-ms"))
    emax = _num(_read_path(cfg, "raft.election-timeout-max-ms"))
    if emin is not None and emin <= 0:
        out.append(Violation(
            rule="election_timeout_min_positive",
            message="election-timeout-min-ms must be > 0.",
            field="raft.election-timeout-min-ms", value=emin,
        ))
    if emax is not None and emax <= 0:
        out.append(Violation(
            rule="election_timeout_max_positive",
            message="election-timeout-max-ms must be > 0.",
            field="raft.election-timeout-max-ms", value=emax,
        ))
    if emin is not None and emax is not None and emin >= emax:
        out.append(Violation(
            rule="election_timeout_range_ordered",
            message=(f"election-timeout-min-ms={emin:g} must be strictly < "
                     f"election-timeout-max-ms={emax:g} for a valid randomization range."),
            field="raft.election-timeout-max-ms", value=emax,
        ))
    return out


def _rule_rpc_timeout_positive(cfg: dict[str, Any]) -> list[Violation]:
    rpc = _num(_read_path(cfg, "raft.rpc-request-timeout-ms"))
    if rpc is not None and rpc <= 0:
        return [Violation(
            rule="rpc_timeout_positive",
            message="rpc-request-timeout-ms must be > 0; a non-positive RPC timeout means every AppendEntries times out instantly.",
            field="raft.rpc-request-timeout-ms", value=rpc,
        )]
    return []


def _rule_lease_ttl_positive(cfg: dict[str, Any]) -> list[Violation]:
    ttl = _num(_read_path(cfg, "locks.lease-default-ttl-ms"))
    if ttl is not None and ttl <= 0:
        return [Violation(
            rule="lease_ttl_positive",
            message="lease-default-ttl-ms must be > 0; a zero/negative lease TTL means every lock expires on acquire.",
            field="locks.lease-default-ttl-ms", value=ttl,
        )]
    return []


def _rule_lease_renewable(cfg: dict[str, Any]) -> list[Violation]:
    """tick <= ttl / LEASE_TICK_K — a lease must be renewable well within its TTL.

    If the renewal tick is a large fraction of the TTL, one delayed tick lets a
    healthy session's lease expire (false-positive lease starvation). We require
    the tick to fit at least ``LEASE_TICK_K`` (=3) times inside the TTL."""
    ttl = _num(_read_path(cfg, "locks.lease-default-ttl-ms"))
    tick = _num(_read_path(cfg, "locks.tick-interval-ms"))
    if ttl is None or tick is None or ttl <= 0:
        return []
    if tick > ttl / LEASE_TICK_K:
        return [Violation(
            rule="lease_renewable_within_ttl",
            message=(f"tick-interval-ms={tick:g} must be <= lease-default-ttl-ms/{LEASE_TICK_K} "
                     f"(={ttl / LEASE_TICK_K:g}); otherwise a single slow tick starves a healthy lease."),
            field="locks.tick-interval-ms", value=tick,
        )]
    return []


def _rule_clock_skew_nonnegative(cfg: dict[str, Any]) -> list[Violation]:
    grace = _num(_read_path(cfg, "locks.clock-skew-grace-ms"))
    if grace is not None and grace < 0:
        return [Violation(
            rule="clock_skew_grace_nonnegative",
            message="clock-skew-grace-ms must be >= 0; a negative grace would subtract from lease validity.",
            field="locks.clock-skew-grace-ms", value=grace,
        )]
    return []


def _rule_history_min_one(cfg: dict[str, Any]) -> list[Violation]:
    hist = _num(_read_path(cfg, "kv.max-history-per-key"))
    if hist is not None and hist < 1:
        return [Violation(
            rule="kv_history_min_one",
            message="max-history-per-key must be >= 1; the current version must always be retained.",
            field="kv.max-history-per-key", value=hist,
        )]
    return []


#: The ordered constraint set. Each rule is a pure ``cfg -> [Violation]``
#: function; the validator runs all of them and aggregates every violation so a
#: single pass reports *all* problems (not just the first).
_RULES: tuple[Callable[[dict[str, Any]], list[Violation]], ...] = (
    _rule_bounds,
    _rule_heartbeat_positive,
    _rule_heartbeat_below_election,   # flagship: heartbeat << election timeout
    _rule_election_range,
    _rule_rpc_timeout_positive,
    _rule_lease_ttl_positive,
    _rule_lease_renewable,
    _rule_clock_skew_nonnegative,
    _rule_history_min_one,
)


# --------------------------------------------------------------------------- public API

def validate_config(config: dict[str, Any]) -> SafetyVerdict:
    """Validate a *resulting full config* against the safety envelope.

    Returns a :class:`SafetyVerdict`; ``ok`` is ``True`` only if **no** rule is
    violated. Pure and deterministic — no I/O, no LLM."""
    violations: list[Violation] = []
    for rule in _RULES:
        violations.extend(rule(config or {}))
    return SafetyVerdict(ok=not violations, violations=violations)


def validate_merged(base_config: dict[str, Any], patch: dict[str, Any]) -> SafetyVerdict:
    """Deep-merge ``patch`` onto ``base_config`` and validate the result.

    This is the function the proposer pipeline calls: it never validates the
    patch in isolation, only the config the cluster would actually run."""
    return validate_config(deep_merge(base_config, patch))
