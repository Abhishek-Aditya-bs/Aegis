"""Validate that the chaos harness fault-injector scripts produce parseable events.jsonl.

We don't run the scripts here (that requires a live cluster and docker
permissions). Instead we exercise the lib.sh JSON encoder through bash
in dry-run mode and assert the resulting file parses cleanly.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
CHAOS_DIR = REPO_ROOT / "chaos"
EVENTS_FILE = CHAOS_DIR / "events.jsonl"


@pytest.fixture
def events_file(tmp_path: Path):
    backup = tmp_path / "events.bak"
    if EVENTS_FILE.exists():
        shutil.copy(EVENTS_FILE, backup)
        EVENTS_FILE.unlink()
    yield EVENTS_FILE
    if EVENTS_FILE.exists():
        EVENTS_FILE.unlink()
    if backup.exists():
        shutil.copy(backup, EVENTS_FILE)


def _run_script(name: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["CHAOS_DRY_RUN"] = "1"
    env.setdefault("AEGIS_CLUSTER", "locks")
    return subprocess.run(
        [str(CHAOS_DIR / name)],
        env=env, capture_output=True, text=True, timeout=10,
    )


def test_lib_sh_syntax():
    """`bash -n` catches any shell syntax errors before we exercise the lib."""
    for script in CHAOS_DIR.glob("*.sh"):
        result = subprocess.run(["bash", "-n", str(script)],
                                 capture_output=True, text=True)
        assert result.returncode == 0, (
            f"{script.name} has syntax errors:\n{result.stderr}"
        )


@pytest.mark.parametrize("script", [
    "partition-leader.sh",
    "slow-follower.sh",
    "clock-skew.sh",
    "kill-and-restore.sh",
    "flapping-network.sh",
    "critical-cascade.sh",
])
def test_script_dry_run_writes_start_and_end_events(events_file: Path, script: str):
    result = _run_script(script)
    assert result.returncode == 0, (
        f"{script} exited {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )

    assert events_file.exists(), "events.jsonl was not created"
    lines = [l for l in events_file.read_text().splitlines() if l.strip()]
    parsed = [json.loads(l) for l in lines]

    # Each script emits at least one start + one end event for its own scenario.
    scenario_base = script.removesuffix(".sh")
    starts = [p for p in parsed if p.get("phase") == "start" and p.get("scenario") == scenario_base]
    ends = [p for p in parsed if p.get("phase") == "end" and p.get("scenario") == scenario_base]
    assert len(starts) >= 1, f"no start event for {scenario_base}: {parsed}"
    assert len(ends) >= 1, f"no end event for {scenario_base}: {parsed}"

    for evt in starts + ends:
        # Canonical fields enforced by lib.sh::write_event.
        assert "at" in evt
        assert "cluster" in evt
        # `at` must be ISO-8601 parseable.
        datetime.fromisoformat(evt["at"].replace("Z", "+00:00"))

    # ``end.result`` is "dry_run" for every dry-run invocation.
    assert all(e.get("result") == "dry_run" for e in ends), (
        f"unexpected end results: {[e.get('result') for e in ends]}"
    )


def test_dry_run_events_can_be_correlated_with_anomaly():
    """The dashboard's job: take an events.jsonl entry and align it with
    the classifier's anomaly stream. Verify the timestamp + scenario tag
    survive a round-trip into a Python datetime."""
    _run_script("slow-follower.sh")
    lines = [json.loads(l) for l in EVENTS_FILE.read_text().splitlines() if l.strip()]
    starts = [l for l in lines if l["phase"] == "start" and l["scenario"] == "slow-follower"]
    assert starts, "no start event"
    evt = starts[-1]
    ts = datetime.fromisoformat(evt["at"].replace("Z", "+00:00"))
    # Sanity: timestamp is within ten minutes of now.
    delta = abs((datetime.now(ts.tzinfo) - ts).total_seconds())
    assert delta < 600, f"timestamp {ts} drifted {delta:.1f}s from now"
    EVENTS_FILE.unlink()
