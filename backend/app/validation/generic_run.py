"""The M2 generated tests in a migration run (DRAFT): advisory, after the engine's run.

``scripts/migrate.py --with-generated`` runs this once the engine has converted and tested
every object. It changes no object's status, starts no repair and calls no Gemini: the
golden tests still decide passed / needs_human. What it adds is a second opinion per object,
the generated cases (generic.py) run on live Oracle and on the deployed conversion, each
difference classed by 7c's triage, written next to the run as ``generated_tests.json``.

Why advisory: some differences are known and not defects (an error-code mapping awaiting a
decision, out-of-contract inputs), and letting them fail an object would send it to repair
or to a human for nothing. Whether generated cases should gate the status is an M2 decision.

Decision 23: the report never carries sampled customer data. An input whose value came from
the data sample (an existing key, a date from the data, a template row's value) is written
as MASKED; a difference's reason names the paths that differ, not the values, since
results are computed from the customer's rows. Synthetic inputs (NULL, '', a missing key,
type boundaries) stay as they are, so a case can still be reproduced from the report and
the recording.

Review of 30 Nov (Aarsh), what else counts as a sampled value:
* the same value in another type or form: 101, Decimal('101.0'), '101', ' Ann Smith', 'ANN SMITH',
  a date and the datetime at its midnight (``_normal``);
* a value that contains a sampled text (4 characters or more), and a list or dict holding one;
* a sampled value quoted inside any message the report carries: every difference's reason (all
  classes, not only translation defects), and the "could not run" and "not judged" messages,
  which quote Oracle's and PostgreSQL's error text (``scrub``).
Derived keys (the sample's largest key plus an offset) and synthetic run dates are not customer
values and stay, so the case can still be reproduced.

Only objects that passed (or await sign-off) are run: anything else has no conversion that
stood up to the golden tests, so a difference there would say nothing new. Oracle runs as
the recorder does it: a fresh session after any case that ended in an error.
"""

from __future__ import annotations

import contextlib
from collections import Counter
import datetime as dt
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from app.contracts import IRObject, ObjectStatus
from app.contracts.models import ExecutionResult, TestCase
from app.validation import generic

RUN_STATUSES = (ObjectStatus.PASSED, ObjectStatus.PASSED_NEEDS_REVIEW)
#: What a sampled value is written as (decision 23).
MASKED = "<masked: sampled from the source data>"
#: What a sampled value quoted inside a message is replaced with.
MASKED_IN_TEXT = "<masked>"
#: A sampled text this long or longer is masked wherever it appears inside another value or a message.
MIN_TEXT = 4


def sampled_values(data) -> frozenset:
    """Every value the data sample holds (keys, dates, template rows): what must not be shown."""
    found = set()
    for values in data.values.values():
        found.update(v for v in values if v is not None and v != "")
    for row in data.rows.values():
        found.update(v for v in row.values() if v is not None and v != "")
    return frozenset(v for v in found if _hashable(v))


def _hashable(value) -> bool:
    try:
        hash(value)
    except TypeError:
        return False
    return True


def _normal(value) -> str | None:
    """One spelling per value, whatever its type: numbers, numeric text, dates, trimmed lower-case text."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time() else value.replace(tzinfo=None).isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, (int, float, Decimal)):
        try:
            return "n:" + format(Decimal(str(value)).normalize(), "f")
        except InvalidOperation:
            return None
    if isinstance(value, str):
        text = value.strip().casefold()
        try:
            return "n:" + format(Decimal(text).normalize(), "f") if text else None
        except InvalidOperation:
            return text
    return None


@dataclass(frozen=True)
class _Sampled:
    normal: frozenset
    texts: tuple[str, ...]          # casefolded, MIN_TEXT or longer, longest first
    pattern: re.Pattern | None      # every spelling of every sampled value, for messages


def _index(sampled: frozenset) -> _Sampled:
    normal = frozenset(n for n in (_normal(v) for v in sampled) if n)
    texts = tuple(sorted({v.strip().casefold() for v in sampled if isinstance(v, str) and len(v.strip()) >= MIN_TEXT},
                         key=lambda t: (-len(t), t)))
    spellings: set[str] = set(texts)
    for v in sampled:
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float, Decimal)):
            forms = {str(v), format(Decimal(str(v)).normalize(), "f")}
        elif isinstance(v, (dt.date, dt.datetime)):
            forms = {v.isoformat(), (v.date() if isinstance(v, dt.datetime) else v).isoformat()}
        else:
            continue
        spellings |= {f for f in forms if len(f) >= 3}
    if not spellings:
        return _Sampled(normal, texts, None)
    alternation = "|".join(re.escape(t) for t in sorted(spellings, key=lambda t: (-len(t), t)))
    return _Sampled(normal, texts, re.compile(rf"(?<![\w.])(?:{alternation})(?![\w])", re.IGNORECASE))


def _is_sampled(value, index: _Sampled) -> bool:
    if isinstance(value, dict):
        return any(_is_sampled(v, index) for v in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_is_sampled(v, index) for v in value)
    normal = _normal(value)
    if normal is None:
        return False
    if normal in index.normal:
        return True
    return isinstance(value, str) and any(t in normal for t in index.texts)


def masked_inputs(inputs: dict, sampled: frozenset) -> dict:
    index = sampled if isinstance(sampled, _Sampled) else _index(sampled)
    return {k: MASKED if _is_sampled(v, index) else v for k, v in inputs.items()}


def scrub(text: str, sampled) -> str:
    """``text`` with every sampled value it quotes replaced by MASKED_IN_TEXT (any letter case)."""
    index = sampled if isinstance(sampled, _Sampled) else _index(sampled)
    if not text or index.pattern is None:
        return text
    return index.pattern.sub(MASKED_IN_TEXT, text)


def masked_reason(failure_class: str, reason: str, outcome) -> str:
    """A translation defect's reason without the values (they come from the customer's rows)."""
    if failure_class != "translation_defect" or not outcome.diffs:
        return reason
    paths = ", ".join(d.path for d in outcome.diffs[:4])
    return f"results differ at {paths} (values masked, decision 23)"


@dataclass
class Difference:
    test_id: str
    object_id: str
    failure_class: str
    in_contract: bool
    reason: str
    inputs: dict


@dataclass
class GeneratedReport:
    generator_version: str
    cases: int = 0
    per_object: dict[str, dict] = field(default_factory=dict)   # object_id -> {cases, passed, differences}
    differences: list[Difference] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)         # object_id -> why not run
    not_judged: dict[str, str] = field(default_factory=dict)      # test_id -> why it has no verdict
    could_not_run: dict[str, str] = field(default_factory=dict)   # test_id -> the object error, to look at
    coverage_gaps: dict[str, str] = field(default_factory=dict)   # object_id -> why its cases fall short

    def as_json(self) -> dict:
        from app.validation.edge_corpus import _encode

        return {"generator_version": self.generator_version, "cases": self.cases, "per_object": self.per_object,
                "skipped": self.skipped, "not_judged": self.not_judged, "could_not_run": self.could_not_run,
                "coverage_gaps": self.coverage_gaps,
                "advisory": True,
                "differences": [{**d.__dict__, "inputs": _encode(d.inputs)} for d in self.differences]}


def run_generated(
    objects: list[IRObject],
    statuses: dict[str, ObjectStatus],
    *,
    oracle_connect: Callable[[], object],
    postgres_runner,
    run_oracle=None,
    run_postgres=None,
    exists=None,
) -> GeneratedReport:
    """Generate from a sample of Oracle's data, run each case on both engines, class differences."""
    from app.validation import triage
    from app.validation.comparator import compare
    from app.validation.harness import _guarded

    if run_oracle is None:
        from app.validation.oracle_runner import run_oracle
    if run_postgres is None:
        from app.validation.postgres_runner import run_postgres

    by_id = {o.object_id: o for o in objects}
    from app.orchestration.stages import _tables

    tables = _tables(objects)          # by key, mapped schemas only (validation/table_names.py)
    noise = generic.noise_columns(objects)
    routing = triage.routing_reasons(objects)
    report = GeneratedReport(generator_version=generic.GENERATOR_VERSION)

    ora = oracle_connect()
    oracle_down: str | None = None   # set when a reconnect fails: the rest is not judged, the report still comes
    sampled: _Sampled | None = None

    def reconnect() -> None:
        """A fresh session after any Oracle error (23 Nov: after ORA-01438, an ordinary error, the same
        session hung). Two tries; if both fail, stop asking Oracle instead of aborting the report."""
        nonlocal ora, oracle_down
        with contextlib.suppress(Exception):
            ora.close()
        failure = None
        for _attempt in range(2):
            try:
                ora = oracle_connect()
                oracle_down = None   # a later try worked: an earlier try's failure must not stick (25 Nov)
                return
            except Exception as exc:  # noqa: BLE001 - reported, never raised: the run is advisory
                failure = f"Oracle unreachable after a reconnect ({type(exc).__name__})"
        oracle_down = failure   # set only when every try failed

    try:
        data = generic.sample_data(ora.cursor(), generic.sample_columns(objects),
                                   templates=generic.templates_for(objects))
        ora.rollback()
        sampled = _index(sampled_values(data))
        columns = generic.columns_of(objects)
        generated = generic.generate(objects, columns, data)
        report.coverage_gaps = generic.coverage_gaps(objects, generated, columns)
        report.not_judged.update(generic.keys_in_use(objects, generated, data, exists or _exists(ora)))
        ora.rollback()
        for object_id, cases in generated.items():
            status = statuses.get(object_id)
            if status not in RUN_STATUSES:
                report.skipped[object_id] = f"not run: {status.value if status else 'not in the run'}"
                continue
            found: list[Difference] = []
            judged = 0
            for case in cases:
                if case.test_id in report.not_judged:
                    continue
                if oracle_down:
                    report.not_judged[case.test_id] = oracle_down
                    continue
                obj = by_id[object_id]
                source = None
                for _try in range(2):   # a lost session or a driver error: once more, on a fresh session
                    source = _guarded("oracle", run_oracle, ora, obj, case, tables, by_id)
                    if source.error:
                        reconnect()
                    if no_answer(source, "oracle") != "session" or oracle_down:
                        break
                kind = no_answer(source, "oracle")
                if kind == "session":
                    report.not_judged[case.test_id] = oracle_down or f"Oracle did not answer: {source.error.code}"
                    continue
                if kind == "object":
                    report.could_not_run[case.test_id] = f"Oracle could not run it: {scrub(source.error.message, sampled)[:200]}"
                    continue
                target = _guarded("postgres", run_postgres, postgres_runner, obj, case, tables, by_id)
                kind = no_answer(target, "postgres")
                if kind:
                    with contextlib.suppress(Exception):
                        postgres_runner.rollback()
                    if kind == "session":   # the target connection failed (08xxx, 57P01): no verdict
                        report.not_judged[case.test_id] = f"PostgreSQL did not answer: {target.error.code}"
                    else:                   # the converted object is missing or invalid on the target
                        report.could_not_run[case.test_id] = f"PostgreSQL could not run it: {scrub(target.error.message, sampled)[:200]}"
                    continue
                judged += 1
                difference = _judge(case, source, target, obj, noise, routing, compare, triage, sampled)
                if difference:
                    found.append(difference)
            with contextlib.suppress(Exception):
                postgres_runner.rollback()
            report.cases += judged
            report.differences += found
            could_not = sum(c.test_id in report.could_not_run for c in cases)
            report.per_object[object_id] = {"cases": judged, "passed": judged - len(found),
                                            "differences": len(found), "could_not_run": could_not,
                                            "not_judged": len(cases) - judged - could_not}
    finally:
        with contextlib.suppress(Exception):
            ora.close()
        if sampled is not None:     # messages quote Oracle's and PostgreSQL's errors: no sampled value in them
            for messages in (report.not_judged, report.could_not_run, report.coverage_gaps):
                for key in list(messages):
                    messages[key] = scrub(messages[key], sampled)
    return report


#: Errors that mean the session or connection is gone, not that the object answered. Everything here
#: is also a harness error in the shared taxonomy (errors.py); a retry on a fresh session may help.
ORACLE_SESSION_LOST = frozenset({"ORA-03113", "ORA-03114", "ORA-03135",   # end of channel, not connected, lost contact
                                 "ORA-00028", "ORA-01012", "ORA-02396"})  # session killed, not logged on, idle time-out


def no_answer(result: ExecutionResult, engine: str) -> str | None:
    """Why a result is not an answer to judge: ``"session"``, ``"object"`` or None (an answer).

    * session: the harness crashed, the driver failed (python-oracledb DPY-: time-outs, closed or
      broken connections) or the session is gone (ORACLE_SESSION_LOST; PostgreSQL 08xxx, 57P01).
      Retried once on a fresh session, then "not judged".
    * object: the shared taxonomy's other harness errors, the object missing or invalid (ORA-00942,
      ORA-04063, ORA-06550, PLS-00201 ...; PostgreSQL 42883, 42P01 ...). Not retried, and never
      dropped: listed as "could not run" with the message, because it can be a real problem with
      the uploaded or the converted object.
    """
    from app.validation.errors import is_harness_error

    if not is_harness_error(engine, result.error):
        return None
    code = (result.error.code or "").upper()
    if code in ("", "HARNESS") or code.startswith("DPY-") or code in ORACLE_SESSION_LOST:
        return "session"
    if engine == "postgres" and (code.startswith("08") or code == "57P01"):
        return "session"
    return "object"


def _exists(ora):
    from app.validation.table_diff import check_identifier
    from app.validation.table_names import oracle_table

    def exists(table: str, column: str, value) -> bool:
        cur = ora.cursor()
        cur.execute(f"SELECT 1 FROM {oracle_table(table)} WHERE {check_identifier(column)} = :v "
                    "FETCH FIRST 1 ROWS ONLY", v=value)
        return cur.fetchone() is not None
    return exists


def _judge(case: TestCase, source: ExecutionResult, target: ExecutionResult, obj: IRObject, noise, routing,
           compare, triage, sampled=frozenset()) -> Difference | None:
    outcome = compare(case, source, target, ordered_rows=bool(case.order_by), masked_columns=noise)
    result = triage.classify(case, outcome, object_name=obj.name, routing=routing)
    if result is None:
        return None
    cls = result.failure_class.value
    index = sampled if isinstance(sampled, _Sampled) else _index(sampled)
    return Difference(case.test_id, case.object_id, cls, result.in_contract,
                      scrub(masked_reason(cls, result.reason, outcome), index)[:500],
                      masked_inputs(dict(case.inputs), index))


def summary_lines(report: GeneratedReport, names: dict[str, str]) -> Iterable[str]:
    """What migrate.py prints: one line per object, then the differences by class."""
    yield (f"Generated tests (M2 draft, advisory: statuses above are unchanged): {report.cases} case(s) judged, "
           f"{len(report.differences)} difference(s) from Oracle, {len(report.not_judged)} not judged, "
           f"{len(report.could_not_run)} could not run.")
    for object_id, counts in sorted(report.per_object.items()):
        extra = (f", {counts['not_judged']} not judged" if counts.get("not_judged") else "") + (
            f", {counts['could_not_run']} could not run" if counts.get("could_not_run") else "")
        yield f"  {names.get(object_id, object_id):22} {counts['cases']:>4} cases, {counts['differences']} differ{extra}"
    for object_id, why in sorted(report.skipped.items()):
        yield f"  {names.get(object_id, object_id):22} {why}"
    for test_id, why in sorted(report.not_judged.items()):
        yield f"  not judged: {test_id}: {why}"
    for test_id, why in sorted(report.could_not_run.items()):
        yield f"  COULD NOT RUN (look at the object): {test_id}: {why}"
    for object_id, why in sorted(report.coverage_gaps.items()):
        yield f"  coverage gap: {names.get(object_id, object_id)}: {why}"
    classes = Counter((d.failure_class, d.in_contract) for d in report.differences)
    for (cls, in_contract), n in sorted(classes.items()):
        yield f"  {n} x {cls}{'' if in_contract else ' (out of contract)'}"
