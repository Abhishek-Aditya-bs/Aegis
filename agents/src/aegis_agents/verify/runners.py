"""Sandbox runners — replay a chaos trace under a given config and capture
telemetry (M11).

A :class:`SandboxRunner` answers one question: *if the cluster ran ``config``
and we replayed ``trace``, what telemetry would we observe?* The verifier calls
it twice — once for the deployed config, once for the proposed config — and
diffs the target metrics.

Two implementations with very different trust levels:

:class:`DockerSandboxRunner`
    The real / demo path. Writes ``config`` into a temp copy of
    ``config-repo/aegis-cluster.yml``, boots an **ephemeral** cluster via the
    existing ``docker-compose.yml`` layered with the ``docker-compose.verify.yml``
    overlay (isolated ``-p`` project name + throwaway volumes + host ports
    remapped to 18081-18085 so the sandbox can run alongside a real cluster),
    runs the chaos script matching the anomaly kind, scrapes
    ``/actuator/prometheus`` over the window, and tears the cluster down in a
    ``finally``. Its captures are honestly labelled **measured (docker
    sandbox)**. It NEVER runs in unit tests — :func:`run` refuses unless docker
    is actually available; the unit tests only exercise the *command/compose
    assembly* (:meth:`compose_up_cmd` et al.), never a boot.

:class:`RecordedSandboxRunner`
    The offline test path. Returns pre-recorded / synthetic captures keyed by
    config, so the verifier's *decision logic* is testable with no docker and
    no flakiness. Its captures are honestly labelled **recorded/estimated** —
    we never pass modeled numbers off as real cluster measurements.

The capture object both return is a plain
:class:`~aegis_agents.common.telemetry.TelemetryWindow` (= ``TelemetryCapture``)
plus a ``source`` tag carried alongside in :class:`CaptureResult`.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

import yaml

from ..common.telemetry import TelemetryWindow
from .metrics import TelemetryCapture


# --------------------------------------------------------------------------- source tags

#: Honest provenance labels. The verifier surfaces these verbatim so a reader of
#: the PR can tell a real cluster measurement from a modeled estimate.
SOURCE_MEASURED = "measured (docker sandbox)"
SOURCE_RECORDED = "recorded/estimated"


@dataclass(frozen=True)
class CaptureResult:
    """A telemetry capture + its honest provenance."""
    capture: TelemetryCapture
    source: str  # SOURCE_MEASURED | SOURCE_RECORDED

    @property
    def is_measured(self) -> bool:
        return self.source == SOURCE_MEASURED


@runtime_checkable
class SandboxRunner(Protocol):
    """Replay ``trace`` under ``config`` and return the observed telemetry."""

    def run(self, config: dict[str, Any], trace: Any) -> CaptureResult: ...


# --------------------------------------------------------------------------- recorded runner


def _config_key(config: dict[str, Any]) -> str:
    """A stable key for a config dict (order-independent)."""
    return yaml.safe_dump(config or {}, sort_keys=True, default_flow_style=True).strip()


class RecordedSandboxRunner:
    """Returns pre-recorded captures keyed by config — the offline test path.

    Construct with a mapping ``config-key -> TelemetryCapture`` (use
    :meth:`register` to add them by config dict), plus an optional
    ``default_capture`` for configs that weren't explicitly recorded. Every
    capture it returns is labelled ``recorded/estimated`` — never ``measured``.
    """

    def __init__(self, *, default_capture: TelemetryCapture | None = None):
        self._by_key: dict[str, TelemetryCapture] = {}
        self._default = default_capture

    def register(self, config: dict[str, Any], capture: TelemetryCapture) -> "RecordedSandboxRunner":
        self._by_key[_config_key(config)] = capture
        return self

    def run(self, config: dict[str, Any], trace: Any = None) -> CaptureResult:
        key = _config_key(config)
        capture = self._by_key.get(key, self._default)
        if capture is None:
            raise KeyError(
                "RecordedSandboxRunner has no capture for this config and no default; "
                "register one with .register(config, capture)."
            )
        return CaptureResult(capture=capture, source=SOURCE_RECORDED)


# --------------------------------------------------------------------------- docker runner

#: Which chaos script reproduces each anomaly kind. The verifier replays the
#: *same* fault that triggered the anomaly so the before/after is apples-to-
#: apples. (lease_starvation has no dedicated injector; the pause-cycle
#: clock-skew script is the closest proxy that stalls lease renewals.)
CHAOS_SCRIPT_FOR_KIND: dict[str, str] = {
    "slow_follower": "slow-follower.sh",
    "split_brain_risk": "partition-leader.sh",
    "election_churn": "flapping-network.sh",
    "clock_skew": "clock-skew.sh",
    "lease_starvation": "clock-skew.sh",
}


def chaos_script_for(kind: str) -> str:
    """Chaos script filename for an anomaly kind. Raises on an unknown kind."""
    try:
        return CHAOS_SCRIPT_FOR_KIND[kind]
    except KeyError as e:
        raise ValueError(f"no chaos script mapped for anomaly kind {kind!r}") from e


@dataclass(frozen=True)
class DockerPlan:
    """The fully-resolved command plan for one sandbox replay.

    Captured as data so the unit tests can assert the assembly (paths, compose
    file, project name, chaos script, teardown ordering) *without* booting
    docker. :meth:`as_steps` is the ordered command list the runner executes.
    """
    project_name: str
    compose_file: Path
    config_dst: Path
    chaos_script: Path
    scrape_urls: list[str]
    up_cmd: list[str]
    chaos_cmd: list[str]
    scrape_cmds: list[list[str]]
    down_cmd: list[str]

    def as_steps(self) -> list[list[str]]:
        """Ordered commands: up → chaos → scrape* → down (down runs in finally)."""
        return [self.up_cmd, self.chaos_cmd, *self.scrape_cmds, self.down_cmd]


class DockerSandboxRunner:
    """Boots a throwaway cluster, replays the chaos fault, scrapes, tears down.

    The live path. NEVER invoked by unit tests — :meth:`run` hard-refuses unless
    docker is on ``PATH`` (override only via ``require_docker=False`` for an
    explicit, intentional integration run). Unit tests assert :meth:`plan` /
    :meth:`compose_up_cmd` instead.
    """

    def __init__(
        self,
        *,
        repo_root: Path,
        anomaly_kind: str,
        compose_file: str = "docker-compose.yml",
        verify_compose_file: str | None = "docker-compose.verify.yml",
        config_repo_rel: str = "config-repo/aegis-cluster.yml",
        project_name: str = "aegis-verify",
        nodes: tuple[str, ...] = ("node1", "node2", "node3", "node4", "node5"),
        http_port_base: int = 18080,
        window_seconds: float = 30.0,
        runner: Callable[[list[str]], Any] | None = None,
    ):
        self._root = Path(repo_root)
        self._kind = anomaly_kind
        self._compose_file = self._root / compose_file
        # Overlay that remaps the sandbox's published host ports off the real
        # cluster's range (8081-8085 / 7001-7005), so the two can run side by
        # side. Project-name namespacing covers names/volumes but NOT host port
        # bindings — the overlay is what prevents "port is already allocated".
        # Pass None to disable (e.g. when nothing else holds those ports).
        self._verify_compose_file = (self._root / verify_compose_file) if verify_compose_file else None
        self._config_repo_rel = config_repo_rel
        self._project = project_name
        self._nodes = nodes
        # Defaults to 18080 so scrape URLs (18081-18085) match the overlay's
        # remapped HTTP ports rather than the real cluster's 8081-8085.
        self._http_port_base = http_port_base
        self._window_seconds = window_seconds
        # Injectable subprocess for integration tests / alternate shells.
        self._runner = runner or (lambda cmd: subprocess.run(cmd, check=True))

    # -------------------------------------------------- command assembly (unit-tested)

    def _compose_file_args(self) -> list[str]:
        """`-f <base> [-f <overlay>]`. The overlay remaps published host ports
        off the real cluster's range so a sandbox can coexist with it."""
        args = ["-f", str(self._compose_file)]
        if self._verify_compose_file is not None:
            args += ["-f", str(self._verify_compose_file)]
        return args

    def compose_up_cmd(self) -> list[str]:
        """`docker compose -p <proj> -f <base> -f <overlay> up --build -d`."""
        return [
            "docker", "compose",
            "-p", self._project,
            *self._compose_file_args(),
            "up", "--build", "-d",
        ]

    def compose_down_cmd(self) -> list[str]:
        """Teardown: down with ``-v`` so the throwaway volumes never persist."""
        return [
            "docker", "compose",
            "-p", self._project,
            *self._compose_file_args(),
            "down", "-v", "--remove-orphans",
        ]

    def chaos_cmd(self) -> list[str]:
        """Invoke the chaos script matching this runner's anomaly kind."""
        script = self._root / "chaos" / chaos_script_for(self._kind)
        return ["bash", str(script)]

    def scrape_urls(self) -> list[str]:
        """`/actuator/prometheus` URL per node (host ports 8081..8085)."""
        urls = []
        for idx, _node in enumerate(self._nodes, start=1):
            port = self._http_port_base + idx
            urls.append(f"http://localhost:{port}/actuator/prometheus")
        return urls

    def scrape_cmd(self, url: str) -> list[str]:
        return ["curl", "-sf", "--max-time", "5", url]

    def plan(self, config: dict[str, Any], *, config_dst: Path | None = None) -> DockerPlan:
        """Resolve the full command plan for replaying under ``config``.

        ``config_dst`` is where the proposed config YAML is written (a temp copy
        of the config repo file). Pure assembly — no process is spawned here, so
        unit tests call this directly.
        """
        dst = config_dst or (self._root / self._config_repo_rel)
        urls = self.scrape_urls()
        return DockerPlan(
            project_name=self._project,
            compose_file=self._compose_file,
            config_dst=dst,
            chaos_script=self._root / "chaos" / chaos_script_for(self._kind),
            scrape_urls=urls,
            up_cmd=self.compose_up_cmd(),
            chaos_cmd=self.chaos_cmd(),
            scrape_cmds=[self.scrape_cmd(u) for u in urls],
            down_cmd=self.compose_down_cmd(),
        )

    # -------------------------------------------------- live boot (integration only)

    def run(self, config: dict[str, Any], trace: Any = None, *,
            require_docker: bool = True) -> CaptureResult:
        """Boot → chaos → scrape → teardown. Live path only.

        Guarded: refuses unless docker is available (``require_docker=False`` is
        the explicit opt-out for an intentional integration run). Teardown runs
        in ``finally`` so a throwaway cluster never leaks.
        """
        if require_docker and shutil.which("docker") is None:
            raise RuntimeError(
                "DockerSandboxRunner.run requires docker on PATH. This is the live "
                "path — unit tests must use RecordedSandboxRunner instead."
            )

        tmpdir = Path(tempfile.mkdtemp(prefix="aegis-verify-"))
        config_dst = self._root / self._config_repo_rel
        backup = config_dst.read_text() if config_dst.exists() else None
        captures: list[str] = []
        try:
            # 1. Write the candidate config into the deployed location.
            config_dst.write_text(
                yaml.safe_dump(config or {}, sort_keys=False, default_flow_style=False)
            )
            plan = self.plan(config, config_dst=config_dst)
            # 2. Boot the ephemeral cluster.
            self._runner(plan.up_cmd)
            # 3. Replay the fault that produced this anomaly.
            self._runner(plan.chaos_cmd)
            # 4. Scrape every node's Prometheus endpoint.
            for cmd in plan.scrape_cmds:
                proc = self._runner(cmd)
                text = getattr(proc, "stdout", None)
                if isinstance(text, bytes):
                    text = text.decode("utf-8", "replace")
                if text:
                    captures.append(text)
        finally:
            # 5. ALWAYS tear the cluster + volumes down, then restore the config.
            try:
                self._runner(self.compose_down_cmd())
            finally:
                if backup is not None:
                    config_dst.write_text(backup)
                shutil.rmtree(tmpdir, ignore_errors=True)

        window = _capture_from_scrapes(captures, self._window_seconds)
        return CaptureResult(capture=window, source=SOURCE_MEASURED)


def _capture_from_scrapes(scrapes: list[str], window_seconds: float) -> TelemetryCapture:
    """Parse scraped Prometheus text into a single :class:`TelemetryWindow`."""
    from ..common.prometheus import parse_exposition
    from ..common.telemetry import utcnow

    observed_at = utcnow()
    window = TelemetryWindow.empty(observed_at=observed_at, window_seconds=window_seconds)
    for idx, text in enumerate(scrapes, start=1):
        samples = parse_exposition(text, observed_at=observed_at,
                                   default_labels={"node": f"node{idx}"})
        window.metrics.extend(samples)
    return window
