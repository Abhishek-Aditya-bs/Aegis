#!/usr/bin/env python3
"""Thin top-level runner for ConsensusOps-Bench.

Delegates to :mod:`aegis_agents.benchmark` so the benchmark can be invoked from
the repo root without remembering the module path::

    python benchmark/run.py
    python benchmark/run.py --json
    python benchmark/run.py --k 5 --corpus-dir agents/incidents

This is a convenience shim only — the real harness lives in
``agents/src/aegis_agents/benchmark/``. It puts ``agents/src`` on ``sys.path``
so it works even from a plain ``python`` (no editable install required);
prefer the venv for the asserted baseline:

    cd agents && .venv/bin/python -m aegis_agents.benchmark
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_AGENTS_SRC = _REPO_ROOT / "agents" / "src"
if _AGENTS_SRC.is_dir() and str(_AGENTS_SRC) not in sys.path:
    sys.path.insert(0, str(_AGENTS_SRC))

from aegis_agents.benchmark.runner import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
