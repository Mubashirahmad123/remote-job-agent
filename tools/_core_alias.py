"""Keep a moved module's old name working.

The old name becomes the same module object as the new one, so module state and
test patches are shared rather than duplicated.
"""

import runpy
import sys
from importlib import import_module


def alias(name: str, target: str) -> None:
    if name == "__main__":  # python -m tools.<module>
        runpy.run_module(target, run_name="__main__")
    else:
        sys.modules[name] = import_module(target)
