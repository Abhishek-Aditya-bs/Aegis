"""CLI runner — reads Anomaly JSON, drafts a postmortem, optionally files an Issue.

Three telemetry-source modes:

- ``--trace-file PATH``  → replay from a JSON trace (offline, deterministic).
- ``--redis-url URL``    → online Redis Streams XRANGE.
- (none)                 → empty source; postmortem still renders the
  template using only the anomaly's own evidence dict.

Two strategies:

- (default)              → :class:`TemplateDraftStrategy`, no API call.
- ``--use-claude``       → :class:`ClaudeAgentDraftStrategy`, an optional
  LLM-narrated strategy on the Anthropic Messages SDK tool-use loop
  (needs ANTHROPIC_API_KEY + the optional ``anthropic`` package, i.e.
  ``pip install -e ".[claude]"``). On any failure the drafter falls back
  to the template — the operator gets a draft either way.

Two output modes:

- ``--dry-run``          → prints the markdown to stdout.
- ``--issues-repo``      → opens (or reuses) a GitHub Issue.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ..common.anomaly import Anomaly
from .claude_strategy import ClaudeAgentDraftStrategy, build_tool_callbacks
from .diagnosis import HeuristicDiagnoser, RetrievalAugmentedDiagnoser
from .drafter import PostmortemDrafter
from .github_issue import DryRunIssuePublisher, PostmortemIssuePublisher
from .telemetry_source import CannedTelemetrySource, RedisTelemetrySource


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="aegis-postmortem",
                                description="Draft an incident postmortem from an Anomaly.")
    p.add_argument("--anomaly-file", type=Path, default=None,
                   help="Read Anomaly JSON from PATH. Otherwise stdin.")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--trace-file", type=Path, default=None,
                     help="Replay telemetry from a fixture JSON trace.")
    src.add_argument("--redis-url", default=os.environ.get("AEGIS_AGENT_REDIS_URL"),
                     help="Redis Streams URL (online mode).")
    p.add_argument("--stream", default=os.environ.get("AEGIS_AGENT_STREAM", "aegis.events"))
    p.add_argument("--prometheus-url", action="append", default=None,
                   help="Optional Prometheus scrape URL(s) for metric tools (repeat to add more).")
    p.add_argument("--use-llm", "--use-claude", dest="use_claude", action="store_true",
                   help="Use the optional LLM-narrated strategy (tool-use loop) instead of "
                        "the deterministic template. Default backend is OpenRouter (any "
                        "OpenAI-compatible model); see --provider. On any failure the drafter "
                        "falls back to the template, so you always get a draft.")
    p.add_argument("--model",
                   default=os.environ.get("AEGIS_AGENT_MODEL", "google/gemini-2.0-flash-001"),
                   help="Model slug for --use-llm. Default is a cheap OpenRouter Gemini Flash "
                        "slug; override with AEGIS_AGENT_MODEL or --model (e.g. your exact "
                        "Gemini Flash-Lite slug). For --provider anthropic use e.g. claude-opus-4-8.")
    p.add_argument("--provider", choices=["anthropic", "openrouter"],
                   default=os.environ.get("AEGIS_AGENT_PROVIDER", "openrouter"),
                   help="LLM backend for --use-llm (default: openrouter — gives access to many "
                        "models via one key). 'anthropic' uses the native Anthropic SDK instead.")
    p.add_argument("--openrouter-key", default=os.environ.get("OPENROUTER_API_KEY"),
                   help="OpenRouter API key (or OPENROUTER_API_KEY env) for --provider openrouter.")
    p.add_argument("--openrouter-base-url",
                   default=os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
                   help="Override the OpenAI-compatible base URL.")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the markdown to stdout instead of opening a GitHub Issue.")
    p.add_argument("--issues-repo", default=os.environ.get("AEGIS_AGENT_ISSUES_REPO"),
                   help="`owner/repo` of the GitHub repo to file the Issue against.")
    p.add_argument("--github-token", default=os.environ.get("GITHUB_TOKEN"))
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    raw = (args.anomaly_file.read_text() if args.anomaly_file else sys.stdin.read()).strip()
    if not raw:
        print("aegis-postmortem: no Anomaly JSON on stdin", file=sys.stderr)
        return 2

    anomaly = Anomaly.from_dict(json.loads(raw.splitlines()[0]))
    source = _build_source(args)
    strategy = None
    # The ranked root-cause block uses the heuristic baseline by default,
    # or the retrieval-augmented (LLM) diagnoser when --use-claude is set. The
    # RAG diagnoser degrades to the baseline if the key/package is unavailable.
    diagnoser = HeuristicDiagnoser()
    if args.use_claude:
        client_factory = _build_client_factory(args)
        strategy = ClaudeAgentDraftStrategy(
            tool_callbacks=build_tool_callbacks(source),
            model=args.model,
            client_factory=client_factory,
        )
        diagnoser = RetrievalAugmentedDiagnoser(model=args.model, client_factory=client_factory)

    drafter = PostmortemDrafter(source=source, strategy=strategy, diagnoser=diagnoser)
    draft = drafter.draft(anomaly)

    if args.dry_run or not args.issues_repo:
        out = {
            "title": draft.title,
            "has_required_sections": draft.has_required_sections(),
            "missing_sections": draft.missing_sections(),
            "body": draft.body,
        }
        print(json.dumps(out, indent=2, default=str))
        return 0

    if not args.github_token:
        print("aegis-postmortem: --github-token required to file an Issue", file=sys.stderr)
        return 2

    publisher = PostmortemIssuePublisher.from_token(args.github_token, args.issues_repo)
    result = publisher.publish(draft)
    print(json.dumps({
        "status": result.status,
        "title": result.title,
        "issue_url": result.issue_url,
        "issue_number": result.issue_number,
        "message": result.message,
    }, indent=2, default=str))
    return 0


def _build_client_factory(args: argparse.Namespace):
    """Return an OpenRouter client factory for --provider openrouter, else None.

    ``None`` means the LLM call sites fall back to the Anthropic SDK (default).
    """
    if args.provider != "openrouter":
        return None
    from ..common.openrouter import make_client_factory
    if not args.openrouter_key:
        print("aegis-postmortem: --openrouter-key (or OPENROUTER_API_KEY) is "
              "required for --provider openrouter", file=sys.stderr)
        raise SystemExit(2)
    return make_client_factory(api_key=args.openrouter_key, base_url=args.openrouter_base_url)


def _build_source(args: argparse.Namespace):
    if args.trace_file is not None:
        return CannedTelemetrySource.from_trace_file(args.trace_file)
    if args.redis_url:
        import redis
        client = redis.Redis.from_url(args.redis_url)
        return RedisTelemetrySource(
            client=client,
            stream_key=args.stream,
            prometheus_urls=list(args.prometheus_url or []),
        )
    return CannedTelemetrySource()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
