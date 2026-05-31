"""M8 — postmortem drafter.

Public surface:

- :class:`PostmortemDrafter` — orchestrates tool calls + strategy and
  returns markdown.
- :class:`TemplateDraftStrategy` — deterministic, no-LLM fallback (used by
  tests and by the offline replay path).
- :class:`ClaudeAgentDraftStrategy` — optional LLM-narrated strategy that
  calls Claude via the Anthropic Messages SDK tool-use loop (the
  ``anthropic`` package, installed via the ``claude`` extra) with the four
  bounded tools wired in. A future version could swap in the official
  ``claude-agent-sdk``.
- :class:`PostmortemIssuePublisher` / :class:`DryRunIssuePublisher` — open
  (or pretend to open) a GitHub Issue with the markdown body.
- :class:`TelemetrySource` — narrow contract that backs the tools; concrete
  implementations live alongside.
"""

from .drafter import PostmortemDrafter, PostmortemDraft
from .template import TemplateDraftStrategy
from .claude_strategy import ClaudeAgentDraftStrategy
from .corpus import IncidentRecord, ROOT_CAUSES, load_corpus, generate_corpus
from .diagnosis import (
    Diagnoser,
    DiagnosisResult,
    HeuristicDiagnoser,
    Hypothesis,
    RetrievalAugmentedDiagnoser,
)
from .github_issue import (
    DryRunIssuePublisher,
    IssuePublisherResult,
    PostmortemIssuePublisher,
)
from .telemetry_source import (
    CannedTelemetrySource,
    RedisTelemetrySource,
    TelemetrySource,
)

__all__ = [
    "PostmortemDrafter",
    "PostmortemDraft",
    "TemplateDraftStrategy",
    "ClaudeAgentDraftStrategy",
    "PostmortemIssuePublisher",
    "DryRunIssuePublisher",
    "IssuePublisherResult",
    "TelemetrySource",
    "CannedTelemetrySource",
    "RedisTelemetrySource",
    # M13 — ranked root-cause diagnosis + eval + corpus
    "Diagnoser",
    "DiagnosisResult",
    "Hypothesis",
    "HeuristicDiagnoser",
    "RetrievalAugmentedDiagnoser",
    "IncidentRecord",
    "ROOT_CAUSES",
    "load_corpus",
    "generate_corpus",
]


def __getattr__(name):  # PEP 562 — lazy so `python -m ...eval_diagnosis` is clean
    if name in ("EvalReport", "evaluate"):
        from . import eval_diagnosis
        return getattr(eval_diagnosis, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
