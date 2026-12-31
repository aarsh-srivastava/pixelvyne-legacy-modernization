"""OC-34: an error handler that would undo changes Oracle keeps.

When a statement fails, Oracle undoes that statement only. If the block's handler catches the error, the
changes the block made before it stay. A PL/pgSQL block with an EXCEPTION section is a subtransaction: when
a handler catches an error, everything since the block's BEGIN is undone. So this code is converted to
something that silently loses the UPDATE:

    BEGIN
      UPDATE emp SET salary = salary + 100 WHERE emp_id = p_id;
      INSERT INTO emp (emp_id) VALUES (p_id);          -- fails
    EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL;
    END;

PL/pgSQL has no SAVEPOINT, and wrapping single statements in blocks of their own changes which handler sees
the error, so nothing is rewritten: such an object goes to review. Detection only.

How it is found. The code is read statement by statement, and for every statement we keep

* ``changes``: it can leave a change (or a row lock) behind when it succeeds;
* ``raises``: the kinds of error it can raise;
* ``late``: the kinds it can raise after it already changed something (a call to a procedure with two
  statements, a FORALL). One SQL statement is atomic in both databases, so it has none, with one exception:
  RETURNING ... INTO a variable that may not hold the value, or the rows, fails once the rows are changed. What Oracle
  keeps then was not verified, so that failure counts as late too, and is marked as not verified.

A sequence, loop or branch combines these. A block is reported when one of its handlers can catch a
``late`` error, unless that handler only raises again: then the error leaves the block, and either a block
or a caller further out catches it (reported there), or the whole call fails and both databases undo it.
Calls are followed through the uploaded routines, and a change to a table through its triggers. What
cannot be read or resolved counts as changing data and raising anything.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

ANY = "*"             # an error of an unknown kind: every handler may catch it
GENERAL = "general"   # a value, conversion, arithmetic, constraint or cursor error
APPLICATION = "application"   # RAISE_APPLICATION_ERROR, or another routine's own exception
_KIND_OF = {"no_data_found": "no_data_found", "too_many_rows": "too_many_rows",
            "dup_val_on_index": "dup_val_on_index"}
_PREDEFINED = frozenset(
    "access_into_null case_not_found collection_is_null cursor_already_open invalid_cursor invalid_number "
    "login_denied no_data_needed not_logged_on program_error rowtype_mismatch self_is_null storage_error "
    "subscript_beyond_count subscript_outside_limit sys_invalid_rowid timeout_on_resource value_error "
    "zero_divide".split())

_TOKEN = re.compile(
    r"\s*(?:(?P<label><<\s*(?:\"[^\"]*\"|[\w$#]+)\s*>>)|(?P<string>n?'(?:[^']|'')*')"
    r"|(?P<word>\"[^\"]*\"|[^\W\d][\w$#]*)|(?P<number>\d+(?:\.(?!\.)\d*)?(?:[eE][-+]?\d+)?|\.\d+)"
    r"|(?P<op>:=|=>|\.\.|\*\*|\|\||<>|!=|\^=|<=|>=|\S))", re.I)


@dataclass(frozen=True)
class _Token:
    kind: str
    text: str       # words in lower case and without quotes, everything else as written
    at: int


def _tokens(masked: str, source: str) -> list[_Token]:
    """The tokens of ``masked``; a string that is not plain ASCII in ``source`` counts four bytes a letter."""
    found, at = [], 0
    while match := _TOKEN.match(masked, at):
        kind = match.lastgroup
        text = match.group(kind)
        if kind == "string" and not source[match.start(kind):match.end(kind)].isascii():
            text = "'" + "x" * 4 * len(text) + "'"
        found.append(_Token(kind, text.strip('"').lower() if kind == "word" else text, match.start(kind)))
        at = match.end()
    return found


_Late = tuple[int, int, bool]


@dataclass(frozen=True)
class Effect:
    """What running a piece of code can do (see the module's text). ``late`` gives for each kind
    one example: where the change is, where the later failure is, and True when it was not verified what
    Oracle keeps there (RETURNING ... INTO)."""

    changes: int | None = None       # where the first change is, or None
    left: int | None = None          # the same, for a path that ends in RETURN: what follows does not run
    raises: Mapping[str, int] = field(default_factory=dict)
    late: Mapping[str, _Late] = field(default_factory=dict)

    def then(self, other: Effect) -> Effect:
        late = dict(other.late)
        if self.changes is not None:
            late = _all_late({k: (self.changes, at, False) for k, at in other.raises.items()}, late)
        return Effect(_first(self.changes, other.changes), _first(self.left, other.left),
                      {**other.raises, **self.raises}, _all_late(late, self.late))

    def either(self, other: Effect) -> Effect:
        return Effect(_first(self.changes, other.changes), _first(self.left, other.left),
                      {**other.raises, **self.raises}, _all_late(other.late, self.late))

    def ended(self) -> Effect:
        """After RETURN or RAISE: the changes are made, but no later statement follows them."""
        return Effect(None, _first(self.changes, self.left), self.raises, self.late)

    def finished(self) -> Effect:
        """The whole routine's effect: what follows the call follows every path through it."""
        return Effect(_first(self.changes, self.left), None, self.raises, self.late)

    @property
    def shape(self) -> tuple:
        return self.changes is not None, self.left is not None, frozenset(self.raises), frozenset(self.late)


def _first(a: int | None, b: int | None) -> int | None:
    return b if a is None else a


def _all_late(a: Mapping[str, _Late], b: Mapping[str, _Late]) -> dict[str, _Late]:
    """Both; for the same kind the one that is known to lose a change, then ``b``'s."""
    return {k: a[k] if k not in b or (k in a and b[k][2] and not a[k][2]) else b[k] for k in {**a, **b}}


NOTHING = Effect()


def _raising(at: int, *kinds: str) -> Effect:
    return Effect(raises=dict.fromkeys(kinds, at))


def _anything(at: int) -> Effect:
    return Effect(at, None, {ANY: at}, {ANY: (at, at, False)})


@dataclass(frozen=True)
class CaughtChange:
    """One handler that can catch an error after its block changed data (offsets in the source)."""

    handler: int
    change: int
    failure: int
    #: The failure is the change's own RETURNING ... INTO: what Oracle keeps then was not verified.
    unverified: bool = False


class _Unreadable(ValueError):
    pass


#: Where a statement can go instead of the next one: ("exit" or "continue", loop label or ""), and where the
#: first change on the way there is (None: nothing was changed).
_Jumps = Mapping[tuple[str, str], int | None]


@dataclass(frozen=True)
class _Run:
    """The effect of a statement list, whether control can reach its end, and the loops it can jump out of
    or to the next turn of. When it cannot reach its end, ``effect.changes`` is None."""

    effect: Effect = NOTHING
    completes: bool = True
    jumps: _Jumps = field(default_factory=dict)

    def then(self, other: _Run) -> _Run:
        if not self.completes:                       # code after RETURN, RAISE or EXIT never runs
            return self
        effect = self.effect.then(other.effect)
        jumps = _merged(self.jumps, {k: _first(self.effect.changes, at) for k, at in other.jumps.items()})
        return _Run(effect if other.completes else effect.ended(), other.completes, jumps)

    def either(self, other: _Run) -> _Run:
        return _Run(self.effect.either(other.effect), self.completes or other.completes,
                    _merged(self.jumps, other.jumps))


def _merged(a: _Jumps, b: _Jumps) -> _Jumps:
    return {k: _first(a.get(k), b.get(k)) for k in {**a, **b}}


#: No path at all: the start for ``either``.
_NO_PATH = _Run(completes=False)


@dataclass
class _Scope:
    names: dict[str, list[_Token]] = field(default_factory=dict)       # variable -> its type
    params: set[str] = field(default_factory=set)
    nocopy: set[str] = field(default_factory=set)                      # parameters written with NOCOPY
    cursors: dict[str, bool] = field(default_factory=dict)             # cursor -> locks its rows
    exceptions: dict[str, bool] = field(default_factory=dict)          # exception -> has EXCEPTION_INIT
    routines: dict[str, Effect] = field(default_factory=dict)          # local subprograms
    returns: list[_Token] = field(default_factory=list)

    def inner(self) -> _Scope:
        return _Scope(dict(self.names), set(self.params), set(self.nocopy), dict(self.cursors), dict(self.exceptions),
                      dict(self.routines), self.returns)


#: Words that can stand before "(" without being a call to somebody's routine.
_SQL_VERBS = frozenset({"select", "insert", "update", "delete", "merge", "with"})
_SEQUENCE_END = frozenset({"end", "exception", "else", "elsif", "when"})
_TEXT_TYPES = frozenset({"varchar2", "nvarchar2", "varchar", "char", "nchar", "clob", "nclob"})
_NUMBER_TYPES = frozenset({"number", "numeric", "decimal", "integer", "int", "smallint", "pls_integer",
                           "binary_integer", "float"})


class _Reader:
    """Reads one routine or trigger, or raises _Unreadable."""

    def __init__(self, masked: str, routines: RoutineEffects, package: str | None, source: str | None = None):
        self.masked = masked
        self.tokens = _tokens(masked, source or masked)
        self.pos = 0
        self.routines, self.package = routines, package
        self.own_names = _declared_names(masked)
        self.caught: list[CaughtChange] = []
        self.sections = 0            # EXCEPTION sections read

    # --- tokens

    def word(self, ahead: int = 0) -> str | None:
        i = self.pos + ahead
        return self.tokens[i].text if i < len(self.tokens) and self.tokens[i].kind == "word" else None

    def at(self) -> int:
        if self.pos >= len(self.tokens):
            raise _Unreadable("the code ends too early")
        return self.tokens[self.pos].at

    def expect(self, text: str) -> None:
        if self.pos >= len(self.tokens) or self.tokens[self.pos].text != text:
            raise _Unreadable(f"{text} expected")
        self.pos += 1

    def until(self, *stops: str) -> list[_Token]:
        """The tokens up to a stop word outside brackets and CASE expressions (which stays next)."""
        start, depth, cases = self.pos, 0, 0
        while self.pos < len(self.tokens):
            token = self.tokens[self.pos]
            if depth == 0 and cases == 0 and token.text in stops and token.kind in ("word", "op"):
                return self.tokens[start:self.pos]
            if token.text == ";" and token.kind == "op":
                break
            depth += (token.text == "(") - (token.text == ")")
            if token.kind == "word" and not (self.pos and self.tokens[self.pos - 1].text == "."):
                cases += (token.text == "case") - (token.text == "end")
            self.pos += 1
        raise _Unreadable(f"{' or '.join(stops)} expected")

    # --- routines

    def routine(self) -> Effect:
        """A function, procedure or trigger from its header to its last END."""
        scope = _Scope()
        while self.word() not in ("function", "procedure", "trigger"):
            self.at()
            self.pos += 1
        if self.word() == "trigger":
            depth = 0
            while depth or self.word() not in ("declare", "begin"):
                self.at()
                if self.word() == "compound":
                    raise _Unreadable("compound trigger")
                if self.word() == "call":
                    raise _Unreadable("trigger with CALL")
                depth += (self.tokens[self.pos].text == "(") - (self.tokens[self.pos].text == ")")
                self.pos += 1
            before = NOTHING
            if self.word() == "declare":
                self.pos += 1
                before = self.declarations(scope)
        else:
            if self.header(scope):
                raise _Unreadable("a declaration without a body")
            before = self.declarations(scope)
        return self.body(before, scope)

    def body(self, before: Effect, scope: _Scope) -> Effect:
        """The block of a routine, after its declarations."""
        run = _Run(before).then(self.block(scope))
        if scope.returns:                                    # a function that ends without RETURN fails
            run = run.then(_Run(_raising(self.tokens[self.pos - 1].at, GENERAL)))
        if run.jumps:
            raise _Unreadable("EXIT or CONTINUE without its loop")
        return run.effect.finished()

    def header(self, scope: _Scope) -> bool:
        """FUNCTION / PROCEDURE name (parameters) RETURN type ... IS. True for a forward declaration."""
        self.pos += 2
        while self.pos < len(self.tokens) and self.tokens[self.pos].text == ".":
            self.pos += 2                                    # schema.name
        if self.pos < len(self.tokens) and self.tokens[self.pos].text == "(":
            self.pos += 1
            depth, start = 0, True
            name = None
            while depth or self.tokens[self.pos].text != ")":
                self.at()
                token = self.tokens[self.pos]
                if start:
                    name, start = token.text, False
                    scope.names[name] = []
                    scope.params.add(name)
                    scope.nocopy.discard(name)
                elif depth == 0 and token.text == ",":
                    start = True
                elif token.text not in ("in", "out", "nocopy"):
                    scope.names[name].append(token)
                elif token.text == "nocopy":
                    scope.nocopy.add(name)
                depth += (token.text == "(") - (token.text == ")")
                self.pos += 1
                self.at()
            self.pos += 1
            for name in scope.params & scope.names.keys():
                scope.names[name] = self.known_type(scope.names[name])
        while self.word() not in ("is", "as"):
            self.at()
            if self.tokens[self.pos].text == ";":
                self.pos += 1
                return True
            if self.word() == "return":
                scope.returns = self.known_type(self.tokens[self.pos + 1:self.pos + 2])
            self.pos += 1
        self.pos += 1
        return False

    def declarations(self, scope: _Scope) -> Effect:
        """Up to BEGIN. Errors here are not caught by the block's own handlers, in both databases."""
        effect = NOTHING
        while self.word() != "begin":
            at = self.at()
            if self.word() in ("function", "procedure"):
                name, inner = self.word(1), scope.inner()
                inner.returns = []
                if self.header(inner):
                    scope.routines.setdefault(name, _anything(at))      # until its body is read
                    continue
                scope.routines[name] = _anything(at)                    # a call to itself
                scope.routines[name] = self.body(self.declarations(inner), inner)
                continue
            item = self.until(";")
            self.pos += 1
            if not item:
                continue
            first = item[0].text
            if first == "cursor" and len(item) > 1:
                scope.cursors[item[1].text] = _locks(item)
            elif first == "pragma":
                if len(item) > 3 and item[1].text == "exception_init":
                    scope.exceptions[item[3].text] = True
            elif first in ("type", "subtype"):
                continue
            elif len(item) == 2 and item[1].text == "exception":
                scope.exceptions[first] = False
            else:
                cut = next((i for i, t in enumerate(item) if t.text in (":=", "default")), len(item))
                scope.names[first] = self.known_type(item[1:cut])
                scope.params.discard(first)
                if cut < len(item) and not _safe_assignment(scope.names[first], item[cut + 1:], scope, parameter=False):
                    effect = effect.then(self.expression(item[cut + 1:], scope, at)).then(_raising(at, GENERAL))
        return effect

    # --- blocks and statements

    def block(self, scope: _Scope) -> _Run:
        self.expect("begin")
        body = self.sequence(scope)
        if self.word() == "exception":
            body = self.handlers(body, scope)
        self.expect("end")
        if self.word():
            self.pos += 1                                    # END name
        if self.pos < len(self.tokens):
            self.expect(";")
        return body

    def handlers(self, body: _Run, scope: _Scope) -> _Run:
        self.pos += 1
        self.sections += 1
        raises, late = dict(body.effect.raises), dict(body.effect.late)
        total = _NO_PATH
        while self.word() == "when":
            handler = self.at()
            self.pos += 1
            condition = self.until("then")
            self.pos += 1
            start = self.pos
            names = [t.text for t in condition if t.text != "or"]
            qualified = "." in names
            caught = {k: at for k, at in raises.items() if qualified or any(_catches(n, k, scope) for n in names)}
            caught_late = {k: v for k, v in late.items() if k in caught}
            first = min(caught_late.values(), key=lambda v: (v[2], v), default=None)
            run = self.sequence(scope, caught or {ANY: handler})
            if caught_late and not self.only_raises_again(start, run, scope):
                self.caught.append(CaughtChange(handler, *first))
            if caught_late:            # Oracle still has the earlier change when the handler runs
                run = _Run(Effect(first[0])).then(run)
                if first[2]:           # or may have it
                    effect = run.effect
                    late_again = {k: (c, f, u or c == first[0]) for k, (c, f, u) in effect.late.items()}
                    run = _Run(Effect(effect.changes, effect.left, effect.raises, late_again), run.completes, run.jumps)
            if caught:
                total = total.either(run)
            for name in names:         # a later handler does not see these any more
                if name == "others" and not qualified:
                    raises, late = {}, {}
                else:
                    raises.pop(_KIND_OF.get(name, ""), None)
                    late.pop(_KIND_OF.get(name, ""), None)
        own = Effect(body.effect.changes, body.effect.left, raises, late)
        return _Run(own, body.completes, body.jumps).either(total)

    def only_raises_again(self, start: int, run: _Run, scope: _Scope) -> bool:
        """Whether a handler always ends in an error and neither reads nor changes data before it."""
        if run.completes:
            return False
        code = self.tokens[start:self.pos]
        if any(t.kind == "word" and t.text in (*_SQL_VERBS, "return", "exit", "continue", "goto", "open", "fetch",
                                               "execute", "lock", "forall") for t in code):
            return False
        return not self.calls(code, scope, unknown=True)

    def sequence(self, scope: _Scope, caught: Mapping[str, int] | None = None) -> _Run:
        """Statements up to END, EXCEPTION, ELSE, ELSIF or WHEN. ``caught`` is what RAISE raises again."""
        if caught is not None:
            self.raised_again = caught
        run = _Run()
        while self.word() not in _SEQUENCE_END:
            self.at()
            run = run.then(self.statement(scope))
        return run

    raised_again: Mapping[str, int] = {ANY: 0}

    def statement(self, scope: _Scope) -> _Run:
        labels = set()
        while self.at() is not None and self.tokens[self.pos].kind == "label":
            labels.add(self.tokens[self.pos].text.strip("<> \t\r\n").strip('"').lower())
            self.pos += 1
        at = self.at()
        if self.word() in _SEQUENCE_END:
            return _Run()
        word = self.word()
        if word == "declare":
            self.pos += 1
            inner = scope.inner()
            before, again = self.declarations(inner), self.raised_again
            run = self.block(inner)
            self.raised_again = again
            return _Run(before).then(run)
        if word == "begin":
            again = self.raised_again
            run = self.block(scope.inner())
            self.raised_again = again
            return run
        if word == "if":
            return self.if_statement(scope)
        if word == "case":
            return self.case_statement(scope)
        if word in ("loop", "while", "for"):
            return self.loop(scope, labels)
        code = self.until(";")
        self.pos += 1
        return self.simple(code, scope, at)

    def if_statement(self, scope: _Scope) -> _Run:
        total, conditions, otherwise = _NO_PATH, _Run(), False
        while self.word() in ("if", "elsif", "else"):
            otherwise = self.word() == "else"
            at = self.at()
            self.pos += 1
            if not otherwise:
                conditions = conditions.then(_Run(self.expression(self.until("then"), scope, at)))
                self.pos += 1
            total = total.either(conditions.then(self.sequence(scope)))
        self.expect("end")
        self.expect("if")
        self.expect(";")
        return total if otherwise else total.either(conditions)

    def case_statement(self, scope: _Scope) -> _Run:
        at = self.at()
        self.pos += 1
        selector = [] if self.word() == "when" else self.until("when")
        total, conditions, otherwise = _NO_PATH, _Run(self.expression(selector, scope, at)), False
        while self.word() in ("when", "else"):
            otherwise = self.word() == "else"
            self.pos += 1
            if not otherwise:
                condition = self.until("then")
                if selector:                    # compared with the selector, which can need a conversion
                    condition = [*selector, _Token("op", "=", at), *condition]
                conditions = conditions.then(_Run(self.expression(condition, scope, at)))
                self.pos += 1
            total = total.either(conditions.then(self.sequence(scope)))
        self.expect("end")
        self.expect("case")
        self.until(";")
        self.pos += 1
        if otherwise:
            return total
        return total.either(conditions.then(_Run(_raising(at, GENERAL)).then(_NO_PATH)))      # CASE_NOT_FOUND

    def loop(self, scope: _Scope, labels: set[str]) -> _Run:
        at, word = self.at(), self.word()
        start = each = NOTHING                       # before the loop, and before each turn
        scope = scope.inner()
        if word != "loop":
            self.pos += 1
            head = self.until("loop")
            if word == "while":
                each = self.expression(head, scope, at)
            else:
                if len(head) < 3 or head[1].text != "in":
                    raise _Unreadable("FOR without IN")
                numbers = any(t.text == ".." for t in head)
                bounds = [t for t in head[2:] if t.text not in ("reverse", "..", "-")]
                if not numbers or not all(t.kind == "number" and t.text.isdigit() for t in bounds):
                    start = self.expression(head[2:], scope, at).then(_raising(at, GENERAL))
                name = head[0].text
                scope.names[name] = [_Token("word", "pls_integer", at)] if numbers else []
                scope.params.discard(name)
                if not numbers:                      # a cursor: rows are fetched as the loop runs
                    each = _raising(at, GENERAL)
                    if self.opens_lock(head[2:], scope):
                        start = start.then(Effect(at))
        self.expect("loop")
        turn = _Run(each).then(self.sequence(scope))
        self.expect("end")
        self.expect("loop")
        self.until(";")
        self.pos += 1

        def own(kind: str) -> _Jumps:
            return {k: v for k, v in turn.jumps.items() if k[0] == kind and k[1] in ("", *labels)}
        exits, again = own("exit"), own("continue")
        outer = {k: v for k, v in turn.jumps.items() if k not in exits and k not in again}
        changes = None                               # what a turn that is followed by another one left
        for found in (turn.effect.changes, *again.values()):
            changes = _first(changes, found)
        effect = Effect(changes, turn.effect.left, turn.effect.raises, turn.effect.late)
        one = _Run(effect, turn.completes or bool(again), outer)
        turns = one.then(one).then(_Run(each))       # a second turn, and its condition, follow the first's changes
        after = _NO_PATH
        if word != "loop":                           # it ends when its condition or its rows say so
            after = after.either(_Run(each)).either(turns)
        for found in exits.values():
            after = after.either(_Run(Effect(_first(changes, found))))
        whole = turns.effect
        return _Run(start).then(_Run(Effect(after.effect.changes, _first(whole.left, after.effect.left), whole.raises,
                                            whole.late), after.completes, turns.jumps))

    def opens_lock(self, cursor: list[_Token], scope: _Scope) -> bool:
        if any(t.text == "select" for t in cursor):
            return _locks(cursor)
        return scope.cursors.get(cursor[0].text, True) if cursor else True

    def simple(self, code: list[_Token], scope: _Scope, at: int) -> _Run:
        if not code:
            return _Run()
        word = code[0].text if code[0].kind == "word" else None
        rest = code[1:]
        if word in ("null", "pragma") and not rest:
            return _Run()
        if word in ("exit", "continue"):
            when = next((i for i, t in enumerate(rest) if t.text == "when"), None)
            target = rest[:when]
            jump = _Run(completes=False, jumps={(word, target[0].text if target else ""): None})
            if when is None:
                return jump
            return _Run(self.expression(rest[when + 1:], scope, at)).then(jump.either(_Run()))
        if word == "return":
            if not rest or _safe_assignment(scope.returns, rest, scope, parameter=True):
                return _NO_PATH
            return _Run(self.expression(rest, scope, at).then(_raising(at, GENERAL))).then(_NO_PATH)
        if word == "raise":
            return _Run(_raising(at, *self.raised(rest, scope))).then(_NO_PATH)
        if word == "raise_application_error":
            return _Run(self.expression(rest, scope, at).then(_raising(at, APPLICATION))).then(_NO_PATH)
        if word == "goto":
            raise _Unreadable("GOTO")
        if word in _SQL_VERBS or (code[0].text == "(" and any(t.text == "select" for t in code[:4])):
            return _Run(self.sql(code, scope, at))
        if word == "forall":           # Oracle keeps the rows done before the one that fails
            raises = {**self.sql(code, scope, at).raises, GENERAL: at}
            return _Run(Effect(at, None, raises, {k: (at, at, False) for k in raises}))
        if word == "lock":
            return _Run(Effect(at, None, {GENERAL: at}))
        if word == "execute":
            return _Run(_anything(at))
        if word == "open":
            query = next((rest[i + 1:] for i, t in enumerate(rest) if t.text == "for"), None)
            locks = self.opens_lock(rest if query is None else query, scope)
            return _Run(Effect(at if locks else None, None,
                               {**self.expression(rest, scope, at).raises, GENERAL: at}))
        if word in ("fetch", "close"):
            return _Run(_raising(at, GENERAL))
        if word in ("commit", "rollback", "savepoint", "set", "pipe"):     # review on their own
            return _Run(_raising(at, GENERAL))
        assign = next((i for i, t in enumerate(code) if t.text == ":="), None)
        if assign is not None:
            target, value = code[:assign], code[assign + 1:]
            if len(target) == 1 and _safe_assignment(scope.names.get(target[0].text, []), value, scope,
                                                     parameter=target[0].text in scope.params):
                return _Run()
            return _Run(self.expression(code, scope, at).then(_raising(at, GENERAL)))
        return _Run(self.call(code, scope, at))

    def raised(self, name: list[_Token], scope: _Scope) -> Iterable[str]:
        if not name:
            return self.raised_again
        if len(name) > 1:
            return (ANY,)
        written = name[0].text
        if written in scope.exceptions:
            # with EXCEPTION_INIT it has the number of another error, whose handler catches it too
            return (ANY,) if scope.exceptions[written] else ("user:" + written,)
        return (_KIND_OF.get(written) or (GENERAL if written in _PREDEFINED else ANY),)

    def call(self, code: list[_Token], scope: _Scope, at: int) -> Effect:
        """A procedure call. Its own statements are not undone together in Oracle."""
        chain = _chain(code, 0)
        arguments = code[2 * len(chain) - 1:]
        found = self.resolve(chain, scope)
        if found is None:
            if len(chain) == 2 and chain[0] in scope.names and chain[1] in ("extend", "delete", "trim"):
                return _raising(at, GENERAL)                                       # a collection method
            if chain == ["dbms_output", "put_line"] and _plain_value(arguments[1:-1], scope):
                return NOTHING
            if any(part.startswith(("dbms_", "utl_")) for part in chain[:-1]):
                return self.expression(arguments, scope, at).then(
                    _anything(at) if "dbms_sql" in chain else _raising(at, GENERAL, APPLICATION))
            return _anything(at)
        effect = _here(found, at)
        if effect.changes is not None and arguments:                   # copying an OUT argument back can fail
            if chain[0] in scope.routines or self.routines.has_out(chain):
                effect = effect.then(_raising(at, GENERAL))
        return self.expression(arguments, scope, at).then(effect)

    def sql(self, code: list[_Token], scope: _Scope, at: int) -> Effect:
        """One SQL statement: atomic with its triggers and the functions it calls, in both databases."""
        words = [t.text for t in code if t.kind == "word"]
        kinds, late = {GENERAL: at}, {}
        first = next((w for w in words if w in ("select", "insert", "update", "delete", "merge")), "select")
        changes = None
        if first == "select":
            if "into" in words:
                kinds |= {"no_data_found": at, "too_many_rows": at}
            changes = at if _locks(code) else None
        else:
            changes = at
            if first != "delete":
                kinds["dup_val_on_index"] = at
            kinds |= dict.fromkeys(self.routines.trigger_errors(words, first), at)
            returned = _returning(code)
            if returned is not None:
                expressions, bulk, targets = returned
                if not bulk:
                    kinds["too_many_rows"] = at
                    if not self.one_row(code, scope):
                        late["too_many_rows"] = (at, at, True)
                if bulk or not self.targets_fit(code, expressions, targets, scope):
                    late[GENERAL] = (at, at, True)
        for effect in self.calls(code, scope):
            kinds |= dict.fromkeys(effect.raises, at)
            changes = at if effect.changes is not None else changes
        return Effect(changes, None, kinds, late)

    def known_type(self, declared: list[_Token]) -> list[_Token]:
        """The type as written, or one that nothing is known about when the code or its package declares that name
        itself: after SUBTYPE integer IS PLS_INTEGER RANGE 0..5, an INTEGER cannot hold every number."""
        if declared and self.shadowed(declared[0].text):
            return [_Token("word", _REDECLARED, declared[0].at)]
        return declared

    def shadowed(self, name: str) -> bool:
        """Whether a declaration of this code or of its package has the name, so that it may not be the table or
        type it looks like (``CURSOR emp``, ``SUBTYPE number``)."""
        package = self.routines.package_names(self.package)
        return package is None or name in package or name in self.own_names

    def one_row(self, code: list[_Token], scope: _Scope) -> bool:
        """Whether an INSERT, UPDATE or DELETE changes at most one row for certain: INSERT INTO ... VALUES with
        one list, or a WHERE that sets every column of the table's primary key equal to one value, with AND."""
        top, depth = [], 0                                            # words and commas outside brackets
        for i, token in enumerate(code):
            depth += (token.text == "(") - (token.text == ")")
            if depth == 0 and (token.kind == "word" or token.text == ",") and not (i and code[i - 1].text == "."):
                top.append((i, token.text))
        end = max((i for i, text in top if text in ("returning", "return")), default=len(code))
        if code[0].text == "insert":
            values = [i for i, text in top if text == "values" and i < end]
            return code[1].text == "into" and len(values) == 1 and not any(
                text == "select" or (text == "," and i > values[0]) for i, text in top if i < end)
        table, aliases = _changed_table(code)
        where = next((i for i, text in top if text == "where"), end)
        if not table or where >= end or any(self.masked[t.at] == '"' for t in code) \
                or table[0] in scope.names or table[0] in scope.cursors:
            return False
        columns, key = self.routines.table_key(table)
        fixed = set()
        for left, right in _equalities(code[where + 1:end]):
            for column, value in ((left, right), (right, left)):
                name = _chain(column, 0) if column and column[0].kind == "word" else []
                if (name and len(column) == 2 * len(name) - 1 and name[-1] in key
                        and (len(name) == 1 or name[:-1] in aliases)
                        and self.one_value(value, self.routines.column_type(table, name[-1]), columns, aliases, scope)):
                    fixed.add(name[-1])
        return bool(key) and fixed >= key

    def one_value(self, value: list[_Token], column: str | None, columns: set[str], aliases: list[list[str]],
                  scope: _Scope) -> bool:
        """Whether ``value`` is a literal or a variable of a type that can equal only one key value. (A text key
        compared with a number is converted, so '1' and '01' both match.)"""
        family = _family(column)
        if family is None or not value:
            return False
        if len(value) == 1 and value[0].kind != "word":
            return value[0].kind == "string" and family != "date" or value[0].kind == "number" and family == "number"
        name = _chain(value, 0) if value[0].kind == "word" else []
        if not name or len(value) != 2 * len(name) - 1 or name[0] not in scope.names or name[0] in columns \
                or [name[0]] in aliases:                              # in SQL a column hides a variable
            return False
        declared = scope.names[name[0]]
        words = [t.text for t in declared]
        if any(self.masked[t.at] == '"' for t in declared) or not declared or self.shadowed(words[0]):
            return False
        chain = _chain(declared, 0) if declared and declared[0].kind == "word" else []
        after = words[2 * len(chain) - 1:]
        if len(name) == 2 and after == ["%", "rowtype"] and chain:
            held = _family(self.routines.column_type(chain, name[1]))
        elif len(name) == 1 and after[:2] == ["%", "type"] and len(chain) > 1:
            held = _family(self.routines.column_type(chain[:-1], chain[-1]))
        elif len(name) == 1 and "%" not in words and "." not in words:
            held = _family(words[0] if words else None)
        else:
            return False
        return held == family or (family == "number" and held == "text")

    def targets_fit(self, code: list[_Token], expressions: list[list[_Token]], targets: list[list[_Token]],
                    scope: _Scope) -> bool:
        """Whether every value of RETURNING surely fits its variable: a column of the changed table, into a
        variable of that column's %TYPE, a field of the table's %ROWTYPE, or a type at least as large."""
        table, aliases = _changed_table(code)
        if not table or len(expressions) != len(targets):
            return False
        if self.routines.altered(table) or any(self.shadowed(part) for part in table):
            return False
        if table[0] in scope.names or table[0] in scope.cursors:      # table.column%TYPE would mean the variable
            return False
        if any(self.masked[t.at] == '"' for t in code):               # "Name" and NAME are two names
            return False
        for value, target in zip(expressions, targets):
            column = _chain(value, 0) if value and value[0].kind == "word" else []
            if len(value) != 2 * len(column) - 1 or not column or (len(column) > 1 and column[:-1] not in aliases):
                return False
            name = _chain(target, 0) if target and target[0].kind == "word" else []
            if len(target) != 2 * len(name) - 1 or not name or name[0] not in scope.names:
                return False
            if any(self.masked[t.at] == '"' for t in scope.names[name[0]]):
                return False
            declared = [t.text for t in scope.names[name[0]]]
            if declared and self.shadowed(declared[0]):
                return False
            anchor = [p for part in table for p in (part, ".")]
            parameter = name[0] in scope.params
            if len(name) == 2:                # record.column. A parameter's sizes can come from the caller
                if parameter or name[1] != column[-1] or declared != [*anchor[:-1], "%", "rowtype"]:
                    return False
            elif declared == [*anchor, column[-1], "%", "type"] and not parameter:
                continue
            elif len(name) != 1 or name[0] in scope.nocopy or not _type_holds(
                    declared, self.routines.column_type(table, column[-1]), parameter=parameter):
                return False
        return True

    def expression(self, code: list[_Token], scope: _Scope, at: int) -> Effect:
        if not code or (len(code) == 1 and (code[0].kind != "word" or code[0].text in scope.names)):
            return NOTHING
        if _Condition(code, scope).cannot_fail():
            return NOTHING
        effect = _raising(at, GENERAL)
        for i, token in enumerate(code[:-1]):        # an element of a collection that is not there
            if token.text in scope.names and code[i + 1].text == "(":
                effect = effect.then(_raising(at, "no_data_found"))
        found = [_here(e, at) for e in self.calls(code, scope)]
        for i, token in enumerate(code):             # a call nobody knows: it can raise anything
            if token.kind == "word" and not (i and code[i - 1].text in (".", ":", "%")):
                chain = _chain(code, i)
                after = i + 2 * len(chain) - 1
                if (after < len(code) and code[after].text == "(" and chain[0] not in scope.names
                        and self.resolve(chain, scope) is None and not self.harmless_call(chain)):
                    effect = effect.then(_raising(at, ANY))
        for call in found:
            effect = effect.then(call)
        if any(e.changes is not None for e in found):              # the order inside an expression is open
            effect = effect.then(effect)
        return effect

    def calls(self, code: list[_Token], scope: _Scope, *, unknown: bool = False) -> list[Effect]:
        """The effects of the uploaded routines named in ``code``; with ``unknown``, also something for
        every other call that is not known to be harmless."""
        found = []
        for i, token in enumerate(code):
            if token.kind != "word" or (i and code[i - 1].text in (".", ":", "%")):
                continue
            chain = _chain(code, i)
            if chain[0] in scope.names:
                continue
            effect = self.resolve(chain, scope)
            if effect is not None:
                found.append(effect)
            elif unknown:
                after = i + 2 * len(chain) - 1
                called = after < len(code) and code[after].text == "("
                if called and not self.harmless_call(chain):
                    found.append(_anything(token.at))
        return found

    @staticmethod
    def harmless_call(chain: list[str]) -> bool:
        from app.migration.allow_list import ALLOWED_FUNCTIONS, SYNTAX_WORDS

        if len(chain) == 2:
            return chain[0] == "dbms_output" or chain == ["dbms_utility", "format_error_backtrace"]
        return len(chain) == 1 and (chain[0].upper() in ALLOWED_FUNCTIONS or chain[0].upper() in SYNTAX_WORDS
                                    or chain[0] in ("raise_application_error", "sqlerrm", "to_char", "substr"))

    def resolve(self, chain: list[str], scope: _Scope) -> Effect | None:
        if len(chain) == 1 and chain[0] in scope.routines:
            return scope.routines[chain[0]]
        return self.routines.effect_of(chain, self.package)


def _here(effect: Effect, at: int) -> Effect:
    """A called routine's effect, with every position at the call."""
    return Effect(None if effect.changes is None else at, None, dict.fromkeys(effect.raises, at),
                  {k: (at, at, unverified) for k, (_, _, unverified) in effect.late.items()})


def _chain(code: list[_Token], i: int) -> list[str]:
    parts = [code[i].text]
    while i + 2 < len(code) and code[i + 1].text == "." and code[i + 2].kind == "word":
        i += 2
        parts.append(code[i].text)
    return parts


def _locks(code: list[_Token]) -> bool:
    return any(a.text == "for" and b.text == "update" for a, b in zip(code, code[1:]))


_DECLARATION = re.compile(
    r"(?:;|\b(?:IS|AS|DECLARE))(?=\s*(\"[^\"]+\"|[^\W\d][\w$#]*)\s+[\"\w])"
    r"|\b(?:CURSOR|SUBTYPE|TYPE|FUNCTION|PROCEDURE)(?=\s*(\"[^\"]+\"|[^\W\d][\w$#]*))", re.I)


def _declared_names(masked: str) -> set[str]:
    """Every name a declaration of the code may give, in any block, in lower case. A name too many only sends a
    routine to a person."""
    return {(m.group(1) or m.group(2)).strip('"').lower() for m in _DECLARATION.finditer(masked)}


def _split(code: list[_Token]) -> list[list[_Token]]:
    """At the commas outside brackets."""
    parts, depth = [[]], 0
    for token in code:
        depth += (token.text == "(") - (token.text == ")")
        if token.text == "," and depth == 0:
            parts.append([])
        else:
            parts[-1].append(token)
    return parts


def _returning(code: list[_Token]) -> tuple[list[list[_Token]], bool, list[list[_Token]]] | None:
    """(values, BULK COLLECT, targets) of RETURNING or RETURN ... INTO in a change, or None without one."""
    depth, start = 0, None
    for i, token in enumerate(code):
        depth += (token.text == "(") - (token.text == ")")
        if depth or token.kind != "word" or (i and code[i - 1].text == "."):
            continue
        if token.text in ("returning", "return"):
            start = i
        elif token.text == "into" and start is None and i > 1:       # RETURNING glued to the next word
            return [], True, []
        elif token.text == "into" and start is not None:
            bulk = code[i - 1].text == "collect"
            return _split(code[start + 1:i - 2 * bulk]), bulk, _split(code[i + 1:])
    return None if start is None else ([], True, [])               # no INTO found: nothing is known


def _changed_table(code: list[_Token]) -> tuple[list[str], list[list[str]]]:
    """The table an UPDATE, INSERT or DELETE names, and what its columns can be written with."""
    i = 1 + (len(code) > 1 and code[1].text in ("into", "from"))
    if code[0].text not in ("update", "insert", "delete") or i >= len(code) or code[i].kind != "word":
        return [], []
    table = _chain(code, i)
    after = i + 2 * len(table) - 1
    if len(table) > 2 or (after < len(code) and code[after].text == "@"):
        return [], []
    if after < len(code) and code[after].text == "as":
        after += 1
    alias = code[after] if after < len(code) and code[after].kind == "word" else None
    if alias is None or alias.text in ("set", "where", "values", "select", "returning", "return", "partition"):
        return table, [table, table[-1:]]
    return table, [[alias.text]]


def _equalities(condition: list[_Token]) -> list[tuple[list[_Token], list[_Token]]]:
    """The two sides of every ``a = b`` that must hold: parts joined with AND only, also in brackets."""
    parts, depth = [[]], 0
    for token in condition:
        depth += (token.text == "(") - (token.text == ")")
        if depth == 0 and token.kind == "word" and token.text in ("or", "case", "between"):
            return []
        if depth == 0 and token.kind == "word" and token.text == "and":
            parts.append([])
        else:
            parts[-1].append(token)
    found = []
    for part in parts:
        signs = [i for i, t in enumerate(part) if t.kind == "op" and t.text == "="]
        if len(part) > 2 and part[0].text == "(" and _closes(part) == len(part) - 1:
            found += _equalities(part[1:-1])
        elif len(signs) == 1:
            found.append((part[:signs[0]], part[signs[0] + 1:]))
    return found


def _closes(code: list[_Token]) -> int:
    """Where the bracket that ``code`` starts with closes, or -1."""
    depth = 0
    for i, token in enumerate(code):
        depth += (token.text == "(") - (token.text == ")")
        if depth == 0:
            return i
    return -1


def _family(written: str | None) -> str | None:
    """number, text or date; None for every other type (a BINARY_DOUBLE rounds, so two keys can equal it)."""
    kind = re.match(r"\w*", (written or "").lower()).group()
    if kind in _NUMBER_TYPES:
        return "number"
    if kind in _TEXT_TYPES - {"clob", "nclob"}:
        return "text"
    return "date" if kind == "date" else None


_SIZED = re.compile(r"(n?varchar2?|n?char|number|numeric|decimal)(?:\((\d+|\*)(?:,(-?\d+)|(byte|char))?\))?")


def _type_holds(declared: list[str], column: str | None, *, parameter: bool) -> bool:
    """Whether a variable of the ``declared`` type holds every value of a ``column`` type."""
    if column is None:
        return False
    to, of = _size("".join(declared)), _size(re.sub(r"\s+", "", column.lower()))
    if to is None or of is None or to[0] != of[0]:
        return False
    if to[0] == "number":
        (digits, scale), (its_digits, its_scale) = to[1:], of[1:]
        if digits is None:                                            # NUMBER
            return True
        return its_digits is not None and scale >= its_scale and digits - scale >= its_digits - its_scale
    if to[0] == "date":
        return True
    if parameter:                                                     # its length is the caller's
        return False
    (length, unit, national), (its_length, its_unit, its_national) = to[1:], of[1:]
    if national != its_national or length is None or its_length is None:
        return False
    # without BYTE or CHAR the length is in either, so a letter counts up to four
    return length >= its_length * (1 if unit in ("char", its_unit) or its_unit == "byte" else 4)


def _size(written: str) -> tuple | None:
    if written in ("integer", "int", "smallint"):
        return "number", 38, 0
    if written in ("pls_integer", "binary_integer"):
        return "number", 9, 0
    if written == "date":
        return "date", None, None
    match = _SIZED.fullmatch(written)
    if match is None:
        return None
    kind, size, scale, unit = match.groups()
    if kind in ("number", "numeric", "decimal"):
        if size is None:
            return ("number", None, None) if kind == "number" else ("number", 38, 0)
        return "number", 38 if size == "*" else int(size), int(scale or 0)
    length = int(size) if size and size != "*" else (1 if kind in ("char", "nchar") else None)
    return "text", length, unit, kind.startswith("n")


def _catches(handler: str, kind: str, scope: _Scope) -> bool:
    if handler == "others" or kind == ANY:
        return True
    if handler in scope.exceptions:
        return scope.exceptions[handler] or kind == "user:" + handler
    if handler in _KIND_OF:
        return kind == _KIND_OF[handler]
    if handler in _PREDEFINED:
        return kind == GENERAL
    return True          # an exception declared somewhere else: it can stand for any error


#: Stands for any type name that the code or its package declares itself. Two of them may be different types.
_REDECLARED = "redeclared type"


def _safe_assignment(declared: list[_Token], value: list[_Token], scope: _Scope, *, parameter: bool) -> bool:
    """Whether assigning ``value`` cannot fail: a literal that fits the declared type, or a variable of
    the same type written without a size. Parameters and return types have no size."""
    if not declared or not value or any(t.text in ("not", "%", ".", "range", _REDECLARED) for t in declared):
        return False
    if len(value) == 2 and value[0].text == "-" and value[1].kind == "number":
        value = value[1:]
    if len(value) != 1:
        return False
    kind, sizes = declared[0].text, [int(t.text) for t in declared if t.text.isdigit()]
    literal = value[0]
    if literal.kind == "word" and literal.text == "null":
        return kind in _TEXT_TYPES | _NUMBER_TYPES | {"date", "boolean", "timestamp"}
    if literal.kind == "word" and literal.text in ("true", "false"):
        return kind == "boolean"
    if literal.kind == "word" and literal.text == "sysdate":
        return kind == "date"
    if literal.kind == "string":
        if kind not in _TEXT_TYPES:
            return False
        room = sizes[0] if sizes else (None if parameter or kind in ("clob", "nclob") else 1)
        return room is None or len(literal.text) - 2 <= room
    if literal.kind == "number" and literal.text.isdigit():
        if kind not in _NUMBER_TYPES or len(literal.text) > 9:
            return False
        return not sizes or len(literal.text) <= sizes[0] - (sizes[1] if len(sizes) > 1 else 0)
    if literal.kind == "word" and literal.text in scope.names:
        other = scope.names[literal.text]
        return len(other) >= 1 and other[0].text == kind and not sizes and (parameter or kind not in _TEXT_TYPES) \
            and not any(t.text in ("%", ".") for t in other)
    return False


def _plain_value(value: list[_Token], scope: _Scope) -> bool:
    """A string, a number, or a variable of a text, number or date type."""
    if len(value) != 1:
        return False
    if value[0].kind != "word":
        return value[0].kind in ("string", "number")
    declared = scope.names.get(value[0].text) or []
    return bool(declared) and declared[0].text in _TEXT_TYPES | _NUMBER_TYPES | {"date"} \
        and not any(t.text in ("%", ".") for t in declared)


class _Condition:
    """Whether a condition cannot fail: comparisons of numbers with numbers, IS [NOT] NULL on a variable and
    BOOLEAN variables, joined with AND, OR and NOT. Everything else (a conversion, arithmetic, a call, a
    type taken from a column) may fail."""

    def __init__(self, code: list[_Token], scope: _Scope):
        self.code, self.scope, self.pos = code, scope, 0

    def cannot_fail(self) -> bool:
        return self.condition() and self.pos == len(self.code)

    def next(self, *texts: str) -> bool:
        if self.pos < len(self.code) and self.code[self.pos].kind in ("word", "op") \
                and self.code[self.pos].text in texts:
            self.pos += 1
            return True
        return False

    def condition(self) -> bool:
        while True:
            while self.next("not"):
                pass
            if self.next("("):
                if not (self.condition() and self.next(")")):
                    return False
            elif not self.comparison():
                return False
            if not self.next("and", "or"):
                return True

    def comparison(self) -> bool:
        if self.next("true", "false", "null"):
            return True
        start = self.pos
        if self.variable() is not None and self.next("is"):
            self.next("not")
            return self.next("null")
        self.pos = start
        if self.number():
            return self.next("=", "<>", "!=", "^=", "<", ">", "<=", ">=") and self.number()
        self.pos = start
        declared = self.variable()
        return declared is not None and [t.text for t in declared] == ["boolean"]

    def variable(self) -> list[_Token] | None:
        if self.pos < len(self.code) and self.code[self.pos].kind == "word" \
                and self.code[self.pos].text in self.scope.names:
            self.pos += 1
            return self.scope.names[self.code[self.pos - 1].text]
        return None

    def number(self) -> bool:
        self.next("-")
        if self.pos < len(self.code) and self.code[self.pos].kind == "number":
            self.pos += 1
            return True
        declared = self.variable()
        return bool(declared) and declared[0].text in _NUMBER_TYPES and not any(t.text in ("%", ".") for t in declared)


# --- the uploaded routines ------------------------------------------------------------------------

@dataclass
class _Routine:
    masked: str
    package: str | None
    schema: str
    name: str
    has_out: bool
    source: str
    effect: Effect = NOTHING


_HANDLER = re.compile(r"\bEXCEPTION\s*WHEN\b", re.I)


class RoutineEffects:
    """What each uploaded function, procedure and trigger can do, followed through their calls."""

    def __init__(self, objects: Iterable = ()):
        from app.migration.features import mask_oracle
        from app.parsers.oracle_parser import ALTERED_TABLE

        self._by_name: dict[tuple[str | None, str], list[_Routine]] = {}
        self._triggers: dict[str, list[_Routine]] = {}
        self._views: set[str] = set()
        self._packages: dict[str, set[str] | None] = {}      # name -> what it declares; None: it cannot be read
        self._altered: set[str] = set()
        self._tables: dict[str, list] = {}            # name -> the tables, views and others with it
        routines = []
        for obj in objects:
            kind = getattr(obj.type, "value", obj.type)
            if kind == "view":
                self._views.add(obj.name.lower())
            if kind == "table" and ALTERED_TABLE in obj.oracle_features:
                self._altered.add(obj.name.lower())
            if kind == "package":
                try:
                    declared = _declared_names(mask_oracle(obj.source_code))
                except ValueError:
                    declared = None
                known = self._packages.get(obj.name.lower(), set())
                self._packages[obj.name.lower()] = None if None in (known, declared) else known | declared
            if kind in ("table", "view", "sequence", "package"):
                self._tables.setdefault(obj.name.lower(), []).append((kind, obj))
            if kind not in ("function", "procedure", "trigger"):
                continue
            try:
                masked = mask_oracle(obj.source_code, keep_positions=True)
            except ValueError:
                masked = ""                                      # unreadable: counts as anything
            routine = _Routine(masked, obj.package.lower() if obj.package else None,
                               obj.object_id.split(":", 1)[1].split(".")[0].lower(), obj.name.lower(),
                               any(getattr(p.mode, "value", p.mode).lower() != "in" for p in obj.params), obj.source_code)
            routines.append(routine)
            if kind == "trigger":
                table = obj.trigger.table.rsplit(".", 1)[-1] if obj.trigger is not None else "*"
                self._triggers.setdefault(table, []).append(routine)
            else:
                self._by_name.setdefault((routine.package, routine.name), []).append(routine)
        self._routines, self._used, self._ready = routines, set(), False

    def _follow(self) -> None:
        """The smallest effects that agree with each other, recursion included. An effect only grows and
        there are few kinds of error, so this ends, and the result does not depend on the order."""
        if self._ready:
            return
        self._ready = True
        users: dict[int, set[int]] = {}                # routine -> those whose effect used it
        queue, waiting = deque(range(len(self._routines))), set(range(len(self._routines)))
        while queue:
            index = queue.popleft()
            waiting.discard(index)
            routine = self._routines[index]
            self._used = set()
            effect = self._effect(routine)
            for used in self._used:
                users.setdefault(used, set()).add(index)
            if effect.shape != routine.effect.shape:
                routine.effect = effect.either(routine.effect)
                for user in sorted(users.get(id(routine), set()) - waiting):
                    waiting.add(user)
                    queue.append(user)

    def _effect(self, routine: _Routine) -> Effect:
        try:
            effect = _Reader(routine.masked, self, routine.package, routine.source).routine()
        except (_Unreadable, IndexError, RecursionError):
            return _anything(0)

        def outside(kinds: Mapping) -> dict:                     # its own exceptions have no name outside
            return {APPLICATION if k.startswith("user:") else k: v for k, v in kinds.items()}
        return Effect(effect.changes, None, outside(effect.raises), outside(effect.late))

    def _find(self, chain: list[str], package: str | None = None) -> list[_Routine]:
        name = chain[-1]
        if len(chain) == 1:
            own = self._by_name.get((package, name), []) if package else []
            return own or self._by_name.get((None, name), [])
        found = self._by_name.get((chain[-2], name), [])
        if len(chain) == 3:
            return [r for r in found if r.schema == chain[0]]
        if len(chain) == 2 and not found:
            return [r for r in self._by_name.get((None, name), []) if r.schema == chain[0]]
        return found if len(chain) == 2 else []

    def effect_of(self, chain: list[str], package: str | None = None) -> Effect | None:
        self._follow()
        found = self._find(chain, package)
        if not found:
            return None
        self._used.update(map(id, found))
        effect = NOTHING
        for routine in found:                                     # overloads: any of them
            effect = effect.either(routine.effect)
        return effect

    def has_out(self, chain: list[str]) -> bool:
        return any(r.has_out for r in self._by_name.get((chain[-2] if len(chain) > 1 else None, chain[-1]), [])) \
            or any(r.has_out for (_, name), rs in self._by_name.items() if name == chain[-1] for r in rs)

    def altered(self, table: list[str]) -> bool:
        """Whether the upload changes the table after its CREATE TABLE."""
        return table[-1] in self._altered

    def package_names(self, package: str | None) -> set[str] | None:
        return self._packages.get(package, set()) if package else set()

    def column_type(self, table: list[str], column: str) -> str | None:
        """The type a column has in the uploaded DDL, when only one object can be meant."""
        from app.migration.plsql_translator import column_types_from_ddl

        found = self._tables.get(table[-1], [])
        if len(found) != 1 or found[0][0] != "table" or self.altered(table):
            return None
        obj = found[0][1]
        schema = obj.object_id.split(":", 1)[1].split(".")[0].lower()
        if (len(table) == 2 and table[0] != schema) or '"' in obj.source_code:     # "Name" and NAME are two columns
            return None
        found = column_types_from_ddl([obj.source_code]).get(f"{schema}.{table[-1]}.{column}")
        return None if found == "INT" and re.search(r"\bLONG\b", obj.source_code, re.I) else found    # LONG reads as INT

    def table_key(self, table: list[str]) -> tuple[set[str], set[str]]:
        """(every column, the primary key's columns) from the uploaded CREATE TABLE. No key when it is not known, or
        when it does not surely keep rows apart (disabled, not validated, checked only at the end)."""
        import sqlglot
        from sqlglot import exp

        found = self._tables.get(table[-1], [])
        if len(found) != 1 or found[0][0] != "table" or self.altered(table):
            return set(), set()
        obj = found[0][1]
        schema = obj.object_id.split(":", 1)[1].split(".")[0].lower()
        if (len(table) == 2 and table[0] != schema) or '"' in obj.source_code or re.search(
                r"\b(?:DISABLE|NOVALIDATE|DEFERRABLE|DEFERRED|RELY)\b", obj.source_code, re.I):
            return set(), set()
        try:
            created = [s for s in sqlglot.parse(obj.source_code, read="oracle") if isinstance(s, exp.Create)]
        except sqlglot.errors.ParseError:
            return set(), set()
        if len(created) != 1 or not isinstance(created[0].this, exp.Schema):
            return set(), set()
        columns, key = set(), set()
        for item in created[0].this.expressions:
            if isinstance(item, exp.ColumnDef):
                columns.add(item.name.lower())
                if item.find(exp.PrimaryKeyColumnConstraint):
                    key.add(item.name.lower())
            elif not isinstance(item, (exp.Constraint, exp.PrimaryKey, exp.ForeignKey, exp.UniqueColumnConstraint,
                                       exp.CheckColumnConstraint)):
                return set(), set()                                   # perhaps a column that was not understood
            for primary in item.find_all(exp.PrimaryKey):
                key |= {(c.name or c.sql()).lower() for c in primary.expressions}
        return (columns, key) if key <= columns else (columns, set())

    def trigger_errors(self, words: list[str], verb: str) -> set[str]:
        """The kinds of error a change can get from triggers on the tables it names. A DELETE can reach
        other tables through ON DELETE CASCADE, and a change to a view the tables behind it."""
        self._follow()
        everywhere = verb == "delete" or any(w in self._views for w in words)
        found = [r for table, rs in self._triggers.items() if everywhere or table == "*" or table in words
                 for r in rs]
        self._used.update(map(id, found))
        return {kind for r in found for kind in r.effect.raises}


def caught_changes(masked: str, routines: RoutineEffects | None = None,
                   package: str | None = None, source: str | None = None) -> list[CaughtChange] | None:
    """Every handler in ``masked`` (mask_oracle, positions kept) that can catch an error after its block
    changed data. ``source``: the same text unmasked. None: the code has a handler and could not be read, so nobody knows."""
    if not _HANDLER.search(masked):
        return []
    reader = _Reader(masked, routines or RoutineEffects(), package.lower() if package else None, source)
    try:
        reader.routine()
    except (_Unreadable, IndexError, RecursionError):
        return None
    # A handler that was not read as one: a removed comment can glue words ("EXCEPTIONWHEN").
    return reader.caught if reader.sections == len(_HANDLER.findall(masked)) else None
