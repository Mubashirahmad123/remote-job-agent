"""Alias of ``remote_job_core.materials.cv_parser``, where this module now lives."""

import sys
from pathlib import Path

if __name__ == "__main__":  # python tools/cv_parser.py <cv>
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools._core_alias import alias

alias(__name__, "remote_job_core.materials.cv_parser")
