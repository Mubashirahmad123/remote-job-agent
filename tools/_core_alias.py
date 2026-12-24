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
        module = import_module(target)
        # A thread already waiting on this import is handed the original module
        # object, not the replacement below, so that one must resolve names too.
        sys.modules[name].__getattr__ = lambda attribute: getattr(module, attribute)
        sys.modules[name] = module
