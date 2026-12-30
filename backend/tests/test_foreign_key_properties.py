"""D3 PR E: a foreign key of the prepared target must work as Oracle's does, and two keys on one column get two names.

* FK-9: only the columns, the table and ON DELETE were compared. A key of the target that checks no old rows (NOT VALID),
  waits for the end of the transaction (DEFERRABLE), changes rows by ON UPDATE or is not enforced passed.
* Oracle's DEFERRABLE and NOVALIDATE on a foreign key mean the same in PostgreSQL, so such a table no longer needs a person.
* FK-10: ``plan_schema`` named a key after its table and columns, so two keys on one column got one name.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.contracts import CONTRACT_VERSION, ForeignKeyDef, MigrationRun, ObjectStatus, RunStatus
from app.migration.prepared_target import oracle_tables_by_schema
from app.parsers.oracle_parser import parse_sources
from app.reporting.run_report import render_run_report
from tests.test_contract_v07 import sample
from tests.test_foreign_key_isolation import CNT_EMP, CNT_LONE, DEPT, EMP, LONE, blocked, offline, on_postgres, passed
from tests.test_lost_constraints import PLAIN, target, with_item
from tests.test_target_column_checks import planned

KEY = "FOREIGN KEY (d) REFERENCES hr.dept (id)"
FK = "FOREIGN KEY (d) REFERENCES hr_target.dept (id)"

#: {what: (Oracle's words after the key, PostgreSQL's)} that are the same rule
SAME = {
    "plain": ("", ""),
    "not-deferrable": ("NOT DEFERRABLE INITIALLY IMMEDIATE ENABLE VALIDATE", "NOT DEFERRABLE"),
    "deferrable": ("DEFERRABLE", "DEFERRABLE"),
    "deferrable-immediate": ("INITIALLY IMMEDIATE DEFERRABLE ENABLE", "DEFERRABLE INITIALLY IMMEDIATE"),
    "deferred": ("ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED RELY", "ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED"),
    "deferred-first": ("INITIALLY DEFERRED DEFERRABLE", "DEFERRABLE INITIALLY DEFERRED"),
    "novalidate": ("ENABLE NOVALIDATE", "NOT VALID"),
    "novalidate-deferrable": ("DEFERRABLE NOVALIDATE", "DEFERRABLE NOT VALID"),
}


def alter(key: str) -> str:
    return f"ALTER TABLE public.emp ADD CONSTRAINT k {key};"


@pytest.mark.parametrize("oracle, postgres", list(SAME.values()), ids=list(SAME))
def test_db_a_key_that_works_alike_passes_and_its_definition_says_how(oracle, postgres):
    result = on_postgres(DEPT + LONE + with_item(f"{KEY} {oracle}"), target(after=alter(f"{FK} {postgres}")))
    assert result.status is RunStatus.COMPLETED, (result.problems, result.outcome(EMP).reason)
    passed(result, EMP, CNT_EMP, CNT_LONE)
    [key] = result.schema_result.outcome(EMP).definition.foreign_keys
    deferrable = "DEFERRABLE" in postgres.replace("NOT DEFERRABLE", "")
    assert (key.on_update, key.deferrable, key.initially_deferred, key.validated) == (
        "no_action", deferrable, "INITIALLY DEFERRED" in postgres, "NOT VALID" not in postgres)


@pytest.mark.parametrize("oracle, postgres, reason", [
    ("", "NOT VALID", "NOT VALID"),
    ("", "DEFERRABLE", "DEFERRABLE"),
    ("", "DEFERRABLE INITIALLY DEFERRED", "INITIALLY DEFERRED"),
    ("", "ON UPDATE CASCADE", "ON UPDATE CASCADE"),
    ("", "ON UPDATE RESTRICT", "ON UPDATE RESTRICT"),
    ("", "ON UPDATE SET NULL", "ON UPDATE SET NULL"),
    ("", "MATCH FULL", "MATCH FULL"),
    ("ON DELETE SET NULL", "ON DELETE SET NULL (d)", "ON DELETE SET NULL (d)"),
    ("DEFERRABLE", "", "DEFERRABLE"),
    ("DEFERRABLE", "DEFERRABLE INITIALLY DEFERRED", "INITIALLY DEFERRED"),
    ("DEFERRABLE INITIALLY DEFERRED", "DEFERRABLE", "INITIALLY DEFERRED"),
    ("ENABLE NOVALIDATE", "", "NOT VALID"),
])
def test_db_a_key_that_works_in_another_way_is_a_difference(oracle, postgres, reason):
    result = on_postgres(DEPT + LONE + with_item(f"{KEY} {oracle}"), target(after=alter(f"{FK} {postgres}")))
    assert result.status is RunStatus.NOT_RUN and result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    assert "foreign key (d)" in result.outcome(EMP).reason and reason in result.outcome(EMP).reason


@pytest.mark.parametrize("table", ["public.emp", "hr_target.dept"])
def test_db_a_key_whose_checks_are_switched_off_is_a_difference(table):
    off = alter(FK) + f" ALTER TABLE {table} DISABLE TRIGGER ALL;"
    result = on_postgres(DEPT + LONE + with_item(KEY), target(after=off))
    assert result.status is RunStatus.NOT_RUN and "switched off" in result.outcome(EMP).reason


@pytest.mark.parametrize("item, name", [("PRIMARY KEY (id)", "emp_pkey"), ("UNIQUE (d)", "emp_d_key")])
def test_db_a_deferrable_primary_or_unique_key_of_the_target_is_a_difference(item, name):
    """Oracle's checks each statement, and ON CONFLICT and foreign keys cannot use a deferrable one."""
    result = on_postgres(DEPT + LONE + with_item(item), target(f"{item} DEFERRABLE"))
    assert result.status is RunStatus.NOT_RUN and f"{name} is DEFERRABLE" in result.outcome(EMP).reason


@pytest.mark.parametrize("words", ["ENABLE CONSTRAINT k", "ENABLE VALIDATE CONSTRAINT k", "RENAME CONSTRAINT k TO j ENABLE CONSTRAINT j"])
@pytest.mark.parametrize("state", ["", "NOT VALID"])
def test_db_a_key_that_is_validated_later_needs_a_person_whatever_the_target_holds(words, state):
    ddl = PLAIN + f"ALTER TABLE emp ADD CONSTRAINT k {KEY} NOVALIDATE;\nALTER TABLE emp {words};\n"
    result = on_postgres(DEPT + LONE + ddl, target(after=alter(f"{FK} {state}")))
    assert result.status is RunStatus.COMPLETED and result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    assert "ENABLE CONSTRAINT" in result.outcome(EMP).reason
    blocked(result, "cnt_emp")
    passed(result, CNT_LONE)


def test_a_key_validated_in_another_file_needs_a_person_and_a_key_beside_it_does_not():
    enable = "ALTER TABLE emp ENABLE CONSTRAINT k;\n"
    for key, needs in ((f"{KEY} NOVALIDATE", True), (KEY, False)):
        files = {"1.sql": enable, "2.sql": DEPT + with_item(f"CONSTRAINT k {key}")}
        for sources in (list(files.values()), [o.source_code for o in parse_sources(files) if o.object_id == EMP]):
            problems = oracle_tables_by_schema(sources)["legacy", "emp"].problems()
            assert any("ENABLE CONSTRAINT" in p for p in problems) is needs, (key, sources)


@pytest.mark.parametrize("states", ["NOT DEFERRABLE DEFERRABLE", "VALIDATE NOVALIDATE", "NOVALIDATE ENABLE VALIDATE",
                                    "DEFERRABLE INITIALLY DEFERRED INITIALLY IMMEDIATE", "DEFERRABLE NOT DEFERRABLE"])
def test_states_that_contradict_each_other_need_a_person(states):
    problems = oracle_tables_by_schema([with_item(f"{KEY} {states}")])["legacy", "emp"].problems()
    assert any("contradict" in p for p in problems)


@pytest.mark.parametrize("item, reason", [
    ("PRIMARY KEY (id) DEFERRABLE", "is DEFERRABLE"), ("UNIQUE (d) INITIALLY DEFERRED DEFERRABLE", "is DEFERRABLE"),
    ("CHECK (d > 0) DEFERRABLE", "is DEFERRABLE"), ("UNIQUE (d) ENABLE NOVALIDATE", "is NOVALIDATE"),
    ("CHECK (d > 0) NOVALIDATE", "is NOVALIDATE"), (f"{KEY} DISABLE", "is DISABLE"),
    (f"{KEY} DEFERRABLE DISABLE NOVALIDATE", "is DISABLE"),
    (f"{KEY} INITIALLY DEFERRED", "INITIALLY DEFERRED without DEFERRABLE"),
    (f"{KEY} NOT DEFERRABLE INITIALLY DEFERRED", "INITIALLY DEFERRED without DEFERRABLE"),
])
def test_what_has_no_equal_in_postgresql_still_needs_a_person(item, reason):
    result = offline(DEPT + LONE + with_item(item))
    assert result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN and reason in result.outcome(EMP).reason
    blocked(result, "cnt_emp")
    passed(result, CNT_LONE)


@pytest.mark.parametrize("ddl", [
    "CREATE TABLE emp (id NUMBER(4), d NUMBER(4) REFERENCES hr.dept (id) DEFERRABLE INITIALLY DEFERRED NOVALIDATE);\n",
    PLAIN + f"ALTER TABLE emp ADD CONSTRAINT k {KEY} DEFERRABLE INITIALLY DEFERRED ENABLE NOVALIDATE;\n",
])
def test_the_state_is_read_on_a_column_and_in_an_alter_table(ddl):
    table = oracle_tables_by_schema([ddl])["legacy", "emp"]
    [key] = table.foreign_keys
    assert (key.deferrable, key.initially_deferred, key.validated) == (True, True, False) and not table.problems()


# ------------------------------------------------------------------ the planned target

TWO = "CREATE TABLE other (id NUMBER(4) PRIMARY KEY);\n"


def test_two_keys_on_one_column_get_two_names():
    ddl = DEPT + TWO + with_item(f"{KEY}, FOREIGN KEY (d) REFERENCES other (id)")
    names = [k.name for k in next(t for t in planned(ddl).tables if t.object_id == EMP).foreign_keys]
    assert names == ["emp_d_fkey", "emp_d_fkey1"]


def test_names_that_are_cut_to_postgresqls_length_stay_different():
    a, b = "a" * 60, "a" * 59 + "b"
    ddl = TWO + f"CREATE TABLE emp ({a} NUMBER(4) REFERENCES other (id), {b} NUMBER(4) REFERENCES other (id));\n"
    names = [k.name for k in next(t for t in planned(ddl).tables if t.object_id == EMP).foreign_keys]
    assert len(set(names)) == 2 and all(len(n) <= 63 for n in names)


def test_db_the_planned_target_holds_each_key_as_declared_and_passes_its_own_check():
    """Two keys on one column, each with its own state: only the NOVALIDATE one stays NOT VALID."""
    ddl = DEPT + LONE + with_item(f"{KEY} NOVALIDATE, FOREIGN KEY (d) REFERENCES lone (id) DEFERRABLE INITIALLY DEFERRED")
    plan = planned(ddl)
    assert not plan.refused
    assert len([s for s in plan.statements if "VALIDATE CONSTRAINT" in s]) == 1
    result = on_postgres(ddl, " ".join(f"{s};" for s in plan.statements))
    assert result.status is RunStatus.COMPLETED, (result.problems, result.outcome(EMP).reason)
    passed(result, EMP, CNT_EMP)


# ------------------------------------------------------------------ the contract

def test_a_key_deferred_at_first_is_deferrable():
    with pytest.raises(ValidationError, match="initially_deferred"):
        ForeignKeyDef(columns=["a"], ref_table="table:legacy.t", ref_columns=["b"], initially_deferred=True, deferrable=False)


def test_a_run_of_0_8_is_still_read_and_claims_nothing_about_what_it_did_not_record():
    data = sample() | {"contract_version": "0.8"}
    tables = [o["definition"] for o in data["schema_result"]["objects"] if (o["definition"] or {}).get("foreign_keys")]
    for key in [k for t in tables for k in t["foreign_keys"]]:
        for name in ("on_update", "deferrable", "initially_deferred", "validated"):
            key.pop(name, None)
    run = MigrationRun.model_validate(data)
    keys = [k for o in run.schema_result.objects if hasattr(o.definition, "foreign_keys") for k in o.definition.foreign_keys]
    assert run.contract_version == "0.8" != CONTRACT_VERSION and keys
    assert {(k.on_update, k.deferrable, k.initially_deferred, k.validated) for k in keys} == {(None,) * 4}
    page = render_run_report(run)
    assert "Contract 0.8." in page and f"Contract {CONTRACT_VERSION}." not in page
