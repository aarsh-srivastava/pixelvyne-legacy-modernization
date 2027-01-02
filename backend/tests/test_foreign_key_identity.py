"""D3 PR C: a foreign key is checked against exactly the table it names, or not at all.

FK-4  "Hr".dept and hr."Dept" are not hr.dept to Oracle, and "Hr"."DEPT" is not a table of schema HR;
FK-5  a target key into a PostgreSQL schema that is called like the Oracle schema (hr, next to hr_target), or
      to a table whose name differs in case only, is a different key;
rule  (approved 28 Dec) in a table of another schema, REFERENCES dept without a schema may mean that schema's
      dept or the upload schema's: the table needs a person, both are named, and what deletes from either or
      changes its key is blocked. Everything else goes on.

Oracle's answers are stood in. Database tests need PV_TEST_ADMIN_URL.
"""

from __future__ import annotations

import pytest

from app.contracts import ObjectStatus, Route, RunStatus, SourceFile
from app.orchestration.pipeline import analyse
from app.schema.active import schema_map_in_use
from app.schema.ddl import plan_schema
from tests.test_foreign_key_isolation import (
    CNT_EMP,
    CNT_LONE,
    CODE,
    DEPT,
    EMP,
    HR_DEPT,
    LONE,
    MAP,
    PG_DEPT,
    PG_LONE,
    blocked,
    count,
    details,
    emp,
    offline,
    on_postgres,
    passed,
    routine,
)

HR_EMP, UP_DEPT = "table:hr.emp", "table:legacy.dept"
OWN = "CREATE TABLE dept (id NUMBER(4) PRIMARY KEY, n NUMBER(4));\n"
HRS = "CREATE TABLE hr.dept (id NUMBER(4) PRIMARY KEY, n NUMBER(4));\n"


def hr_emp(key: str = "REFERENCES dept (id)") -> str:
    return f"CREATE TABLE hr.emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4) {key});\n"


def planned(ddl: str):
    with schema_map_in_use(MAP):
        tables = [o.object_id for o in analyse([SourceFile.of("1.sql", ddl)]).objects if o.object_id.startswith("table:")]
        return plan_schema([ddl], expected_tables=tables, expected_sequences=[])


# ================================================================== FK-4: a quoted, case-sensitive name

@pytest.mark.parametrize("space, written", [(" ", '"Hr".dept'), (" ", 'hr."Dept"'), (" ", '"Hr"."Dept"'),
                                            ("", '"Hr".dept'), ("", '"Hr"."Dept"')])
def test_a_key_to_a_quoted_name_is_never_the_folded_table(space, written):
    ddl = DEPT + LONE + f"CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4) REFERENCES{space}{written} (id));\n"
    result = offline(ddl)
    outcome = result.outcome(EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and written in outcome.reason, outcome
    blocked(result, "cnt_emp")
    passed(result, HR_DEPT, "table:legacy.lone", CNT_LONE)
    assert written in planned(ddl).refused[EMP]


def test_a_key_to_the_unquoted_name_is_not_the_quoted_table():
    ddl = 'CREATE TABLE hr."Dept" (id NUMBER(4) PRIMARY KEY);\n' + LONE + emp("hr.dept (id)")
    outcome = offline(ddl).outcome(EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and '"Dept"' in outcome.reason


@pytest.mark.parametrize("written", ['"HR"."DEPT"', 'hr."DEPT"', '"HR".dept', "HR . Dept"])
def test_other_spellings_of_the_same_name_are_the_same_table(written):
    result = offline(DEPT + LONE + emp(f"{written} (id)"))
    passed(result, EMP, CNT_EMP, HR_DEPT)


def test_each_of_two_keys_goes_to_its_own_table():
    """The key to "Hr".dept hid the one to hr.dept, so nothing knew that deleting there reaches emp."""
    ddl = DEPT + LONE + ('CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4) REFERENCES "Hr".dept (id), '
                         "e NUMBER(4) REFERENCES hr.dept (id) ON DELETE CASCADE);\n")
    result = offline(ddl, CODE + routine("del", "DELETE FROM hr.dept WHERE id = 1;"))
    blocked(result, "del", "cnt_emp")
    passed(result, HR_DEPT, CNT_LONE)


@pytest.mark.parametrize("name", ['"Hr"."DEPT"', '"Hr".dept'])
def test_a_table_of_a_quoted_schema_is_not_one_of_the_mapped_schema(name):
    ddl = f"CREATE TABLE {name} (id NUMBER(4) PRIMARY KEY);\n" + LONE + emp(f"{name} (id)")
    result = offline(ddl)
    outcome = result.outcome(HR_DEPT)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and '"Hr"' in outcome.reason, outcome
    assert result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    assert HR_DEPT in planned(ddl).refused and EMP in planned(ddl).refused
    passed(result, "table:legacy.lone", CNT_LONE)


def test_a_sequence_of_a_quoted_schema_is_not_one_of_the_mapped_schema():
    result = offline('CREATE SEQUENCE "Hr"."S" START WITH 1;\n' + LONE, count("cnt_lone", "lone"))
    assert result.outcome("sequence:hr.s").status is ObjectStatus.NEEDS_HUMAN
    passed(result, CNT_LONE)


# ================================================================== no schema written, in another schema's table

@pytest.mark.parametrize("ddl, there", [
    (HRS + OWN, (HR_DEPT, UP_DEPT)), (HRS, (HR_DEPT,)), (OWN, (UP_DEPT,)), ("", ()),
], ids=["both", "own-schema-only", "upload-schema-only", "neither"])
@pytest.mark.parametrize("key", ["REFERENCES dept (id)", "REFERENCES dept", 'REFERENCES"DEPT" (id)', "REFERENCES/*c*/dept (id)",
                                 ", CONSTRAINT k FOREIGN KEY (d) REFERENCES dept (id)", ", FOREIGN KEY (d) REFERENCES dept (id)"])
def test_the_table_needs_a_person_and_both_tables_are_named(ddl, there, key):
    ddl = ddl + LONE + hr_emp(key)
    result = offline(ddl, count("cnt_emp", "hr.emp") + count("cnt_lone", "lone"))
    outcome = result.outcome(HR_EMP)
    assert result.status is RunStatus.COMPLETED and outcome.status is ObjectStatus.NEEDS_HUMAN, outcome
    texts = [outcome.reason, details(result, HR_EMP)]
    if not key.startswith(", FOREIGN"):                 # the plan does not read an unnamed table-level key yet (FK-1)
        texts.append(planned(ddl).refused[HR_EMP])
    for text in texts:
        assert "hr.dept" in text and "legacy.dept" in text, text
    blocked(result, "cnt_emp")
    passed(result, CNT_LONE, "table:legacy.lone", *there)
    assert HR_EMP in {t.object_id for t in result.tickets}


USES = "".join(
    routine(f"{name}_{where}", statement.format(table)) for where, table in (("own", "hr.dept"), ("up", "dept"))
    for name, statement in {
        "del": "DELETE FROM {} WHERE id = 1;", "key": "UPDATE {} SET id = 2 WHERE id = 1;",
        "other": "UPDATE {} SET n = 2 WHERE id = 1;", "ins": "INSERT INTO {} (id) VALUES (1);"}.items())


@pytest.mark.parametrize("key", ["REFERENCES dept (id)", "REFERENCES dept", 'REFERENCES"DEPT" (id)'])
def test_what_the_key_could_refuse_is_blocked_in_both_tables_and_nothing_else(key):
    result = offline(HRS + OWN + hr_emp(key), USES + count("reads", "dept"))
    blocked(result, "del_own", "del_up", "key_own", "key_up")
    passed(result, HR_DEPT, UP_DEPT, *(f"function:legacy.{n}" for n in ("other_own", "other_up", "ins_own", "ins_up", "reads")))


def test_a_cascade_may_go_on_from_either_table():
    sub = "CREATE TABLE sub (id NUMBER(4) PRIMARY KEY, e NUMBER(4) REFERENCES hr.emp (id) ON DELETE CASCADE);\n"
    result = offline(HRS + OWN + hr_emp("REFERENCES dept (id) ON DELETE CASCADE") + sub, USES)
    assert result.outcome("table:legacy.sub").status is ObjectStatus.NEEDS_HUMAN
    blocked(result, "del_own", "del_up")


def test_a_key_to_its_own_name_is_not_told_either():
    result = offline(LONE + hr_emp("REFERENCES emp (id)"), count("cnt_lone", "lone"))
    outcome = result.outcome(HR_EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and "legacy.emp" in outcome.reason
    passed(result, CNT_LONE)


@pytest.mark.parametrize("ddl, ids", [
    (HRS + OWN + hr_emp("REFERENCES hr.dept (id)"), (HR_EMP, HR_DEPT, UP_DEPT)),
    (HRS + OWN + hr_emp("REFERENCES legacy.dept (id)"), (HR_EMP, HR_DEPT, UP_DEPT)),
    (HRS + OWN + emp("dept (id)"), (EMP, HR_DEPT, UP_DEPT)),
    (OWN + emp("dept (id)").replace("TABLE emp", "TABLE legacy.emp"), (EMP, UP_DEPT)),
    # a column whose name starts like the keyword is no key
    ("CREATE TABLE hr.emp (id NUMBER(4) PRIMARY KEY, references_id NUMBER(4), \"REFERENCES_X\" NUMBER(4), "
     "CONSTRAINT references_u UNIQUE (references_id));\n", (HR_EMP,)),
], ids=["own-schema", "upload-schema", "table-of-the-upload-schema", "the-same-qualified", "column-names"])
def test_a_key_that_can_be_told_is_untouched(ddl, ids):
    passed(offline(ddl, ""), *ids)


# ================================================================== FK-5, on PostgreSQL

KEY = "CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4) REFERENCES {});\n"
PG_KEY = "CREATE TABLE public.emp (id numeric(4) PRIMARY KEY, d numeric(4) REFERENCES {}); "


@pytest.mark.parametrize("place", ["hr.dept", 'hr."Dept"', 'hr_target."Dept"', 'hr."my dept"', "hr_target.dept2"])
def test_a_target_key_into_another_table_is_a_difference(place):
    """hr.dept passed as Oracle's hr.dept; the names with capitals or spaces crashed the run."""
    result = on_postgres(DEPT + LONE + KEY.format("hr.dept (id)"), PG_LONE + PG_DEPT + "CREATE SCHEMA hr; "
                         + f"CREATE TABLE {place} (id numeric(4) PRIMARY KEY); " + PG_KEY.format(place))
    assert result.status is RunStatus.NOT_RUN
    outcome = result.outcome(EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN
    assert place.replace('"', "") in outcome.reason and "hr_target.dept" in outcome.reason, outcome.reason


def test_a_target_key_into_a_schema_called_like_the_upload_schema_is_a_difference():
    result = on_postgres(OWN + LONE + KEY.format("dept (id)"), PG_LONE + "CREATE SCHEMA legacy; "
                         "CREATE TABLE public.dept (id numeric(4) PRIMARY KEY, n numeric(4)); "
                         "CREATE TABLE legacy.dept (id numeric(4) PRIMARY KEY); " + PG_KEY.format("legacy.dept"))
    assert result.status is RunStatus.NOT_RUN and "legacy.dept" in result.outcome(EMP).reason


def test_the_right_key_beside_a_table_with_the_wrong_one_passes():
    result = on_postgres(DEPT + LONE + KEY.format("hr.dept (id)"), PG_LONE + PG_DEPT + "CREATE SCHEMA hr; "
                         "CREATE TABLE hr.dept (id numeric(4) PRIMARY KEY); " + PG_KEY.format("hr_target.dept"))
    assert result.status is RunStatus.COMPLETED
    passed(result, EMP, HR_DEPT, CNT_EMP)


def test_on_postgres_only_the_unclear_key_stops_its_table():
    """The target may hold either key or none: the table is not looked at, and the run goes on."""
    for target in ("", "CREATE TABLE hr_target.emp (id numeric(4) PRIMARY KEY, d numeric(4) REFERENCES public.dept); "):
        result = on_postgres(HRS + OWN + LONE + hr_emp(), PG_LONE
                             + "CREATE TABLE hr_target.dept (id numeric(4) PRIMARY KEY, n numeric(4)); "
                             "CREATE TABLE public.dept (id numeric(4) PRIMARY KEY, n numeric(4)); " + target,
                             count("cnt_emp", "hr.emp") + count("cnt_lone", "lone") + USES)
        assert result.status is RunStatus.COMPLETED and result.problems == []
        assert result.outcome(HR_EMP).status is ObjectStatus.NEEDS_HUMAN
        blocked(result, "cnt_emp", "del_own", "del_up", "key_own", "key_up")
        passed(result, HR_DEPT, UP_DEPT, CNT_LONE)


# ================================================================== review of df5130e (29 Dec)

TWO_KEYS = "CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4), e NUMBER(4), {}, {});\n"
TO_DEPT = "FOREIGN KEY (e) REFERENCES hr.dept (id)"


@pytest.mark.parametrize("written", ['"Hr".dept', '"HR"."Dept"', '"Hr"."Dept"', 'hr."Dept"'])
@pytest.mark.parametrize("gap", ["", " ", "/*c*/"])
@pytest.mark.parametrize("order", [1, -1])
def test_a_key_to_the_folded_table_does_not_vouch_for_the_quoted_one(written, gap, order):
    """Without a space the parser links nothing for "Hr".dept, and the other key's hr.dept was taken for it."""
    ddl = DEPT + LONE + TWO_KEYS.format(*[f"FOREIGN KEY (d) REFERENCES{gap}{written} (id)", TO_DEPT][::order])
    result = offline(ddl, CODE + routine("del", "DELETE FROM hr.dept WHERE id = 1;"))
    outcome = result.outcome(EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and written in outcome.reason, outcome
    assert written in details(result, EMP)
    blocked(result, "del", "cnt_emp")
    passed(result, HR_DEPT, CNT_LONE)


def test_the_other_key_does_not_vouch_on_postgres_either():
    ddl = DEPT + LONE + TWO_KEYS.format('FOREIGN KEY (d) REFERENCES"Hr".dept (id)', TO_DEPT)
    result = on_postgres(ddl, PG_LONE + PG_DEPT + "CREATE TABLE public.emp (id numeric(4) PRIMARY KEY, d numeric(4), "
                         "e numeric(4) REFERENCES hr_target.dept); ")
    assert result.status is RunStatus.COMPLETED and result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    passed(result, HR_DEPT, CNT_LONE)


@pytest.mark.parametrize("written", ['"MY DEPT"', 'hr."MY DEPT"', '"my dept"', 'hr."my dept"', '"MY-DEPT"', '"HR X".mydept',
                                     '"HR"."MYDEPT "', 'hr."MY.DEPT"',
                                     '"LEGACY ".mydept'])
@pytest.mark.parametrize("key", ["d NUMBER(4) REFERENCES{} (id)", "d NUMBER(4), FOREIGN KEY (d) REFERENCES{} (id)",
                                 "d NUMBER(4), CONSTRAINT k FOREIGN KEY (d) REFERENCES{} (id)"])
@pytest.mark.parametrize("gap", [" ", ""])
def test_a_key_to_a_name_no_id_can_hold_is_not_a_key_to_a_similar_one(written, key, gap):
    """ "MY DEPT" was read as MYDEPT, and "MY-DEPT" ended the whole analysis."""
    gap = gap or ("" if written[0] == '"' else "/*c*/")
    tables = "".join(f"CREATE TABLE {n} (id NUMBER(4) PRIMARY KEY);\n" for n in
                     ("mydept", "my_dept", "hr.mydept", "hr.my_dept"))
    ddl = tables + LONE + f"CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, {key.format(gap + written)});\n"
    result = offline(ddl)
    outcome = result.outcome(EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and written in outcome.reason, outcome
    assert outcome.reason.count("references") <= 1, outcome.reason
    assert written in details(result, EMP)
    user = result.outcome(CNT_EMP)                     # it reaches the name, so a person decides on it too
    assert user.status is ObjectStatus.NEEDS_HUMAN and user.route is Route.REVIEW, user
    passed(result, CNT_LONE, "table:legacy.mydept", "table:legacy.my_dept", "table:hr.mydept", "table:hr.my_dept")
    if not key.startswith("d NUMBER(4), FOREIGN"):     # the plan does not read an unnamed table-level key yet (FK-1)
        assert written in planned(ddl).refused[EMP]


def test_a_name_no_id_can_hold_beside_a_key_to_the_similar_one():
    """Looking for the line of the key to hr.dept met "HR ".dept and ended the analysis."""
    ddl = DEPT + LONE + TWO_KEYS.format('FOREIGN KEY (d) REFERENCES "HR ".dept (id)', TO_DEPT)
    result = offline(ddl)
    assert result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN and '"HR ".dept' in result.outcome(EMP).reason
    passed(result, HR_DEPT, CNT_LONE)


def test_a_similar_name_in_another_schemas_table_is_shown_as_written():
    outcome = offline(LONE + hr_emp('REFERENCES "my dept" (id)')).outcome(HR_EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN
    assert 'hr."my dept"' in outcome.reason and 'legacy."my dept"' in outcome.reason, outcome.reason


def test_a_table_of_an_unmapped_schema_says_which_tables_its_key_may_mean():
    ddl = OWN + LONE + hr_emp().replace("hr.emp", "finance.emp")
    for result in (offline(ddl, count("cnt_lone", "lone")),
                   on_postgres(ddl, PG_LONE + "CREATE TABLE public.dept (id numeric(4) PRIMARY KEY, n numeric(4)); ",
                               count("cnt_lone", "lone"))):
        for text in (result.outcome("table:finance.emp").reason, details(result, "table:finance.emp")):
            assert "schema map" in text and "finance.dept" in text and "legacy.dept" in text, text
        passed(result, UP_DEPT, CNT_LONE)
