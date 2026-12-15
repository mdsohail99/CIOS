#!/usr/bin/env python3
"""Verify the hash-chained audit log (docs/observability/audit-log.md)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "apps", "api"))
from src.core.audit import verify_chain
from src.core.database import SessionLocal

db = SessionLocal()
ok, msg = verify_chain(db)
print(msg)
sys.exit(0 if ok else 1)
