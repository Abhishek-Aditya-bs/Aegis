from dataclasses import dataclass

from aegis_agents.postmortem.drafter import PostmortemDraft
from aegis_agents.postmortem.github_issue import (
    DryRunIssuePublisher,
    PostmortemIssuePublisher,
)

from .conftest import mk_anomaly


def _draft(title="[AEGIS postmortem] 2026-05-26 — Slow Follower (warning)") -> PostmortemDraft:
    return PostmortemDraft(
        title=title,
        body="## Summary\nbody...\n",
        evidence={},
        anomaly=mk_anomaly(),
    )


# ---------------------------------------------------------------- dry-run

def test_dry_run_returns_dry_run_status_without_network():
    p = DryRunIssuePublisher()
    result = p.publish(_draft())
    assert result.status == "dry_run"
    assert result.title.startswith("[AEGIS postmortem]")
    assert result.issue_url is None


# ---------------------------------------------------------------- fake repo

@dataclass
class _Issue:
    number: int
    title: str
    html_url: str


class FakeRepo:
    def __init__(self, *, open_issues=None):
        self._issues: list[_Issue] = list(open_issues or [])
        self.create_calls = []

    def create_issue(self, title, body, labels=None):
        issue = _Issue(number=len(self._issues) + 1, title=title,
                       html_url=f"https://example/issues/{len(self._issues) + 1}")
        self.create_calls.append({"title": title, "body": body, "labels": list(labels or [])})
        self._issues.append(issue)
        return issue

    def get_issues(self, state="open", labels=None):
        return list(self._issues)


def test_github_publisher_opens_new_issue_when_none_exists():
    repo = FakeRepo()
    p = PostmortemIssuePublisher(repo, labels=("aegis-agent", "postmortem"))
    result = p.publish(_draft())
    assert result.status == "opened"
    assert result.issue_url is not None
    assert len(repo.create_calls) == 1
    assert repo.create_calls[0]["labels"] == ["aegis-agent", "postmortem"]


def test_github_publisher_reuses_existing_issue():
    pre = _Issue(number=99, title="[AEGIS postmortem] 2026-05-26 — Slow Follower (warning)",
                  html_url="https://example/issues/99")
    repo = FakeRepo(open_issues=[pre])
    p = PostmortemIssuePublisher(repo)
    result = p.publish(_draft())
    assert result.status == "exists"
    assert result.issue_number == 99
    assert repo.create_calls == []  # we did NOT open a duplicate


def test_github_publisher_handles_repo_without_label_filter_support():
    """Some PyGithub versions don't accept the labels kwarg in get_issues.

    The publisher must fall back gracefully instead of crashing."""
    class _LimitedRepo(FakeRepo):
        def get_issues(self, state="open"):  # no labels kwarg
            return super().get_issues(state=state)

    repo = _LimitedRepo()
    p = PostmortemIssuePublisher(repo)
    result = p.publish(_draft())
    assert result.status == "opened"
