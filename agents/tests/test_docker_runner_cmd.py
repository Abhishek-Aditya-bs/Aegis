"""Unit-test the DockerSandboxRunner command/compose assembly — NO docker boot.

We never boot a cluster here. We assert the *plan*: compose file + project name,
per-anomaly chaos-script selection, scrape URLs, and teardown ordering. The one
test that touches ``run`` mocks the subprocess entirely and checks the call
order (up → chaos → scrape → down) and that teardown happens in ``finally``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from aegis_agents.verify.runners import (
    SOURCE_MEASURED,
    CHAOS_SCRIPT_FOR_KIND,
    DockerSandboxRunner,
    chaos_script_for,
)


REPO_ROOT = Path("/srv/aegis")  # fake root — nothing is read from disk in plan()


def _runner(kind: str = "slow_follower", **kw) -> DockerSandboxRunner:
    return DockerSandboxRunner(repo_root=REPO_ROOT, anomaly_kind=kind, **kw)


# ----------------------------------------------------------------- compose assembly

def test_compose_up_uses_project_compose_file_and_detached_build():
    r = _runner(project_name="aegis-verify")
    up = r.compose_up_cmd()
    assert up[:2] == ["docker", "compose"]
    assert "-p" in up and "aegis-verify" in up
    assert "-f" in up and str(REPO_ROOT / "docker-compose.yml") in up
    assert up[-3:] == ["up", "--build", "-d"]


def test_compose_down_removes_volumes_and_orphans():
    r = _runner(project_name="aegis-verify")
    down = r.compose_down_cmd()
    assert down[:2] == ["docker", "compose"]
    assert "-p" in down and "aegis-verify" in down
    # Throwaway: -v drops the volumes so a sandbox never persists state.
    assert "down" in down and "-v" in down and "--remove-orphans" in down


def test_custom_compose_file_is_honoured():
    r = _runner(compose_file="docker-compose.kv.yml")
    assert str(REPO_ROOT / "docker-compose.kv.yml") in r.compose_up_cmd()


def test_verify_overlay_is_layered_to_avoid_host_port_collision():
    """The port-remapping overlay must be passed alongside the base file on
    BOTH up and down so the sandbox can coexist with a running real cluster."""
    r = _runner(project_name="aegis-verify")
    up = r.compose_up_cmd()
    assert str(REPO_ROOT / "docker-compose.yml") in up
    assert str(REPO_ROOT / "docker-compose.verify.yml") in up
    # down must reference the same overlay so the project tears down cleanly.
    assert str(REPO_ROOT / "docker-compose.verify.yml") in r.compose_down_cmd()


def test_verify_overlay_can_be_disabled():
    r = _runner(verify_compose_file=None)
    assert "docker-compose.verify.yml" not in " ".join(r.compose_up_cmd())


# ----------------------------------------------------------------- chaos selection

@pytest.mark.parametrize("kind,script", [
    ("slow_follower", "slow-follower.sh"),
    ("split_brain_risk", "partition-leader.sh"),
    ("election_churn", "flapping-network.sh"),
    ("clock_skew", "clock-skew.sh"),
    ("lease_starvation", "clock-skew.sh"),
])
def test_chaos_script_selected_per_anomaly_kind(kind, script):
    assert chaos_script_for(kind) == script
    r = _runner(kind=kind)
    chaos = r.chaos_cmd()
    assert chaos[0] == "bash"
    assert chaos[1] == str(REPO_ROOT / "chaos" / script)


def test_unknown_anomaly_kind_raises():
    with pytest.raises(ValueError):
        chaos_script_for("definitely_not_a_kind")
    with pytest.raises(ValueError):
        _runner(kind="definitely_not_a_kind").chaos_cmd()


def test_every_mapped_script_lives_in_the_real_chaos_dir():
    """Guard against drift: each mapped script must exist on disk."""
    real_root = Path(__file__).resolve().parents[2]
    for script in set(CHAOS_SCRIPT_FOR_KIND.values()):
        assert (real_root / "chaos" / script).exists(), f"missing chaos/{script}"


# ----------------------------------------------------------------- scrape assembly

def test_scrape_urls_cover_all_five_nodes_on_host_ports():
    r = _runner(http_port_base=8080)
    urls = r.scrape_urls()
    assert len(urls) == 5
    assert urls[0] == "http://localhost:8081/actuator/prometheus"
    assert urls[4] == "http://localhost:8085/actuator/prometheus"
    assert all(u.endswith("/actuator/prometheus") for u in urls)


def test_default_scrape_ports_are_offset_off_the_real_cluster_range():
    # With no explicit base, scrape ports must NOT collide with a real cluster's
    # 8081-8085 — they land on the overlay's remapped 18081-18085 range.
    r = _runner()
    urls = r.scrape_urls()
    assert urls[0] == "http://localhost:18081/actuator/prometheus"
    assert urls[4] == "http://localhost:18085/actuator/prometheus"


def test_scrape_cmd_is_a_bounded_curl():
    r = _runner()
    cmd = r.scrape_cmd("http://localhost:8081/actuator/prometheus")
    assert cmd[0] == "curl"
    assert "--max-time" in cmd
    assert cmd[-1].endswith("/actuator/prometheus")


# ----------------------------------------------------------------- full plan + ordering

def test_plan_orders_steps_up_chaos_scrape_down():
    r = _runner(kind="slow_follower", project_name="aegis-verify")
    plan = r.plan({"raft": {"heartbeat-interval-ms": 75}})
    steps = plan.as_steps()
    # First step boots, last step tears down.
    assert steps[0] == r.compose_up_cmd()
    assert steps[-1] == r.compose_down_cmd()
    # Chaos comes before any scrape.
    chaos_idx = steps.index(r.chaos_cmd())
    first_scrape_idx = next(i for i, s in enumerate(steps) if s and s[0] == "curl")
    assert chaos_idx < first_scrape_idx
    # Exactly five scrapes, one per node.
    assert sum(1 for s in steps if s and s[0] == "curl") == 5


# ----------------------------------------------------------------- run() guard + order

def test_run_refuses_without_docker(monkeypatch):
    monkeypatch.setattr("aegis_agents.verify.runners.shutil.which", lambda _: None)
    r = _runner()
    with pytest.raises(RuntimeError):
        r.run({"raft": {"heartbeat-interval-ms": 75}})


def test_run_executes_up_chaos_scrape_down_in_order_and_tears_down(monkeypatch, tmp_path):
    # Pretend docker exists.
    monkeypatch.setattr("aegis_agents.verify.runners.shutil.which", lambda _: "/usr/bin/docker")
    # Use a real temp config-repo so the runner's write/backup/restore works.
    cfg = tmp_path / "config-repo" / "aegis-cluster.yml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("raft:\n  heartbeat-interval-ms: 50\n")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "chaos").mkdir()
    (tmp_path / "chaos" / "slow-follower.sh").write_text("#!/usr/bin/env bash\n")

    calls: list[list[str]] = []

    class _Proc:
        stdout = "aegis_raft_log_lag{node=\"node1\",follower=\"node3\"} 5.0\n"

    def fake_runner(cmd):
        calls.append(cmd)
        if "down" in cmd:
            # Even though down runs in finally, prove the prior steps ran first.
            assert any("up" in c for c in calls)
        return _Proc()

    r = DockerSandboxRunner(repo_root=tmp_path, anomaly_kind="slow_follower",
                            runner=fake_runner)
    result = r.run({"raft": {"heartbeat-interval-ms": 75}})

    # Honest provenance: a real boot is labelled measured.
    assert result.source == SOURCE_MEASURED
    # Ordering: up first, exactly one chaos, then scrapes, down LAST.
    assert "up" in calls[0]
    assert any("down" in c for c in calls)
    assert "down" in calls[-1]
    chaos_calls = [c for c in calls if c and c[0] == "bash"]
    assert len(chaos_calls) == 1
    # The original config file is restored after teardown.
    assert cfg.read_text() == "raft:\n  heartbeat-interval-ms: 50\n"


def test_run_tears_down_even_when_chaos_raises(monkeypatch, tmp_path):
    monkeypatch.setattr("aegis_agents.verify.runners.shutil.which", lambda _: "/usr/bin/docker")
    cfg = tmp_path / "config-repo" / "aegis-cluster.yml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("raft:\n  heartbeat-interval-ms: 50\n")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "chaos").mkdir()
    (tmp_path / "chaos" / "slow-follower.sh").write_text("#!/usr/bin/env bash\n")

    calls: list[list[str]] = []

    def fake_runner(cmd):
        calls.append(cmd)
        if cmd and cmd[0] == "bash":
            raise RuntimeError("chaos blew up mid-run")
        return None

    r = DockerSandboxRunner(repo_root=tmp_path, anomaly_kind="slow_follower",
                            runner=fake_runner)
    with pytest.raises(RuntimeError):
        r.run({"raft": {"heartbeat-interval-ms": 75}})
    # Teardown must still have run (cleanup in finally) and config restored.
    assert any("down" in c for c in calls)
    assert cfg.read_text() == "raft:\n  heartbeat-interval-ms: 50\n"
