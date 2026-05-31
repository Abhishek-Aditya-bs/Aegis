"""Adapter that plugs the counterfactual verifier into the config proposer.

The proposer defines a tiny ``Verifier`` protocol
(``verify(anomaly, config_before, config_after) -> report | None``) and stays
agnostic of how verification happens. :class:`SandboxVerifier` is the concrete
implementation: it holds a :class:`~aegis_agents.verify.runners.SandboxRunner`
and the chaos ``trace``, and calls :func:`verify_proposal` for each proposal.

Wiring it in is one line at the call site::

    from aegis_agents.verify import RecordedSandboxRunner
    from aegis_agents.verify.proposer_hook import SandboxVerifier

    verifier = SandboxVerifier(runner=runner, trace=trace)
    proposer = DryRunProposer(config_path=..., current_yaml=..., verifier=verifier)

When no verifier is passed the proposer behaves exactly as before.
"""
from __future__ import annotations

from typing import Any

from ..common.anomaly import Anomaly
from .runners import SandboxRunner
from .verifier import VerificationReport, verify_proposal


class SandboxVerifier:
    """Proposer ``Verifier`` backed by a sandbox runner + a chaos trace."""

    def __init__(self, *, runner: SandboxRunner, trace: Any = None,
                 margin: float | None = None):
        self._runner = runner
        self._trace = trace
        self._margin = margin

    def verify(self, anomaly: Anomaly, config_before: dict[str, Any],
               config_after: dict[str, Any]) -> VerificationReport | None:
        kwargs: dict[str, Any] = {"runner": self._runner}
        if self._margin is not None:
            kwargs["margin"] = self._margin
        return verify_proposal(
            anomaly,
            config_before,
            config_after,
            self._trace,
            **kwargs,
        )
