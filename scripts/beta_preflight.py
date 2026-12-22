#!/usr/bin/env python3
"""
Controlled-local-beta preflight. Read-only: opens no database, makes no network call, prints no secret.

    python3 scripts/beta_preflight.py                  # --mode beta (strict; exit 1 = refuse to start)
    python3 scripts/beta_preflight.py --mode dev       # same checks, softer severities

Typical use before starting the portal against an operational database:

    DATABASE_URL=sqlite:////abs/path/operational.db python3 scripts/beta_preflight.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.startup_check import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
