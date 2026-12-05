"""Monthly scripts import source roots from here."""

from __future__ import annotations

import sys
from pathlib import Path

_PIPELINE = Path(__file__).resolve().parents[2] / "pipeline"
if str(_PIPELINE) not in sys.path:
    sys.path.insert(0, str(_PIPELINE))

from source_roots import inbox_dir, macro_raw_dir, rent_dir  # noqa: E402

__all__ = ["inbox_dir", "macro_raw_dir", "rent_dir"]
