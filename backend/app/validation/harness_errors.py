"""Errors the harness reports for itself, the same way on both engines.

F2 (review of 24 Nov, decision 2 of 25 Nov): a fixture row or setup call that fails means the
case was never run. Before, that error landed in the same place as the object's own error, so
a fixture key that clashed on both engines (ORA-00001 and 23505) compared as "the same error"
and the case passed without running. Now it is a HARNESS error: the case is not judged.
"""

from __future__ import annotations

from app.contracts.models import ExecutionError


#: The harness's own steps around the object, as a runner names them: none of them is the object
#: running, so an error in any of them means the case cannot be judged (review of 25 Nov, v3: the
#: table snapshots before and after the object were still counted as the object's behaviour).
SETUP = "fixture or setup step"
SNAPSHOT_BEFORE = "table snapshot before the object ran"
SNAPSHOT_AFTER = "table snapshot after the object ran"
OBJECT = "object"


def setup_failed(error: ExecutionError, step: str = SETUP) -> ExecutionError:
    """The engine's error in a harness ``step``, re-coded HARNESS, its own code kept as evidence."""
    return ExecutionError(code="HARNESS",
                          message=f"{step} failed, the case was not judged: {error.code}: {error.message}",
                          context=error.context)
