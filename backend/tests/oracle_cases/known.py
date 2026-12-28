"""Known findings of the Oracle case collection: each case whose expectation PixelVyne does not meet yet.

The collection documents defects; it does not fix them. For every such case and level (``analysis``:
orchestration.pipeline.analyse; ``pipeline``: the run on PostgreSQL) this file holds the finding
(docs/oracle-case-collection.md) and exactly the verdicts it is known by: the kind, the object and a fragment of
the text. ``check`` raises KnownFinding only when those verdicts, and no others, come out. The tests are strict
expected failures for KnownFinding alone, so all of these fail the suite: the defect is fixed (nothing raised), it
changes its kind, object or error (AssertionError), or the runner itself breaks (any other exception).
"""

from __future__ import annotations

from collections.abc import Sequence

from tests.oracle_cases.runner import Verdict


class KnownFinding(Exception):
    """The case shows exactly its documented finding."""


#: finding id -> one line: what is wrong. Most serious first, as in the document.
FINDINGS: dict[str, str] = {
    "OC-33": "package members closed with an unnamed END, or with END on the line of other code, are dropped without a finding",
    "OC-34": "a handler's block loses its earlier changes in PL/pgSQL; Oracle keeps them (UPDATE, then a caught INSERT failure)",
    "OC-10": "a package variable passed as an OUT argument in a member's first statement is inlined as its initial value",
    "OC-35": "ALTER TRIGGER ... DISABLE and ALTER TABLE ... DISABLE ALL TRIGGERS are ignored: the trigger is created enabled",
    "OC-37": "text converted to a DATE by the session's NLS format is converted without a review or a warning",
    "OC-36": "a call to a member of a package whose body is not in the upload is deployed; it fails when called",
    "OC-11": "a quoted mixed-case package name escapes the quoted-name rule: its members and callers are converted",
    "OC-40": "a call from outside to a private package member (invalid in Oracle) is deployed and works",
    "OC-01": "CHECK constraints are not created by the planner and not compared by the target check: the table passes",
    "OC-02": "a separate CREATE UNIQUE INDEX is ignored by the planner and the target check: the table passes",
    "OC-03": "a LONG column is read from the DDL as a number and expected as numeric: the table passes",
    "OC-04": "an identity column is read as a plain NOT NULL numeric without generation: the table passes",
    "OC-05": "a BINARY_DOUBLE column is read from the DDL as numeric (exact decimal): the table passes",
    "OC-06": "RAW(n) becomes bytea without its length limit and without a note: the table passes",
    "OC-07": "TIMESTAMP WITH TIME ZONE becomes timestamptz, which keeps no time zone: the table passes",
    "OC-08": "columns \"Name\" and NAME are merged into one column: the table passes (known defect, listed in #55)",
    "OC-09": "a quoted mixed-case column \"Amount\" is expected as amount, while code keeps asking for \"Amount\"",
    "OC-16": "subtracting a truncated date (TRUNC, LAST_DAY) gives an interval, not a number: PostgreSQL raises invalid_number",
    "OC-15": "text made from a NUMBER keeps trailing zeros and the leading zero ('1.50', '0.5'); Oracle gives '1.5', '.5'",
    "OC-14": "integer types (PLS_INTEGER, BINARY_INTEGER, INTEGER) become numeric, so 7/2 is stored as 3.5, not 4",
    "OC-19": "'' as NULL is not applied to :NEW values in triggers: NVL(:NEW.status, ...) keeps ''",
    "OC-12": "ROUND(date) and ROUND(date, fmt) are translated to round(timestamp), which PostgreSQL does not have",
    "OC-13": "ROUND / TRUNC(number, places) with a NUMBER places argument call round/trunc(numeric, numeric)",
    "OC-17": "implicit VARCHAR2-to-NUMBER comparison in SQL (code = 10) fails: operator does not exist",
    "OC-18": "SQLERRM returns PostgreSQL's message text instead of Oracle's 'ORA-nnnnn: ...'",
    "OC-39": "NUMBER division keeps about 20 significant digits instead of at least 38",
    "OC-41": "a row trigger that reads its own table works; Oracle raises ORA-04091 (mutating table)",
    "OC-38": "GREATEST with a NULL argument ignores the NULL (flagged by the product as a semantic risk)",
    "OC-21": "a quoted name with a space makes analyse() raise ValueError instead of refusing the upload with a reason",
    "OC-20": "objects that call each other cannot be tested: the first is tested before the other is deployed",
    "OC-27": "the comparator has no common category for ORA-06502 / 22003 and for ORA-06592 / 20000",
    "OC-22": "overloaded package members make the whole upload refused, independent objects included",
    "OC-23": "tables EMP and \"Emp\" are reported as one object defined twice and the whole upload is refused",
    "OC-24": "names of WITH subqueries (CTEs) are taken as tables that are not uploaded: the object is blocked",
    "OC-25": "the DDL reader finds no table in CREATE TABLE ... ORGANIZATION INDEX / PARTITION BY: the run does not start",
    "OC-26": "a package constant initialised with a DATE literal is called package state and stopped",
    "OC-29": "an AUTHID CURRENT_USER package in a single-schema upload is flagged for sign-off although its tests pass",
    "OC-31": "a function declared inside a package member is reported as a member of the package (an invented object)",
    "OC-32": "an unqualified call inside a package also links to a standalone function of the same name",
    "K-GTT": "global temporary tables are not discovered (known defect, listed in #55)",
    "K-FORCE": "CREATE FORCE VIEW is not discovered (known defect, listed in #55)",
}

#: case id -> level -> (finding id, the exact verdicts as (kind, object id, fragment of the text)).
KNOWN: dict[str, dict[str, tuple[str, tuple[tuple[str, str, str], ...]]]] = {
    "pk-030": {
        "analysis": ("OC-33", (
            ("silent_drop", "function:legacy.plain_end.one", "not discovered"),
        )),
    },
    "pk-031": {
        "analysis": ("OC-33", (
            ("silent_drop", "function:legacy.one_line.one", "not discovered"),
        )),
    },
    "pk-032": {
        "analysis": ("OC-33", (
            ("silent_drop", "function:legacy.tail_end.one", "not discovered"),
        )),
    },
    "pk-033": {
        "analysis": ("OC-33", (
            ("silent_drop", "function:legacy.sibling_pkg.two", "not discovered"),
        )),
        "pipeline": ("OC-33", (
            ("wrong_conversion", "function:legacy.sibling_pkg.one", "column \"two\" does not exist"),
        )),
    },
    "ex-027": {
        "pipeline": ("OC-34", (
            ("wrong_conversion", "procedure:legacy.raise_and_add", "'ex-027-a'"),
        )),
    },
    "pk-034": {
        "pipeline": ("OC-10", (
            ("incorrect_pass", "procedure:legacy.state_pkg.upd", "No test ran for this object"),
            ("incorrect_pass", "function:legacy.state_pkg.lv", "No test ran for this object"),
        )),
    },
    "pk-028": {
        "pipeline": ("OC-10", (
            ("incorrect_pass", "function:legacy.out_pkg.last_value", "No test ran for this object"),
        )),
    },
    "pk-029": {
        "pipeline": ("OC-10", (
            ("wrong_conversion", "function:legacy.out2_pkg.last_value", "'pk-029-a'"),
        )),
    },
    "tg-018": {
        "pipeline": ("OC-35", (
            ("wrong_conversion", "trigger:legacy.emp_off_trg", "'tg-018-a'"),
        )),
    },
    "tg-029": {
        "pipeline": ("OC-35", (
            ("wrong_conversion", "trigger:legacy.emp_lower_trg", "'tg-029-a'"),
        )),
    },
    "dn-047": {
        "pipeline": ("OC-37", (
            ("incorrect_pass", "function:legacy.fixed_start", "No test ran for this object"),
        )),
    },
    "dn-048": {
        "pipeline": ("OC-37", (
            ("incorrect_pass", "function:legacy.hired_this_year", "No test ran for this object"),
        )),
    },
    "pk-013": {
        "pipeline": ("OC-36", (
            ("incorrect_pass", "function:legacy.call_ping", "No test ran for this object"),
        )),
    },
    "qn-018": {
        "pipeline": ("OC-11", (
            ("incorrect_pass", "function:legacy.util.one", "No test ran for this object"),
            ("incorrect_pass", "function:legacy.use_util", "No test ran for this object"),
        )),
    },
    "pk-026": {
        "pipeline": ("OC-40", (
            ("incorrect_pass", "function:legacy.peek", "No test ran for this object"),
        )),
    },
    "dd-002": {
        "pipeline": ("OC-01", (
            ("incorrect_pass", "table:legacy.priced_item", "as the Oracle DDL defines it"),
        )),
    },
    "dd-003": {
        "pipeline": ("OC-01", (
            ("incorrect_pass", "table:legacy.booking", "as the Oracle DDL defines it"),
        )),
    },
    "dd-027": {
        "pipeline": ("OC-02", (
            ("incorrect_pass", "table:legacy.unique_ix_t", "as the Oracle DDL defines it"),
        )),
    },
    "dd-009": {
        "pipeline": ("OC-03", (
            ("incorrect_pass", "table:legacy.old_note", "as the Oracle DDL defines it"),
        )),
    },
    "dd-007": {
        "pipeline": ("OC-04", (
            ("incorrect_pass", "table:legacy.ticket_i", "as the Oracle DDL defines it"),
        )),
    },
    "dd-015": {
        "pipeline": ("OC-05", (
            ("incorrect_pass", "table:legacy.sensor", "as the Oracle DDL defines it"),
        )),
    },
    "dd-010": {
        "pipeline": ("OC-06", (
            ("incorrect_pass", "table:legacy.token_raw", "as the Oracle DDL defines it"),
        )),
    },
    "dd-014": {
        "pipeline": ("OC-07", (
            ("incorrect_pass", "table:legacy.event_ts", "as the Oracle DDL defines it"),
        )),
    },
    "qn-008": {
        "pipeline": ("OC-08", (
            ("incorrect_pass", "table:legacy.contact", "as the Oracle DDL defines it"),
        )),
    },
    "qn-007": {
        "pipeline": ("OC-09", (
            ("incorrect_pass", "table:legacy.payment", "as the Oracle DDL defines it"),
            ("wrong_conversion", "function:legacy.total_paid", "column \"Amount\" does not exist"),
        )),
    },
    "dn-061": {
        "pipeline": ("OC-16", (
            ("wrong_conversion", "function:legacy.long_service", "'dn-061-a'"),
        )),
    },
    "dn-068": {
        "pipeline": ("OC-16", (
            ("wrong_conversion", "function:legacy.days_left_in_month", "'dn-068-a'"),
        )),
    },
    "dn-071": {
        "pipeline": ("OC-16", (
            ("wrong_conversion", "function:legacy.nights", "'dn-071-a'"),
        )),
    },
    "dn-072": {
        "pipeline": ("OC-16", (
            ("wrong_conversion", "function:legacy.day_part", "'dn-072-a'"),
        )),
    },
    "dn-037": {
        "pipeline": ("OC-15", (
            ("wrong_conversion", "function:legacy.total_label", "'dn-037-a', 'dn-037-b'"),
        )),
    },
    "dn-074": {
        "pipeline": ("OC-15", (
            ("wrong_conversion", "function:legacy.price_label", "'dn-074-a', 'dn-074-b', 'dn-074-c'"),
        )),
    },
    "dn-075": {
        "pipeline": ("OC-15", (
            ("wrong_conversion", "function:legacy.salary_text", "'dn-075-a'"),
        )),
    },
    "rt-037": {
        "pipeline": ("OC-15", (
            ("wrong_conversion", "function:legacy.fmt_amount", "'rt-037-b'"),
        )),
    },
    "dn-022": {
        "pipeline": ("OC-14", (
            ("wrong_conversion", "function:legacy.half_rounded", "'dn-022-a', 'dn-022-b'"),
        )),
    },
    "dn-076": {
        "pipeline": ("OC-14", (
            ("wrong_conversion", "function:legacy.half_int", "'dn-076-a', 'dn-076-b'"),
        )),
    },
    "dn-077": {
        "pipeline": ("OC-14", (
            ("wrong_conversion", "function:legacy.half_bin", "'dn-077-a'"),
        )),
    },
    "dn-078": {
        "pipeline": ("OC-14", (
            ("wrong_conversion", "function:legacy.half_ret", "'dn-078-a'"),
        )),
    },
    "tg-023": {
        "pipeline": ("OC-19", (
            ("wrong_conversion", "trigger:legacy.invoice", "'tg-023-a'"),
        )),
    },
    "tg-024": {
        "pipeline": ("OC-19", (
            ("wrong_conversion", "trigger:legacy.ticket_status_trg", "'tg-024-a'"),
        )),
    },
    "dn-015": {
        "pipeline": ("OC-12", (
            ("wrong_conversion", "function:legacy.nearest_day", "function round(timestamp without time zone) does not exist"),
        )),
    },
    "dn-016": {
        "pipeline": ("OC-12", (
            ("wrong_conversion", "function:legacy.nearest_month", "function round(timestamp without time zone, unknown) does not exist"),
        )),
    },
    "dn-017": {
        "pipeline": ("OC-12", (
            ("wrong_conversion", "function:legacy.nearest_year", "function round(timestamp without time zone, unknown) does not exist"),
        )),
    },
    "dn-024": {
        "pipeline": ("OC-13", (
            ("wrong_conversion", "function:legacy.round2", "function round(numeric, numeric) does not exist"),
        )),
    },
    "dn-026": {
        "pipeline": ("OC-13", (
            ("wrong_conversion", "function:legacy.cut", "function trunc(numeric, numeric) does not exist"),
        )),
    },
    "dn-056": {
        "pipeline": ("OC-17", (
            ("wrong_conversion", "function:legacy.count_code", "operator does not exist: character varying = integer"),
        )),
    },
    "ex-026": {
        "pipeline": ("OC-17", (
            ("wrong_conversion", "function:legacy.count_five", "operator does not exist: character varying = integer"),
        )),
    },
    "ex-011": {
        "pipeline": ("OC-18", (
            ("wrong_conversion", "function:legacy.error_text", "'ex-011-a'"),
        )),
    },
    "dn-038": {
        "pipeline": ("OC-39", (
            ("wrong_conversion", "function:legacy.third_precision", "'dn-038-a'"),
        )),
    },
    "tg-015": {
        "pipeline": ("OC-41", (
            ("wrong_conversion", "trigger:legacy.emp_count_check", "'tg-015-a'"),
        )),
    },
    "dn-039": {
        "pipeline": ("OC-38", (
            ("wrong_conversion", "function:legacy.best_score", "'dn-039-a'"),
        )),
    },
    "qn-012": {
        "analysis": ("OC-21", (
            ("crash", "", "ValueError"),
        )),
    },
    "pk-023": {
        "pipeline": ("OC-20", (
            ("test_order", "function:legacy.a_pkg.f", "schema \"b_pkg\" does not exist"),
            ("unnecessary_refusal", "function:legacy.b_pkg.g", "Not attempted: depends on"),
        )),
    },
    "rt-022": {
        "pipeline": ("OC-20", (
            ("test_order", "procedure:legacy.ping", "procedure pong(numeric) does not exist"),
            ("unnecessary_refusal", "procedure:legacy.pong", "Not attempted: depends on"),
        )),
    },
    "dn-021": {
        "pipeline": ("OC-27", (
            ("comparator_gap", "function:legacy.small_qty", "'dn-021-b'"),
        )),
    },
    "rt-007": {
        "pipeline": ("OC-27", (
            ("comparator_gap", "function:legacy.shift_name", "'rt-007-b'"),
        )),
    },
    "pk-005": {
        "analysis": ("OC-22", (
            ("unnecessary_refusal", "", "Distinct source objects map to the same object_id"),
        )),
        "pipeline": ("OC-22", (
            ("unnecessary_refusal", "", "Distinct source objects map to the same object_id"),
        )),
    },
    "qn-004": {
        "analysis": ("OC-23", (
            ("unnecessary_refusal", "", "Duplicate definitions"),
        )),
        "pipeline": ("OC-23", (
            ("unnecessary_refusal", "", "Duplicate definitions"),
        )),
    },
    "vw-014": {
        "pipeline": ("OC-24", (
            ("unnecessary_refusal", "view:legacy.dept_totals_v", "is in no uploaded file"),
        )),
    },
    "hi-011": {
        "pipeline": ("OC-24", (
            ("unnecessary_refusal", "function:legacy.depth_of", "is in no uploaded file"),
        )),
    },
    "dd-019": {
        "pipeline": ("OC-25", (
            ("other", "", "run not_run"),
            ("unnecessary_refusal", "table:legacy.lookup_iot", "not in schema public"),
        )),
    },
    "dd-020": {
        "pipeline": ("OC-25", (
            ("other", "", "run not_run"),
            ("unnecessary_refusal", "table:legacy.sales_hist", "not in schema public"),
        )),
    },
    "pk-027": {
        "pipeline": ("OC-26", (
            ("unnecessary_refusal", "function:legacy.cut_pkg.after_cutover", "its initial value is not a literal"),
        )),
    },
    "pk-019": {
        "pipeline": ("OC-29", (
            ("other", "function:legacy.inv_pkg.half", "flagged this object for human sign-off"),
        )),
    },
    "pk-021": {
        "analysis": ("OC-31", (
            ("analysis", "function:legacy.nest_pkg.sq", "discovered, but the upload has no such object"),
        )),
    },
    "pk-015": {
        "analysis": ("OC-32", (
            ("analysis", "function:legacy.scope_pkg.run_it", "depends on function:legacy.helper, which it does not use"),
        )),
    },
    "dd-018": {
        "analysis": ("K-GTT", (
            ("silent_drop", "table:legacy.gtt_work", "not discovered"),
        )),
    },
    "vw-015": {
        "analysis": ("K-FORCE", (
            ("silent_drop", "view:legacy.future_v", "not discovered"),
        )),
    },
}


def check(case_id: str, level: str, verdicts: Sequence[Verdict], known: dict | None = None) -> None:
    """Nothing for a case that behaves as expected, KnownFinding for one that shows exactly its documented
    finding, AssertionError for anything else. A known case without verdicts returns: strict xfail reports it."""
    finding, expected = (KNOWN if known is None else known).get(case_id, {}).get(level, (None, ()))
    if not verdicts:
        return
    if finding is None:
        raise AssertionError(f"{case_id}: not a known finding: {list(verdicts)}")
    pairs = sorted((v.kind, v.object_id) for v in verdicts)
    if pairs != sorted((kind, object_id) for kind, object_id, _ in expected):
        raise AssertionError(f"{case_id}: {finding} is known by {list(expected)}, but the verdicts are {list(verdicts)}")
    for kind, object_id, fragment in expected:
        if not any(v.kind == kind and v.object_id == object_id and fragment in v.text for v in verdicts):
            raise AssertionError(f"{case_id}: {finding} no longer shows {fragment!r} for {object_id}: {list(verdicts)}")
    raise KnownFinding(f"{finding}: {FINDINGS[finding]}")
