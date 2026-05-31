"""CLI runner — reads Anomaly JSON from stdin, opens (or dry-runs) a PR.

The classifier (``aegis-classifier``) and this runner are designed to be
piped together:

    aegis-classifier --once \\
        --prometheus-url http://localhost:8081/actuator/prometheus | \\
    aegis-proposer --dry-run --config-path ../config-repo/aegis-cluster.yml

In production, the proposer reads ``--github-token`` and ``--config-repo``
and opens a real PR. The dry-run path covers tests and demos.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ..common.anomaly import Anomaly
from .github_publisher import DryRunProposer, GithubProposer, ProposerResult


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="aegis-proposer",
                                description="Open a config-tuning PR from a classifier Anomaly.")
    p.add_argument("--dry-run", action="store_true",
                   help="Skip GitHub entirely; print the PR payload as JSON.")
    p.add_argument("--config-path", default="aegis-cluster.yml",
                   help="Path of the YAML file inside the config repo to patch.")
    p.add_argument("--local-config", type=Path, default=None,
                   help="Path to a local copy of the config file (used by --dry-run).")
    p.add_argument("--config-repo", default=os.environ.get("AEGIS_AGENT_CONFIG_REPO"),
                   help="`owner/repo` of the GitHub config repo (live mode).")
    p.add_argument("--base-branch", default=os.environ.get("AEGIS_AGENT_BASE_BRANCH", "main"))
    p.add_argument("--github-token", default=os.environ.get("GITHUB_TOKEN"))
    p.add_argument("--input", type=Path, default=None, help="Read Anomaly JSON from FILE instead of stdin.")
    # M11 — counterfactual verification (opt-in). Default off keeps the flow as-is.
    p.add_argument("--verify", action="store_true",
                   help="Enable M11 counterfactual verification (shortcut for --verify-mode recorded).")
    p.add_argument("--verify-mode", choices=["off", "docker", "recorded"], default="off",
                   help="off (default): no verification. docker: boot an ephemeral sandbox "
                        "and measure before/after. recorded: replay pre-recorded captures.")
    p.add_argument("--repo-root", type=Path, default=None,
                   help="AEGIS repo root (for --verify-mode docker; defaults to cwd's parent).")
    p.add_argument("--trace", type=Path, default=None,
                   help="Chaos trace JSON to replay for verification (matches the anomaly).")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    raw = (args.input.read_text() if args.input is not None else sys.stdin.read()).strip()
    if not raw:
        print("aegis-proposer: no input on stdin", file=sys.stderr)
        return 2

    results: list[ProposerResult] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        anomaly = Anomaly.from_dict(json.loads(line))
        if anomaly.kind == "none":
            results.append(ProposerResult(status="no_change", payload=None,
                                          message="Healthy window."))
            continue
        verifier = _build_verifier(args, anomaly)
        if args.dry_run:
            current = _load_local_config(args.local_config or _default_local_path(args.config_path))
            publisher = DryRunProposer(config_path=args.config_path, current_yaml=current,
                                       verifier=verifier)
            results.append(publisher.propose(anomaly))
        else:
            if not args.github_token or not args.config_repo:
                print("aegis-proposer: --github-token and --config-repo required outside --dry-run",
                      file=sys.stderr)
                return 2
            publisher = GithubProposer.from_token(
                args.github_token,
                args.config_repo,
                config_path=args.config_path,
                base_branch=args.base_branch,
                verifier=verifier,
            )
            results.append(publisher.propose(anomaly))

    for r in results:
        _emit(r)
    return 0


def _verify_mode(args) -> str:
    """Resolve the effective verification mode. ``--verify`` is shorthand for
    ``--verify-mode recorded`` unless an explicit mode was already chosen."""
    if args.verify_mode != "off":
        return args.verify_mode
    return "recorded" if args.verify else "off"


def _build_verifier(args, anomaly: Anomaly):
    """Construct the M11 verifier for the requested mode (or ``None`` = off).

    Imported lazily so the proposer has no import-time dependency on the verify
    subpackage when verification is off (the default)."""
    mode = _verify_mode(args)
    if mode == "off":
        return None

    from ..verify.proposer_hook import SandboxVerifier

    trace = None
    if args.trace is not None and args.trace.exists():
        from ..classifier.replay import Trace
        trace = Trace.from_file(args.trace)

    if mode == "docker":
        from ..verify.runners import DockerSandboxRunner
        repo_root = args.repo_root or Path.cwd().parent
        runner = DockerSandboxRunner(repo_root=repo_root, anomaly_kind=anomaly.kind)
        return SandboxVerifier(runner=runner, trace=trace)

    # mode == "recorded": no live data available from the CLI; surface that the
    # operator must supply recorded captures rather than silently faking numbers.
    print("aegis-proposer: --verify-mode recorded has no captures from the CLI; "
          "use the docker mode for live measurement or wire a RecordedSandboxRunner "
          "programmatically.", file=sys.stderr)
    return None


def _default_local_path(config_path: str) -> Path:
    # When invoked from `agents/`, the sibling config-repo/ directory is two
    # levels up by default. Best-effort guess — explicit --local-config wins.
    candidates = [
        Path.cwd() / config_path,
        Path.cwd() / "config-repo" / config_path,
        Path.cwd().parent / "config-repo" / config_path,
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _load_local_config(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text()


def _emit(result: ProposerResult) -> None:
    out: dict = {"status": result.status, "branch": result.branch,
                 "pr_url": result.pr_url, "message": result.message}
    if result.violations:
        out["violations"] = [
            {"rule": v.rule, "message": v.message, "field": v.field, "value": v.value}
            for v in result.violations
        ]
    if result.verification is not None:
        v = result.verification
        out["verification"] = {
            "improved": v.improved,
            "source": v.source,
            "label": v.label,
            "summary": v.summary,
        }
    if result.payload is not None:
        out["payload"] = result.payload.summary()
        out["body_preview"] = result.payload.body[:1200]
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
