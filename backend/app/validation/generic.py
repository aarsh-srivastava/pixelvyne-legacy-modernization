"""Generic test generation from each object's signature and data (M2 prototype, steps A and B1).

DRAFT, written before the M2 proposal is approved: functions and procedures only, plus (B1)
fixture rows for month-end date arithmetic. Views, triggers, package-state reset and the
other noise rules are still to come. The choices the
proposal leaves open (budget per object, out-of-contract limits) are parameters here.

For every function and procedure the cases come from three things the analysis has:

* the signature: each IN parameter's declared Oracle type gives a list of values
  (``type_values``), each labelled with a coverage category;
* the tables it reads and writes, and the columns of those tables (Oracle DDL);
* a sample of the source data (``DataSample``): a parameter the object compares to a column
  (``WHERE emp_id = p_emp_id``) gets an existing key, a missing key and NULL.

Fixture rows (B1): an object with ``ADD_MONTHS`` and a DATE parameter also gets cases that add
one row, a copy of the table's first row, dated where ADD_MONTHS of a 28th/29th/30th lands
(``date_fixture_cases``). They go through the 7c fixture checks (fixtures.py) like any other.

Combining: a baseline case (existing keys, typical values), then each parameter varied alone
through its values with the others at the baseline, then seeded pairs: at least ``MIN_PAIRS``,
then more until the object has ``per_object`` cases.
The expected result of every case is Oracle's (live, or replayed from a recording); nothing
here states an expected value. Same objects, data, seed and version: same cases, same IDs.
No clock, no environment, no unordered iteration.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.contracts.models import GenerationInfo, IRObject, ObjectType, ParamMode, TestCase
from app.migration.features import mask_oracle
from app.validation.generators import _canon, canonical_form
from app.validation.table_names import key_of_object, key_of_reference

GENERATOR_VERSION = "m2.2-draft"
DEFAULT_SEED = 2_000_011
DEFAULT_PER_OBJECT = 12          # A6 asks for at least 10 (open question 1 in the proposal)
MIN_PAIRS = 3                    # seeded pairs every object with two or more parameters gets
KEY_SPREAD = 8                   # existing keys tried per key parameter, spread over the sorted sample
DATA_SAMPLE_ROWS = 50            # distinct values sampled per column
#: run months whose last day is the 28th, 29th or 30th: where ADD_MONTHS (last day to last day)
#: differs from interval or day-of-month arithmetic (step B, fixture rows)
BOUNDARY_RUN_MONTHS = ((2026, 2), (2028, 2), (2026, 4), (2026, 9))
FIXTURE_KEY_OFFSET = 2000        # fixture keys start this far above the largest key (the missing key is +1000)
FROZEN_NOW = dt.datetime(2024, 6, 14, 10, 30, 0)   # for objects that read SYSDATE and the like

ROUTINES = (ObjectType.FUNCTION, ObjectType.PROCEDURE)
GENERATED_TYPES = (*ROUTINES, ObjectType.VIEW)   # triggers: their DML actions are allow-listed (D-7c.4)
_NUMERIC = re.compile(r"^(NUMBER|INTEGER|INT|PLS_INTEGER|BINARY_INTEGER|SMALLINT|DECIMAL|FLOAT|BINARY_DOUBLE|"
                      r"BINARY_FLOAT|NATURAL|POSITIVE)\b", re.I)
_INTEGRAL = re.compile(r"^(INTEGER|INT|PLS_INTEGER|BINARY_INTEGER|SMALLINT|NATURAL|POSITIVE)\b", re.I)
_TEXT = re.compile(r"^(VARCHAR2|VARCHAR|NVARCHAR2|CHAR|NCHAR|CLOB)\b", re.I)
_DATE = re.compile(r"^(DATE|TIMESTAMP)\b", re.I)
_ADD_MONTHS = re.compile(r"\bADD_MONTHS\s*\([^;]*?,\s*(-?\s*\d+)\s*\)", re.I)
_CONNECT_BY_PATH = re.compile(r"\bSYS_CONNECT_BY_PATH\s*\(\s*(\w+)\s*,\s*'([^']*)'\s*\)", re.I)
_LENGTH = re.compile(r"\(\s*(\d+)")
_CLOCK = re.compile(r"\b(SYSDATE|SYSTIMESTAMP|CURRENT_DATE|CURRENT_TIMESTAMP|LOCALTIMESTAMP)\b", re.I)


@dataclass(frozen=True)
class Value:
    category: str
    value: Any
    in_contract: bool = True


@dataclass(frozen=True)
class DataSample:
    """Distinct non-NULL values of the columns that matter, from the source data, sorted.

    Keys are ``table.column`` (lower case). Built from Oracle when recording
    (generic_recording.sample_data) and stored in the recording, so replaying needs no Oracle.
    """

    values: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)
    #: {table: its first row by primary key, as {column: value} in DDL order}: the template a
    #: fixture row copies (step B), so every NOT NULL column and foreign key holds a real value
    rows: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def of(self, table: str, column: str) -> tuple[Any, ...]:
        return tuple(self.values.get(f"{table.lower()}.{column.lower()}", ()))


# ---------------------------------------------------------------- values per type

def type_values(oracle_type: str, seen: tuple[Any, ...] = ()) -> list[Value]:
    """The values a parameter of this Oracle type is tried with, each with its category."""
    kind = oracle_type.strip().upper()
    typical = [Value("valid", v) for v in seen[:2]]
    if _NUMERIC.match(kind):
        integral = bool(_INTEGRAL.match(kind))
        values = [Value("valid", Decimal("100")), *typical, Value("boundary", Decimal("0")),
                  Value("boundary", Decimal("1")), Value("boundary", Decimal("-1")), Value("null", None),
                  Value("boundary", Decimal("1000000"))]
        if not integral:   # rounding and truncation: halves at several scales, both signs
            values += [Value("boundary", Decimal(x)) for x in ("0.5", "2.5", "0.25", "2.25", "0.125", "-0.25",
                                                                "12345.675")]
        values.append(Value("boundary", Decimal("99999999999999999999"), in_contract=False))   # the limit
        if integral:   # whole-number types get Python ints, as the golden tests pass them: bound as
            # integer, so a conversion declaring the parameter integer is called (numeric would not be)
            values = [Value(v.category, None if v.value is None else int(v.value), v.in_contract) for v in values]
        return values
    if _TEXT.match(kind):
        return [Value("valid", "A"), *typical, Value("null", None), Value("empty_string", ""),
                Value("valid", "x"), Value("boundary", "O'Brien"), Value("boundary", " padded "),
                Value("boundary", "Y" * 4000, in_contract=False)]
    if _DATE.match(kind):
        return [Value("valid", dt.datetime(2024, 6, 15)), *typical, Value("boundary", dt.datetime(2024, 1, 31)),
                Value("boundary", dt.datetime(2024, 2, 29)), Value("boundary", dt.datetime(2023, 2, 28)),
                Value("boundary", dt.datetime(2024, 3, 31)), Value("boundary", dt.datetime(2024, 4, 30)),
                Value("boundary", dt.datetime(2024, 9, 30)), Value("boundary", dt.datetime(2024, 12, 31)),
                Value("boundary", dt.datetime(2025, 1, 1)),
                Value("null", None)]
    return [Value("null", None)]


def _month_end(day: dt.datetime) -> dt.datetime:
    following = (day.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    return following - dt.timedelta(days=1)


def _months_later(day: dt.datetime, months: int) -> dt.datetime:
    index = day.year * 12 + day.month - 1 + months
    return dt.datetime(index // 12, index % 12 + 1, 1)


def date_values_from_data(dates: Iterable[dt.datetime], offsets: Iterable[int]) -> list[Value]:
    """Dates that put the source data on the object's own month arithmetic.

    For each ``ADD_MONTHS(x, k)`` in the object and each date d in the data it reads, the month
    end k months before d's month, so that ADD_MONTHS(that month end, k) lands on d's month:
    month ends and the 28/29/30/31 boundary are where ADD_MONTHS differs from interval arithmetic.
    """
    found = []
    for k in sorted(set(offsets)):
        for day in sorted(set(dates)):
            found.append(Value("boundary", _month_end(_months_later(day, -k))))
    return found


#: A parameter's declared type when it is anchored: [schema.]table.column%TYPE (the parser keeps
#: it whole, decision 3; before, it kept only the table and the anchor was read from the source).
_ANCHOR = re.compile(r"^((?:\w+\.)?\w+)\.(\w+)%TYPE$", re.I)


def _anchored_type(obj: IRObject, name: str, columns: Mapping[str, Any]) -> str | None:
    """The DDL type of a parameter declared ``table.column%TYPE``, from its IR type."""
    param = next((p for p in obj.params if p.name == name), None)
    match = _ANCHOR.match(param.oracle_type.strip()) if param is not None else None
    if match is None:
        return None
    types = columns.get(key_of_reference(match.group(1)))      # hr.employees.salary%TYPE: HR's table
    return types.get(match.group(2).lower()) if isinstance(types, Mapping) else None


def param_type(obj: IRObject, param, columns: Mapping[str, Any]) -> str:
    """The type the generator uses for a parameter: its anchored column type for ``%TYPE``."""
    return _anchored_type(obj, param.name, columns) or param.oracle_type


def known_type(oracle_type: str) -> bool:
    kind = oracle_type.strip().upper()
    return bool(_NUMERIC.match(kind) or _TEXT.match(kind) or _DATE.match(kind))


def coverage_gaps(objects: Iterable[IRObject], generated: Mapping[str, list[TestCase]],
                  columns: Mapping[str, Any], minimum: int = 10) -> dict[str, str]:
    """{object_id: why its generated cases fall short}: a parameter of a type the generator does
    not know (tried with NULL only), or fewer than ``minimum`` cases for a routine (A6). Printed by
    the recorder and the run, so a thin object is never silently counted as covered."""
    gaps = {}
    for obj in objects:
        if obj.object_id not in generated or obj.type not in ROUTINES:
            continue
        unknown = [f"{p.name} ({param_type(obj, p, columns)})" for p in obj.params
                   if p.mode is not ParamMode.OUT and not known_type(param_type(obj, p, columns))
                   and p.name not in key_columns(obj, columns)]
        count = len(generated[obj.object_id])
        parts = ([f"parameter type not supported, tried with NULL only: {', '.join(unknown)}"] if unknown else [])
        parts += [f"{count} case(s), fewer than {minimum}"] if count < minimum else []
        if parts:
            gaps[obj.object_id] = "; ".join(parts)
    return gaps


def key_values(existing: tuple[Any, ...], spread: int = KEY_SPREAD) -> list[Value]:
    """Existing keys spread over the sample (the first is the baseline), a missing key, NULL.

    Different rows take different paths through the code (grades, statuses, NULL columns), so
    several existing keys are worth more than one; ``spread`` of them, evenly spaced.
    """
    if not existing:
        return []
    count = min(spread, len(existing))
    picks = sorted({round(i * (len(existing) - 1) / max(count - 1, 1)) for i in range(count)})
    last = existing[-1]
    missing = last + 1000 if isinstance(last, (int, Decimal)) and not isinstance(last, bool) else None
    values = [Value("valid", existing[i]) for i in picks]
    if missing is not None:
        values.append(Value("missing_key", missing))
    values.append(Value("null", None))
    return values


# ---------------------------------------------------------------- keys

def key_columns(obj: IRObject, columns: Mapping[str, Iterable[str]]) -> dict[str, tuple[str, str]]:
    """{parameter: (table, column)} for each IN parameter the object compares to a column.

    ``columns`` is {table: its column names} for the tables in the upload. Only the tables
    the object reads or writes count; a column found in several of them takes the first,
    in the object's own reads-then-writes order (sorted, so the choice is stable).
    """
    masked = mask_oracle(obj.source_code)
    tables = sorted({key_of_reference(t) for t in {*obj.reads_tables, *obj.writes_tables}})
    found: dict[str, tuple[str, str]] = {}
    for param in obj.params:
        if param.mode is ParamMode.OUT:
            continue
        name = re.escape(param.name)
        pattern = re.compile(rf"(?:\b\w+\.)?\b(\w+)\s*=\s*{name}\b|\b{name}\s*=\s*(?:\w+\.)?(\w+)\b", re.I)
        for match in pattern.finditer(masked):
            column = (match.group(1) or match.group(2)).lower()
            owner = next((t for t in tables if column in {c.lower() for c in columns.get(t, ())}), None)
            if owner:
                found[param.name] = (owner, column)
                break
    return found


# ---------------------------------------------------------------- cases

def plain(value: Any) -> Any:
    """A sampled value as the generator uses it: whole numbers as int (as the golden tests bind
    them, so a key read from Oracle and one read from PostgreSQL give the same case), dates as
    datetime."""
    if isinstance(value, Decimal) and value == value.to_integral_value():
        return int(value)
    if isinstance(value, Decimal):   # 85000.50 from PostgreSQL, 85000.5 from Oracle: one value
        return value.normalize()
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return dt.datetime(value.year, value.month, value.day)
    return value


def _key(inputs: dict[str, Any]) -> str:
    return json.dumps(_canon(inputs), sort_keys=True)


def _case_id(obj: IRObject, category: str, inputs: dict[str, Any], fixtures: dict | None = None) -> str:
    form = {"o": obj.object_id, "i": _canon(inputs)}
    if fixtures:
        form["f"] = _canon(fixtures)
    digest = hashlib.sha256(json.dumps(form, sort_keys=True).encode())
    return f"m2-{obj.name.lower()}-{category}-{digest.hexdigest()[:8]}"


def _months_after(day: dt.datetime, months: int) -> dt.datetime:
    """Oracle's ADD_MONTHS for a last day of a month: the last day of the month ``months`` later."""
    return _month_end(_months_later(day, months))


def date_fixture_cases(
    obj: IRObject, columns: Mapping[str, Any], keys: Mapping[str, tuple[tuple[str, ...], set]], data: DataSample,
    offsets: Iterable[int], baseline: dict[str, Any],
) -> list[tuple[str, dict[str, Any], dict[str, list[dict[str, Any]]]]]:
    """(category, inputs, fixture rows): a row dated where ADD_MONTHS of a short month's last day lands.

    For each ``ADD_MONTHS(x, k)`` in the object, each date column of a table it reads and each run
    month in BOUNDARY_RUN_MONTHS: the run date is that month's last day (28th, 29th or 30th), and a
    copy of the table's template row is dated ADD_MONTHS(that day, k), the 31st or last day Oracle
    gives. Arithmetic that is not month-end to month-end (an interval, ``day >= 30``) lands a day
    or more earlier, so a comparison against that date changes. The copy gets a new primary key
    and keeps every other value of the template (status, foreign keys, NOT NULL columns).
    """
    date_params = [p.name for p in obj.params if p.mode is not ParamMode.OUT and _DATE.match(p.oracle_type.strip())]
    found = []
    for table, column in date_columns(obj, columns):
        template = data.rows.get(table)
        primary, unique = keys.get(table, ((), set()))
        if not template or len(primary) != 1 or unique or not date_params:
            continue   # no template, a composite key or other unique columns: not in this draft
        (pk,) = primary
        existing = [v for v in data.of(table, pk) if isinstance(v, int)]
        if not existing:
            continue
        next_key = max(existing) + FIXTURE_KEY_OFFSET
        for k in sorted(set(offsets)):
            for year, month in BOUNDARY_RUN_MONTHS:
                run = _month_end(dt.datetime(year, month, 1))
                row = {**template, pk: next_key, column: _months_after(run, k)}
                next_key += 1
                found.append(("month_end", {**baseline, **{p: run for p in date_params}}, {table: [row]}))
    return found


def cases_for_object(
    obj: IRObject,
    columns: Mapping[str, Iterable[str]],
    data: DataSample,
    *,
    seed: int = DEFAULT_SEED,
    per_object: int = DEFAULT_PER_OBJECT,
    table_keys: Mapping[str, tuple[tuple[str, ...], set]] | None = None,
    details: Mapping[str, Mapping[str, tuple[str, bool]]] | None = None,
) -> list[TestCase]:
    """The generated cases for one function, procedure or view (empty for any other object)."""
    if obj.type == ObjectType.VIEW:
        return view_cases(obj, data, seed=seed, details=details or {}, table_keys=table_keys or {})
    if obj.type not in ROUTINES:
        return []
    keys = key_columns(obj, columns)
    masked = mask_oracle(obj.source_code)
    offsets = [int(k.replace(" ", "")) for k in _ADD_MONTHS.findall(masked)]
    data_dates = [d for t, c in date_columns(obj, columns) for d in data.of(t, c)]
    params = [p for p in obj.params if p.mode is not ParamMode.OUT]
    domains: dict[str, list[Value]] = {}
    for param in params:
        if param.name in keys:
            domains[param.name] = key_values(data.of(*keys[param.name])) or type_values(param_type(obj, param, columns))
        else:
            kind = param_type(obj, param, columns)
            domains[param.name] = type_values(kind)
            if _DATE.match(kind.strip()):
                domains[param.name] += date_values_from_data(data_dates, offsets)
    frozen = FROZEN_NOW if _CLOCK.search(masked) else None
    baseline = {name: values[0].value for name, values in domains.items()}

    chosen: list[tuple[str, bool, dict[str, Any]]] = [("valid", True, dict(baseline))]
    seen = {_key(baseline)}

    def add(category: str, in_contract: bool, inputs: dict[str, Any]) -> None:
        key = _key(inputs)
        if key not in seen:
            seen.add(key)
            chosen.append((category, in_contract, inputs))

    for name, values in domains.items():          # one parameter at a time
        for value in values[1:]:
            add(value.category, value.in_contract, {**baseline, name: value.value})

    draw = random.Random(seed ^ int(hashlib.sha256(obj.object_id.encode()).hexdigest()[:8], 16)).random
    names = list(domains)
    attempts, singles = 0, len(chosen)
    # seeded pairs: at least MIN_PAIRS, then until the object has per_object cases
    while (len(chosen) < per_object or len(chosen) - singles < MIN_PAIRS) and len(names) >= 2 and attempts < 200:
        attempts += 1
        a, b = names[int(draw() * len(names))], names[int(draw() * len(names))]
        if a == b:
            continue
        a, b = sorted((a, b))
        va = domains[a][int(draw() * len(domains[a]))]
        vb = domains[b][int(draw() * len(domains[b]))]
        add("combination", va.in_contract and vb.in_contract, {**baseline, a: va.value, b: vb.value})

    cases = []
    for category, in_contract, inputs in chosen:
        cases.append(TestCase(
            test_id=_case_id(obj, category, inputs), object_id=obj.object_id,
            description=f"generated ({category})", inputs=inputs, frozen_now=frozen, origin="rule",
            generation=GenerationInfo(generator_version=GENERATOR_VERSION, seed=seed, category=category,
                                      in_contract=in_contract)))
    for category, inputs, fixtures in date_fixture_cases(obj, columns, table_keys or {}, data, offsets, baseline):
        cases.append(TestCase(
            test_id=_case_id(obj, category, inputs, fixtures), object_id=obj.object_id,
            description=f"generated ({category}, fixture row)", inputs=inputs, fixture_rows=fixtures,
            frozen_now=frozen, origin="rule",
            generation=GenerationInfo(generator_version=GENERATOR_VERSION, seed=seed, category=category,
                                      rule="ADD_MONTHS", in_contract=True)))
    return cases


def generate(
    objects: Iterable[IRObject],
    columns: Mapping[str, Iterable[str]],
    data: DataSample,
    *,
    seed: int = DEFAULT_SEED,
    per_object: int = DEFAULT_PER_OBJECT,
) -> dict[str, list[TestCase]]:
    """{object_id: its generated cases}, objects in object_id order."""
    objects = list(objects)
    keys, details = table_keys(objects), column_details(objects)
    generated = {o.object_id: cases_for_object(o, columns, data, seed=seed, per_object=per_object, table_keys=keys,
                                               details=details)
                 for o in sorted(objects, key=lambda o: o.object_id) if o.type in GENERATED_TYPES}
    ids = [c.test_id for cases in generated.values() for c in cases]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:   # an 8-hex digest clash: never let one case's recorded answer stand for another's
        raise ValueError(f"generated test_ids collide: {', '.join(twice)}")
    return generated


def keys_in_use(objects: Iterable[IRObject], generated: Mapping[str, list[TestCase]], data: DataSample,
                exists) -> dict[str, str]:
    """{test_id: why}: cases whose 'missing' key or fixture-row key is in the database after all.

    ``exists(table, column, value) -> bool`` asks the database the cases will run on. Such a case
    would not test what it says (a missing key that exists), or its fixture INSERT would fail
    with a duplicate key on both engines and the case would pass without running the object.
    The recorder refuses to record while any exist; the run leaves them out, listed.
    """
    objects = list(objects)
    by_id, columns, keys = {o.object_id: o for o in objects}, columns_of(objects), table_keys(objects)
    found = {}
    for object_id, cases in generated.items():
        params = key_columns(by_id[object_id], columns)
        for case in cases:
            for name, (table, column) in params.items():
                value = case.inputs.get(name)
                if (case.generation.category == "missing_key" and value is not None
                        and value not in data.of(table, column) and exists(table, column, value)):
                    found[case.test_id] = f"the missing key {table}.{column} = {value} exists"
            for table, rows in case.fixture_rows.items():
                primary, unique = keys.get(table, ((), set()))
                if len(primary) != 1 or unique:
                    # the generator makes no rows for such tables; if one appears, fail closed
                    found[case.test_id] = (f"a fixture row for {table}, whose key cannot be checked "
                                           "(a composite or missing primary key, or other unique columns)")
                    continue
                for row in rows:
                    if exists(table, primary[0], row[primary[0]]):
                        found[case.test_id] = f"the fixture key {table}.{primary[0]} = {row[primary[0]]} exists"
    return found


def column_details(objects: Iterable[IRObject]) -> dict[str, dict[str, tuple[str, bool]]]:
    """{table: {column: (Oracle type, nullable)}}; a primary key column is never nullable."""
    from app.migration.prepared_target import oracle_tables

    tables = oracle_tables([o.source_code for o in objects if o.type == ObjectType.TABLE])
    return {name.lower(): {c.name.lower(): (c.oracle_type, not c.not_null and c.name not in t.primary_key)
                           for c in t.columns.values()}
            for name, t in sorted(tables.items())}


def _fits(value: str, oracle_type: str) -> bool:
    length = _LENGTH.search(oracle_type)
    return length is None or len(value) <= int(length.group(1))


def view_cases(
    obj: IRObject, data: DataSample, *, seed: int, details: Mapping[str, Mapping[str, tuple[str, bool]]],
    table_keys: Mapping[str, tuple[tuple[str, ...], set]],
) -> list[TestCase]:
    """A view's cases: the view as it stands, then one added row per data edge (step B2).

    Rows are compared as a set (no ORDER BY: a view has no order). Each added row is a copy of
    the read table's template row with a new key, and one change: a nullable column NULL, a
    text column holding a quote, or (``SYS_CONNECT_BY_PATH(col, 'sep')`` in the view) ``col``
    holding the separator itself. No row makes a cycle, and no value breaks a column's length.
    """
    raw = obj.source_code
    separators = {(c.lower(), sep) for c, sep in _CONNECT_BY_PATH.findall(raw)}
    variants: list[tuple[str, str | None, dict]] = [("valid", None, {})]
    for table in sorted({key_of_reference(t) for t in obj.reads_tables}):
        template, cols = data.rows.get(table), details.get(table, {})
        primary, unique = table_keys.get(table, ((), set()))
        existing = [v for v in data.of(table, primary[0]) if isinstance(v, int)] if len(primary) == 1 else []
        if not template or not existing or unique:
            continue
        (pk,) = primary
        next_key = max(existing) + FIXTURE_KEY_OFFSET
        changes: list[tuple[str, str | None, dict]] = []
        for column, (_kind, nullable) in cols.items():
            if nullable and template.get(column) is not None:   # already NULL in the template: nothing new
                changes.append(("null", None, {column: None}))
        for column, (kind, _nullable) in cols.items():
            if _TEXT.match(kind.upper()) and column != pk and _fits("O'Brien", kind):
                changes.append(("boundary", None, {column: "O'Brien"}))
        for column, sep in sorted(separators):
            value = f"Fixture{sep}Name"
            if column in cols and _fits(value, cols[column][0]):
                changes.append(("separator", "SYS_CONNECT_BY_PATH", {column: value}))
        for category, rule, change in changes:
            variants.append((category, rule, {table: [{**template, pk: next_key, **change}]}))
            next_key += 1
    cases = []
    for category, rule, fixtures in variants:
        cases.append(TestCase(
            test_id=_case_id(obj, category, {}, fixtures), object_id=obj.object_id,
            description=f"generated ({category}{', fixture row' if fixtures else ''})", fixture_rows=fixtures,
            origin="rule", generation=GenerationInfo(generator_version=GENERATOR_VERSION, seed=seed,
                                                     category=category, rule=rule, in_contract=True)))
    return cases


def table_keys(objects: Iterable[IRObject]) -> dict[str, tuple[tuple[str, ...], set]]:
    """{table: (primary key columns, unique column sets)} from the upload's CREATE TABLE statements."""
    from app.migration.prepared_target import oracle_tables

    tables = oracle_tables([o.source_code for o in objects if o.type == ObjectType.TABLE])
    return {name.lower(): (tuple(c.lower() for c in t.primary_key), {tuple(u) for u in t.unique})
            for name, t in sorted(tables.items())}


def columns_of(objects: Iterable[IRObject]) -> dict[str, dict[str, str]]:
    """{table: {column: Oracle type}} from the upload's CREATE TABLE statements."""
    from app.migration.prepared_target import oracle_tables

    tables = oracle_tables([o.source_code for o in objects if o.type == ObjectType.TABLE])
    return {name.lower(): {c.name.lower(): c.oracle_type for c in t.columns.values()}
            for name, t in sorted(tables.items())}


def date_columns(obj: IRObject, columns: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The DATE and TIMESTAMP columns of the tables the object reads, when it has a DATE parameter
    and month arithmetic (ADD_MONTHS) to put that data on; otherwise none (nothing is sampled)."""
    if not any(p.mode is not ParamMode.OUT and _DATE.match(p.oracle_type.strip()) for p in obj.params):
        return []
    if not _ADD_MONTHS.search(mask_oracle(obj.source_code)):
        return []
    found = []
    for table in sorted({key_of_reference(t) for t in obj.reads_tables}):
        types = columns.get(table) or {}
        if isinstance(types, Mapping):
            found += [(table, c) for c, kind in sorted(types.items()) if _DATE.match(str(kind).upper())]
    return found


def sample_columns(objects: Iterable[IRObject]) -> list[tuple[str, str]]:
    """The (table, column) pairs whose data the generator needs: key columns and date columns."""
    objects = list(objects)
    columns = columns_of(objects)
    keys = table_keys(objects)
    needed = set()
    for o in objects:
        if o.type in ROUTINES:
            needed |= {*key_columns(o, columns).values(), *date_columns(o, columns)}
            # a fixture row's new key is placed above the largest one: sample the primary key too
            needed |= {(t, keys[t][0][0]) for t, _ in date_columns(o, columns) if len(keys.get(t, ((),))[0]) == 1}
        elif o.type == ObjectType.VIEW:
            needed |= {(t, keys[t][0][0]) for t in _view_tables(o) if len(keys.get(t, ((),))[0]) == 1}
    return sorted(needed)


def _view_tables(obj: IRObject) -> list[str]:
    return sorted({key_of_reference(t) for t in obj.reads_tables})


def template_tables(objects: Iterable[IRObject]) -> list[str]:
    """The tables a fixture row copies a template row from: those with a date column on ADD_MONTHS."""
    objects = list(objects)
    columns = columns_of(objects)
    found = {t for o in objects if o.type in ROUTINES for t, _ in date_columns(o, columns)}
    found |= {t for o in objects if o.type == ObjectType.VIEW for t in _view_tables(o)}
    return sorted(found & set(columns))


def sample_data(cursor, pairs: Iterable[tuple[str, str]], rows: int = DATA_SAMPLE_ROWS,
                templates: Mapping[str, tuple[tuple[str, ...], list[str]]] | None = None) -> DataSample:
    """Read the sample from a DB-API cursor (Oracle when recording; the same SQL runs on PostgreSQL).

    Each column's sample is its ``rows`` distinct values from BOTH ends: the lowest half and the
    highest half, so the largest key and the newest date are always in it. The generator's
    missing key (largest + 1000) and fixture keys (largest + 2000 on) build on the largest
    value; a sample of only the lowest values made both land on real rows in any table with
    more distinct keys than the sample (Aarsh's review, 24 Nov). ``keys_in_use`` checks it again.

    ``templates`` = {table: (its primary key, its columns in DDL order)}: the first row by primary
    key is read for each. Names come from the parsed DDL and are checked as identifiers before use.
    """
    from app.validation.table_diff import check_identifier
    from app.validation.table_names import oracle_table

    if int(rows) < 1:
        raise ValueError(f"a data sample needs at least 1 value per column, not {rows}")
    # the highest half first: with an odd count (rows=1 included) the largest value is never left out
    high, low = (int(rows) + 1) // 2, int(rows) // 2
    values = {}
    for table, column in pairs:
        t, c = oracle_table(table), check_identifier(column)    # HR.EMPLOYEES for key hr.employees
        found: set[Any] = set()
        for direction, count in (("ASC", low), ("DESC", high)):
            if count:
                cursor.execute(f"SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL ORDER BY {c} {direction} "
                               f"FETCH FIRST {count} ROWS ONLY")
                found |= {plain(r[0]) for r in cursor.fetchall()}
        values[f"{table.lower()}.{c.lower()}"] = tuple(sorted(found))
    found = {}
    for table, (primary, cols) in sorted((templates or {}).items()):
        names = [check_identifier(c) for c in cols]
        order = ", ".join(check_identifier(c) for c in primary)
        cursor.execute(f"SELECT {', '.join(names)} FROM {oracle_table(table)} ORDER BY {order} "
                       "FETCH FIRST 1 ROWS ONLY")
        row = cursor.fetchone()
        if row is not None:
            found[table.lower()] = {c.lower(): plain(v) for c, v in zip(names, row, strict=True)}
    return DataSample(values, found)


def templates_for(objects: Iterable[IRObject]) -> dict[str, tuple[tuple[str, ...], list[str]]]:
    """What sample_data needs to read the template rows: {table: (primary key, columns in DDL order)}."""
    objects = list(objects)
    columns, keys = columns_of(objects), table_keys(objects)
    return {t: (keys[t][0], list(columns[t])) for t in template_tables(objects) if keys.get(t, ((),))[0]}


_INSERT = re.compile(r"\bINSERT\s+INTO\s+((?:\w+\.)?\w+)\s*(?:\(([^)]*)\))?\s*(VALUES\s*\(|SELECT\b)", re.I)
_UPDATE_SET = re.compile(r"\bUPDATE\s+((?:\w+\.)?\w+)\s+SET\s+(.*?)(?:\bWHERE\b|;)", re.I | re.S)
_NEW_ASSIGN = re.compile(r":\s*NEW\s*\.\s*(\w+)\s*:=\s*([^;]+);", re.I)
_SELECT_INTO_NEW = re.compile(r"\bSELECT\s+(.*?)\s+INTO\s+((?::\s*NEW\s*\.\s*\w+\s*,?\s*)+)\s*FROM\b", re.I | re.S)
_IDENTITY = re.compile(r"\bGENERATED\s+(?:ALWAYS|BY\s+DEFAULT(?:\s+ON\s+NULL)?)\s+AS\s+IDENTITY\b", re.I)
_NOISE = re.compile(r"\.\s*NEXTVAL\b|\bNEXTVAL\s*\(|" + _CLOCK.pattern, re.I)


_QUOTED_IDENTIFIER = re.compile(r'"([A-Za-z_][A-Za-z0-9_$#]*)"')


def _code(obj: IRObject) -> str:
    """The object's code for pattern matching: comments out, strings masked (``'x'``), and
    quoted identifiers unquoted (``"LOGS"."ID"`` reads as ``LOGS.ID``). Names are compared in
    lower case everywhere in the tool, so a mixed-case quoted name (``"Id"``) is one known limit."""
    return _QUOTED_IDENTIFIER.sub(r"\1", mask_oracle(obj.source_code))


def _split_top(text: str, start: int) -> list[str]:
    """The comma-separated items of the parenthesised list that opens just before ``start``."""
    items, depth, current = [], 1, []
    for ch in text[start:]:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                break
        if ch == "," and depth == 1:
            items.append("".join(current))
            current = []
        else:
            current.append(ch)
    items.append("".join(current))
    return items


def _select_items(text: str) -> list[str]:
    """The top-level comma-separated items of a SELECT list (up to its FROM, or the end)."""
    return _split_top(text + ")", 0)


def _table_columns(objects: list[IRObject]) -> dict[str, list[str]]:
    from app.migration.prepared_target import oracle_tables

    tables = oracle_tables([o.source_code for o in objects if o.type == ObjectType.TABLE])
    return {name.lower(): [c.name.lower() for c in t.columns.values()] for name, t in tables.items()}


def filled_columns(objects: Iterable[IRObject], pattern: re.Pattern[str]) -> list[tuple[str, str]]:
    """(table, column) for each place where the code fills a column from a value that ``pattern`` finds, with
    the forms and limits that noise_columns names. A column filled in two places is listed twice."""
    from app.migration.prepared_target import oracle_tables

    objects = list(objects)
    table_columns = _table_columns(objects)
    found: list[tuple[str, str]] = []

    def mark(table: str, column: str) -> None:
        found.append((table.lower(), column.strip().lower()))

    for obj in objects:
        if obj.type == ObjectType.TABLE:
            continue
        code = _code(obj)
        for match in _INSERT.finditer(code):
            table = key_of_reference(match.group(1))
            columns = ([c.strip().lower() for c in match.group(2).split(",")] if match.group(2)
                       else table_columns.get(table, []))
            if match.group(3).upper().startswith("VALUES"):
                values = _split_top(code, match.end())
            else:
                tail = code[match.end():]
                stop = re.search(r"\bFROM\b|;", tail, re.I)
                values = _select_items(tail[: stop.start() if stop else len(tail)])
            for column, value in zip(columns, values, strict=False):
                if pattern.search(value):
                    mark(table, column)
        for match in _UPDATE_SET.finditer(code):
            for assignment in _split_top(match.group(2) + ")", 0):
                column, _, value = assignment.partition("=")
                if value and pattern.search(value):
                    mark(key_of_reference(match.group(1)), column)
        if obj.type == ObjectType.TRIGGER and obj.trigger is not None:

            table = key_of_object(obj.trigger.table)
            for column, value in _NEW_ASSIGN.findall(code):
                if pattern.search(value):
                    mark(table, column)
            for items, targets in _SELECT_INTO_NEW.findall(code):
                names = [t.split(".")[-1] for t in re.findall(r":\s*NEW\s*\.\s*\w+", targets, re.I)]
                for column, value in zip(names, _select_items(items), strict=False):
                    if pattern.search(value):
                        mark(table, column)
    tables = oracle_tables([o.source_code for o in objects if o.type == ObjectType.TABLE])
    for name, table in tables.items():
        for column in table.columns.values():
            if column.default and pattern.search(column.default):
                mark(name, column.name)
    return found


def identity_columns(objects: Iterable[IRObject]) -> list[tuple[str, str]]:
    """(table, column) for each IDENTITY column, from each CREATE TABLE's column list."""
    found = []
    for obj in objects:
        if obj.type != ObjectType.TABLE:
            continue
        code = _code(obj)
        body = re.search(r"\bCREATE\s+TABLE\s+(?:\w+\.)?(\w+)\s*\(", code, re.I)
        if body:
            for definition in _split_top(code, body.end()):
                words = definition.split()
                if words and _IDENTITY.search(definition):
                    found.append((key_of_object(obj.object_id), words[0].lower()))
    return found


def noise_columns(objects: Iterable[IRObject]) -> dict[str, set[str]]:
    """{table: columns whose values differ run to run}, from the upload itself (step B3).

    A column is noise when the code fills it from a sequence (``seq.NEXTVAL``) or the clock
    (SYSDATE and the like): in an INSERT (with or without a column list, ... VALUES or ...
    SELECT), an UPDATE ... SET, a trigger's ``:NEW.col := ...`` or ``SELECT ... INTO :NEW.col``,
    or the table's own DDL (a DEFAULT, an IDENTITY column). Sequences are not rolled back, and
    the clock moves; the comparator leaves these columns out. Comments, strings, hints and
    schema names are handled, and quoted names are unquoted.

    Not supported (pattern matching, not a full Oracle parser): mixed-case quoted names (read
    in lower case, as everywhere in the tool); the clock or a sequence reaching a column through
    a variable (``v := SYSDATE; INSERT ... VALUES (v)``); MERGE; INSERT ALL; dynamic SQL. When
    one of these makes a recording unstable, the recorder's two-pass check refuses it.
    """
    objects = list(objects)
    found: dict[str, set[str]] = {}

    def mark(table: str, column: str) -> None:
        found.setdefault(table.lower(), set()).add(column.strip().lower())

    for table, column in [*filled_columns(objects, _NOISE), *identity_columns(objects)]:
        mark(table, column)
    return {t: found[t] for t in sorted(found)}


def case_set_hash(cases: Iterable[TestCase]) -> str:
    """One hash for a generated set: ids and canonical forms, in order (as generators.case_set_hash)."""
    form = {"cases": [[c.test_id, canonical_form(c)] for c in cases]}
    return hashlib.sha256(json.dumps(form, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# ---------------------------------------------------------------- the Oracle recording

CORPUS_FORMAT = "m2-draft-3"
HEADER_KEYS = ("format", "generator_version", "seed", "per_object", "case_set_hash", "sources", "data_sample")


def source_hashes(sources: Mapping[str, str]) -> dict[str, str]:
    """SHA-256 of each source file's text, CRLF normalised to LF (a Windows checkout hashes the same)."""
    return {name: hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()
            for name, text in sorted(sources.items())}


def encode_sample(data: DataSample) -> dict[str, Any]:
    from app.validation.edge_corpus import _encode

    return {"values": {k: _encode(list(v)) for k, v in sorted(data.values.items())},
            "rows": {t: _encode(dict(r)) for t, r in sorted(data.rows.items())}}


def decode_sample(encoded: Mapping[str, Any]) -> DataSample:
    from app.validation.edge_corpus import _decode

    return DataSample({k: tuple(_decode(v)) for k, v in encoded["values"].items()},
                      {t: _decode(r) for t, r in encoded.get("rows", {}).items()})


def expected_header(cases: Iterable[TestCase], *, seed: int, per_object: int, sources: Mapping[str, str],
                    data: DataSample) -> dict[str, Any]:
    cases = list(cases)
    return {"format": CORPUS_FORMAT, "generator_version": GENERATOR_VERSION, "seed": seed, "per_object": per_object,
            "case_set_hash": case_set_hash(cases), "case_count": len(cases), "sources": source_hashes(sources),
            "data_sample": encode_sample(data)}


def stale_reason(header: Mapping[str, Any], results, expected: Mapping[str, Any]) -> str | None:
    """Why a recording can't judge the current cases (None if it can). Replay fails closed on it."""
    from app.validation.edge_corpus import results_digest

    for key in HEADER_KEYS:
        if header.get(key) != expected.get(key):
            return (f"recording header {key!r} differs from the current generator, sources or data; "
                    "re-record it on Oracle (scripts/record_generic.py)")
    if header.get("results_sha256") != results_digest(results):
        return "the recorded results do not match their checksum (changed after recording); re-record it"
    return None


def all_cases(generated: Mapping[str, list[TestCase]]) -> list[TestCase]:
    """Every generated case, objects in object_id order (the order the recording hashes)."""
    return [c for object_id in sorted(generated) for c in generated[object_id]]
