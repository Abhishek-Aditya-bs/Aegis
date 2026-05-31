"""YAML patch model.

Given a :class:`PolicyDecision` and a parsed-YAML dict, produce:

- a :class:`ConfigPatch` (key path + before/after pairs);
- a deep-copied "after" YAML structure so we can emit it as text.

We don't use a general-purpose YAML diff library — the proposer only ever
changes scalar leaves under known sections, and we want full control over
serialization to keep PR diffs minimal and reviewable.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

import yaml

from ..common.anomaly import Anomaly
from .policies import FieldChange, PolicyDecision, decide_policy


@dataclass(frozen=True)
class PatchEntry:
    yaml_path: str
    before: Any
    after: Any
    rationale: str

    def is_change(self) -> bool:
        return self.before != self.after


@dataclass(frozen=True)
class ConfigPatch:
    decision_kind: str
    entries: list[PatchEntry] = field(default_factory=list)
    expected_effect: str = ""
    rollback_hint: str = ""
    branch_prefix: str = "aegis-agent"

    @property
    def has_changes(self) -> bool:
        return any(e.is_change() for e in self.entries)


def propose_patch(anomaly: Anomaly, current_yaml: dict[str, Any] | str) -> ConfigPatch:
    """Compute the patch for ``anomaly`` against the current config.

    ``current_yaml`` may be either a parsed dict or a YAML string."""
    parsed = current_yaml if isinstance(current_yaml, dict) else (yaml.safe_load(current_yaml) or {})
    decision = decide_policy(anomaly, parsed)
    entries: list[PatchEntry] = []
    for change in decision.changes:
        before = _read_path(parsed, change.yaml_path)
        entries.append(PatchEntry(
            yaml_path=change.yaml_path,
            before=before,
            after=change.new_value,
            rationale=change.rationale,
        ))
    return ConfigPatch(
        decision_kind=decision.kind,
        entries=entries,
        expected_effect=decision.expected_effect,
        rollback_hint=decision.rollback_hint,
        branch_prefix=decision.branch_prefix,
    )


def apply_patch(current_yaml: dict[str, Any] | str, patch: ConfigPatch) -> dict[str, Any]:
    """Return a new dict with the patch applied. ``current_yaml`` is not mutated."""
    parsed = current_yaml if isinstance(current_yaml, dict) else (yaml.safe_load(current_yaml) or {})
    updated = copy.deepcopy(parsed)
    for entry in patch.entries:
        _write_path(updated, entry.yaml_path, entry.after)
    return updated


def render_patch_yaml(updated: dict[str, Any]) -> str:
    """Serialise the "after" YAML preserving key order."""
    return yaml.safe_dump(updated, sort_keys=False, default_flow_style=False).rstrip() + "\n"


def _read_path(data: dict[str, Any], path: str) -> Any:
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
        if cur is None:
            return None
    return cur


def _write_path(data: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur: Any = data
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = value
