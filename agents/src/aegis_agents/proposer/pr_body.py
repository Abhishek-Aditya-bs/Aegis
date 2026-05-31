"""Pull-request payload assembly.

The payload is the *user-visible* output of the proposer:

- A title that names the anomaly + branch.
- A markdown body that a reviewer can act on without leaving GitHub:
  evidence, the diff, expected effect, rollback instructions.
- The file path + new file contents (so the publisher can commit them).
- A branch name + commit message.

Keeping this assembly separated from the GitHub call means tests can
inspect the exact payload that would be submitted, and the dry-run path
is essentially "build payload and stop".
"""
from __future__ import annotations

import json
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..common.anomaly import Anomaly
from .diff import ConfigPatch


@dataclass(frozen=True)
class PullRequestPayload:
    title: str
    body: str
    branch_name: str
    commit_message: str
    config_path: str
    file_contents_after: str
    patch: ConfigPatch
    anomaly: Anomaly
    #: M11: True when a verification ran and found NO improvement → open as draft.
    draft: bool = False
    #: M11: label to attach (``"no-improvement"`` for a non-improving proposal).
    labels: tuple[str, ...] = ()

    def summary(self) -> dict[str, Any]:
        """Compact JSON-friendly representation — what the dry-run runner prints."""
        return {
            "title": self.title,
            "branch": self.branch_name,
            "config_path": self.config_path,
            "draft": self.draft,
            "labels": list(self.labels),
            "anomaly": self.anomaly.to_dict(),
            "entries": [
                {"yaml_path": e.yaml_path, "before": e.before, "after": e.after}
                for e in self.patch.entries
            ],
        }


def build_pr_payload(*, anomaly: Anomaly, patch: ConfigPatch, config_path: str,
                     file_contents_after: str, branch_suffix: str | None = None,
                     verification: Any | None = None) -> PullRequestPayload:
    """Assemble the PR payload from an Anomaly + computed patch.

    ``branch_suffix`` defaults to a short hash of the patch so re-runs of
    the proposer on the *same* anomaly evidence target the same branch
    (idempotent), but a re-tuning attempt with different values gets a fresh
    branch.

    ``verification`` (M11, optional) is a
    :class:`~aegis_agents.verify.verifier.VerificationReport`. When present, its
    empirical before/after proof is embedded in the body; if it found no
    improvement the PR is marked ``draft`` and labelled ``no-improvement`` so a
    non-improving change is never passed off as a win. When absent (the default)
    the body and flags are exactly as before — existing behaviour is unchanged.
    """
    suffix = branch_suffix or _short_hash(anomaly, patch)
    branch = f"{patch.branch_prefix}/{suffix}"
    title = _title(anomaly, patch, verification)
    body = _render_body(anomaly, patch, config_path, verification)
    commit_message = f"agent: tune {patch.decision_kind} ({suffix})"
    draft = bool(verification is not None and not verification.improved)
    labels: tuple[str, ...] = ()
    if verification is not None and getattr(verification, "label", None):
        labels = (verification.label,)
    return PullRequestPayload(
        title=title,
        body=body,
        branch_name=branch,
        commit_message=commit_message,
        config_path=config_path,
        file_contents_after=file_contents_after,
        patch=patch,
        anomaly=anomaly,
        draft=draft,
        labels=labels,
    )


def _title(anomaly: Anomaly, patch: ConfigPatch, verification: Any | None = None) -> str:
    severity = anomaly.severity.upper()
    kind = anomaly.kind.replace("_", " ")
    if not patch.has_changes:
        return f"[AEGIS agent] {severity}: {kind} observed — no config change recommended"
    target = ", ".join(sorted({e.yaml_path.split(".", 1)[0] for e in patch.entries}))
    base = f"[AEGIS agent] {severity}: tune {target} in response to {kind}"
    if verification is not None and not verification.improved:
        # Don't dress a non-improving change up as a win in the title.
        return base + " [no-improvement]"
    return base


def _render_body(anomaly: Anomaly, patch: ConfigPatch, config_path: str,
                 verification: Any | None = None) -> str:
    lines: list[str] = []
    lines.append("> Opened automatically by the AEGIS M7 proposer agent.")
    lines.append("> Reviewer holds the merge bit — the agent's only mutation pathway is this PR.\n")

    lines.append("## Anomaly")
    lines.append(f"- **Kind:** `{anomaly.kind}`")
    lines.append(f"- **Severity:** `{anomaly.severity}`")
    lines.append(f"- **Observed at:** `{anomaly.observed_at.isoformat()}`")
    lines.append(f"- **Window:** `{anomaly.window_seconds:.0f}s`")
    lines.append(f"- **Suggested action class:** `{anomaly.suggested_action_class}`")
    lines.append("")

    lines.append("### Evidence")
    lines.append("```json")
    lines.append(json.dumps(anomaly.evidence, indent=2, sort_keys=True, default=str))
    lines.append("```")
    lines.append("")

    lines.append("## Proposed change")
    lines.append(f"Patching `{config_path}`:\n")
    if not patch.has_changes:
        lines.append("_(no config change recommended)_\n")
    else:
        lines.append("| YAML path | Before | After | Rationale |")
        lines.append("|---|---|---|---|")
        for e in patch.entries:
            lines.append(f"| `{e.yaml_path}` | `{e.before}` | `{e.after}` | {e.rationale} |")
        lines.append("")

    lines.append("## Expected effect")
    lines.append(patch.expected_effect or "_(no qualitative effect captured)_")
    lines.append("")

    if verification is not None:
        lines.extend(_render_verification(verification))
        lines.append("")

    lines.append("## Rollback")
    lines.append(patch.rollback_hint or "Close this PR without merging to roll back.")
    lines.append("")

    lines.append("---")
    lines.append("_The data plane is unchanged by this PR until a human merges it. "
                 "Re-running the proposer on the same evidence is idempotent — "
                 "the branch name is derived from a hash of the anomaly + patch._")
    return "\n".join(lines)


def _render_verification(verification: Any) -> list[str]:
    """Embed the M11 counterfactual before/after proof into the PR body.

    Honest by construction: the data ``source`` (measured vs recorded/estimated)
    is printed verbatim, and a non-improving result is announced as such rather
    than buried — the reader sees the numbers and the verdict together.
    """
    lines: list[str] = ["## Counterfactual verification (M11)"]
    verdict = "✅ **improves** the target metric" if verification.improved \
        else "⚠️ **does NOT improve** the target metric — opened as a draft"
    lines.append(f"- **Result:** {verdict}")
    lines.append(f"- **Target metric:** `{verification.target_metric}`")
    lines.append(f"- **Data source:** _{verification.source}_")
    if verification.label:
        lines.append(f"- **Label:** `{verification.label}`")
    lines.append("")
    lines.append(verification.summary)
    lines.append("")
    lines.append("| Metric | Before | After | Direction | Improved? |")
    lines.append("|---|---|---|---|---|")
    for d in verification.deltas:
        direction = "lower=better" if d.lower_is_better else "higher=better"
        mark = "✅" if d.improved else ("⚠️ regressed" if d.regressed else "—")
        before = _fmt_metric(d.name, d.before)
        after = _fmt_metric(d.name, d.after)
        lines.append(f"| `{d.name}` | {before} | {after} | {direction} | {mark} |")
    lines.append("")
    lines.append("> Replayed in a throwaway sandbox cluster — the data plane and "
                 "production config are untouched. No LLM is in this verification path.")
    return lines


def _fmt_metric(name: str, value: float) -> str:
    if name.endswith("_ms"):
        return f"{value / 1000.0:.1f}s"
    if value == int(value):
        return str(int(value))
    return f"{value:.2f}"


def _short_hash(anomaly: Anomaly, patch: ConfigPatch) -> str:
    blob = json.dumps({
        "kind": anomaly.kind,
        "severity": anomaly.severity,
        "evidence": _stable(anomaly.evidence),
        "entries": [{"path": e.yaml_path, "after": e.after} for e in patch.entries],
    }, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:10]


def _stable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _stable(value[k]) for k in sorted(value)}
    if isinstance(value, list):
        return [_stable(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value
