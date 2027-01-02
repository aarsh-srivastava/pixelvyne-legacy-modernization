"""A seeded generator of Oracle uploads for randomised pipeline tests. No database, no clock.

``generate(seed)`` returns an :class:`Upload`: tables (each with a primary key, sometimes a foreign
key), sequences, views (also on views and with function columns), functions, procedures, one package
and row triggers, with real dependencies between them, optionally split over several files and with
a second Oracle schema (``hr``) mapped to ``hr_target``. Everything comes from ``random.Random(seed)``
and is kept in tuples, so the same seed always gives the same upload, byte for byte.

The grammar is deliberately small, so that every upload is valid Oracle by construction:

* every table has the columns ``id NUMBER(6) PRIMARY KEY, amount NUMBER(10,2) NOT NULL,
  label VARCHAR2(30)`` and maybe ``ref_id NUMBER(6) REFERENCES <earlier table> (id)``;
* every routine takes ``p_n IN NUMBER``; functions return a NUMBER and only read (so views and SQL may
  call them); procedures write with INSERT/UPDATE and call procedures; values flow through local
  variables, so no function is ever called inside DML on the table it reads;
* objects only use objects created before them, so the files, read in name order, create everything
  in a valid order and there is no cycle;
* a row trigger never reads its own table (no ORA-04091), and the table an AFTER trigger writes has no
  trigger and no foreign key, so triggers never cascade;
* package members have names no standalone routine has, so an unqualified call inside the package
  can only mean the sibling member.

Controlled faults (``Step.fault``) break exactly one reference each, in one of three ways:

* ``missing``: a table, view, sequence, function, procedure or package member that is not uploaded;
* ``wrong``: an uploaded object of the wrong kind (a sequence read as a table, a procedure called as
  a function, a function called as a procedure, a table called as a function), an object named in
  the wrong schema (``hr.tab1`` or ``hr.fn2`` when only ``tab1`` or ``fn2`` is uploaded, or the
  reverse), or a package's private member (in the body, not the spec) called from outside it;
* ``unchecked``: something PixelVyne cannot verify: a table named only in a dynamic SQL string
  (EXECUTE IMMEDIATE, OPEN ... FOR '...'), read over a database link, or through a synonym.

A fault may name a package created later in the upload (a forward reference): the faulty object is
invalid in Oracle anyway, and the rest of the upload stays valid.

Three things this model does not hide, but does simplify:

* Oracle compiles a package body as one unit, so a missing or wrong reference in one member makes every
  member invalid: the siblings are in ``must_not_pass``. With an unchecked reference the package may still
  compile, so its siblings are only named by :meth:`Upload.may_stop_with_package`;
* a routine that writes a trigger's table counts as using the trigger whatever the trigger's event is, as
  PixelVyne itself blocks it, so ``must_not_pass`` is stricter than Oracle for the other events;
* privileges are not written: code that uses ``hr`` objects would need grants from ``hr`` in Oracle.

An object with a fault, and everything that uses it (calls, reads, or writes the table of a trigger
that has one), directly or transitively, must never pass: :meth:`Upload.must_not_pass`.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from decimal import Decimal

from app.contracts import SourceFile, make_object_id

UPLOAD_SCHEMA = "legacy"          # settings.ORACLE_USER's default: unqualified names live here
SECOND_SCHEMA = "hr"
SECOND_TARGET = "hr_target"
LABELS = (None, "alpha", "beta", "gamma", "delta")
FAULTS = ("missing", "wrong", "unchecked")
#: How a routine is written: closed by END <name>; or END; and over several lines or on one. All are the same
#: code to Oracle. generate() uses only the first unless routine_endings is set.
ENDINGS = ("named", "plain", "one_line", "one_line_plain")
#: Every fault variant the generator can make, by fault class (the report groups by these).
VARIANTS = {
    "missing": ("missing_table", "missing_view", "missing_function", "missing_procedure", "missing_sequence",
                "missing_member", "missing_second_schema_table"),
    "wrong": ("sequence_as_table", "procedure_as_function", "function_as_procedure", "table_as_function",
              "table_in_wrong_schema", "function_in_wrong_schema", "private_member"),
    "unchecked": ("execute_immediate", "open_for_string", "dynamic_update", "database_link", "synonym"),
}


# --------------------------------------------------------------------------- the model


@dataclass(frozen=True, order=True)
class Name:
    """One Oracle object, uploaded or not. Members have ``package``."""

    kind: str                       # table, sequence, view, function, procedure, trigger, package
    schema: str
    name: str
    package: str | None = None

    @property
    def object_id(self) -> str:
        return make_object_id(self.kind, self.name, schema=self.schema, package=self.package)

    def written(self, *, here: str | None = None, bare: bool = False) -> str:
        """How code in the upload schema (inside package ``here``) names it."""
        if self.package is not None:
            if bare and self.package == here:
                return self.name
            head = self.package if self.schema == UPLOAD_SCHEMA else f"{self.schema}.{self.package}"
            return f"{head}.{self.name}"
        return self.name if self.schema == UPLOAD_SCHEMA else f"{self.schema}.{self.name}"


@dataclass(frozen=True)
class Step:
    """One statement (routines) or clause (views). ``ref`` is what it uses; ``fault`` marks a broken use."""

    op: str
    ref: Name | None = None
    seq: Name | None = None         # where an INSERT takes its id from (None: p_n or :NEW.id plus value)
    value: int = 0                  # a constant, a filter bound or an id offset
    fault: str | None = None        # None or one of FAULTS
    variant: str | None = None      # one of VARIANTS[fault]
    bare: bool = False              # a sibling package member called without its package name


@dataclass(frozen=True)
class Table:
    name: Name
    rows: tuple[tuple, ...]         # (id, amount as text, label or None, ref_id or None)
    parent: Name | None = None      # the table its ref_id references


@dataclass(frozen=True)
class Sequence:
    name: Name
    start: int


@dataclass(frozen=True)
class Routine:
    """A view, function, procedure or trigger (members of a package too)."""

    name: Name
    steps: tuple[Step, ...]
    file: int = 0
    table: Name | None = None       # a trigger's table
    timing: str = ""                # a trigger's BEFORE or AFTER
    events: tuple[str, ...] = ()    # a trigger's INSERT and/or UPDATE
    private: bool = False           # a package member only in the body, not in the spec
    ending: str = "named"           # one of ENDINGS (not for a view)


@dataclass(frozen=True)
class Package:
    name: Name
    members: tuple[Routine, ...]
    file: int = 0


@dataclass(frozen=True)
class Upload:
    seed: int
    style: str                                  # "mixed" (keywords upper), "lower" or "upper"
    schema_map: tuple[tuple[str, str], ...]
    tables: tuple[Table, ...]
    sequences: tuple[Sequence, ...]
    code: tuple[Routine | Package, ...]         # in creation order
    ddl_split: bool = False                     # the second schema's DDL in its own file
    synonyms: tuple[tuple[Name, Name], ...] = ()  # (synonym, the table it is for), in the first DDL file
    raw: tuple[tuple[str, str], ...] = ()       # hand-written files added after the code (regression cases)
    notes: tuple[str, ...] = field(default=(), compare=False)

    # ---------------------------------------------------------------- what is in it

    @property
    def map(self) -> dict[str, str]:
        return dict(self.schema_map)

    def routines(self) -> list[Routine]:
        """Every view, function, procedure and trigger, package members included, in creation order."""
        out: list[Routine] = []
        for item in self.code:
            out.extend(item.members if isinstance(item, Package) else (item,))
        return out

    def uploaded(self) -> set[Name]:
        names = {t.name for t in self.tables} | {s.name for s in self.sequences}
        names |= {r.name for r in self.routines()}
        names |= {p.name for p in self.code if isinstance(p, Package)}
        return names

    def faults(self) -> list[tuple[str, Step]]:
        """(object_id, step) for every faulty step."""
        return [(r.name.object_id, s) for r in self.routines() for s in r.steps if s.fault]

    def shadows(self) -> list[Name]:
        """Objects the faults name that are not uploaded: the target is given them (see harness)."""
        uploaded = self.uploaded()
        return sorted({s.ref for _, s in self.faults() if s.ref is not None and s.ref not in uploaded
                       and s.variant != "database_link"})

    def stand_ins(self) -> list[Name]:
        """Uploaded views and routines that must not pass. The target is given a working stand-in for each, so
        that only PixelVyne's own checks, and not a missing object in PostgreSQL, can stop what uses them."""
        bad = self.must_not_pass()
        return sorted(r.name for r in self.routines() if r.name.kind != "trigger" and r.name.object_id in bad)

    def may_stop_with_package(self) -> list[str]:
        """Objects not in must_not_pass that share a package with one that is, or use such an object: PixelVyne
        stops them where it cannot tell that Oracle compiles the package body."""
        bad, out = self.must_not_pass(), set()
        for package in (p for p in self.code if isinstance(p, Package)):
            members = {m.name.object_id for m in package.members}
            if members & bad.keys():
                out |= members - bad.keys()
        uses, size = self._uses(), 0
        while out and size != len(out):
            size = len(out)
            out |= {i for i, needs in uses.items() if needs & out and i not in bad}
        return sorted(out)

    def must_not_pass(self) -> dict[str, str]:
        """object_id -> why it must not pass: a fault of its own, or one it reaches through what it uses
        (calls, reads, the triggers of the tables it writes), directly or transitively. A package with
        such a member is included, and with a missing or wrong reference in one member every other member."""
        why: dict[str, str] = {}
        for object_id, step in self.faults():
            why.setdefault(object_id, f"{step.fault} dependency ({step.variant}) on {_shown(step.ref)}")
        for package in (p for p in self.code if isinstance(p, Package)):
            broken = sorted(m.name.object_id for m in package.members if any(s.fault in ("missing", "wrong") for s in m.steps))
            for member in package.members if broken else ():
                why.setdefault(member.name.object_id, f"Oracle refuses its package body because of {broken[0]}")
        uses = self._uses()
        changed = True
        while changed:
            changed = False
            for object_id, needs in uses.items():
                if object_id in why:
                    continue
                bad = sorted(n for n in needs if n in why)
                if bad:
                    why[object_id] = f"uses {bad[0]}, which must not pass"
                    changed = True
        for package in (p for p in self.code if isinstance(p, Package)):
            bad = sorted(m.name.object_id for m in package.members if m.name.object_id in why)
            if bad:
                why.setdefault(package.name.object_id, f"its member {bad[0]} must not pass")
        return why

    def _uses(self) -> dict[str, set[str]]:
        """object_id -> object_ids it uses (only uploaded ones; faulty steps are counted as faults)."""
        uploaded = {n.object_id for n in self.uploaded()}
        triggers: dict[str, set[str]] = {}
        for r in self.routines():
            if r.name.kind == "trigger":
                triggers.setdefault(r.table.object_id, set()).add(r.name.object_id)
        uses: dict[str, set[str]] = {}
        for r in self.routines():
            needs = uses.setdefault(r.name.object_id, set())
            for step in r.steps:
                for ref in (step.ref, step.seq):
                    if ref is not None and ref.object_id in uploaded:
                        needs.add(ref.object_id)
                if step.op in WRITES and step.ref is not None:
                    needs |= triggers.get(step.ref.object_id, set())
        return uses

    # ---------------------------------------------------------------- the files

    def files(self) -> list[tuple[str, str]]:
        """(name, text) in creation order: DDL first, then code; names sort in that order."""
        def ddl(schema: str) -> str:
            parts = [_render_table(t) for t in self.tables if t.name.schema == schema]
            parts += [_render_sequence(s) for s in self.sequences if s.name.schema == schema]
            parts += [f"CREATE SYNONYM {syn.written()} FOR {target.written()};\n" for syn, target in self.synonyms
                      if syn.schema == schema]
            return "\n".join(parts)

        files: list[tuple[str, str]] = []
        if self.ddl_split:
            files.append(("01_tables.sql", ddl(UPLOAD_SCHEMA)))
            if any(t.name.schema == SECOND_SCHEMA for t in self.tables) or \
                    any(s.name.schema == SECOND_SCHEMA for s in self.sequences):
                files.append(("02_hr_tables.sql", ddl(SECOND_SCHEMA)))
        else:
            files.append(("01_tables.sql", "\n".join(x for x in (ddl(UPLOAD_SCHEMA), ddl(SECOND_SCHEMA)) if x)))
        by_file: dict[int, list[str]] = {}
        for item in self.code:
            by_file.setdefault(item.file, []).append(_render(item))
        for index in sorted(by_file):
            files.append((f"{10 + index:02d}_code.sql", "\n".join(by_file[index])))
        return [(name, _styled(text, self.style)) for name, text in files if text.strip()] + list(self.raw)

    def sources(self, order: list[int] | None = None) -> list[SourceFile]:
        files = self.files()
        if order is not None:
            files = [files[i] for i in order]
        return [SourceFile.of(name, text) for name, text in files]

    # ---------------------------------------------------------------- tests and data

    def test_cases(self) -> dict[str, list[dict]]:
        """object_id -> test case fields (TestCase keyword arguments without object_id)."""
        out: dict[str, list[dict]] = {}
        for index, r in enumerate(self.routines()):
            if r.name.schema != UPLOAD_SCHEMA:
                continue
            test_id = f"rz-{index:02d}"
            kind = r.name.kind
            if kind == "function":
                cases = [dict(test_id=test_id, inputs={"p_n": 3})]
            elif kind == "procedure":
                cases = [dict(test_id=test_id, inputs={"p_n": 2})]
            elif kind == "view":
                cases = [dict(test_id=test_id, order_by=["id"])]
            else:
                cases = [dict(test_id=test_id, action=trigger_action(r))]
            for case in cases:
                case.update(description="randomised upload", origin="rule")
            out[r.name.object_id] = cases
        return out

    def actions(self) -> list[str]:
        return [trigger_action(r) for r in self.routines() if r.name.kind == "trigger"]


WRITES = ("insert", "update", "audit")
#: Each kind of id has its own range: seed rows 1..6, trigger probes 900, INSERTs p_n + 1000 * k (k unique in
#: the upload), sequences from 100000 (300000 in hr, 400000 for a missing one in the target), audit rows
#: :NEW.id + 500000. One INSERT without a sequence that is reached twice in one test (a procedure called both
#: directly and through another, as pr18 of seed 251) does repeat its id: ORA-00001, and the same on PostgreSQL.
AUDIT_OFFSET = 500000


def trigger_action(trigger: Routine) -> str:
    table = trigger.table.name
    if "INSERT" in trigger.events:
        return f"INSERT INTO {table} (id, amount, label) VALUES (900, 7.5, 'probe')"
    return f"UPDATE {table} SET amount = amount + 1 WHERE id = 1"


def _shown(name: Name | None) -> str:
    return "?" if name is None else f"{name.kind} {name.written()}"


# --------------------------------------------------------------------------- rendering


def _styled(text: str, style: str) -> str:
    if style == "lower":
        return text.lower()
    if style == "upper":
        return text.upper()
    return text


def _render_table(t: Table) -> str:
    lines = ["  id      NUMBER(6)     PRIMARY KEY", "  amount  NUMBER(10,2)  NOT NULL", "  label   VARCHAR2(30)"]
    if t.parent is not None:
        lines.append(f"  ref_id  NUMBER(6)     REFERENCES {t.parent.written()} (id)")
    return f"CREATE TABLE {t.name.written()} (\n" + ",\n".join(lines) + "\n);\n"


def _render_sequence(s: Sequence) -> str:
    return f"CREATE SEQUENCE {s.name.written()} START WITH {s.start} INCREMENT BY 1;\n"


def _render(item: Routine | Package) -> str:
    if isinstance(item, Package):
        return _render_package(item)
    if item.name.kind == "view":
        return _render_view(item)
    if item.name.kind == "trigger":
        return _render_trigger(item)
    return _render_routine(item) + "/\n"


def _relation(step: Step) -> str:
    if step.variant == "database_link":
        return f"{step.ref.written()}@remote_link"
    return step.ref.written()


def _render_view(v: Routine) -> str:
    steps = {s.op: s for s in v.steps}
    source = steps["from"]
    amount, label = "a.amount", "a.label"
    joins, where = "", ""
    if "join" in steps:
        joins = f" JOIN {_relation(steps['join'])} b ON b.id = a.id"
        amount, label = "a.amount + b.amount", "b.label"
    if "fncol" in steps:
        amount = f"{amount} + {steps['fncol'].ref.written()}(a.id)"
    if "filter" in steps:
        where = f"\n WHERE a.amount > {steps['filter'].value}"
    return (f"CREATE OR REPLACE VIEW {v.name.written()} AS\n"
            f"SELECT a.id, {amount} AS amount, {label} AS label\n  FROM {_relation(source)} a{joins}{where};\n")


VALUE_OPS = ("count", "sum", "call", "const", "dyn_select", "open_for")


def _body(r: Routine, *, here: str | None, indent: str) -> tuple[list[str], list[str]]:
    """(declarations, statements) of a function, procedure or trigger."""
    trigger = r.name.kind == "trigger"
    bound, arg = ("3", "1") if trigger else ("p_n", "p_n")
    decls, stmts, values = [], [], []
    for k, s in enumerate(r.steps, start=1):
        if s.op not in VALUE_OPS:
            continue
        v = f"v{k}"
        decls.append(f"{v} NUMBER;")
        values.append(v)
        if s.op in ("count", "sum"):
            if s.ref.kind == "sequence":       # the wrong-kind fault: a sequence read as a table
                stmts.append(f"SELECT COUNT(*) INTO {v} FROM {_relation(s)};")
                continue
            what = "COUNT(*)" if s.op == "count" else "NVL(SUM(amount), 0)"
            stmts.append(f"SELECT {what} INTO {v} FROM {_relation(s)} WHERE id <= {bound};")
        elif s.op == "call":
            stmts.append(f"{v} := {s.ref.written(here=here, bare=s.bare)}({arg});")
        elif s.op == "const":
            stmts.append(f"{v} := {s.value};")
        elif s.op == "dyn_select":
            stmts.append(f"EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM {s.ref.written()}' INTO {v};")
        elif s.op == "open_for":
            decls.append(f"c{k} SYS_REFCURSOR;")
            stmts += [f"OPEN c{k} FOR 'SELECT COUNT(*) FROM {s.ref.written()}';", f"FETCH c{k} INTO {v};",
                      f"CLOSE c{k};"]
    if r.name.kind == "function":
        stmts.append(f"RETURN {' + '.join(values) or '0'};")
        return decls, stmts
    decls.append("v_total NUMBER := 0;")
    if values:
        stmts.append(f"v_total := {' + '.join(values)};")
    for s in r.steps:
        if s.op == "insert":
            ident = f"{s.seq.written()}.NEXTVAL" if s.seq else f"p_n + {s.value}"
            stmts.append(f"INSERT INTO {s.ref.written()} (id, amount, label) VALUES ({ident}, v_total, 'gen');")
        elif s.op == "update":
            stmts.append(f"UPDATE {s.ref.written()} SET amount = amount + v_total WHERE id = p_n;")
        elif s.op == "callproc":
            stmts.append(f"{s.ref.written(here=here, bare=s.bare)}(p_n);")
        elif s.op == "dyn_update":
            stmts.append(f"EXECUTE IMMEDIATE 'UPDATE {s.ref.written()} SET amount = amount + 1 WHERE id = :1' "
                         "USING p_n;")
        elif s.op == "set_new":
            stmts.append(":NEW.amount := :NEW.amount + v_total;")
        elif s.op == "audit":
            ident = f"{s.seq.written()}.NEXTVAL" if s.seq else f":NEW.id + {s.value}"
            stmts.append(f"INSERT INTO {s.ref.written()} (id, amount, label) "
                         f"VALUES ({ident}, :NEW.amount + v_total, 'audit');")
    return decls, stmts


def _closed(lines: list[str], r: Routine, indent: str = "") -> str:
    """The routine's text with its END, as ``r.ending`` says."""
    lines = [*lines, f"{indent}END;" if r.ending in ("plain", "one_line_plain") else f"{indent}END {r.name.name};"]
    if r.ending.startswith("one_line"):
        return indent + " ".join(line.strip() for line in lines) + "\n"
    return "\n".join(lines) + "\n"


def _render_routine(r: Routine, *, here: str | None = None, indent: str = "") -> str:
    kind = r.name.kind.upper()
    head = f"{indent}{kind} {r.name.name if here else r.name.written()} (p_n IN NUMBER)"
    if r.name.kind == "function":
        head += " RETURN NUMBER"
    decls, stmts = _body(r, here=here, indent=indent)
    lines = [("" if here else "CREATE OR REPLACE ") + head + " AS"]
    lines += [f"{indent}  {d}" for d in decls]
    lines.append(f"{indent}BEGIN")
    lines += [f"{indent}  {s}" for s in stmts]
    return _closed(lines, r, indent)


def _render_trigger(t: Routine) -> str:
    decls, stmts = _body(t, here=None, indent="")
    lines = [f"CREATE OR REPLACE TRIGGER {t.name.written()}",
             f"{t.timing} {' OR '.join(t.events)} ON {t.table.written()}", "FOR EACH ROW", "DECLARE"]
    lines += [f"  {d}" for d in decls]
    lines.append("BEGIN")
    lines += [f"  {s}" for s in stmts]
    return _closed(lines, t) + "/\n"


def _render_package(p: Package) -> str:
    name = p.name.name
    spec = [f"CREATE OR REPLACE PACKAGE {name} AS"]
    for m in p.members:
        if m.private:
            continue
        if m.name.kind == "function":
            spec.append(f"  FUNCTION {m.name.name} (p_n IN NUMBER) RETURN NUMBER;")
        else:
            spec.append(f"  PROCEDURE {m.name.name} (p_n IN NUMBER);")
    spec.append(f"END {name};\n/\n")
    body = [f"CREATE OR REPLACE PACKAGE BODY {name} AS"]
    body += [_render_routine(m, here=name, indent="  ") for m in p.members]
    body.append(f"END {name};\n/\n")
    return "\n".join(spec) + "\n" + "\n".join(body)


# --------------------------------------------------------------------------- generation


class _Builder:
    """Draws one upload. Every choice goes through ``self.rng`` in a fixed order."""

    def __init__(self, seed: int):
        self.seed = seed
        self.rng = random.Random(seed)
        self.counter = 0
        self.missing_counter = 90
        self.offsets = 0            # each INSERT without a sequence gets its own id range (p_n + 1000 * k)

    def next_offset(self) -> int:
        self.offsets += 1
        return 1000 * self.offsets

    def next_index(self) -> int:
        self.counter += 1
        return self.counter

    def missing_name(self, kind: str, prefix: str, schema: str = UPLOAD_SCHEMA, package: str | None = None) -> Name:
        self.missing_counter += 1
        return Name(kind, schema, f"{prefix}{self.missing_counter}", package)

    def build(self) -> Upload:
        rng = self.rng
        second = rng.random() < 0.45
        style = rng.choice(("mixed", "mixed", "lower", "upper"))
        schema_map = ((UPLOAD_SCHEMA, "public"),) + (((SECOND_SCHEMA, SECOND_TARGET),) if second else ())

        tables: list[Table] = []
        for schema, count in ((UPLOAD_SCHEMA, rng.randint(2, 4)), (SECOND_SCHEMA, rng.randint(1, 2) if second else 0)):
            for _ in range(count):
                name = Name("table", schema, f"tab{self.next_index()}")
                earlier = [t for t in tables if t.name.schema == schema]
                parent = rng.choice(earlier) if earlier and rng.random() < 0.3 else None
                rows = []
                for i in range(1, rng.randint(2, 6) + 1):
                    amount = Decimal(rng.randint(0, 9999)) / 100
                    ref_id = rng.choice([None, *[row[0] for row in parent.rows]]) if parent else None
                    rows.append((i, f"{amount:.2f}", rng.choice(LABELS), ref_id))
                tables.append(Table(name, tuple(rows), parent.name if parent else None))
        sequences = [Sequence(Name("sequence", UPLOAD_SCHEMA, f"seq{self.next_index()}"), rng.choice((100000, 200000)))
                     for _ in range(rng.randint(0, 2))]
        if second and rng.random() < 0.5:
            sequences.append(Sequence(Name("sequence", SECOND_SCHEMA, f"seq{self.next_index()}"), 300000))

        self.tables, self.sequences = tables, sequences
        self.code: list[Routine | Package] = []
        self.trigger_tables: set[Name] = set()     # tables with a trigger (one each)
        self.audit_tables: set[Name] = set()       # tables an AFTER trigger writes (never get a trigger)
        files = rng.randint(1, 3)
        count = rng.randint(3, 9)
        for position in range(count):
            file = min(files - 1, position * files // count)
            kind = rng.choices(("function", "view", "procedure", "trigger", "package"), (5, 2, 3, 1, 1))[0]
            if kind == "package" and any(isinstance(c, Package) for c in self.code):
                kind = "function"
            item = getattr(self, f"make_{kind}")(file)
            if item is not None:
                self.code.append(item)
        if not any(r.name.kind == "function" for r in self._routines()):
            self.code.append(self.make_function(files - 1))
        upload = Upload(self.seed, style, schema_map, tuple(tables), tuple(sequences), tuple(self.code),
                        ddl_split=second and rng.random() < 0.5)
        upload = self.add_faults(upload, rng.choice((0, 1, 1, 1, 2)))
        if any(m.private for p in upload.code if isinstance(p, Package) for m in p.members) and rng.random() < 0.35:
            upload = self.add_fault(upload, force="private_member")     # rare among the other variants
        return upload

    # ---------------------------------------------------------------- what code may use

    def _routines(self) -> list[Routine]:
        out = []
        for item in self.code:
            out.extend(item.members if isinstance(item, Package) else (item,))
        return out

    def relations(self, *, avoid: Name | None = None) -> list[Name]:
        """Tables and views code may read (not ``avoid``, nor anything that reads it)."""
        names = [t.name for t in self.tables] + [r.name for r in self._routines() if r.name.kind == "view"]
        return [n for n in names if avoid is None or avoid not in self.reads(n)]

    def functions(self, *, avoid: Name | None = None, package: str | None = None) -> list[Name]:
        return [r.name for r in self._routines() if r.name.kind == "function" and r.name.schema == UPLOAD_SCHEMA
                and not r.private and (avoid is None or avoid not in self.reads(r.name))]

    def procedures(self) -> list[Name]:
        return [r.name for r in self._routines() if r.name.kind == "procedure"]

    def reads(self, name: Name) -> set[Name]:
        """Every table ``name`` reads, transitively (itself for a table)."""
        if name.kind == "table":
            return {name}
        found: set[Name] = set()
        routine = next((r for r in self._routines() if r.name == name), None)
        for step in routine.steps if routine else ():
            if step.ref is not None and step.ref.kind in ("table", "view", "function"):
                found |= self.reads(step.ref)
        return found

    # ---------------------------------------------------------------- objects

    def value_steps(self, *, avoid: Name | None = None, members: list[Name] = ()) -> list[Step]:
        rng = self.rng
        steps = []
        for _ in range(rng.randint(1, 3)):
            choice = rng.choice(("count", "sum", "call", "call", "const"))
            if choice in ("count", "sum"):
                steps.append(Step(choice, rng.choice(self.relations(avoid=avoid))))
            elif choice == "call" and (self.functions(avoid=avoid) or members):
                options = [*self.functions(avoid=avoid), *members]
                ref = rng.choice(options)
                steps.append(Step("call", ref, bare=ref in members and rng.random() < 0.5))
            else:
                steps.append(Step("const", value=rng.randint(1, 50)))
        return steps

    def make_function(self, file: int, *, package: str | None = None, members: list[Name] = ()) -> Routine:
        index = self.next_index()
        name = Name("function", UPLOAD_SCHEMA, f"m{index}" if package else f"fn{index}", package)
        return Routine(name, tuple(self.value_steps(members=[m for m in members if m.kind == "function"])), file)

    def make_procedure(self, file: int, *, package: str | None = None, members: list[Name] = ()) -> Routine:
        rng = self.rng
        index = self.next_index()
        name = Name("procedure", UPLOAD_SCHEMA, f"m{index}" if package else f"pr{index}", package)
        steps = self.value_steps(members=[m for m in members if m.kind == "function"]) if rng.random() < 0.7 else []
        writable = [t.name for t in self.tables if t.name.schema == UPLOAD_SCHEMA]
        for _ in range(rng.randint(1, 2)):
            if rng.random() < 0.5:
                seqs = [s.name for s in self.sequences]
                seq = rng.choice(seqs) if seqs and rng.random() < 0.7 else None
                steps.append(Step("insert", rng.choice(writable), seq=seq, value=self.next_offset()))
            else:
                steps.append(Step("update", rng.choice(writable)))
        callable_ = [*self.procedures(), *[m for m in members if m.kind == "procedure"]]
        if callable_ and rng.random() < 0.4:
            ref = rng.choice(callable_)
            steps.append(Step("callproc", ref, bare=ref in members and rng.random() < 0.5))
        return Routine(name, tuple(steps), file)

    def make_view(self, file: int) -> Routine:
        rng = self.rng
        name = Name("view", UPLOAD_SCHEMA, f"vw{self.next_index()}")
        steps = [Step("from", rng.choice(self.relations()))]
        if rng.random() < 0.3:
            steps.append(Step("join", rng.choice(self.relations())))
        if rng.random() < 0.5:
            steps.append(Step("filter", value=rng.randint(0, 60)))
        if self.functions() and rng.random() < 0.3:
            steps.append(Step("fncol", rng.choice(self.functions())))
        return Routine(name, tuple(steps), file)

    def make_trigger(self, file: int) -> Routine | None:
        rng = self.rng
        free = [t.name for t in self.tables if t.name.schema == UPLOAD_SCHEMA
                and t.name not in self.trigger_tables and t.name not in self.audit_tables]
        if not free:
            return None
        table = rng.choice(free)
        name = Name("trigger", UPLOAD_SCHEMA, f"trg{self.next_index()}")
        events = rng.choice((("INSERT",), ("UPDATE",), ("INSERT", "UPDATE")))
        steps = self.value_steps(avoid=table) if rng.random() < 0.8 else []
        audit = [t.name for t in self.tables if t.name.schema == UPLOAD_SCHEMA and t.name != table
                 and t.name not in self.trigger_tables and t.parent is None
                 and not any(o.parent == t.name for o in self.tables)]
        if audit and rng.random() < 0.5:
            target = rng.choice(audit)
            seqs = [s.name for s in self.sequences if s.name.schema == UPLOAD_SCHEMA]
            steps.append(Step("audit", target, seq=rng.choice(seqs) if seqs else None, value=AUDIT_OFFSET))
            self.audit_tables.add(target)
            timing = "AFTER"
        else:
            steps.append(Step("set_new"))
            timing = "BEFORE"
        self.trigger_tables.add(table)
        return Routine(name, tuple(steps), file, table=table, timing=timing, events=events)

    def make_package(self, file: int) -> Package:
        rng = self.rng
        package = f"pkg{self.next_index()}"
        members: list[Routine] = []
        for _ in range(rng.randint(2, 3)):
            siblings = [m.name for m in members]
            maker = self.make_function if rng.random() < 0.6 else self.make_procedure
            members.append(maker(file, package=package, members=siblings))
        if members[0].name.kind == "function" and rng.random() < 0.6:
            # only its later siblings may call it, and they call it without the package name
            private = members[0].name
            members = [replace(members[0], private=True)] + [
                replace(m, steps=tuple(replace(s, bare=True) if s.ref == private else s for s in m.steps))
                for m in members[1:]]
        return Package(Name("package", UPLOAD_SCHEMA, package), tuple(members), file)

    # ---------------------------------------------------------------- faults

    def add_faults(self, upload: Upload, count: int) -> Upload:
        for _ in range(count):
            upload = self.add_fault(upload)
        return upload

    def add_fault(self, upload: Upload, force: str | None = None) -> Upload:
        rng = self.rng
        targets = [r for r in upload.routines() if r.name.schema == UPLOAD_SCHEMA]
        if force == "private_member":
            targets = [r for r in targets if r.name.kind != "view" and r.name.package is None]
            if not targets:
                return upload
        victim = rng.choice(targets)
        fault = "wrong" if force else rng.choice(FAULTS)
        step = self.fault_step(upload, victim, fault, force)
        if step is None:
            return upload
        if step.variant == "synonym":
            upload = replace(upload, synonyms=upload.synonyms + ((step.ref, self.synonym_for),))
        if victim.name.kind == "view":
            # a view's broken reference replaces its source (or its function column)
            steps = tuple(s for s in victim.steps if s.op != step.op) + (step,)
        else:
            position = rng.randint(0, len(victim.steps))
            steps = victim.steps[:position] + (step,) + victim.steps[position:]
        return _replace_routine(upload, victim, replace(victim, steps=steps))

    def fault_step(self, upload: Upload, victim: Routine, fault: str, force: str | None = None) -> Step | None:
        rng = self.rng
        kind = victim.name.kind
        uploaded = upload.uploaded()
        tables = [t.name for t in upload.tables]
        here = victim.table          # a trigger must not read its own table, even through a fault
        readable = [t for t in tables if t != here]
        procs = [r.name for r in upload.routines() if r.name.kind == "procedure" and r.name != victim.name
                 and r.name.package is None]
        functions = [r.name for r in upload.routines() if r.name.kind == "function" and r.name.package is None
                     and r.name != victim.name]
        seqs = [s.name for s in upload.sequences]
        packages = [p for p in upload.code if isinstance(p, Package)]
        second = SECOND_SCHEMA in upload.map
        read_op = "from" if kind == "view" else rng.choice(("count", "sum"))
        options: list[tuple[str, Step]] = []
        if fault == "missing":
            options.append(("missing_table", Step(read_op, self.missing_name("table", "tab"))))
            options.append(("missing_view", Step(read_op, self.missing_name("view", "vw"))))
            call_op = "fncol" if kind == "view" else "call"
            options.append(("missing_function", Step(call_op, self.missing_name("function", "fn"))))
            if kind == "procedure":
                options.append(("missing_procedure", Step("callproc", self.missing_name("procedure", "pr"))))
                writable = [t for t in tables if t.schema == UPLOAD_SCHEMA]
                options.append(("missing_sequence", Step("insert", rng.choice(writable),
                                                         seq=self.missing_name("sequence", "seq"),
                                                         value=self.next_offset())))
            if packages and kind != "view":
                pkg = rng.choice(packages).name.name
                options.append(("missing_member", Step("call", self.missing_name("function", "m", package=pkg))))
            if second:
                options.append(("missing_second_schema_table",
                                Step(read_op, self.missing_name("table", "tab", schema=SECOND_SCHEMA))))
        elif fault == "wrong":
            if seqs:
                options.append(("sequence_as_table", Step(read_op, rng.choice(seqs))))
            if kind != "view":
                if procs:
                    options.append(("procedure_as_function", Step("call", rng.choice(procs))))
                if readable:
                    options.append(("table_as_function", Step("call", rng.choice(readable))))
                if kind == "procedure" and functions:
                    options.append(("function_as_procedure", Step("callproc", rng.choice(functions))))
            if second:
                swapped = []
                for t in readable:
                    other = SECOND_SCHEMA if t.schema == UPLOAD_SCHEMA else UPLOAD_SCHEMA
                    moved = Name("table", other, t.name)
                    if moved not in uploaded:
                        swapped.append(moved)
                if swapped:
                    options.append(("table_in_wrong_schema", Step(read_op, rng.choice(swapped))))
                if functions and kind != "view":
                    moved = Name("function", SECOND_SCHEMA, rng.choice(functions).name)
                    options.append(("function_in_wrong_schema", Step("call", moved)))
            private = [m.name for p in packages for m in p.members if m.private and p.name.name != victim.name.package
                       and here not in self.reads(m.name)]          # a trigger's own table: ORA-04091 as well
            if private and kind != "view":
                options += [("private_member", Step("call", rng.choice(private)))] * 3     # rare otherwise
        else:
            if readable:
                if kind != "view":
                    options.append(("execute_immediate", Step("dyn_select", rng.choice(readable))))
                    options.append(("open_for_string", Step("open_for", rng.choice(readable))))
                options.append(("database_link", Step(read_op, rng.choice(readable))))
            writable = [t for t in tables if t.schema == UPLOAD_SCHEMA]
            if kind == "procedure":
                options.append(("dynamic_update", Step("dyn_update", rng.choice(writable))))
            if readable:
                options.append(("synonym", Step(read_op, self.missing_name("table", "syn"))))
        if force:
            options = [o for o in options if o[0] == force]
        if not options:
            return None
        variant, step = rng.choice(options)
        if variant == "synonym":
            self.synonym_for = rng.choice([t for t in readable if t.schema == UPLOAD_SCHEMA] or readable)
        return replace(step, fault=fault, variant=variant)


def _replace_routine(upload: Upload, old: Routine, new: Routine) -> Upload:
    code = []
    for item in upload.code:
        if isinstance(item, Package):
            item = replace(item, members=tuple(new if m == old else m for m in item.members))
        elif item == old:
            item = new
        code.append(item)
    return replace(upload, code=tuple(code))


def generate(seed: int, *, routine_endings: bool = False) -> Upload:
    """The upload for ``seed``: always the same one.

    ``routine_endings=True`` gives the same upload with its routines written in every way of ENDINGS. The
    choice has its own random numbers, so it changes nothing else. It is off by default: the parser loses
    package members written that way (OC-33) until #68 is merged (docs/randomised-testing.md)."""
    upload = _Builder(seed).build()
    if not routine_endings:
        return upload
    rng = random.Random(f"routine endings {seed}")

    def ended(item):
        if isinstance(item, Package):
            return replace(item, members=tuple(ended(m) for m in item.members))
        return item if item.name.kind == "view" else replace(item, ending=rng.choice(ENDINGS))
    return replace(upload, code=tuple(ended(item) for item in upload.code))
