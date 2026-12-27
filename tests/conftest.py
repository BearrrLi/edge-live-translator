"""Shared pytest bootstrap: make project, server, desktop and tools importable."""
from __future__ import annotations
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / "server"), str(ROOT / "desktop")):
    if path not in sys.path:
        sys.path.insert(0, path)
