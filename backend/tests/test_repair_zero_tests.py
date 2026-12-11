"""When the final version ran no test, the repair run's reason says so (audit of 10 Dec, L2).

A real upload has no golden tests, so its objects can reach finish_passed with zero tests.
The status was already right (status_for_repair: passed_needs_review), but the reason said
"All tests pass on attempt 1.", claiming evidence that does not exist. Runs with tests keep
their exact wording (the committed sample fixture depends on it).
"""

from app.contracts import ObjectStatus, ValidationStatus
from app.contracts.pipeline import status_for_repair
from app.orchestration.repair_loop import NO_TESTS_REASON, RepairOutcome
from tests.test_repair_loop import FAIL, PASS, FakeConverter, run, scripted_validator, validation

NO_TESTS = validation(ValidationStatus.PASSED)  # nothing failed because nothing ran


def test_zero_tests_say_no_test_ran_and_stay_passed_needs_review():
    result = run(FakeConverter(), scripted_validator(NO_TESTS))
    assert result.outcome == RepairOutcome.PASSED
    assert result.reason == ("No test ran for this object: v1 compiled and deployed, but nothing showed that it "
                             "behaves like the original. It needs sign-off.")
    assert "All tests pass" not in result.reason
    assert status_for_repair(result) is ObjectStatus.PASSED_NEEDS_REVIEW


def test_zero_tests_change_only_the_reason_when_the_converter_asked_for_sign_off():
    result = run(FakeConverter(needs_review=True), scripted_validator(NO_TESTS))
    assert result.outcome == RepairOutcome.PASSED_NEEDS_REVIEW   # unchanged (e.g. every Gemini attempt)
    assert result.reason == NO_TESTS_REASON.format(version=1)
    assert status_for_repair(result) is ObjectStatus.PASSED_NEEDS_REVIEW


def test_the_version_named_is_the_one_that_ran_no_test():
    result = run(FakeConverter(), scripted_validator(FAIL, NO_TESTS))
    assert result.reason == NO_TESTS_REASON.format(version=2)


def test_runs_with_tests_keep_their_exact_wording():
    assert run(FakeConverter(), scripted_validator(PASS)).reason == "All tests pass on attempt 1."
    assert run(FakeConverter(), scripted_validator(FAIL, PASS)).reason == "All tests pass on attempt 2."
    flagged = run(FakeConverter(needs_review=True), scripted_validator(PASS))
    assert flagged.reason == "All tests pass; the converter flagged this object for human sign-off."
    assert status_for_repair(run(FakeConverter(), scripted_validator(PASS))) is ObjectStatus.PASSED
