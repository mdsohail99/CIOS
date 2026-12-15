"""Eval-suite path setup (mirrors apps/api/tests/unit/conftest.py).

Evals are pure-function checks over the tailoring/matching services —
no database, no live LLM calls, no network. They run under the same
``pytest apps/api/tests`` invocation as the unit suite.
"""
from __future__ import annotations

import os
import sys

# Same test credentials as the unit suite: importing a plugin package
# (e.g. the tailoring service) now pulls in the plugin router, which
# loads core settings at import time. The env vars must be set BEFORE
# any src import, or the settings object loads with the wrong install
# token and every install-token authed request in the same process
# fails with 401.
os.environ.setdefault("CIOS_INSTALL_TOKEN", "test-install-token-01")
os.environ.setdefault("CIOS_JWT_SECRET", "test-jwt-secret-1234")
os.environ.setdefault("CIOS_VAULT_BACKEND", "env")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))
