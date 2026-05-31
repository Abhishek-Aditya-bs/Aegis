"""Tests for the GitHub publisher.

We don't exercise PyGithub itself — we stub the narrow ``_Repo`` protocol
with a fake. The point is to verify the orchestration: branch + commit +
PR get the right call order, idempotency works, and the dry-run path
never touches the network.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aegis_agents.proposer.github_publisher import DryRunProposer, GithubProposer

from .conftest import mk_anomaly


BASE_YAML = """
raft:
  heartbeat-interval-ms: 50
  rpc-request-timeout-ms: 3000
  election-timeout-min-ms: 150
  election-timeout-max-ms: 300
locks:
  lease-default-ttl-ms: 15000
  tick-interval-ms: 500
  clock-skew-grace-ms: 500
"""


# ---------------------------------------------------------------- Dry-run

def test_dry_run_returns_payload_without_network():
    p = DryRunProposer(config_path="aegis-cluster.yml", current_yaml=BASE_YAML)
    a = mk_anomaly(kind="slow_follower", evidence={"follower": "node3", "max_lag": 420})
    result = p.propose(a)
    assert result.status == "dry_run"
    assert result.payload is not None
    assert result.branch == result.payload.branch_name
    assert "node3" in result.payload.body


def test_dry_run_reports_no_change_for_healthy_anomaly():
    p = DryRunProposer(config_path="aegis-cluster.yml", current_yaml=BASE_YAML)
    a = mk_anomaly(kind="none", severity="info", evidence={}, suggested="no_action")
    result = p.propose(a)
    assert result.status == "no_change"
    assert result.payload is None


# ---------------------------------------------------------------- GitHub fake

class _Content:
    def __init__(self, text: str, sha: str = "abc1234"):
        self._text = text
        self.sha = sha

    @property
    def decoded_content(self) -> bytes:
        return self._text.encode("utf-8")


@dataclass
class _Commit:
    sha: str = "deadbeef"


@dataclass
class _Branch:
    commit: _Commit = field(default_factory=_Commit)


@dataclass
class _PR:
    html_url: str
    title: str
    head_ref: str


class FakeRepo:
    full_name = "aegis/config-repo"
    default_branch = "main"

    def __init__(self, file_text: str = BASE_YAML, *, pre_existing_branch: bool = False,
                 pre_existing_pr: bool = False):
        self._text = file_text
        self._file_sha = "abc1234"
        self._branches: dict[str, _Branch] = {"main": _Branch()}
        if pre_existing_branch:
            # the branch hash is deterministic; test computes it via the payload
            pass
        self._pre_existing_pr = pre_existing_pr
        self.create_branch_calls: list[tuple[str, str]] = []
        self.update_file_calls: list[dict[str, Any]] = []
        self.create_file_calls: list[dict[str, Any]] = []
        self.create_pull_calls: list[dict[str, Any]] = []
        self._open_prs: list[_PR] = []
        if pre_existing_pr:
            self._open_prs.append(_PR(html_url="https://example/pulls/42",
                                      title="pre-existing", head_ref="any"))

    def get_branch(self, name: str):
        if name in self._branches:
            return self._branches[name]
        raise KeyError(name)

    def get_contents(self, path: str, ref: str = "main"):
        return _Content(self._text, sha=self._file_sha)

    def create_git_ref(self, ref: str, sha: str):
        branch = ref.replace("refs/heads/", "", 1)
        self.create_branch_calls.append((branch, sha))
        self._branches[branch] = _Branch(commit=_Commit(sha=sha))

    def update_file(self, path: str, message: str, content: str, sha: str, branch: str):
        self.update_file_calls.append({"path": path, "message": message,
                                        "content": content, "sha": sha, "branch": branch})
        self._text = content

    def create_file(self, path: str, message: str, content: str, branch: str):
        self.create_file_calls.append({"path": path, "message": message,
                                        "content": content, "branch": branch})
        self._text = content

    def create_pull(self, title: str, body: str, head: str, base: str):
        pr = _PR(html_url=f"https://example/pulls/{len(self.create_pull_calls)+1}",
                 title=title, head_ref=head)
        self.create_pull_calls.append({"title": title, "body": body, "head": head, "base": base})
        self._open_prs.append(pr)
        return pr

    def get_pulls(self, state: str = "open", head: str = ""):
        return list(self._open_prs)


# ---------------------------------------------------------------- GitHub publisher

def test_github_publisher_opens_branch_commit_and_pr():
    repo = FakeRepo(BASE_YAML)
    publisher = GithubProposer(repo, config_path="aegis-cluster.yml", base_branch="main")
    a = mk_anomaly(kind="slow_follower", evidence={"follower": "node3", "max_lag": 420})
    result = publisher.propose(a)
    assert result.status == "opened"
    assert result.pr_url is not None
    assert len(repo.create_branch_calls) == 1
    assert len(repo.update_file_calls) == 1
    assert len(repo.create_pull_calls) == 1
    pr_call = repo.create_pull_calls[0]
    assert pr_call["base"] == "main"
    assert pr_call["head"] == result.branch


def test_github_publisher_reuses_existing_pr():
    repo = FakeRepo(BASE_YAML, pre_existing_pr=True)
    publisher = GithubProposer(repo, config_path="aegis-cluster.yml", base_branch="main")
    a = mk_anomaly(kind="slow_follower", evidence={"follower": "node3", "max_lag": 420})
    result = publisher.propose(a)
    # The fake reports an existing PR, so we should *not* call create_pull.
    assert result.status == "exists"
    assert repo.create_pull_calls == []


def test_github_publisher_reports_no_change_for_healthy():
    repo = FakeRepo(BASE_YAML)
    publisher = GithubProposer(repo, config_path="aegis-cluster.yml", base_branch="main")
    a = mk_anomaly(kind="none", severity="info", evidence={}, suggested="no_action")
    result = publisher.propose(a)
    assert result.status == "no_change"
    # No branch should have been created.
    assert repo.create_branch_calls == []
