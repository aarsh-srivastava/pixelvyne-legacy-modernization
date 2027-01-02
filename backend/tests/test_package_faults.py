"""No routine of a package passes with a fault anywhere in the package (see package_faults.py)."""

from __future__ import annotations

import pytest

from app.contracts import SourceFile
from app.orchestration.pipeline import analyse
from tests.package_faults import FAULTS, PACKAGE_FAULTS, PLACES, UPLOADS, mutated, with_fault, with_package_fault


def going_on(files: dict[str, str], upload: str) -> list[str]:
    """The routines of the package that go on to conversion; none when the upload is refused."""
    try:
        report = analyse([SourceFile.of(name, text) for name, text in files.items()]).readiness
    except ValueError:
        return []
    return [i for i in report.can_proceed if f".{UPLOADS[upload][2]}." in i]


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("upload", UPLOADS)
def test_the_harness_itself_stops_nothing(upload, place):
    assert going_on(UPLOADS[upload][0], upload) == going_on(with_fault(upload, None, place), upload) != []


@pytest.mark.parametrize("fault", FAULTS)
def test_a_fault_in_code_that_never_runs_stops_every_routine(fault):
    turn = list(FAULTS).index(fault)
    for k, upload in enumerate(UPLOADS):              # two of the four places in each package, in turn
        for place in (PLACES[(turn + k) % 4], PLACES[(turn + k + 2) % 4]):
            assert going_on(with_fault(upload, fault, place), upload) == [], (upload, place)


@pytest.mark.parametrize("fault", PACKAGE_FAULTS)
@pytest.mark.parametrize("upload", UPLOADS)
def test_a_fault_of_the_package_itself_stops_every_routine(upload, fault):
    assert going_on(with_package_fault(upload, fault), upload) == []


#: Changes after which the package still goes on. Each result was compared with the original and is valid Oracle by its
#: documented rules; none was compiled on Oracle.
STILL_VALID = {
    ("payroll", 21): 'delete SUM (line 24)',
    ("payroll", 23): 'delete SUM (line 24)',
    ("payroll", 67): 'swap NUMBER and NUMBER, line 10 (line 10)',
    ("payroll", 74): 'swap ) and ), line 19 (line 19)',
    ("shop", 47): 'repeat sale (line 39)',
    ("shop", 49): 'swap ( and (, line 44 (line 24)',
    ("shop", 93): 'swap ; and ;, line 47 (line 22)',
}


@pytest.mark.parametrize("upload", UPLOADS)
def test_a_random_change_goes_on_only_where_the_result_is_known_to_be_valid(upload):
    found = {}
    for seed in range(120):
        files, what = mutated(upload, seed)
        if going_on(files, upload):
            found[(upload, seed)] = what
    assert found == {key: what for key, what in STILL_VALID.items() if key[0] == upload}
