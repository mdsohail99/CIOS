"""Job search tests: parsers, client gating, plugin SDK, ingestion upsert/dedupe."""
from __future__ import annotations

import os
import sys
from pathlib import Path

SEARCH_ROOT = Path(__file__).resolve().parents[1]
if str(SEARCH_ROOT) not in sys.path:
    sys.path.insert(0, str(SEARCH_ROOT))

# No Adzuna credentials in the test environment, ever.
for key in ("CIOS_SECRET_ADZUNA_APP_ID", "CIOS_SECRET_ADZUNA_API_KEY",
            "ADZUNA_APP_ID", "ADZUNA_APP_KEY"):
    os.environ.pop(key, None)

# Ephemeral test credentials: ingest tests import the API core settings,
# which refuses to start without an install token + JWT secret. Set them
# before any such import so the suite runs without external env setup.
os.environ.setdefault("CIOS_INSTALL_TOKEN", "test-install-token-01")
os.environ.setdefault("CIOS_JWT_SECRET", "test-jwt-secret-1234")
