"""Random uploads that use names no object id can hold ("My Table"), and what in them reaches such a name.

``upload(seed)`` first draws objects and the relations between them (who reads, changes, calls or references
whom), then writes them as Oracle source in one of many spellings. ``Upload.reached`` follows the relations it
drew, never the text, and shares no code with app.parsers.unsupported_names.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

#: Where Oracle's grammar takes a name from outside the code, {n} being a quoted name. In a declaration ...
DECLARED = (
    "{v} {n};", "{v} NUMBER := {n}(1);", "{v} NUMBER := {n};", "{v} NUMBER := pk.{n};", "{v} {n}.id%TYPE;", "{v} {n}.t0.id%TYPE;",
    "{v} CONSTANT NUMBER := {n}.c;", '{v} {n}."Id"%TYPE;', "{v} {n}.t_rec;", "TYPE {v} IS TABLE OF {n} INDEX BY PLS_INTEGER;",
    "TYPE {v} IS RECORD (a NUMBER, b {n});", "SUBTYPE {v} IS {n};", "TYPE {v} IS REF CURSOR RETURN {n}%ROWTYPE;",
    "CURSOR {v} IS SELECT {n}(id) c FROM t0;", "CURSOR {v}(a {n}.t) IS SELECT 1 c FROM t0;", "{v} t0@{n}%ROWTYPE;",
    "CURSOR {v} RETURN {n}%ROWTYPE IS SELECT id FROM t0;", "{v} NUMBER DEFAULT NVL({n}.f(1), 0);",
    "PROCEDURE {v}(a {n}) IS BEGIN NULL; END;", "FUNCTION {v} RETURN {n} IS BEGIN RETURN NULL; END;",
    "PROCEDURE {v} IS BEGIN {n}; END;", "PROCEDURE {v}(a NUMBER := {n}) IS BEGIN NULL; END;")
#: ... and in a statement.
STATED = (
    "{n};", "{n}(1);", "{n}.p;", "legacy.{n}(v);", "v := {n};", "v := {n}(1) + 1;", "v := {n}.c;", "v := 1 + {n}.f(v);", "{n}.g := 1;",
    'DELETE {n}."EMPLOYEES";', "DELETE FROM {n}.t0;", "UPDATE ({n}) SET id = 1;", "UPDATE {n}.t0 SET id = 1;", "UPDATE t0 SET id = {n};",
    "UPDATE t0 SET id = {n}(id), x = 1;", "INSERT INTO t0 (id) VALUES ({n});", "INSERT INTO t0 (id) SELECT {n}(1) FROM dual;",
    "INSERT INTO ({n}) VALUES (1);", "DELETE FROM t0@{n};", "DELETE FROM t0 WHERE id = {n};", "DELETE FROM t0 WHERE {n}.f(id) = 1;",
    "DELETE FROM t0 a WHERE EXISTS (SELECT 1 FROM {n} b WHERE b.id = a.id);", "SELECT {n} INTO v FROM dual;",
    "SELECT MAX({n}(id)) INTO v FROM t0;", "SELECT id INTO v FROM t0 ORDER BY {n};", "SELECT CAST(id AS {n}) INTO v FROM t0;",
    "SELECT 1 INTO v FROM t0 a, {n};", "SELECT 1 INTO v FROM t0 a JOIN t0 b ON a.id = b.id, {n} c;", "SELECT 1 INTO v FROM TABLE({n}(1));",
    "SELECT 1 INTO v FROM ONLY ({n});", "SELECT 1 INTO v FROM t0 a WHERE a.id IN (1, {n});",
    "SELECT 1 INTO v FROM (({n} a JOIN t0 b ON 1 = 1));",
    "SELECT {n}.NEXTVAL INTO v FROM dual;", "SELECT 1 INTO v FROM t0 GROUP BY {n}(id);", "SELECT 1 INTO v FROM t0 PARTITION ({n});",
    "MERGE INTO t0 a USING {n} b ON (a.id = b.id) WHEN MATCHED THEN UPDATE SET a.x = 1;", "IF {n} THEN NULL; END IF;",
    "IF v = 1 THEN {n}; ELSE NULL; END IF;", "CASE v WHEN {n} THEN NULL; ELSE NULL; END CASE;", "WHILE {n}(1) LOOP NULL; END LOOP;",
    "FOR i IN 1..{n} LOOP NULL; END LOOP;", "FOR i IN {n} LOOP NULL; END LOOP;", "FOR i IN {n}.c LOOP NULL; END LOOP;",
    "LOOP EXIT WHEN {n}(1); END LOOP;", "OPEN {n}.c;", "RAISE {n}.e;", "BEGIN NULL; EXCEPTION WHEN {n}.e THEN NULL; END;",
    "LOCK TABLE t0, {n} IN SHARE MODE;", "dbms_output.put_line({n});", "DECLARE a {n}; BEGIN NULL; END;",
    "v := CASE WHEN v = 1 THEN {n} ELSE 2 END;",
    "SELECT 1 INTO v FROM t0 a, (SELECT {n}.c FROM dual) b;", "SELECT 1 INTO v FROM t0 START WITH id = 1 CONNECT BY PRIOR id = {n};")
#: The same name as the code's own, in a block of its own just before: it says nothing about the use after it.
DECOYS = ("DECLARE {n} NUMBER; BEGIN {n} := 1; END;", "FOR {n} IN 1..2 LOOP v := {n}; END LOOP;", "SELECT 1 {n} INTO v FROM dual;",
          "SELECT {n}.id INTO v FROM t0 {n};", "<<{n}>> LOOP EXIT {n}; END LOOP {n};",
          "DECLARE CURSOR a({n} NUMBER) IS SELECT {n} c FROM dual; BEGIN OPEN a({n} => 1); END;",
          "FOR r IN (SELECT id AS {n} FROM t0 ORDER BY {n}) LOOP v := 1; END LOOP;")
#: A use from outside ({e}) around, before or after a statement ({q}) that has the same name as its own: Oracle ends
#: an alias with its SQL statement and a declaration with its block.
AROUND = (
    "IF {e} = 1 THEN {q} END IF;", "IF v = 1 THEN {q} ELSIF {e} = 1 THEN {q} END IF;", "CASE {e} WHEN 1 THEN {q} ELSE NULL; END CASE;",
    "CASE WHEN {e} = 1 THEN {q} END CASE;", "FOR i IN 1..{e} LOOP {q} END LOOP;", "WHILE {e} = 1 LOOP {q} END LOOP;", "{q} v := {e};",
    "v := {e}; {q}", "LOOP {q} EXIT WHEN {e} = 1; END LOOP;", "BEGIN {q} EXCEPTION WHEN OTHERS THEN v := {e}; END;",
    "v := CASE WHEN {e} = 1 THEN 1 END; {q}", "FOR r IN (SELECT id FROM t0 {n}) LOOP v := {e}; END LOOP;",
    "FOR r IN (SELECT id {n} FROM t0) LOOP v := {e}; END LOOP;", "FORALL i IN 1..{e} UPDATE t0 {n} SET {n}.id = 1;",
    "IF v = 1 THEN SELECT id INTO v FROM t0 {n}; ELSE v := {e}; END IF;",
    "FOR i IN 1..2 LOOP SELECT id INTO v FROM t0 {n}; v := {e}; END LOOP;")
OWN_USE = ("{n}.c", "{n}(1)", "{n}.f(1)")
#: The same inside one SQL statement: {n}.c stands where Oracle does not see the alias.
OUT_OF_SIGHT = (
    "INSERT INTO t0 (SELECT 1, {n} FROM dual);", "INSERT INTO t0 (id) (SELECT {n}.c FROM dual);", "INSERT INTO t0 {n} (id) VALUES ({n}.c);",
    "INSERT INTO t0 {n} SELECT {n}.c FROM dual;", "INSERT INTO t0 (SELECT {n} FROM dual);",
    "SELECT {n}.c INTO v FROM (SELECT id FROM t0 {n}) x;", "SELECT 1 INTO v FROM t0 a WHERE id IN (SELECT 1 FROM t0 {n}) AND {n}.c = 1;",
    "SELECT id INTO v FROM t0 {n} UNION SELECT {n}.c FROM dual;", "SELECT {n}.c INTO v FROM dual UNION ALL SELECT id FROM t0 {n};",
    "WITH w AS (SELECT {n}.c FROM dual) SELECT 1 INTO v FROM t0 {n}, w;", "SELECT 1 INTO v FROM t0 {n}, (SELECT {n}.c d FROM dual) x;",
    "MERGE INTO t0 {n} USING (SELECT {n}.c d FROM dual) x ON (1 = 1) WHEN MATCHED THEN UPDATE SET x = 1;",
    "SELECT * INTO r FROM t0 PIVOT (MAX(x) FOR {n} IN (1, 2));", "SELECT 1 INTO v FROM t0 a JOIN t0 b ON {n}.c = 1 JOIN t0 {n} ON 1 = 1;",
    "SELECT (SELECT 1 FROM t0 {n}) INTO v FROM t0 WHERE {n}.c = 1;", "DELETE FROM t0 WHERE id = (SELECT 1 FROM t0 {n}) OR {n}.c = 1;",
    "SELECT 1 INTO v FROM t0 a JOIN t0 b ON (a.id = {n}.c), t0 {n};", "SELECT 1 {n} INTO v FROM t0 WHERE {n}(1) = 1;")
#: Statements that are no object.
LOOSE = ("ALTER TABLE t0 MODIFY (id DEFAULT {n}(1));", "ALTER TABLE t0 RENAME TO {n};",
    "PROMPT keys\nALTER TABLE t0 ADD FOREIGN KEY (id) REFERENCES {n};",
         "CREATE MATERIALIZED VIEW mv AS SELECT {n}(id) c FROM t0;", "CREATE INDEX ix ON t0 ({n}(id));", "RENAME {n} TO t9;",
         "CREATE TYPE ty AS TABLE OF {n};\n/", "GRANT SELECT ON {n} TO x;", "CREATE SYNONYM sz FOR {n};",
    "INSERT INTO t0 SELECT 1 FROM {n};",
         "CREATE FORCE VIEW fv AS SELECT 1 c FROM {n};", "BEGIN\n  {n};\nEND;\n/", "COMMENT ON TABLE {n} IS 'x';", "DROP TABLE {n};",
         "CREATE GLOBAL TEMPORARY TABLE gt (a {n});", "ALTER TRIGGER {n} DISABLE;", "ANALYZE TABLE {n} COMPUTE STATISTICS;")

BAD_NAMES = ("My Table", "ORDER LINES", "a-b", "Emp.Old", "50% off", "É t", "it's", "My  Table")


@dataclass
class Item:
    #: table, view, sequence, function, procedure, trigger, package; "outside": something the upload only names
    kind: str
    name: str
    package: str | None = None
    bad: bool = False
    uses: list[Item] = field(default_factory=list)       # read, called, typed by: enough to be reached
    changes: list[tuple[Item, str]] = field(default_factory=list)       # (table or view, verb)
    parents: list[tuple[Item, str]] = field(default_factory=list)       # (table, "" / CASCADE / SET NULL)
    altered: list[tuple[Item, str]] = field(default_factory=list)       # the same, added by ALTER TABLE
    on: Item | None = None                      # a trigger's table or view
    dynamic: bool = False                       # runs SQL given as text
    members: list[Item] = field(default_factory=list)
    end_name: bool = True
    synonym: str = ""
    declared: bool = True                       # False: the upload only uses it

    @property
    def id(self) -> str:
        return f"{self.kind}:legacy.{f'{self.package}.' if self.package else ''}{self.name}".lower()


@dataclass
class Upload:
    files: dict[str, str]
    items: list[Item]                           # members included
    reached: set[str]                           # ids of what must not pass (bad names have none)
    refused: bool                               # a statement that is no object has a bad name


def _spelled(rng: random.Random, item: Item, *, own: bool = False) -> str:
    if item.synonym and not own and rng.random() < 0.3:
        return rng.choice((item.synonym, item.synonym.lower()))
    if item.bad:
        return f'"{item.name}"'
    return rng.choice((item.name.lower(), item.name, item.name.capitalize(), f'"{item.name}"', f"legacy.{item.name}",
                       item.name.lower()))


def _reached(items: list[Item]) -> set[int]:
    """The relations followed to a fixed point: positions of the items that use or reach a bad name."""
    named = {id(x) for i in items for x in (*i.uses, *(t for t, _ in i.changes), i.on, *(p for p, _ in i.parents + i.altered))}
    found = {id(i) for i in items if i.bad and (i.declared or id(i) in named)}       # the others are not in the text
    if found:
        found |= {id(i) for i in items if i.dynamic}
    while True:
        # tables whose change reaches a bad name
        hot: set[int] = set()
        before = -1
        while before != len(hot):
            before = len(hot)
            for item in items:
                if item.kind == "trigger" and id(item) in found:
                    hot.add(id(item.on))
                if item.kind == "table":
                    for parent, action in item.parents + item.altered:
                        if id(item) in found or (action and id(item) in hot):
                            hot.add(id(parent))
                if item.kind == "view" and any(id(u) in hot for u in item.uses):
                    hot.add(id(item))
        more = set()
        for item in items:
            linked = [*item.uses, *(t for t, _ in item.changes), *(p for p, _ in item.parents + item.altered)]
            if item.on is not None:
                linked.append(item.on)
            if any(id(x) in found for x in linked) or any(id(t) in hot for t, _ in item.changes):
                more.add(id(item))
            if item.kind == "package" and id(item) in found:           # its own code: every member runs it
                more |= {id(m) for m in item.members}
        if more <= found:
            return found
        found |= more


def _query(rng, item: Item, target: str = "") -> str:
    name, into = _spelled(rng, item), f" INTO {target}" if target else ""
    other = "dual d"
    return rng.choice((
        f"SELECT 1{into} FROM {name}", f"SELECT 1{into} FROM {other}, {name} t", f"SELECT 1{into} FROM/*c*/{name} x",
        f"SELECT 1{into}\n  FROM {other}\n  JOIN {name} ON 1 = 1", f"SELECT 1{into} FROM ({other} CROSS JOIN {name})",
        f"WITH w AS (SELECT 1 c FROM {name}) SELECT 1{into} FROM w", f"SELECT 1{into} FROM (SELECT 1 c FROM {name})"))


def _change(rng, item: Item, verb: str) -> str:
    name = _spelled(rng, item)
    return {"INSERT": rng.choice((f"INSERT INTO {name} (id) VALUES (1);", f"INSERT /*+ append */ INTO {name} SELECT 1 FROM dual;",
                                  f"INSERT ALL INTO {name} (id) VALUES (1) SELECT 1 FROM dual;")),
            "UPDATE": rng.choice((f"UPDATE {name} SET id = 1;", f"UPDATE {name} u SET u.id = 1 WHERE u.id = 2;",
                                  f"UPDATE (SELECT id FROM {name}) SET id = 1;")),
            "DELETE": rng.choice((f"DELETE FROM {name};", f"DELETE {name};", f"delete\n  {name} WHERE id = 1;")),
            "MERGE": f"MERGE INTO {name} m USING dual d ON (m.id = 1) WHEN MATCHED THEN UPDATE SET m.x = 1;"}[verb]


def _use(rng, item: Item) -> tuple[str, str]:
    """(a declaration, a statement) that use ``item``; one of them is empty."""
    name = _spelled(rng, item)
    if item.kind == "outside":
        own = f"g{rng.randrange(10**6)}"
        if rng.random() < 0.35:
            return rng.choice(DECLARED).format(n=name, v=own), ""
        roll = rng.random()
        if roll < 0.4:
            inner = rng.choice(DECOYS).format(n=name)
            return "", rng.choice(AROUND).format(n=name, q=inner, e=rng.choice(OWN_USE).format(n=name))
        if roll < 0.55:
            return "", rng.choice(OUT_OF_SIGHT).format(n=name)
        decoy = rng.choice(DECOYS).format(n=name) + " " if rng.random() < 0.4 else ""
        return "", decoy + rng.choice(STATED).format(n=name)
    if item.kind in ("table", "view"):
        return rng.choice((("", _query(rng, item, "v") + ";"), (f"r{rng.randrange(10**6)} {name}%ROWTYPE;", ""),
                           (f"r{rng.randrange(10**6)} {name}.id%TYPE;", ""), ("", f"LOCK TABLE {name} IN SHARE MODE;"),
                           (f"CURSOR c{rng.randrange(10**6)} IS {_query(rng, item)};", ""),
                           ("", f"FOR r IN ({_query(rng, item)}) LOOP NULL; END LOOP;")))
    if item.kind == "sequence":
        return "", rng.choice((f"v := {name}.NEXTVAL;", f"SELECT {name}.CURRVAL INTO v FROM dual;"))
    full = f"{item.package}." if item.package else ""
    if item.package and rng.random() < 0.3:
        full = full.lower()
    if item.kind == "function":
        return "", rng.choice((f"v := {full}{item.name}();", f"SELECT {full}{item.name.lower()} INTO v FROM dual;",
                               f"IF {full}{item.name}(1) > 0 THEN NULL; END IF;"))
    return "", rng.choice((f"{full}{item.name};", f"{full.lower()}{item.name.lower()}(1);"))


def _routine(rng, item: Item, head: str, pad: str = "") -> str:
    declarations, statements = ["v NUMBER;"], []
    for used in item.uses:
        declaration, statement = _use(rng, used)
        declarations += [declaration] * bool(declaration)
        statements += [statement] * bool(statement)
    statements += [_change(rng, table, verb) for table, verb in item.changes]
    if item.dynamic:
        statements.append(rng.choice(("EXECUTE IMMEDIATE 'DELETE FROM ' || v;", "OPEN rc FOR v_sql;", "DBMS_SQL.PARSE(1, v, 1);")))
    rng.shuffle(statements)
    statements = [f"IF v = 1 THEN {s} ELSE NULL; END IF;" if rng.random() < 0.2 else
                  f"BEGIN {s} EXCEPTION WHEN OTHERS THEN NULL; END;" if rng.random() < 0.2 else s for s in statements]
    if item.kind == "function":
        statements.append("RETURN CASE WHEN v = 1 THEN 1 ELSE 2 END;")
    local = f"{pad}  PROCEDURE inner_{rng.randrange(10**6)} IS BEGIN NULL; END;\n" if rng.random() < 0.15 else ""
    end = f"END {item.name.lower()};" if item.end_name else "END;"
    body = "\n".join(pad + "  " + s for s in statements or ["NULL;"])
    return (f"{head}\n" + "\n".join(pad + "  " + d for d in declarations) + f"\n{local}{pad}BEGIN\n{body}\n{pad}{end}")


def _header(item: Item, name: str) -> str:
    return f"{item.kind.upper()} {name}" + (" RETURN NUMBER" if item.kind == "function" else "")


def upload(seed: int) -> Upload:
    rng = random.Random(seed)
    items: list[Item] = []
    bads: list[Item] = []
    alters: list[str] = []
    synonyms: list[str] = []
    odds = rng.choice((0.1, 0.25, 0.5))

    def pick(kinds: tuple[str, ...]) -> Item | None:
        """An earlier item of these kinds: a bad one with ``odds``."""
        bad = [b for b in bads if b.kind in kinds]
        if bad and rng.random() < odds:
            return rng.choice(bad)
        found = [i for i in items if i.kind in kinds and not i.bad]
        return rng.choice(found) if found else None

    def some(kinds, most: int) -> list[Item]:
        return [i for _ in range(rng.randrange(most + 1)) if (i := pick(kinds)) is not None]

    for name in rng.sample(BAD_NAMES, rng.choice((1, 1, 2))):
        kind = rng.choice(("table", "table", "table", "view", "sequence"))
        bad = Item(kind, name, bad=True, declared=rng.random() < 0.5)
        bads.append(bad)
    for i in range(rng.randrange(3, 6)):
        items.append(Item("table", f"T{i}"))
    items += [Item("sequence", "SQ1")]
    items += [b for b in bads]
    if rng.random() < 0.6:
        bads.append(Item("outside", rng.choice(("My Func", "MY PKG", "x-y", "p q")), bad=True, declared=False))
        items.append(bads[-1])
    tables = [i for i in items if i.kind == "table" and i.declared]
    for table in tables:
        if not table.bad and rng.random() < 0.15:
            table.uses = some(("outside",), 1)
        others = [t for t in tables if t is not table]
        for _ in range(rng.randrange(2)):
            parent = pick(("table",))
            if parent is None or parent is table:
                parent = rng.choice(others) if others else None
            if parent is not None:
                action = rng.choice(("", "CASCADE", "SET NULL"))
                outside = table.bad or (parent.bad and rng.random() < 0.95)       # in an ALTER it refuses the upload
                (table.altered if rng.random() < 0.3 and not outside else table.parents).append((parent, action))

    def fill(item: Item) -> Item:
        item.uses = some(("table", "view", "sequence", "function", "procedure", "outside"), 2)
        item.changes = [(t, rng.choice(("INSERT", "UPDATE", "DELETE", "MERGE"))) for t in some(("table", "view"), 1)]
        return item

    for b in bads:
        if b.kind == "view" and b.declared:
            b.uses = some(("table",), 1) or [items[0]]
    for i in range(rng.randrange(6, 14)):
        roll = rng.random()
        if roll < 0.2:
            items.append(Item("view", f"V{i}", uses=some(("table", "view", "function", "outside"), 2) or [items[0]]))
        elif roll < 0.4:
            target = pick(("table", "table", "view"))
            items.append(fill(Item("trigger", f"TR{i}", on=target)))
        elif roll < 0.6:
            package = Item("package", f"PK{i}")
            if rng.random() < 0.3:                 # code of the package itself
                package.uses = some(("table", "view", "function", "outside"), 1)
            package.members = []
            for m in range(rng.randrange(1, 4)):
                member = fill(Item(rng.choice(("function", "procedure")), f"M{i}_{m}", package=package.name))
                member.end_name = rng.random() < 0.85
                earlier = [x for x in package.members if rng.random() < 0.3]
                member.uses += earlier
                package.members.append(member)
            items.append(package)
            items += package.members
        else:
            routine = fill(Item(rng.choice(("function", "procedure")), f"R{i}"))
            routine.dynamic = rng.random() < 0.05
            items.append(routine)

    for n, item in enumerate(i for i in items if i.kind in ("table", "view", "sequence")):
        if rng.random() < (0.02 if item.bad else 0.15):
            item.synonym = f"SY{n}"
            synonyms.append(f"CREATE {rng.choice(('', 'OR REPLACE ', 'PUBLIC '))}SYNONYM sy{n} FOR "
                            f"{_spelled(rng, item, own=True)};")
    # A call into a package also runs its own code; a member can be reached only that way.
    reached = _reached(items)
    source: list[str] = []
    refused = any(i.bad and i.synonym for i in items) or any(p.bad for i in items for p, _ in i.altered)
    for item in items:
        if not item.declared or item.package:          # a member is written with its package
            continue
        name = _spelled(rng, item, own=True)
        create = rng.choice(("CREATE", "CREATE OR REPLACE", "create"))
        if item.kind == "table":
            lines = ["id NUMBER(6)", "x VARCHAR2(10) DEFAULT 'a, b'"]
            for used in item.uses:
                n = _spelled(rng, used)
                lines.append(rng.choice((f"o1 {n}", f"o2 NUMBER DEFAULT {n}.NEXTVAL", f"o3 NUMBER AS ({n}(id))",
                                         f"o4 NUMBER CHECK (o4 > {n}(1))", f'"O w" {n}.ty', f"o5 NUMBER DEFAULT {n}.f")))
            for n, (parent, action) in enumerate(item.parents):
                lines.append(f"p{n} NUMBER {rng.choice(('', 'CONSTRAINT k%d ' % rng.randrange(10**6)))}REFERENCES "
                             f"{_spelled(rng, parent, own=True)} (id)" + (f" ON DELETE {action}" if action else ""))
            source.append(f"CREATE TABLE {name} (\n  " + ",\n  ".join(lines) + "\n);")
            for n, (parent, action) in enumerate(item.altered):
                alters.append(f"ALTER TABLE {_spelled(rng, item, own=True)} ADD CONSTRAINT a{rng.randrange(10**6)} FOREIGN KEY (id)\n"
                              f"  REFERENCES {_spelled(rng, parent, own=True)} (id)" + (f" ON DELETE {action}" if action else "") + ";")
        elif item.kind == "sequence":
            source.append(f"CREATE SEQUENCE {name};")
        elif item.kind == "view":
            parts = [f"SELECT {_spelled(rng, u)}(1) c FROM dual" if u.kind == "outside" else
                     _query(rng, u) if u.kind != "function" else f"SELECT {u.package + '.' if u.package else ''}{u.name}() c FROM dual"
                     for u in item.uses]
            source.append(f"{create} VIEW {name} AS\n" + "\nUNION ALL\n".join(parts) + ";")
        elif item.kind == "trigger":
            time = "INSTEAD OF" if item.on.kind == "view" else rng.choice(("BEFORE", "AFTER"))
            head = (f"{create} TRIGGER {name}\n{time} {rng.choice(('INSERT', 'UPDATE OR DELETE', 'INSERT OR UPDATE'))} ON "
                    f"{_spelled(rng, item.on, own=True)} FOR EACH ROW\nDECLARE")
            source.append(_routine(rng, item, head) + "\n/")
        elif item.kind == "package":
            own = [u for u in item.uses]
            place = rng.choice(("spec", "body", "init"))
            in_spec, in_body, init = "", "", ""
            for used in own:
                if used.kind == "outside":
                    text = f"  {rng.choice(DECLARED).format(n=_spelled(rng, used), v=f'g{rng.randrange(10**6)}')}\n"
                    text = text if place != "spec" or " IS BEGIN" not in text else f"  g{rng.randrange(10**6)} {_spelled(rng, used)};\n"
                elif used.kind == "function":
                    text = f"  g{rng.randrange(10**6)} NUMBER := {used.package + '.' if used.package else ''}{used.name}();\n"
                else:
                    text = f"  CURSOR c{rng.randrange(10**6)} IS {_query(rng, used)};\n"
                if place == "spec":
                    in_spec += text
                elif place == "body":
                    in_body += text
                else:
                    init += "  " + _use(rng, used)[1].replace("INTO v", "INTO g_v") + "\n"
            if place == "init" and own and not init.strip():
                in_body = f"  g_r {_spelled(rng, own[0])}%ROWTYPE;\n"
            spec = "".join(f"  {_header(m, m.name)};\n" for m in item.members)
            body = "\n".join(_routine(rng, m, f"  {_header(m, m.name)} IS", "  ") for m in item.members)
            source.append(f"{create} PACKAGE {name} AS\n{in_spec}{spec}END {item.name};\n/\n"
                          f"{create} PACKAGE BODY {name} AS\n  g_v NUMBER;\n{in_body}{body}\n"
                          + (f"BEGIN\n{init}" if init.strip() else "") + f"END {item.name};\n/")
        else:
            source.append(_routine(rng, item, f"{create} {_header(item, name)} IS") + "\n/")
    source += alters + synonyms
    if rng.random() < 0.08:
        refused = True
        source.append(rng.choice(LOOSE).format(n=f'"{rng.choice(BAD_NAMES)}"'))
    if rng.random() < 0.5:
        rng.shuffle(source)
    cut = rng.randrange(len(source) + 1)
    # In front of a routine such a line makes the parser cut the routine at its semicolons.
    setting = "SET DEFINE OFF\n" if source[0].startswith("CREATE TABLE") else ""
    files = {"01.sql": setting + "\n".join(source[:cut]) + "\n", "02.sql": "\n".join(source[cut:]) + "\n"}
    return Upload(files, items, {i.id for i in items if id(i) in reached and not i.bad}, refused)
