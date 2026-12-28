"""Known findings of the Oracle case collection: each case whose expectation PixelVyne does not meet yet.

The collection documents defects; it does not fix them. Each entry names the finding (docs/oracle-case-collection.md)
and the level where the case differs: ``analysis`` (orchestration.pipeline.analyse) or ``pipeline`` (the run on
PostgreSQL). test_oracle_case_collection.py marks those tests as strict expected failures, so a fix makes them
pass unexpectedly and fail the suite until the entry is removed here.
"""

from __future__ import annotations

#: finding id -> one line: what is wrong.
FINDINGS: dict[str, str] = {
    "OC-01": "CHECK constraints are not created by the planner and not compared by the target check: the table passes",
    "OC-02": "a separate CREATE UNIQUE INDEX is ignored by the planner and the target check: the table passes",
    "OC-03": "a LONG column is read from the DDL as a number and planned as numeric: the table passes",
    "OC-04": "an identity column is planned as a plain NOT NULL numeric without generation: the table passes",
    "OC-05": "a BINARY_DOUBLE column is read from the DDL as numeric (exact decimal): the table passes",
    "OC-06": "RAW(n) is planned as bytea without its length limit and without a note: the table passes",
    "OC-07": "TIMESTAMP WITH TIME ZONE is planned as timestamptz, which keeps no time zone: the table passes",
    "OC-08": "columns \"Name\" and NAME are merged into one column: the table passes (known defect in CLAUDE.md)",
    "OC-09": "a quoted mixed-case column \"Amount\" is folded to amount without a review: the table passes",
    "OC-10": "a package variable passed as an OUT argument is inlined as its initial value (package state missed)",
    "OC-11": "a quoted mixed-case package name escapes the quoted-name rule: its members and callers are converted",
    "OC-12": "ROUND(date) and ROUND(date, fmt) are translated to round(timestamp), which PostgreSQL does not have",
    "OC-13": "ROUND / TRUNC(number, places) with a NUMBER places argument call round/trunc(numeric, numeric)",
    "OC-14": "a PLS_INTEGER variable becomes numeric, so assignment no longer rounds (7/2 gives 3.5, not 4)",
    "OC-15": "implicit NUMBER-to-text conversion keeps the leading zero ('0.5'); Oracle gives '.5'",
    "OC-16": "LAST_DAY(d) - d is not translated as date arithmetic: PostgreSQL raises invalid_number",
    "OC-17": "implicit VARCHAR2-to-NUMBER comparison in SQL (code = 10) fails: operator does not exist",
    "OC-18": "SQLERRM returns PostgreSQL's message text instead of Oracle's 'ORA-nnnnn: ...'",
    "OC-19": "'' as NULL is not applied to :NEW values in triggers: NVL(:NEW.status, ...) keeps ''",
    "OC-20": "functions of two packages that call each other cannot be tested: the other package is not deployed yet",
    "OC-21": "a quoted name with a space makes analyse() raise ValueError instead of refusing the upload with a reason",
    "OC-22": "overloaded package members make the whole upload refused, independent objects included",
    "OC-23": "tables EMP and \"Emp\" are reported as one object defined twice and the whole upload is refused",
    "OC-24": "names of WITH subqueries (CTEs) are taken as tables that are not uploaded: the object is blocked",
    "OC-25": "the DDL reader finds no table in CREATE TABLE ... ORGANIZATION INDEX / PARTITION BY: the run does not start",
    "OC-26": "a package constant initialised with a DATE literal is called package state and stopped",
    "OC-27": "the comparator never matches ORA-06502 (value_error) with PostgreSQL's numeric overflow (22003)",
    "OC-28": "constructs with no rule yet (user exceptions, VALUE_ERROR, SQLCODE, RETURNING INTO, REFERENCING, "
             "triggers on another mapped schema's table) are refused although a conversion is plausible",
    "OC-29": "an AUTHID CURRENT_USER package in a single-schema upload is flagged for sign-off although its tests pass",
    "OC-31": "a function declared inside a package member is reported as a member of the package (an invented object)",
    "OC-32": "an unqualified call inside a package also links to a standalone function of the same name",
    "K-GTT": "global temporary tables are not discovered (known defect in CLAUDE.md)",
    "K-FORCE": "CREATE FORCE VIEW is not discovered (known defect in CLAUDE.md)",
}

#: case id -> {level: finding id}.
KNOWN: dict[str, dict[str, str]] = {
    "dd-002": {"pipeline": "OC-01"},
    "dd-003": {"pipeline": "OC-01"},
    "dd-027": {"pipeline": "OC-02"},
    "dd-009": {"pipeline": "OC-03"},
    "dd-007": {"pipeline": "OC-04"},
    "dd-015": {"pipeline": "OC-05"},
    "dd-010": {"pipeline": "OC-06"},
    "dd-014": {"pipeline": "OC-07"},
    "qn-008": {"pipeline": "OC-08"},
    "qn-007": {"pipeline": "OC-09"},
    "pk-028": {"pipeline": "OC-10"},
    "qn-018": {"pipeline": "OC-11"},
    "dn-015": {"pipeline": "OC-12"},
    "dn-016": {"pipeline": "OC-12"},
    "dn-017": {"pipeline": "OC-12"},
    "dn-024": {"pipeline": "OC-13"},
    "dn-026": {"pipeline": "OC-13"},
    "dn-022": {"pipeline": "OC-14"},
    "dn-037": {"pipeline": "OC-15"},
    "dn-068": {"pipeline": "OC-16"},
    "dn-056": {"pipeline": "OC-17"},
    "ex-026": {"pipeline": "OC-17"},
    "ex-011": {"pipeline": "OC-18"},
    "tg-024": {"pipeline": "OC-19"},
    "pk-023": {"pipeline": "OC-20"},
    "qn-012": {"analysis": "OC-21"},
    "pk-005": {"analysis": "OC-22", "pipeline": "OC-22"},
    "qn-004": {"analysis": "OC-23", "pipeline": "OC-23"},
    "vw-014": {"pipeline": "OC-24"},
    "hi-011": {"pipeline": "OC-24"},
    "dd-019": {"pipeline": "OC-25"},
    "dd-020": {"pipeline": "OC-25"},
    "pk-027": {"pipeline": "OC-26"},
    "dn-021": {"pipeline": "OC-27"},
    "ex-005": {"pipeline": "OC-28"},
    "ex-010": {"pipeline": "OC-28"},
    "ex-012": {"pipeline": "OC-28"},
    "ex-016": {"pipeline": "OC-28"},
    "ex-017": {"pipeline": "OC-28"},
    "rt-027": {"pipeline": "OC-28"},
    "tg-014": {"pipeline": "OC-28"},
    "sc-011": {"pipeline": "OC-28"},
    "pk-019": {"pipeline": "OC-29"},
    "pk-021": {"analysis": "OC-31"},
    "pk-015": {"analysis": "OC-32"},
    "dd-018": {"analysis": "K-GTT"},
    "vw-015": {"analysis": "K-FORCE"},
}


def known(case_id: str, level: str) -> str | None:
    return KNOWN.get(case_id, {}).get(level)
