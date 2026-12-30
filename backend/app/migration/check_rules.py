"""CHECK rules, compared by what they allow (D3 PR D, OC-01).

``oracle_rules`` and ``postgres_rules`` turn an expression into the same canonical form, or None when it uses
anything whose meaning could differ between the two databases: the table then needs a person. Read are numbers and
strings compared with columns of that kind, column against column of one kind, IN, BETWEEN, IS [NOT] NULL, AND, OR
and NOT. Not read: functions and arithmetic, a date beside anything but a DATE column, LIKE, '' (NULL in Oracle),
a string's order (it depends on the collation), and a number written as a string.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation

Rule = tuple
_TOKEN = re.compile(r"\s*(?:(?P<string>'(?:[^']|'')*')|(?P<number>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)(?![\w$#])"
                    r"|(?P<quoted>\"[^\"]+\")|(?P<word>[A-Za-z_][\w$#]*)|(?P<sign>::|<>|!=|\^=|<=|>=|[<>=(),\[\]+-]))")
_OPPOSITE = {"<": ">", ">": "<", "<=": ">=", ">=": "<=", "=": "=", "<>": "<>"}
_NUMBER_CASTS = frozenset({"numeric", "integer", "bigint", "smallint"})
_STRING_CASTS = frozenset({"text", "character varying", "bpchar", "character"})


class _Unread(Exception):
    pass


class _Reader:
    """A recursive-descent reader. ``kinds``: {column: "number" | "string" | "char" | "date" | "other"}."""

    def __init__(self, text: str, kinds: Mapping[str, str], postgres: bool):
        self.kinds, self.postgres, self.at = kinds, postgres, 0
        self.tokens: list[tuple[str, str]] = []
        place, text = 0, text.rstrip()
        if _depth(text) > 12:                         # each bracket is read twice at worst
            raise _Unread
        while place < len(text):
            match = _TOKEN.match(text, place)
            if match is None:
                raise _Unread
            self.tokens.append((match.lastgroup or "", match.group(match.lastgroup or 0)))
            place = match.end()

    def peek(self, *words: str) -> bool:
        kind, text = self.tokens[self.at] if self.at < len(self.tokens) else ("", "")
        return kind in ("word", "sign") and text.upper() in words

    def take(self, *words: str) -> bool:
        if self.peek(*words):
            self.at += 1
            return True
        return False

    def need(self, word: str) -> None:
        if not self.take(word):
            raise _Unread

    # --- conditions ---------------------------------------------------------------------

    def whole(self) -> Rule:
        found = self.either()
        if self.at < len(self.tokens):
            raise _Unread
        return found

    def either(self) -> Rule:
        parts = [self.both()]
        while self.take("OR"):
            parts.append(self.both())
        return _joined("or", parts)

    def both(self) -> Rule:
        parts = [self.single()]
        while self.take("AND"):
            parts.append(self.single())
        return _joined("and", parts)

    def single(self) -> Rule:
        if self.take("NOT"):
            return ("not", self.single())
        if self.peek("("):                            # a condition in brackets, or an operand in brackets
            back = self.at
            try:
                self.at += 1
                found = self.either()
                self.need(")")
                if not self.peek("=", "<>", "!=", "^=", "<", ">", "<=", ">=", "IS", "IN", "NOT", "BETWEEN", "::"):
                    return found
            except _Unread:
                pass
            self.at = back
        return self.comparison()

    def comparison(self) -> Rule:
        left = self.operand()
        if self.take("IS"):
            negated = self.take("NOT")
            self.need("NULL")
            if left[0] != "column":
                raise _Unread
            return ("not null" if negated else "null", left[1])
        negated = self.take("NOT")
        if self.take("IN"):
            self.need("(")
            return self.listed(left, self.operands(")"), negated)
        if self.take("BETWEEN"):
            low = self.operand()
            self.need("AND")
            high = self.operand()
            if negated:
                return _joined("or", [self.compared("<", left, low), self.compared(">", left, high)])
            return _joined("and", [self.compared(">=", left, low), self.compared("<=", left, high)])
        if negated or self.at >= len(self.tokens):
            raise _Unread
        kind, sign = self.tokens[self.at]
        sign = "<>" if sign in ("!=", "^=") else sign
        if kind != "sign" or sign not in _OPPOSITE:
            raise _Unread
        self.at += 1
        if self.postgres and self.peek("ANY", "ALL"):   # how PostgreSQL shows IN and NOT IN
            word = self.tokens[self.at][1].upper()
            self.at += 1
            if (sign, word) not in (("=", "ANY"), ("<>", "ALL")):
                raise _Unread
            self.need("(")
            values = self.array()
            self.need(")")
            return self.listed(left, values, word == "ALL")
        return self.compared(sign, left, self.operand())

    def listed(self, left: Rule, values: list[Rule], negated: bool) -> Rule:
        sign = "<>" if negated else "="
        return _joined("and" if negated else "or", [self.compared(sign, left, v) for v in values])

    def compared(self, sign: str, left: Rule, right: Rule) -> Rule:
        if left[0] != "column":
            left, right, sign = right, left, _OPPOSITE[sign]
        if left[0] != "column":
            raise _Unread
        kind = self.kinds[left[1]]
        if right[0] == "column":
            if kind != self.kinds[right[1]] or kind not in ("number", "string", "date"):
                raise _Unread
            if right[1] < left[1]:
                left, right, sign = right, left, _OPPOSITE[sign]
        elif (kind == "number") != (right[0] == "number") or kind in ("date", "other"):
            raise _Unread
        if kind not in ("number", "date") and sign not in ("=", "<>"):
            raise _Unread
        return ("compare", left[1], sign, right)

    # --- operands -----------------------------------------------------------------------

    def operands(self, end: str) -> list[Rule]:
        found = [self.operand()]
        while self.take(","):
            found.append(self.operand())
        self.need(end)
        return found

    def array(self) -> list[Rule]:
        if self.take("("):
            found = self.array()
            self.need(")")
        else:
            self.need("ARRAY")
            self.need("[")
            found = self.operands("]")
        while self.take("::"):
            if self.cast() not in {"text", "numeric"}:
                raise _Unread
            self.need("[")
            self.need("]")
        return found

    def cast(self) -> str:
        words = []
        while self.at < len(self.tokens) and self.tokens[self.at][0] == "word" and not self.peek("AND", "OR", "IS", "NOT", "IN"):
            words.append(self.tokens[self.at][1].lower())
            self.at += 1
        if self.peek("("):                            # a length or a precision can change the value
            raise _Unread
        return " ".join(words)

    def operand(self) -> Rule:
        if self.take("("):
            found = self.operand()
            self.need(")")
        elif self.peek("-", "+"):
            negative = self.tokens[self.at][1] == "-"
            self.at += 1
            found = self.operand()
            if found[0] != "number":
                raise _Unread
            found = ("number", -found[1]) if negative else found
        elif self.at >= len(self.tokens):
            raise _Unread
        else:
            kind, text = self.tokens[self.at]
            self.at += 1
            if kind == "number":
                number = Decimal(text)
                if abs(number.adjusted()) > 125:      # more than a NUMBER holds
                    raise _Unread
                found = ("number", number)
            elif kind == "string":
                found = ("string", text[1:-1].replace("''", "'"))
            elif kind in ("word", "quoted"):
                name = text.strip('"') if kind == "quoted" else text
                plain = (name == name.lower()) if self.postgres else (kind == "word" or name == name.upper())
                if not plain or name.lower() not in self.kinds:
                    raise _Unread
                found = ("column", name.lower())
            else:
                raise _Unread
        while self.postgres and self.take("::"):
            found = self.converted(found, self.cast())
        if found == ("string", ""):                   # NULL in Oracle, a value in PostgreSQL
            raise _Unread
        return found

    def converted(self, value: Rule, to: str) -> Rule:
        if value[0] == "column":
            if to == "text" and self.kinds[value[1]] == "string":
                return value
        elif to in _STRING_CASTS and value[0] == "string":
            return value
        elif to in _NUMBER_CASTS:
            try:
                number = Decimal(value[1])
            except InvalidOperation:
                raise _Unread from None
            if number.is_finite() and (to == "numeric" or number == number.to_integral_value()):
                return ("number", number)
        raise _Unread


def _depth(text: str) -> int:
    depth = deepest = 0
    for ch in text:
        depth += (ch == "(") - (ch == ")")
        deepest = max(deepest, depth)
    return deepest


def _joined(word: str, parts: list[Rule]) -> Rule:
    flat: set[Rule] = set()
    for part in parts:
        flat |= part[1] if part[0] == word else {part}
    return next(iter(flat)) if len(flat) == 1 else (word, frozenset(flat))


def _read(text: str, kinds: Mapping[str, str], postgres: bool) -> frozenset[Rule] | None:
    try:
        rule = _Reader(text, kinds, postgres).whole()
    except (_Unread, RecursionError):
        return None
    # A CHECK refuses a row only when it is false, so CHECK (a AND b) is CHECK (a) and CHECK (b).
    return rule[1] if rule[0] == "and" else frozenset({rule})


def oracle_rules(text: str, kinds: Mapping[str, str]) -> frozenset[Rule] | None:
    """The rules an Oracle CHECK's expression sets; None when it is not read."""
    return _read(text, kinds, postgres=False)


def postgres_rules(definition: str, kinds: Mapping[str, str]) -> frozenset[Rule] | None:
    """The same for pg_get_constraintdef's ``CHECK (...)``; None also for NOT VALID and NO INHERIT."""
    match = re.fullmatch(r"CHECK (\(.*\))", definition, re.S)
    return _read(match.group(1), kinds, postgres=True) if match else None


def required_columns(rules: Iterable[Rule]) -> set[str]:
    """The columns that ``rules`` demand a value of: CHECK (c IS NOT NULL) is NOT NULL."""
    return {rule[1] for rule in rules if rule[0] == "not null"}


def shown(rule: Rule) -> str:
    """The rule as SQL that both databases read the same way."""
    word = rule[0]
    if word in ("and", "or"):
        return f" {word.upper()} ".join(f"({text})" for text in sorted(map(shown, rule[1])))
    if word == "not":
        return f"NOT ({shown(rule[1])})"
    if word in ("null", "not null"):
        return f"{rule[1]} IS {word.upper()}"
    _, column, sign, (kind, value) = rule
    if kind == "string":
        value = "'" + value.replace("'", "''") + "'"
    return f"{column} {sign} {format(value, 'f') if kind == 'number' else value}"


def kind_of(pg_type: str) -> str:
    """The kind of a column, by the PostgreSQL type its Oracle type converts to."""
    base = re.sub(r"\(.*?\)", "", pg_type.lower()).strip()
    if base in ("numeric", "integer", "bigint", "smallint"):
        return "number"
    if pg_type.lower() == "timestamp(0)":                # an Oracle DATE; finer times are not kept alike
        return "date"
    if base in ("varchar", "character varying", "text"):
        return "string"
    return "char" if base in ("char", "character") else "other"
