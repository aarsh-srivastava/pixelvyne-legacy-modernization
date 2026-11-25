"""Describe an exception without its message (review of 25 Nov).

A database driver's message can carry a host, a user or a whole connection string, and the
engine's exceptions can carry test inputs. Logs and console output get the exception's type and
where it was raised (file, line, function), never ``str(exc)``, its arguments or the code line
(a line of code can hold a literal, a hard-coded connection string included).
"""

from __future__ import annotations

import traceback


def describe(exc: BaseException) -> str:
    """``RuntimeError`` and its traceback's frames (file:line in function), nothing else."""
    frames = traceback.extract_tb(exc.__traceback__)
    where = "".join(f"\n  {f.filename}:{f.lineno} in {f.name}" for f in frames)
    return f"{type(exc).__name__}{where}"
