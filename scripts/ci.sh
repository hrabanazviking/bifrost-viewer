#!/usr/bin/env bash
# Local CI for Bifröst (ingest-viewer): byte-compile + canonical test suite.
# One command:  bash scripts/ci.sh
# The canonical suite is tests/ (pyproject testpaths). Suites outside it
# (ingest/tests/, clients/tests/) need undeclared optional packages and are
# NOT part of this gate — see docs/expansion/S020_CLOSING.md.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
"$PY" -m compileall -q scripts tests sdk viewer.py graph_builder.py
"$PY" -m pytest tests/ -q
# Opt-in golden-set regression gate (H3): needs DB + Ollama, so it is NOT
# part of the default battery above. Enable with:  CI_GOLDEN_GATE=1 bash scripts/ci.sh
if [ "${CI_GOLDEN_GATE:-0}" = "1" ]; then
  "$PY" scripts/hardening/check_regression.py
fi
