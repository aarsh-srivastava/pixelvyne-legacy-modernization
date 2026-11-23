"""Generic test generation from each object's signature and data (M2 prototype, step A).

DRAFT, written before the M2 proposal is approved: functions and procedures only. Views,
triggers, package-state reset and the other noise rules are steps B and C. The choices the
proposal leaves open (budget per object, out-of-contract limits) are parameters here.

For every function and procedure the cases come from three things the analysis has:

* the signature: each IN parameter's declared Oracle type gives a list of values
  (``type_values``), each labelled with a coverage category;
* the tables it reads and writes, and the columns of those tables (Oracle DDL);
* a sample of the source data (``DataSample``): a parameter the object compares to a column
  (``WHERE emp_id = p_emp_id``) gets an existing key, a missing key and NULL.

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

GENERATOR_VERSION = "m2.0-draft"
DEFAULT_SEED = 2_000_011
DEFAULT_PER_OBJECT = 12          # A6 asks for at least 10 (open question 1 in the proposal)
MIN_PAIRS = 3                    # seeded pairs every object with two or more parameters gets
KEY_SPREAD = 8                   # existing keys tried per key parameter, spread over the sorted sample
DATA_SAMPLE_ROWS = 50            # distinct values sampled per column
FROZEN_NOW = dt.datetime(2024, 6, 14, 10, 30, 0)   # for objects that read SYSDATE and the like

ROUTINES = (ObjectType.FUNCTION, ObjectType.PROCEDURE)
_NUMERIC = re.compile(r"^(NUMBER|INTEGER|INT|PLS_INTEGER|BINARY_INTEGER|SMALLINT|DECIMAL|FLOAT|BINARY_DOUBLE|"
                      r"BINARY_FLOAT|NATURAL|POSITIVE)\b", re.I)
_INTEGRAL = re.compile(r"^(INTEGER|INT|PLS_INTEGER|BINARY_INTEGER|SMALLINT|NATURAL|POSITIVE)\b", re.I)
_TEXT = re.compile(r"^(VARCHAR2|VARCHAR|NVARCHAR2|CHAR|NCHAR|CLOB)\b", re.I)
_DATE = re.compile(r"^(DATE|TIMESTAMP)\b", re.I)
_ADD_MONTHS = re.compile(r"\bADD_MONTHS\s*\([^;]*?,\s*(-?\s*\d+)\s*\)", re.I)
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
    tables = [t.split(".")[-1].lower() for t in sorted({*obj.reads_tables, *obj.writes_tables})]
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
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return dt.datetime(value.year, value.month, value.day)
    return value


def _key(inputs: dict[str, Any]) -> str:
    return json.dumps(_canon(inputs), sort_keys=True)


def _case_id(obj: IRObject, category: str, inputs: dict[str, Any]) -> str:
    digest = hashlib.sha256(json.dumps({"o": obj.object_id, "i": _canon(inputs)}, sort_keys=True).encode())
    return f"m2-{obj.name.lower()}-{category}-{digest.hexdigest()[:8]}"


def cases_for_object(
    obj: IRObject,
    columns: Mapping[str, Iterable[str]],
    data: DataSample,
    *,
    seed: int = DEFAULT_SEED,
    per_object: int = DEFAULT_PER_OBJECT,
) -> list[TestCase]:
    """The generated cases for one function or procedure (empty for any other object)."""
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
            domains[param.name] = key_values(data.of(*keys[param.name])) or type_values(param.oracle_type)
        else:
            domains[param.name] = type_values(param.oracle_type)
            if _DATE.match(param.oracle_type.strip()):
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
    return {o.object_id: cases_for_object(o, columns, data, seed=seed, per_object=per_object)
            for o in sorted(objects, key=lambda o: o.object_id) if o.type in ROUTINES}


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
    for table in sorted({t.split(".")[-1].lower() for t in obj.reads_tables}):
        types = columns.get(table) or {}
        if isinstance(types, Mapping):
            found += [(table, c) for c, kind in sorted(types.items()) if _DATE.match(str(kind).upper())]
    return found


def sample_columns(objects: Iterable[IRObject]) -> list[tuple[str, str]]:
    """The (table, column) pairs whose data the generator needs: key columns and date columns."""
    objects = list(objects)
    columns = columns_of(objects)
    needed = {pair for o in objects if o.type in ROUTINES
              for pair in [*key_columns(o, columns).values(), *date_columns(o, columns)]}
    return sorted(needed)


def sample_data(cursor, pairs: Iterable[tuple[str, str]], rows: int = DATA_SAMPLE_ROWS) -> DataSample:
    """Read the sample from a DB-API cursor (Oracle when recording; the same SQL runs on PostgreSQL).

    Names come from the parsed DDL and are checked as identifiers before use.
    """
    from app.validation.table_diff import check_identifier

    values = {}
    for table, column in pairs:
        t, c = check_identifier(table), check_identifier(column)
        cursor.execute(f"SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL ORDER BY {c} "
                       f"FETCH FIRST {int(rows)} ROWS ONLY")
        values[f"{t.lower()}.{c.lower()}"] = tuple(plain(r[0]) for r in cursor.fetchall())
    return DataSample(values)


def case_set_hash(cases: Iterable[TestCase]) -> str:
    """One hash for a generated set: ids and canonical forms, in order (as generators.case_set_hash)."""
    form = {"cases": [[c.test_id, canonical_form(c)] for c in cases]}
    return hashlib.sha256(json.dumps(form, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# ---------------------------------------------------------------- the Oracle recording

CORPUS_FORMAT = "m2-draft-1"
HEADER_KEYS = ("format", "generator_version", "seed", "per_object", "case_set_hash", "sources", "data_sample")


def source_hashes(sources: Mapping[str, str]) -> dict[str, str]:
    """SHA-256 of each source file's text, CRLF normalised to LF (a Windows checkout hashes the same)."""
    return {name: hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()
            for name, text in sorted(sources.items())}


def encode_sample(data: DataSample) -> dict[str, Any]:
    from app.validation.edge_corpus import _encode

    return {k: _encode(list(v)) for k, v in sorted(data.values.items())}


def decode_sample(encoded: Mapping[str, Any]) -> DataSample:
    from app.validation.edge_corpus import _decode

    return DataSample({k: tuple(_decode(v)) for k, v in encoded.items()})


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
