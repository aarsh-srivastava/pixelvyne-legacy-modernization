"""Random PL/SQL for OC-34, and a small interpreter that runs it by both databases' rules.

``program(seed)`` writes a procedure with random control flow (loops, labels, EXIT, CONTINUE, RETURN, RAISE,
nested blocks and handlers) and the routines and the trigger it uses. ``diverges`` runs it many times. Every
statement that can fail may fail, every condition may go either way, and each change is written to two
databases: in Oracle's a failed statement undoes itself, in PostgreSQL's a caught error also undoes everything
since the BEGIN of the block that catches it. For RETURNING INTO a variable that is too small, or for several rows, it takes the
worse case, that Oracle keeps the change (not verified). When a run ends normally and the two differ, the converted code
would have lost a change. The interpreter shares no code with app.migration.caught_errors.
"""

from __future__ import annotations

import random

TABLES = """CREATE TABLE emp (emp_id NUMBER(6) PRIMARY KEY, ename VARCHAR2(40), salary NUMBER(10,2));
CREATE TABLE log_t (id NUMBER(6), msg VARCHAR2(200));
"""
GENERAL, NO_ROW, MANY, DUP, APP = "general", "no_data_found", "too_many_rows", "dup_val_on_index", "application"
#: Statements that change nothing or one thing: text, what it does, and the errors it can raise.
SIMPLE = [
    ("UPDATE emp SET salary = 1 WHERE emp_id = p_id;", "change", (GENERAL, DUP)),
    ("INSERT INTO emp (emp_id) VALUES (p_id);", "change", (GENERAL, DUP)),
    ("DELETE FROM emp WHERE emp_id = p_id;", "change", (GENERAL,)),
    ("INSERT INTO log_t (id) VALUES (p_id);", "trigger", (GENERAL, DUP)),
    ("SELECT salary INTO v FROM emp WHERE emp_id = p_id;", "none", (GENERAL, NO_ROW, MANY)),
    ("SELECT salary INTO v FROM emp WHERE emp_id = p_id FOR UPDATE;", "change", (GENERAL, NO_ROW, MANY)),
    ("LOCK TABLE emp IN EXCLUSIVE MODE;", "change", (GENERAL,)),
    ("FORALL i IN 1..3 INSERT INTO emp (emp_id) VALUES (i);", "rows", (GENERAL, DUP)),
    ("UPDATE emp SET salary = 1 WHERE emp_id = p_id RETURNING salary INTO v;", "change", (GENERAL, DUP)),
    ("UPDATE emp SET salary = 1 WHERE salary = p_id RETURNING salary INTO v;", "late", (MANY,)),
    ("DELETE FROM emp WHERE emp_id > p_id RETURNING salary INTO v;", "late", (MANY,)),
    ("UPDATE emp SET salary = 1 WHERE emp_id = p_id RETURNING ename INTO w;", "late", (GENERAL,)),
    ("DELETE FROM emp WHERE emp_id = p_id RETURN ename INTO w;", "late", (GENERAL,)),
    ("v := v + 1;", "none", (GENERAL,)),
    ("w := 'abcdef';", "none", (GENERAL,)),
    ("v := 5;", "none", ()),
    ("w := 'abc';", "none", ()),
    ("NULL;", "none", ()),
    ("DBMS_OUTPUT.PUT_LINE('x');", "none", ()),
    ("DBMS_OUTPUT.PUT_LINE(v);", "none", ()),
]
CONDITIONS = [("p_id > 5", ()), ("v IS NULL", ()), ("(p_id = 1 OR v IS NOT NULL)", ()), ("NOT b AND v <= -2", ()),
              ("p_id / v > 1", (GENERAL,)), ("w = 1", (GENERAL,))]
HANDLERS = {"OTHERS": None, "NO_DATA_FOUND": {NO_ROW}, "DUP_VAL_ON_INDEX": {DUP, "e_dup"}, "TOO_MANY_ROWS": {MANY},
            "VALUE_ERROR": {GENERAL}, "e_own": {"e_own"}, "e_dup": {DUP, "e_dup"}}
RAISES = [("RAISE NO_DATA_FOUND;", NO_ROW), ("RAISE VALUE_ERROR;", GENERAL), ("RAISE e_own;", "e_own"),
          ("RAISE e_dup;", "e_dup"), ("RAISE_APPLICATION_ERROR(-20001, 'x');", APP)]
OWN = "e_own EXCEPTION;\n  e_dup EXCEPTION;\n  PRAGMA EXCEPTION_INIT(e_dup, -1);"


class _Writer:
    def __init__(self, rng: random.Random):
        self.rng, self.labels = rng, 0
        self.calls: list[str] = []           # what the routine being written may call
        self.function = False

    def code(self, depth: int, loops: tuple = (), handler: bool = False) -> list:
        return [self.statement(depth, loops, handler) for _ in range(self.rng.choice((1, 1, 2, 2, 3)))]

    def condition(self) -> tuple:
        if "f1" in self.calls and self.rng.random() < 0.08:
            return ("call", "f1(1) = 1", "f1")
        return ("plain", *self.rng.choice(CONDITIONS))

    def statement(self, depth: int, loops: tuple, handler: bool) -> tuple:
        rng, roll = self.rng, self.rng.random()
        if depth and roll < 0.14:
            return ("if", [(self.condition(), self.code(depth - 1, loops, handler))
                           for _ in range(rng.choice((1, 1, 2)))],
                    self.code(depth - 1, loops, handler) if rng.random() < 0.5 else None)
        if depth and roll < 0.18:
            return ("case", rng.random() < 0.5, [self.code(depth - 1, loops, handler) for _ in range(2)],
                    self.code(depth - 1, loops, handler) if rng.random() < 0.5 else None)
        if depth and roll < 0.36:
            self.labels += 1
            label = f"l{self.labels}" if rng.random() < 0.4 else None
            kind = rng.choice(("plain", "while", "for", "for", "cursor", "lock_cursor"))
            return ("loop", kind, label, self.condition(), self.code(depth - 1, (*loops, label), handler))
        if depth and roll < 0.54:
            return self.block(depth - 1, loops, handler)
        if loops and roll < 0.68:
            named = [label for label in loops if label]
            return (rng.choice(("exit", "exit", "continue")), rng.choice(named) if named and rng.random() < 0.5 else None,
                    self.condition() if rng.random() < 0.5 else None)
        if roll < 0.72:
            return ("return", rng.choice((("1", ()), ("v", ()), ("v + 1", (GENERAL,)), ("w", (GENERAL,))))
                    if self.function else None)
        if roll < 0.78:
            return ("raise", None, None) if handler and rng.random() < 0.6 else ("raise", *rng.choice(RAISES))
        if self.calls and roll < 0.86:
            return ("call", rng.choice(self.calls))
        return ("do", *rng.choice(SIMPLE))

    def block(self, depth: int, loops: tuple = (), handler: bool = False, chance: float = 0.8) -> tuple:
        rng, handlers = self.rng, []
        declared = rng.choice((None, None, None, ("d NUMBER(1) := 1;", ()), ("d NUMBER(1) := p_id;", (GENERAL,)),
                               ("d NUMBER := 'x';", (GENERAL,))))
        body = self.code(depth, loops, handler)
        if rng.random() < chance:
            names = rng.sample(sorted(HANDLERS), rng.choice((1, 1, 2)))
            names.sort(key=lambda n: n == "OTHERS")
            handlers = [(name, self.code(min(depth, 1), loops, True)) for name in names]
        return ("block", declared, body, handlers)


def _text(node, pad: str) -> str:
    def lines(code):
        return "\n".join(_text(n, pad + "  ") for n in code)
    kind = node[0]
    if kind == "do":
        return pad + node[1]
    if kind == "if":
        parts = [f"{pad}{'IF' if i == 0 else 'ELSIF'} {c[1]} THEN\n{lines(code)}" for i, (c, code) in enumerate(node[1])]
        return "\n".join([*parts, *([f"{pad}ELSE\n{lines(node[2])}"] if node[2] else []), f"{pad}END IF;"])
    if kind == "case":
        head = "CASE p_id" if node[1] else "CASE"
        parts = [f"{pad}  WHEN {i if node[1] else f'p_id = {i}'} THEN\n{lines(code)}" for i, code in enumerate(node[2])]
        return "\n".join([pad + head, *parts, *([f"{pad}  ELSE\n{lines(node[3])}"] if node[3] else []),
                          f"{pad}END CASE;"])
    if kind == "loop":
        _, how, label, condition, code = node
        head = {"plain": "", "while": f"WHILE {condition[1]} ", "for": "FOR i IN 1..3 ",
                "cursor": "FOR r IN (SELECT emp_id FROM emp) ",
                "lock_cursor": "FOR r IN (SELECT emp_id FROM emp FOR UPDATE) "}[how]
        return f"{pad}{f'<<{label}>> ' if label else ''}{head}LOOP\n{lines(code)}\n{pad}END LOOP{f' {label}' if label else ''};"
    if kind == "block":
        _, declared, body, handlers = node
        text = (f"{pad}DECLARE\n{pad}  {declared[0]}\n" if declared else "") + f"{pad}BEGIN\n{lines(body)}\n"
        if handlers:
            text += f"{pad}EXCEPTION\n" + "".join(f"{pad}  WHEN {n} THEN\n{lines(c)}\n" for n, c in handlers)
        return text + f"{pad}END;"
    if kind in ("exit", "continue"):
        return pad + kind.upper() + (f" {node[1]}" if node[1] else "") + (f" WHEN {node[2][1]}" if node[2] else "") + ";"
    if kind == "return":
        return pad + ("RETURN;" if node[1] is None else f"RETURN {node[1][0]};")
    if kind == "raise":
        return pad + (node[1] or "RAISE;")
    if kind == "call":
        return pad + {"f1": "v := f1(1);"}.get(node[1], f"{node[1]}(p_id);")
    raise AssertionError(kind)


def program(seed: int, depth: int = 2) -> tuple[dict[str, tuple], str]:
    """({routine: its block}, the source): p1, which uses q1, f1, a local procedure and log_t's trigger."""
    rng = random.Random(seed)
    writer, routines, source = _Writer(rng), {}, [TABLES]
    helpers = 0.4 if seed % 2 else 0.0       # a stopped helper stops p1 too, which would hide a mistake in p1
    variables = "v NUMBER;\n  w VARCHAR2(3);\n  b BOOLEAN;\n  " + OWN

    def body(block) -> str:
        # the routine's own block has no DECLARE of its own
        return _text(("block", None, *block[2:]), "").strip()

    def unit(head: str, name: str, block: tuple, local: str = "") -> str:
        return f"CREATE OR REPLACE {head} IS\n  {variables}\n{local}{body(block)[:-4]}END {name};\n/\n"

    trigger = writer.block(1, chance=helpers)
    trigger = (*trigger[:2], [n for n in trigger[2] if "log_t" not in str(n)] or [("do", "NULL;", "none", ())],
               [(n, [c for c in code if "log_t" not in str(c)] or [("do", "NULL;", "none", ())])
                for n, code in trigger[3]])
    routines["trigger"] = trigger
    source.append(f"CREATE OR REPLACE TRIGGER log_trg BEFORE INSERT ON log_t FOR EACH ROW\nDECLARE\n  p_id NUMBER;\n"
                  f"  {variables}\n{body(trigger)}\n/\n")
    routines["q1"] = writer.block(depth - 1, chance=helpers)
    source.append(unit("PROCEDURE q1(p_id IN NUMBER)", "q1", routines["q1"]))
    writer.calls, writer.function = ["q1"], True
    routines["f1"] = writer.block(depth - 2, chance=helpers)
    source.append(unit("FUNCTION f1(p_id IN NUMBER) RETURN NUMBER", "f1", routines["f1"]))
    writer.calls, writer.function = ["q1", "f1"], False
    routines["loc"] = writer.block(1, chance=helpers)
    local = f"  PROCEDURE loc(p_id IN NUMBER) IS\n{body(routines['loc'])}\n"
    writer.calls = ["q1", "f1", "loc"]
    routines["p1"] = writer.block(depth, chance=0.9)
    source.append(unit("PROCEDURE p1(p_id IN NUMBER)", "p1", routines["p1"], local))
    return routines, "\n".join(source)


class _Error(Exception):
    def __init__(self, kind: str):
        self.kind = kind


class _Jump(Exception):
    def __init__(self, how: str, label: str | None):
        self.how, self.label = how, label


class _Return(Exception):
    pass


class _TooLong(Exception):
    pass


class _Run:
    def __init__(self, routines: dict, rng: random.Random):
        self.routines, self.rng = routines, rng
        self.oracle: list[int] = []
        self.postgres: list[int] = []
        self.steps = self.written = 0

    def fail(self, kinds) -> None:
        if kinds and self.rng.random() < 0.25:
            raise _Error(self.rng.choice(kinds))

    def change(self) -> None:
        self.written += 1
        self.oracle.append(self.written)
        self.postgres.append(self.written)

    def test(self, condition: tuple) -> bool:
        if condition[0] == "call":
            self.call("f1")
            self.fail((GENERAL,))
        else:
            self.fail(condition[2])
        return self.rng.random() < 0.5

    def call(self, name: str) -> None:
        try:
            self.block(self.routines[name], None, own=True)
        except _Return:
            return
        except _Error as error:                      # its own exceptions have no name outside; e_dup is ORA-00001
            local = name == "loc"
            if error.kind == "e_own" and not local:
                raise _Error(APP) from None
            if error.kind == "e_dup" and not local:
                raise _Error(DUP) from None
            raise
        if name == "f1":
            raise _Error(GENERAL)                    # a function that ends without RETURN

    def all(self, code: list, error: _Error | None) -> None:
        for node in code:
            self.steps += 1
            if self.steps > 400:
                raise _TooLong
            self.one(node, error)

    def one(self, node: tuple, error: _Error | None) -> None:
        kind = node[0]
        if kind == "do":
            _, _, does, errors = node
            if does == "rows":                       # Oracle keeps the rows done before the one that fails
                for _ in range(3):
                    self.fail(errors)
                    self.change()
                return
            if does == "late":                       # the value does not fit: Oracle may keep the change
                self.change()
                return self.fail(errors)
            before = self.oracle[:], self.postgres[:]
            try:
                if does == "trigger":
                    self.call("trigger")
                self.fail(errors)
            except _Error:                           # the statement with its trigger is undone in both
                self.oracle, self.postgres = before
                raise
            if does != "none":
                self.change()
        elif kind == "if":
            for condition, code in node[1]:
                if self.test(condition):
                    return self.all(code, error)
            if node[2]:
                self.all(node[2], error)
        elif kind == "case":
            for code in node[2]:
                if self.rng.random() < 0.4:
                    return self.all(code, error)
            if not node[3]:
                raise _Error(GENERAL)
            self.all(node[3], error)
        elif kind == "loop":
            self.loop(node, error)
        elif kind == "block":
            self.block(node, error)
        elif kind in ("exit", "continue"):
            if node[2] is None or self.test(node[2]):
                raise _Jump(kind, node[1])
        elif kind == "return":
            if node[1]:
                self.fail(node[1][1])
            raise _Return
        elif kind == "raise":
            raise error if node[1] is None else _Error(node[2])
        elif kind == "call":
            self.call(node[1])
            if node[1] == "f1":
                self.fail((GENERAL,))                # its value may not fit

    def loop(self, node: tuple, error: _Error | None) -> None:
        _, how, label, condition, code = node
        if how == "lock_cursor":
            self.fail((GENERAL,))
            self.change()
        turn = 0
        while True:
            turn += 1
            if how == "while" and not self.test(condition) or how == "for" and turn > 3:
                return
            if how in ("cursor", "lock_cursor"):
                self.fail((GENERAL,))
                if self.rng.random() < 0.3:
                    return
            try:
                self.all(code, error)
            except _Jump as jump:
                if jump.label not in (None, label):
                    raise
                if jump.how == "exit":
                    return

    def block(self, node: tuple, error: _Error | None, own: bool = False) -> None:
        _, declared, body, handlers = node
        if declared and not own:
            self.fail(declared[1])                   # not caught by this block
        start = self.postgres[:]
        try:
            self.all(body, error)
        except _Error as raised:
            for name, code in handlers:
                if HANDLERS[name] is None or raised.kind in HANDLERS[name]:
                    self.postgres = start
                    return self.all(code, raised)
            raise


def diverges(routines: dict, seed: int, runs: int) -> bool:
    """Whether a run of p1 that ends normally leaves different data in the two databases."""
    rng = random.Random(seed)
    for _ in range(runs):
        run = _Run(routines, rng)
        try:
            run.call("p1")
        except (_Error, _TooLong):
            continue                                 # the whole call is undone in both
        if run.oracle != run.postgres:
            return True
    return False
