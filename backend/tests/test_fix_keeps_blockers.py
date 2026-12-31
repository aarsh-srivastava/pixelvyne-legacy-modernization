"""Merged #64 + #79: what a human fix breaks stays a blocker, also when an unread statement asks for a sign-off."""

from __future__ import annotations

import pytest

from tests.test_failed_trigger_and_cycles import CALLS, RECALC, TRG, fixed
from tests.test_sign_off_keeps_blockers import UNREAD


@pytest.mark.parametrize("statement", UNREAD.values(), ids=UNREAD)
@pytest.mark.parametrize("code, cause, broken", [
    (CALLS, "function:legacy.b", "function:legacy.a"), (RECALC, TRG, "procedure:legacy.recalc")], ids=["calls", "trigger"])
def test_what_a_fix_breaks_still_needs_a_person(code, cause, broken, statement):
    before = {o: r.after for o, r in fixed(code, {cause}, cause, breaks={broken})[2].items()}
    after = {o: r.after for o, r in fixed(code + statement.replace("TABLE t ", "TABLE lone "), {cause}, cause, breaks={broken})[2].items()}
    assert before[broken] not in ("passed", "passed_needs_review")
    assert after[broken] == before[broken] and set(after) == set(before)
    for object_id, status in after.items():
        assert status == before[object_id] or (before[object_id], status) == ("passed", "passed_needs_review"), object_id
