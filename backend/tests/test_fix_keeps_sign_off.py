"""Merged #64 + #79: an object whose pass was withdrawn in a cycle is tested again after the fix and must keep its sign-off."""
import pytest
from app.contracts.statuses import ObjectStatus
from tests.test_failed_trigger_and_cycles import CALLS, RECALC, TRG, fixed

@pytest.mark.parametrize("code, cause, other", [
    (CALLS + "ALTER FUNCTION a COMPILE PLSQL_CCFLAGS = 'x:1';\n", "function:legacy.b", "function:legacy.a"),
    (RECALC + "ALTER TABLE lone DROP COLUMN x;\n", TRG, "procedure:legacy.recalc"),
    (CALLS + "EXEC anything\n", "function:legacy.b", "function:legacy.a")], ids=["calls", "trigger", "exec"])
def test_a_withdrawn_pass_keeps_its_sign_off(code, cause, other):
    result, check, retested = fixed(code, {cause}, cause)
    assert result.outcome(other).status is ObjectStatus.NEEDS_HUMAN
    assert retested[other].after == "passed_needs_review"
