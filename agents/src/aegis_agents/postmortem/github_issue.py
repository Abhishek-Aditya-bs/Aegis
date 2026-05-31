"""GitHub Issue publisher for the postmortem drafter.

Mirrors the shape of the config proposer's PR publisher but opens an
Issue, not a PR. The same idempotency story applies: re-running on the
same anomaly evidence reuses the same issue title (which is stable across
invocations) and the publisher will not open a duplicate.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .drafter import PostmortemDraft


@dataclass(frozen=True)
class IssuePublisherResult:
    status: str  # "opened" | "exists" | "dry_run"
    title: str
    issue_url: str | None = None
    issue_number: int | None = None
    message: str = ""


class _IssuesRepo(Protocol):
    """Narrow contract we need from PyGithub's Repository.

    Same pattern as :class:`_Repo` in :mod:`...proposer.github_publisher`:
    duck-typed so the test fake is a plain Python class."""
    def create_issue(self, title: str, body: str, labels: list[str] = ...) -> Any: ...
    def get_issues(self, state: str = ..., labels: list[str] = ...) -> Any: ...


class DryRunIssuePublisher:
    """Test/demo publisher that never hits GitHub."""

    def publish(self, draft: PostmortemDraft) -> IssuePublisherResult:
        return IssuePublisherResult(
            status="dry_run",
            title=draft.title,
            message="Dry-run; markdown body returned in the draft.",
        )


@dataclass
class PostmortemIssuePublisher:
    repo: _IssuesRepo
    labels: tuple[str, ...] = ("aegis-agent", "postmortem")

    @classmethod
    def from_token(cls, token: str, repo_full_name: str,
                   labels: tuple[str, ...] = ("aegis-agent", "postmortem")) -> "PostmortemIssuePublisher":
        from github import Github  # local import keeps PyGithub out of test paths
        return cls(Github(token).get_repo(repo_full_name), labels=labels)

    def publish(self, draft: PostmortemDraft) -> IssuePublisherResult:
        existing = self._find_existing(draft.title)
        if existing is not None:
            return IssuePublisherResult(
                status="exists",
                title=draft.title,
                issue_url=getattr(existing, "html_url", None),
                issue_number=getattr(existing, "number", None),
                message="Reusing open issue with the same title.",
            )
        issue = self.repo.create_issue(
            title=draft.title,
            body=draft.body,
            labels=list(self.labels),
        )
        return IssuePublisherResult(
            status="opened",
            title=draft.title,
            issue_url=getattr(issue, "html_url", None),
            issue_number=getattr(issue, "number", None),
        )

    def _find_existing(self, title: str):
        try:
            open_issues = list(self.repo.get_issues(state="open", labels=list(self.labels)))
        except TypeError:
            try:
                open_issues = list(self.repo.get_issues(state="open"))
            except Exception:
                open_issues = []
        except Exception:
            return None
        for issue in open_issues:
            if getattr(issue, "title", "") == title:
                return issue
        return None
