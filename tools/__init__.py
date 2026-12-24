"""Shared tools. Importing this package makes ``remote_job_core`` importable."""

import sys
from pathlib import Path

_CORE_SRC = str(Path(__file__).resolve().parents[1] / "packages" / "core" / "src")
if _CORE_SRC not in sys.path:
    sys.path.append(_CORE_SRC)
