"""GitHub PR publisher and its dry-run counterpart.

Two implementations:

- :class:`DryRunProposer` — never touches the network. Returns the
  :class:`PullRequestPayload` so tests and the demo runner can print it.
- :class:`GithubProposer` — uses PyGithub to:
    1. Resolve the base branch's tip commit.
    2. Read the current config file content from the repo (so we patch
       what's *deployed* rather than a stale local copy).
    3. Compute the patch.
    4. Create a branch off main (if it doesn't already exist).
    5. Commit the updated file to that branch (idempotent: if the branch
       already has the right content, skip).
    6. Open a PR (idempotent: if a PR for the same branch is already open,
       reuse it).

The "idempotent" parts are how we keep the agent quiet under chronic
anomalies — if the proposer fires every 30s, we don't open 100 duplicate
PRs.

Safety envelope
---------------
Both proposers run the *resulting* config (current YAML + proposed patch)
through the deterministic :mod:`.safety` validator **before** any PR is
assembled or opened. If the config is unsafe the proposal is *blocked*
(``status="blocked_unsafe"``) and never reaches the GitHub PR-creation call —
the violated rules are attached to the result and logged. There is no LLM in
this gate; unsafe proposals are structurally impossible, not model-judged.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import yaml

from ..common.anomaly import Anomaly
from .diff import apply_patch, propose_patch, render_patch_yaml
from .pr_body import PullRequestPayload, build_pr_payload
from .safety import SafetyVerdict, Violation, validate_config

_log = logging.getLogger(__name__)

#: Status returned when the safety validator rejects the resulting config.
BLOCKED_UNSAFE = "blocked_unsafe"


class Verifier(Protocol):
    """Counterfactual verification hook — opt-in. Given the anomaly and the
    deployed vs resulting (proposed) full config, replay the triggering chaos
    trace in a sandbox and return a ``VerificationReport`` (anything with
    ``improved`` / ``label`` / ``summary`` / ``source`` / ``deltas``). Returning
    ``None`` means "couldn't verify" — the proposer falls back to the unverified
    flow.

    Default proposer behaviour is unchanged because ``verifier`` defaults to
    ``None`` everywhere; only an explicit verifier turns verification on.
    """

    def verify(self, anomaly: Anomaly, config_before: dict[str, Any],
               config_after: dict[str, Any]) -> Any | None: ...


def _run_verifier(verifier: "Verifier | None", anomaly: Anomaly,
                  config_before: dict[str, Any], config_after: dict[str, Any]) -> Any | None:
    """Best-effort verification. A verifier raising is logged and treated as
    'unverified' rather than blocking the (already safety-passed) proposal."""
    if verifier is None:
        return None
    try:
        report = verifier.verify(anomaly, config_before, config_after)
    except Exception as exc:  # pragma: no cover - defensive; verifier owns its errors
        _log.warning("Counterfactual verification failed for kind=%s: %s; opening PR unverified.",
                     anomaly.kind, exc)
        return None
    if report is not None:
        _log.info("Counterfactual verification for kind=%s: improved=%s source=%s",
                  anomaly.kind, getattr(report, "improved", None),
                  getattr(report, "source", None))
    return report


@dataclass(frozen=True)
class ProposerResult:
    status: str  # "opened" | "exists" | "no_change" | "dry_run" | "blocked_unsafe"
    payload: PullRequestPayload | None
    pr_url: str | None = None
    branch: str | None = None
    message: str = ""
    violations: list[Violation] = field(default_factory=list)
    #: The VerificationReport, when verification ran. ``None`` otherwise.
    verification: Any | None = None


def _log_block(anomaly: Anomaly, verdict: SafetyVerdict) -> None:
    """Log each violated safety rule for the blocked proposal."""
    _log.warning(
        "Safety envelope BLOCKED proposal for anomaly kind=%s severity=%s: %d violation(s)",
        anomaly.kind, anomaly.severity, len(verdict.violations),
    )
    for v in verdict.violations:
        _log.warning("  blocked-rule=%s field=%s value=%r: %s", v.rule, v.field, v.value, v.message)


def _parse_yaml(text: str | dict[str, Any]) -> dict[str, Any]:
    """Parse a YAML string (or pass a dict through) into a config dict."""
    if isinstance(text, dict):
        return text
    return yaml.safe_load(text) or {}


def _blocked_result(verdict: SafetyVerdict) -> ProposerResult:
    summary = "; ".join(str(v) for v in verdict.violations) or "unsafe config"
    return ProposerResult(
        status=BLOCKED_UNSAFE,
        payload=None,
        message=f"Blocked by safety envelope: {summary}",
        violations=list(verdict.violations),
    )


class _Repo(Protocol):
    """The narrow PyGithub surface the publisher needs.

    Anything fatter (issues, releases, commits API) we'd add here. Keeping
    it narrow makes the test fake one method per protocol member."""
    full_name: str
    default_branch: str
    def get_branch(self, name: str) -> Any: ...
    def get_contents(self, path: str, ref: str = ...) -> Any: ...
    def create_git_ref(self, ref: str, sha: str) -> Any: ...
    def update_file(self, path: str, message: str, content: str, sha: str, branch: str) -> Any: ...
    def create_file(self, path: str, message: str, content: str, branch: str) -> Any: ...
    def create_pull(self, title: str, body: str, head: str, base: str) -> Any: ...
    def get_pulls(self, state: str = ..., head: str = ...) -> Any: ...


class DryRunProposer:
    """No-network proposer — assembles the payload and returns it.

    ``verifier`` (optional) turns on counterfactual verification: after the
    safety gate passes, the triggering chaos trace is replayed in a sandbox
    under the deployed vs proposed config and the empirical proof is embedded in
    the PR. It defaults to ``None`` (off) so existing behaviour is unchanged.
    """

    def __init__(self, *, config_path: str, current_yaml: str,
                 verifier: "Verifier | None" = None):
        self._config_path = config_path
        self._current_yaml = current_yaml
        self._verifier = verifier

    def propose(self, anomaly: Anomaly) -> ProposerResult:
        patch = propose_patch(anomaly, self._current_yaml)
        if not patch.has_changes:
            return ProposerResult(status="no_change", payload=None,
                                   message=f"No tuning recommended for {anomaly.kind}.")
        # Compute the *resulting* full config and gate it through the safety
        # envelope BEFORE assembling any payload. Unsafe → blocked, no payload.
        resulting = apply_patch(self._current_yaml, patch)
        verdict = validate_config(resulting)
        if not verdict.ok:
            _log_block(anomaly, verdict)
            return _blocked_result(verdict)
        updated_yaml = render_patch_yaml(resulting)
        # Opt-in verification: if safe, replay the trace before/after in a sandbox.
        report = _run_verifier(self._verifier, anomaly,
                               _parse_yaml(self._current_yaml), resulting)
        payload = build_pr_payload(
            anomaly=anomaly,
            patch=patch,
            config_path=self._config_path,
            file_contents_after=updated_yaml,
            verification=report,
        )
        return ProposerResult(status="dry_run", payload=payload,
                              branch=payload.branch_name, verification=report)


class GithubProposer:
    """Real PyGithub publisher.

    Caller is responsible for supplying an authenticated ``Github`` (or
    test fake matching :class:`_Repo`'s shape). We instantiate against the
    repo, not the global client, so the publisher can be used against
    multiple config repos."""

    def __init__(self, repo: _Repo, *, config_path: str, base_branch: str | None = None,
                 verifier: "Verifier | None" = None):
        self._repo = repo
        self._config_path = config_path
        self._base_branch = base_branch or getattr(repo, "default_branch", "main")
        self._verifier = verifier

    @classmethod
    def from_token(cls, token: str, repo_full_name: str, *, config_path: str,
                   base_branch: str | None = None,
                   verifier: "Verifier | None" = None) -> "GithubProposer":
        from github import Github  # local import: PyGithub isn't needed for dry-run tests
        return cls(Github(token).get_repo(repo_full_name),
                   config_path=config_path, base_branch=base_branch, verifier=verifier)

    def propose(self, anomaly: Anomaly) -> ProposerResult:
        # 1. Read the deployed file.
        base_ref_obj = self._repo.get_branch(self._base_branch)
        base_sha = base_ref_obj.commit.sha
        contents = self._repo.get_contents(self._config_path, ref=self._base_branch)
        current_text = contents.decoded_content.decode("utf-8")

        # 2. Patch.
        patch = propose_patch(anomaly, current_text)
        if not patch.has_changes:
            return ProposerResult(status="no_change", payload=None,
                                   message=f"No tuning recommended for {anomaly.kind}.")

        # 2a. Safety envelope — validate the RESULTING config before we
        # create a branch, commit, or open a PR. A blocked proposal must never
        # reach the create_pull call below.
        resulting = apply_patch(current_text, patch)
        verdict = validate_config(resulting)
        if not verdict.ok:
            _log_block(anomaly, verdict)
            return _blocked_result(verdict)

        # 2b. Opt-in verification: replay the trace before/after in a sandbox and
        # embed the empirical proof. A non-improving proposal becomes a draft below.
        report = _run_verifier(self._verifier, anomaly,
                               _parse_yaml(current_text), resulting)

        updated_yaml = render_patch_yaml(resulting)
        payload = build_pr_payload(
            anomaly=anomaly,
            patch=patch,
            config_path=self._config_path,
            file_contents_after=updated_yaml,
            verification=report,
        )

        # 3. Branch.
        branch_ref = f"refs/heads/{payload.branch_name}"
        existing_branch = self._safe_get_branch(payload.branch_name)
        if existing_branch is None:
            self._repo.create_git_ref(ref=branch_ref, sha=base_sha)

        # 4. Commit (or skip if the deployed branch already has the new content).
        if existing_branch is not None:
            try:
                existing_contents = self._repo.get_contents(self._config_path, ref=payload.branch_name)
                if existing_contents.decoded_content.decode("utf-8").strip() == updated_yaml.strip():
                    return self._reuse_pr_if_exists(payload, message="Branch already has target content.")
            except Exception:
                # File may not exist on branch yet; fall through and create.
                pass

        try:
            self._repo.update_file(
                path=self._config_path,
                message=payload.commit_message,
                content=updated_yaml,
                sha=contents.sha,
                branch=payload.branch_name,
            )
        except Exception:
            # If update_file fails because the file doesn't exist on the branch, create it.
            self._repo.create_file(
                path=self._config_path,
                message=payload.commit_message,
                content=updated_yaml,
                branch=payload.branch_name,
            )

        # 5. PR (open if missing). A non-improving proposal opens as draft.
        return self._reuse_pr_if_exists(payload, fallback_open=True, report=report)

    def _safe_get_branch(self, name: str):
        try:
            return self._repo.get_branch(name)
        except Exception:
            return None

    def _reuse_pr_if_exists(self, payload: PullRequestPayload, *,
                            fallback_open: bool = False, message: str = "",
                            report: Any | None = None) -> ProposerResult:
        head = f"{self._owner_login()}:{payload.branch_name}" if self._owner_login() else payload.branch_name
        try:
            existing = list(self._repo.get_pulls(state="open", head=head))
        except TypeError:
            existing = []
        if existing:
            pr = existing[0]
            return ProposerResult(status="exists", payload=payload,
                                   pr_url=getattr(pr, "html_url", None),
                                   branch=payload.branch_name,
                                   message=message or "Reusing existing open PR.",
                                   verification=report)
        if not fallback_open:
            return ProposerResult(status="exists", payload=payload, branch=payload.branch_name,
                                   message=message or "Branch present, no open PR.",
                                   verification=report)

        pr = self._create_pull(payload)
        self._apply_labels(pr, payload.labels)
        status = "opened_draft" if payload.draft else "opened"
        return ProposerResult(status=status, payload=payload,
                               pr_url=getattr(pr, "html_url", None),
                               branch=payload.branch_name,
                               verification=report)

    def _create_pull(self, payload: PullRequestPayload):
        """Create the PR, requesting draft mode when verification found no improvement.

        ``draft=`` is only passed when the payload asks for it, and we fall back
        to a non-draft call if the repo shim doesn't accept the kwarg — so a
        non-improving proposal still opens (as a regular PR) rather than failing.
        """
        kwargs = dict(title=payload.title, body=payload.body,
                      head=payload.branch_name, base=self._base_branch)
        if payload.draft:
            try:
                return self._repo.create_pull(draft=True, **kwargs)
            except TypeError:
                _log.info("repo.create_pull does not accept draft=; opening a "
                          "regular PR labelled %s instead.", payload.labels)
        return self._repo.create_pull(**kwargs)

    def _apply_labels(self, pr: Any, labels: tuple[str, ...]) -> None:
        if not labels:
            return
        adder = getattr(pr, "add_to_labels", None) or getattr(pr, "set_labels", None)
        if adder is None:
            return
        try:
            adder(*labels)
        except Exception:  # pragma: no cover - labelling is best-effort
            _log.info("could not attach labels %s to PR", labels)

    def _owner_login(self) -> str:
        full = getattr(self._repo, "full_name", "") or ""
        return full.split("/", 1)[0] if "/" in full else ""
