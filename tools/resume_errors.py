"""Errors raised by tools/resume_generator.py.

Kept apart from the generator, which pulls in LLM and PDF libraries, so the API
can catch these at import time without breaking its lazy-import rule.
"""


class InsufficientCVDataError(ValueError):
    """The CV yields no real experience and no real skills to write from.

    The message is written for the operator and carries no paths or internals,
    so callers may show it as it is.
    """
