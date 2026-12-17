"""Deterministic Oracle SQL to PostgreSQL translation.

SQLGlot handles supported dialect transformations. This module also detects
Oracle constructs that need special handling instead of silently emitting
potentially incorrect PostgreSQL SQL.

Rules on top of SQLGlot (Stage 1 design, section 5 and decisions D2/D3):

* R1  ``''`` is NULL in Oracle: an empty string literal becomes ``NULL``.
* R3  ``a || b`` ignores NULLs in Oracle: ``NULLIF(CONCAT(a, b), '')``.
* R5  ``CAST(x AS DATE)`` keeps the time in Oracle: ``TIMESTAMP(0)``. Date arithmetic is
      in days: ``d1 - d2`` becomes ``EXTRACT(EPOCH FROM (d1 - d2)) / 86400`` (fractional,
      like Oracle) and ``d +/- n`` becomes ``d +/- (n) * INTERVAL '1 day'``. Needs to know
      which operands are dates (``date_names``, date functions, GREATEST/CASE of dates).
* R4  Division is exact decimal, as with Oracle NUMBER: ``CAST(a AS DECIMAL) / b``.
* R6  ``TRUNC(d)`` / ``TRUNC(d, 'MM')`` on dates: ``DATE_TRUNC('day' | 'month', d)``.
* R7  ``ADD_MONTHS(d, n)`` keeps month-ends month-ends, like Oracle.
* R8  ``seq.NEXTVAL`` / ``seq.CURRVAL``: ``NEXTVAL('seq')`` / ``CURRVAL('seq')``.
* R9  The top-N ROWNUM pattern becomes ``LIMIT`` with Oracle's NULL, negative
      and fractional behaviour (D3). Any other ROWNUM is still unsupported.
* R10 ``SYSDATE``: ``CAST(DATE_TRUNC('second', STATEMENT_TIMESTAMP()) AS TIMESTAMP(0))``
      (D2). Truncate, then cast: a plain cast to ``TIMESTAMP(0)`` would round up.
* R13 Package constants and inlinable variables are replaced by their literal.
* R14 One shape of hierarchical query (Option A, 8 Dec 2026): one table, ``START WITH``,
      ``CONNECT BY PRIOR a = b``, optional ``LEVEL`` and one optional
      ``SYS_CONNECT_BY_PATH(column, 'literal')``. It becomes a recursive CTE that keeps Oracle's
      two refusals: ORA-30004 (separator in a value, via ``pv_compat.connect_by_path_checked``,
      SQLSTATE PV001, step 7d) and ORA-01436 (a loop in the data, via the ``CYCLE`` clause and
      ``pv_compat.connect_by_no_cycle``, SQLSTATE PV002, D2 option a). See ``_r14``.

Everything SQLGlot can't render safely is reported, never emitted as if it worked:
``(+)`` outer joins (SQLGlot would silently drop the ``(+)`` and turn the outer
join into an inner join), ``CONNECT BY`` outside the R14 shape, database links, ``TO_DATE``, functions
with no PostgreSQL rule, and any Oracle-only name left in the output.

Context the caller (the converter) supplies, all optional:

* ``date_names`` / ``number_names``: columns, variables and parameters known to be
  dates or numbers. ``TRUNC(x)`` with one argument is a date or a number function
  in Oracle; without knowing which, it's reported rather than guessed.
* ``known_functions``: user routines that will exist in PostgreSQL
  (``get_emp_grade``, ``payroll_pkg.net_pay``).
* ``function_renames``: unqualified calls to qualify, e.g. ``net_pay`` inside the
  package becomes ``payroll_pkg.net_pay``.
* ``constants``: names to inline, ``{"payroll_pkg.c_allowance": "2500"}``.
"""

from __future__ import annotations

import re
from types import MappingProxyType
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp


@dataclass
class TranslationResult:
    """Result of translating one SQL statement."""

    source_sql: str
    target_sql: str
    warnings: list[str] = field(default_factory=list)
    unsupported_features: list[str] = field(default_factory=list)

    @property
    def successful(self) -> bool:
        return not self.unsupported_features


@dataclass(frozen=True)
class _Context:
    date_names: frozenset[str]
    number_names: frozenset[str]
    known_functions: frozenset[str]
    function_renames: Mapping[str, str]
    constants: Mapping[str, str]
    bare_functions: frozenset[str] = frozenset()


# Functions that exist in PostgreSQL with the same meaning, when SQLGlot leaves them
# as plain (anonymous) calls. Anything else unknown is reported.
_POSTGRES_NATIVE = frozenset({
    "abs", "ceil", "floor", "mod", "power", "sqrt", "sign", "round", "trunc", "greatest", "least",
    "coalesce", "nullif", "upper", "lower", "length", "substr", "trim", "ltrim", "rtrim", "lpad", "rpad",
    "replace", "count", "sum", "avg", "min", "max", "to_char", "initcap", "ascii", "chr",
})

# Oracle TRUNC/ROUND date formats -> PostgreSQL DATE_TRUNC units. Formats whose
# meaning depends on Oracle NLS settings (DAY, DY, D, W, WW) are left out on purpose.
_TRUNC_UNITS = {
    **dict.fromkeys(("SYYYY", "YYYY", "YEAR", "SYEAR", "YYY", "YY", "Y"), "year"),
    **dict.fromkeys(("Q",), "quarter"),
    **dict.fromkeys(("MONTH", "MON", "MM", "RM"), "month"),
    **dict.fromkeys(("IW",), "week"),
    **dict.fromkeys(("DDD", "DD", "J"), "day"),
    **dict.fromkeys(("HH", "HH12", "HH24"), "hour"),
    **dict.fromkeys(("MI",), "minute"),
}

_SYSDATE_SQL = "CAST(DATE_TRUNC('second', STATEMENT_TIMESTAMP()) AS TIMESTAMP(0))"

# Oracle-only names that must never reach PostgreSQL (checked on the output, strings masked).
_ORACLE_LEFTOVERS = re.compile(
    r"\b(ROWNUM|SYSDATE|NVL2?|DECODE|ADD_MONTHS|MONTHS_BETWEEN|LAST_DAY|NEXT_DAY|LISTAGG|INSTR|SYS_GUID|"
    r"SYS_CONNECT_BY_PATH|PRIOR|DUAL)\b|\bCONNECT\s+BY\b|\.\s*(NEXTVAL|CURRVAL)\b",
    re.I,
)


def _pg(sql: str) -> exp.Expression:
    return sqlglot.parse_one(sql, read="postgres")


def _sql(node: exp.Expression) -> str:
    return node.sql(dialect="postgres")


def _contains_rownum(tree: exp.Expression) -> bool:
    """Detect ROWNUM references in the parsed SQL expression."""
    return any(
        isinstance(node, exp.Column)
        and node.name.upper() == "ROWNUM"
        for node in tree.walk()
    )


def _remove_dual(tree: exp.Expression) -> None:
    """Remove Oracle DUAL from simple SELECT statements."""
    for select in tree.find_all(exp.Select):
        from_clause = select.args.get("from_")

        if from_clause is None:
            continue

        source = from_clause.this

        if (
            isinstance(source, exp.Table)
            and source.name.upper() == "DUAL"
            and not source.db
            and not source.catalog
            and not select.args.get("joins")
        ):
            select.args.pop("from_", None)


# --- checks on the Oracle tree -------------------------------------------------------

# --- schema qualifiers and quoted names (schema-aware migration, part B) -------------

#: An Oracle name that is the same quoted or not ("EMP" = EMP): upper case, Oracle name characters.
_ORACLE_CANONICAL = re.compile(r"[A-Z_][A-Z0-9_$#]*")
#: A name PostgreSQL takes unquoted (before the reserved-word check).
_PG_PLAIN = re.compile(r"[a-z_][a-z0-9_]*")


def _fold_quoted(ident: exp.Identifier) -> None:
    """Oracle's rule for one quoted name, written for PostgreSQL. "EMP" is EMP in Oracle, which this
    translation writes as emp: it loses its quotes unless PostgreSQL needs them (a reserved word, a $
    or #). Any other quoted name ("EmpSeq", "a b", "x""y") keeps its exact text, quoted."""
    if not ident.quoted or not _ORACLE_CANONICAL.fullmatch(ident.this):
        return
    low = ident.this.lower()
    ident.set("this", low)
    ident.set("quoted", not _PG_PLAIN.fullmatch(low) or low in POSTGRES_RESERVED)


def _schema_of(ident: exp.Expression) -> str | None:
    """The canonical Oracle schema an identifier names (as object ids write it), or None.

    A quoted, case-sensitive name ("Legacy") comes back quoted, as written: it is never a map key, so it
    is never mapped to the target of its upper-case look-alike LEGACY (F1, 17 Dec)."""
    from app.contracts.object_ids import normalize_identifier

    if not isinstance(ident, exp.Identifier):
        return None
    if ident.quoted and ident.this != ident.this.upper():
        return '"' + ident.this.replace('"', '""') + '"'
    try:
        return normalize_identifier(ident.this if ident.quoted is False else f'"{ident.this}"')
    except ValueError:
        return None


def _outside_map(what: str, written: str, schema: str) -> str:
    if schema.startswith('"'):
        return (f"{what} {written} is in Oracle schema {schema}: a quoted, case-sensitive name, which Oracle keeps "
                f"apart from {schema[1:-1].replace(chr(34) * 2, chr(34)).upper()}. PixelVyne cannot tell the two "
                "apart, so it maps neither to the other: review the object.")
    return (f"{what} {written} is in Oracle schema {schema}, which is not in the project's schema map: "
            "add the schema to the map, or review the object.")


def _map_schemas(tree: exp.Expression, schema_map: Mapping[str, str],
                 packages: frozenset[str] = frozenset()) -> list[str]:
    """Resolve every schema qualifier through the map and fold quoted names (Oracle's rules).

    * table ``schema.t`` and column ``schema.t.c``: the schema becomes its mapped PostgreSQL schema;
    * ``schema.seq.NEXTVAL`` / ``CURRVAL``: the same, in the sequence name (R8 writes the literal);
    * a call ``schema.f(...)`` or ``schema.pkg.f(...)``: the upload schema (which maps to public, where
      every uploaded routine is deployed) is dropped; a call into another schema is reported, because
      routines outside the upload schema are not deployed;
    * an unmapped schema is reported (so the result is not successful and never deployed), never sent
      to public;
    * ``schema.pkg.name`` where ``pkg`` is an uploaded package (``packages``): a package variable or
      constant, so the upload schema is dropped like a call's, and another schema is reported;
    * a three-part table name (database link or catalog) is reported.
    """
    from app.schema.schema_map import UPLOAD_TARGET, upload_schema

    problems: list[str] = []
    for ident in list(tree.find_all(exp.Identifier)):
        _fold_quoted(ident)

    def mapped(what: str, node: exp.Expression, key: str) -> None:
        part = node.args.get(key)
        schema = _schema_of(part)
        if schema is None:
            return
        target = schema_map.get(schema)
        if target is None:
            problems.append(_outside_map(what, node.sql(dialect="oracle"), schema))
        else:
            node.set(key, exp.to_identifier(target))

    for table in list(tree.find_all(exp.Table)):
        if table.args.get("catalog") is not None:
            problems.append(f"Table {table.sql(dialect='oracle')} has three parts (a database link or catalog); "
                            "it is not supported.")
        elif table.args.get("db") is not None:
            mapped("Table", table, "db")
    for column in list(tree.find_all(exp.Column)):
        if column.args.get("db") is None:
            continue
        sequence = column.name.upper() in ("NEXTVAL", "CURRVAL")
        schema = _schema_of(column.args["db"])
        if not sequence and column.table.lower() in packages and schema in schema_map:
            if schema == upload_schema() and schema_map[schema] == UPLOAD_TARGET:
                column.set("db", None)          # legacy.pkg.c  ->  pkg.c (members live in schema pkg, D1)
            else:
                problems.append(f"{column.sql(dialect='oracle')} is a package member in Oracle schema {schema} "
                                f"(mapped to {schema_map[schema]}): routines outside the upload schema are not "
                                "deployed yet.")
            continue
        mapped("Sequence" if sequence else "Column", column, "db")
    for call in list(tree.find_all(exp.Anonymous)):
        dot = call.parent
        if not isinstance(dot, exp.Dot) or dot.expression is not call:
            continue
        head = dot.this
        while isinstance(head, exp.Dot):
            head = head.this
        schema = _schema_of(head)
        if schema is not None and schema.startswith('"'):
            problems.append(_outside_map("Call", dot.sql(dialect="oracle"), schema))
            continue
        if schema is None or schema not in schema_map:
            continue                    # a package call, or an unknown prefix (reported as an unknown routine)
        if dot.this is head and schema in packages:
            problems.append(f"Call {dot.sql(dialect='oracle')}: {schema} is both a schema in the map and an uploaded "
                            "package, and which one Oracle takes is not verified, so it is not guessed.")
            continue
        if schema == upload_schema() and schema_map[schema] == UPLOAD_TARGET:
            if dot.this is head:        # schema.f(...)  ->  f(...)
                dot.replace(call)
            else:                       # schema.pkg.f(...)  ->  pkg.f(...)
                head.parent.replace(head.parent.expression)
        else:
            problems.append(f"Call {dot.sql(dialect='oracle')} is in Oracle schema {schema} (mapped to "
                            f"{schema_map[schema]}): routines outside the upload schema are not deployed yet.")
    return problems


def _bare_calls(tree: exp.Expression, ctx: _Context) -> None:
    """``f`` / ``pkg.f`` -> ``f()`` / ``pkg.f()`` for the uploaded functions without parameters that
    Oracle calls without brackets (see translate_sql's ``bare_functions``)."""
    if not ctx.bare_functions:
        return
    aliases = {a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias}
    aliases |= {t.alias.lower() for t in tree.find_all(exp.Table) if t.alias}
    for column in list(tree.find_all(exp.Column)):
        if column.args.get("db") is not None or isinstance(column.this, exp.Star):
            continue
        name, table = column.name.lower(), column.table.lower()
        if not table and name in ctx.bare_functions and name not in aliases:
            column.replace(exp.Anonymous(this=column.name))
        elif table and f"{table}.{name}" in ctx.bare_functions and table not in aliases:
            column.replace(exp.Dot(this=exp.to_identifier(column.table), expression=exp.Anonymous(this=column.name)))


def _function_name(node: exp.Anonymous) -> str:
    parent = node.parent
    if isinstance(parent, exp.Dot) and parent.expression is node:
        return f"{parent.this.name}.{node.name}".lower()
    return node.name.lower()


def _check(tree: exp.Expression, ctx: _Context) -> list[str]:
    problems: list[str] = []
    if tree.find(exp.Connect):
        problems.append("CONNECT BY (hierarchical query) has no rule yet; it needs a recursive CTE.")
    for table in tree.find_all(exp.Table):
        if "@" in table.sql(dialect="oracle"):
            problems.append(f"Database link {table.sql(dialect='oracle')} is not supported.")
    if tree.find(exp.StrToDate):
        problems.append("TO_DATE has no rule yet (Oracle DATE keeps the time of day).")
    for call in tree.find_all(exp.Anonymous):
        name = _function_name(call)
        if name == "trunc" or name in _POSTGRES_NATIVE:
            continue
        if name in ctx.known_functions or name in ctx.function_renames:
            continue
        problems.append(f"Function {name}() has no PostgreSQL rule and is not a known routine.")
    problems.extend(_reserved_columns(tree))
    return problems


#: PostgreSQL reserved words that Oracle reads the same way (a value, never a column): left alone.
_SAME_IN_ORACLE = frozenset({"current_date", "current_timestamp", "localtimestamp", "user", "null", "true", "false"})


def _reserved_columns(tree: exp.Expression) -> list[str]:
    """A plain column whose name PostgreSQL reserves cannot be written unquoted: either the SQL fails
    to deploy, or worse, PostgreSQL reads the name as its own value. LOCALTIME, CURRENT_ROLE,
    CURRENT_SCHEMA, CURRENT_CATALOG, SESSION_USER and SYSTEM_USER are ordinary column names in Oracle,
    but PostgreSQL returns the clock or the user name instead of the column, without an error. Oracle
    has no CURRENT_TIME or CURRENT_USER either (it has USER), so SQLGlot's CurrentTime and CurrentUser
    are columns too. Reported, never emitted."""
    names = set()
    for column in tree.find_all(exp.Column):
        ident = column.this
        if isinstance(ident, exp.Identifier) and not ident.quoted and not column.table:
            name = ident.name.lower()
            if name in POSTGRES_RESERVED and name not in _SAME_IN_ORACLE:
                names.add(name)
    if tree.find(exp.CurrentTime):
        names.add("current_time")
    if tree.find(exp.CurrentUser):   # Oracle has USER, not CURRENT_USER: a column there, a value here
        names.add("current_user")
    return [f"Column {name}: its name is reserved in PostgreSQL, which would read it as a key word or its own "
            f"value, not the column; quote or rename the column." for name in sorted(names)]


# --- R9: top-N ROWNUM ----------------------------------------------------------------

def _rownum_limit(where: exp.Expression) -> tuple[str, exp.Expression] | None:
    """('<=' | '<', n) when the WHERE is exactly ROWNUM <= n / ROWNUM < n (or n >= ROWNUM ...)."""
    def is_rownum(node: exp.Expression) -> bool:
        return isinstance(node, exp.Column) and node.name.upper() == "ROWNUM" and not node.table

    if isinstance(where, (exp.LTE, exp.LT)) and is_rownum(where.this) and not _contains_rownum(where.expression):
        return ("<=" if isinstance(where, exp.LTE) else "<"), where.expression
    if isinstance(where, (exp.GTE, exp.GT)) and is_rownum(where.expression) and not _contains_rownum(where.this):
        return ("<=" if isinstance(where, exp.GTE) else "<"), where.this
    return None


def _apply_top_n(tree: exp.Expression) -> None:
    """Rewrite every safe top-N select in place: the LIMIT goes where the ORDER BY is."""
    for select in list(tree.find_all(exp.Select)):
        where = select.args.get("where")
        from_clause = select.args.get("from_")
        if not where or not from_clause or select.args.get("joins"):
            continue
        limit = _rownum_limit(where.this)
        subquery = from_clause.this
        if not limit or not isinstance(subquery, exp.Subquery) or not isinstance(subquery.this, exp.Select):
            continue
        inner = subquery.this
        if not inner.args.get("order") or inner.args.get("limit") or inner.args.get("offset"):
            continue
        if any(_contains_rownum(e) for e in select.expressions):
            continue
        op, n = limit
        n_sql = _sql(n)
        count = f"FLOOR({n_sql})" if op == "<=" else f"CEIL({n_sql}) - 1"
        # Oracle: ROWNUM <= NULL gives no rows, a negative or zero limit gives no rows.
        inner.set("limit", exp.Limit(expression=_pg(f"CAST(GREATEST(COALESCE({count}, 0), 0) AS BIGINT)")))
        select.set("where", None)


# --- the other rules (applied children first) ------------------------------------------

def _has_interval(node: exp.Expression) -> bool:
    return isinstance(node, exp.Interval) or (
        isinstance(node, exp.Mul) and any(isinstance(side, exp.Interval) for side in (node.this, node.expression))
    )


def _is_date(node: exp.Expression, ctx: _Context) -> bool:
    if isinstance(node, exp.Paren):
        return _is_date(node.this, ctx)
    if isinstance(node, (exp.CurrentTimestamp, exp.AddMonths, exp.LastDay, exp.DateTrunc)):
        return True
    if isinstance(node, exp.Cast):
        return node.to.is_type("timestamp", "date", "timestamptz")
    if isinstance(node, exp.Column):
        return node.name.lower() in ctx.date_names or node.sql(dialect="oracle").lower() in ctx.date_names
    if isinstance(node, exp.Anonymous) and node.name.lower() == "date_trunc":
        return True
    if isinstance(node, (exp.Greatest, exp.Least, exp.Coalesce)):
        return any(_is_date(arg, ctx) for arg in [node.this, *node.expressions] if arg is not None)
    if isinstance(node, exp.Case):
        branches = [i.args.get("true") for i in node.args.get("ifs", [])] + [node.args.get("default")]
        return any(_is_date(b, ctx) for b in branches if b is not None)
    if isinstance(node, (exp.Add, exp.Sub)):
        # date +/- n days, as rewritten by R5 (date + n * INTERVAL '1 day')
        return (_is_date(node.this, ctx) and _has_interval(node.expression)) or (
            isinstance(node, exp.Add) and _has_interval(node.this) and _is_date(node.expression, ctx)
        )
    return False


def _is_number(node: exp.Expression, ctx: _Context) -> bool:
    if isinstance(node, exp.Paren):
        return _is_number(node.this, ctx)
    if isinstance(node, exp.Literal) and not node.is_string:
        return True
    if isinstance(node, exp.Column):
        return node.name.lower() in ctx.number_names or node.sql(dialect="oracle").lower() in ctx.number_names
    if isinstance(node, (exp.Add, exp.Sub)) and (_has_interval(node.this) or _has_interval(node.expression)):
        return False
    return isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Round, exp.Trunc, exp.Extract, exp.Neg))


def _rewrite(node: exp.Expression, ctx: _Context, problems: list[str]) -> exp.Expression | None:
    """Return a replacement for ``node`` (its children are already rewritten), or None."""
    if isinstance(node, exp.Literal) and node.is_string and node.this == "":
        return exp.Null()

    if isinstance(node, exp.CurrentTimestamp) and node.args.get("sysdate"):
        return _pg(_SYSDATE_SQL)

    if isinstance(node, exp.Column) and node.name.upper() in ("NEXTVAL", "CURRVAL") and node.table:
        # Oracle allows [schema.]sequence.NEXTVAL/CURRVAL. Preserve the schema
        # qualifier and quoted identifier case in PostgreSQL's sequence name.
        def _sequence_identifier(identifier: exp.Identifier) -> str:
            value = identifier.this if identifier.args.get("quoted") else identifier.this.lower()
            return f'"{value.replace(chr(34), chr(34) * 2)}"' if identifier.args.get("quoted") else value

        sequence_parts = []
        if node.args.get("db") is not None:
            sequence_parts.append(_sequence_identifier(node.args["db"]))
        sequence_parts.append(_sequence_identifier(node.args["table"]))
        sequence = ".".join(sequence_parts)
        return exp.Anonymous(this=node.name.upper(), expressions=[exp.Literal.string(sequence)])

    if isinstance(node, exp.Column):
        key = node.sql(dialect="oracle").lower()
        if key in ctx.constants:
            return sqlglot.parse_one(ctx.constants[key], read="oracle")

    if isinstance(node, exp.DateTrunc):
        unit = node.args.get("unit")
        fmt = unit.name.upper() if unit is not None else "DD"
        if fmt not in _TRUNC_UNITS:
            problems.append(f"TRUNC(date, '{fmt}') has no rule (format depends on Oracle settings).")
            return None
        return _pg(f"DATE_TRUNC('{_TRUNC_UNITS[fmt]}', {_sql(node.this)})")

    if isinstance(node, exp.Anonymous) and node.name.upper() == "TRUNC" and len(node.expressions) == 1:
        arg = node.expressions[0]
        if _is_date(arg, ctx):
            return _pg(f"DATE_TRUNC('day', {_sql(arg)})")
        if _is_number(arg, ctx):
            return None  # PostgreSQL TRUNC(numeric) is the same
        problems.append(f"TRUNC({_sql(arg)}): can't tell a date from a number; its type is needed.")
        return None

    if isinstance(node, exp.AddMonths):
        d, n = _sql(node.this), _sql(node.expression)
        months = f"CAST(TRUNC({n}) AS INT)"
        # Oracle: a month-end date stays a month-end (30 Nov - 6 months = 31 May), time kept.
        return _pg(
            f"CASE WHEN DATE_TRUNC('day', {d}) = DATE_TRUNC('month', {d}) + INTERVAL '1 month - 1 day' "
            f"THEN DATE_TRUNC('month', {d}) + ({months} + 1) * INTERVAL '1 month' - INTERVAL '1 day' "
            f"+ ({d} - DATE_TRUNC('day', {d})) "
            f"ELSE {d} + {months} * INTERVAL '1 month' END"
        )

    if isinstance(node, exp.Div) and not node.args.get("typed"):
        # Oracle NUMBER division is exact decimal. SQLGlot would cast to DOUBLE PRECISION
        # (float drift, and ROUND(double precision, 2) doesn't exist in PostgreSQL), and
        # leaving it alone would make 1 / 3 an integer division (0) in PostgreSQL.
        left = node.this
        if not (isinstance(left, exp.Cast) and left.to.is_type("decimal")):
            left = exp.Cast(this=left, to=exp.DataType.build("DECIMAL"))
        return exp.Div(this=left, expression=node.expression, typed=True)

    if isinstance(node, (exp.Sub, exp.Add)) and not isinstance(node, exp.DPipe):
        left, right = node.this, node.expression
        left_date, right_date = _is_date(left, ctx), _is_date(right, ctx)
        if isinstance(node, exp.Sub) and left_date and right_date:
            # Oracle: date - date = days, with a fraction for the time of day.
            return _pg(f"EXTRACT(EPOCH FROM ({_sql(left)} - {_sql(right)})) / 86400")
        if left_date and not right_date and not _has_interval(right):
            sign = "-" if isinstance(node, exp.Sub) else "+"
            return _pg(f"{_sql(left)} {sign} ({_sql(right)}) * INTERVAL '1 day'")
        if isinstance(node, exp.Add) and right_date and not left_date and not _has_interval(left):
            return _pg(f"{_sql(right)} + ({_sql(left)}) * INTERVAL '1 day'")

    if isinstance(node, exp.LastDay):
        d = _sql(node.this)
        # Oracle LAST_DAY keeps the time of day.
        return _pg(f"DATE_TRUNC('month', {d}) + INTERVAL '1 month - 1 day' + ({d} - DATE_TRUNC('day', {d}))")

    if isinstance(node, exp.DataType) and isinstance(node.parent, exp.Cast):
        if node.is_type("date"):
            return exp.DataType.build("TIMESTAMP(0)", dialect="postgres")
        if node.is_type("int", "smallint", "bigint", "tinyint"):
            return exp.DataType.build("DECIMAL(38, 0)")

    if isinstance(node, exp.Anonymous) and node.name.lower() in ctx.function_renames:
        if not isinstance(node.parent, exp.Dot):
            qualified = ctx.function_renames[node.name.lower()]
            return _pg(f"{qualified}({', '.join(_sql(a) for a in node.expressions)})")

    return None


def _apply_rules(tree: exp.Expression, ctx: _Context, problems: list[str]) -> exp.Expression:
    for node in reversed(list(tree.walk(bfs=False))):
        if node is tree:
            replacement = _rewrite(node, ctx, problems)
            tree = replacement or tree
            continue
        replacement = _rewrite(node, ctx, problems)
        if replacement is not None:
            node.replace(replacement)

    # R3: only the outermost || of a chain, so a || b || c becomes one CONCAT.
    for node in [n for n in tree.find_all(exp.DPipe) if not isinstance(n.parent, exp.DPipe)]:
        parts: list[exp.Expression] = []
        stack = [node]
        while stack:
            current = stack.pop()
            if isinstance(current, exp.DPipe):
                stack.extend([current.expression, current.this])
            else:
                parts.append(current)
        concat = _pg(f"NULLIF(CONCAT({', '.join(_sql(p) for p in parts)}), '')")
        if node is tree:
            tree = concat
        else:
            node.replace(concat)
    return tree


# --- R14: one shape of CONNECT BY -> recursive CTE (Option A) -------------------------

#: Oracle's own names for the two platform helpers' errors (compat.py installs both).
R14_PATH_CHECK = "pv_compat.connect_by_path_checked"
R14_CYCLE_CHECK = "pv_compat.connect_by_no_cycle"

# Select arguments R14 understands; any other one that is set (WHERE, a join, GROUP BY,
# ORDER [SIBLINGS] BY, DISTINCT, ...) keeps the query outside R14.
_R14_ARGS = {"expressions", "from_", "connect", "kind"}
_R14_VIEW = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NO)?FORCE\s+)?(?:EDITIONABLE\s+)?VIEW\s+"
    r"(?:[A-Za-z_][\w$#]*\s*\.\s*)?[A-Za-z_][\w$#]*\s*(?:\([^)]*\))?\s+AS\s+(.*?)[\s;/]*$",
    re.I | re.S,
)


@dataclass(frozen=True)
class _R14Shape:
    table: str                              # as written, lower case (schema.table or table)
    parent_key: str                         # PRIOR side: the parent row's column
    child_key: str                          # the child row's column that points at the parent
    start: exp.Expression                   # START WITH condition, columns unqualified
    outputs: tuple[tuple[str, str, str | None], ...]   # (kind, column, alias); kind: column|level|path
    path_column: str | None
    separator: str | None


#: A name R14 may write unquoted in PostgreSQL. Oracle also allows # in names, which PostgreSQL does not;
#: and pv_ is R14's own prefix for the CTE's helper columns (pv_depth, pv_path, ...). Any other name keeps
#: the query outside R14, so it is reported as before instead of producing SQL that cannot deploy.
_R14_NAME = re.compile(r"^[a-z_][a-z0-9_$]*$")


#: PostgreSQL 16's reserved key words (pg_get_keywords() categories R and T): unquoted, none of them can
#: name a table or column, so R14 leaves the query outside its shape (cross-check of PR #20; a sweep of
#: all 471 key words in every R14 name position found exactly these refused). A database test compares
#: this list with the server's own, so a PostgreSQL upgrade that changes it fails loudly.
POSTGRES_RESERVED = frozenset({
    "all", "analyse", "analyze", "and", "any", "array", "as", "asc", "asymmetric", "authorization",
    "binary", "both", "case", "cast", "check", "collate", "collation", "column", "concurrently",
    "constraint", "create", "cross", "current_catalog", "current_date", "current_role",
    "current_schema", "current_time", "current_timestamp", "current_user", "default", "deferrable",
    "desc", "distinct", "do", "else", "end", "except", "false", "fetch", "for", "foreign", "freeze",
    "from", "full", "grant", "group", "having", "ilike", "in", "initially", "inner", "intersect",
    "into", "is", "isnull", "join", "lateral", "leading", "left", "like", "limit", "localtime",
    "localtimestamp", "natural", "not", "notnull", "null", "offset", "on", "only", "or", "order",
    "outer", "overlaps", "placing", "primary", "references", "returning", "right", "select",
    "session_user", "similar", "some", "symmetric", "system_user", "table", "tablesample", "then",
    "to", "trailing", "true", "union", "unique", "user", "using", "variadic", "verbose", "when",
    "where", "window", "with",
})


def _r14_name_ok(name: str) -> bool:
    """A name R14 can write unquoted: PostgreSQL-safe characters, not reserved, not R14's own pv_ prefix,
    and not an Oracle-only name the translator's final check refuses (PRIOR, DUAL, SYSDATE, ...), so that
    connect_by_rule_applies() and translate_sql() always agree."""
    return (bool(_R14_NAME.match(name)) and not name.startswith("pv_") and name not in POSTGRES_RESERVED
            and not _ORACLE_LEFTOVERS.search(name))


#: Oracle pseudo-columns and value keywords that SQLGlot parses as plain column names. None of them
#: is a column of the table, so R14 refuses them wherever it expects one.
_R14_PSEUDO = frozenset({
    "LEVEL", "CONNECT_BY_ISLEAF", "CONNECT_BY_ISCYCLE", "ROWNUM", "ROWID", "ORA_ROWSCN", "SYSDATE",
    "SYSTIMESTAMP", "CURRENT_DATE", "CURRENT_TIMESTAMP", "LOCALTIMESTAMP", "USER", "UID", "NULL",
})


def _r14_column(node: exp.Expression, names: set[str]) -> str | None:
    """A plain, unquoted column of the one table (optionally qualified by its name or alias)."""
    if not isinstance(node, exp.Column) or node.args.get("db") or node.args.get("catalog"):
        return None
    ident = node.this
    if not isinstance(ident, exp.Identifier) or ident.quoted or ident.name.upper() in _R14_PSEUDO:
        return None
    if node.table and node.table.lower() not in names:
        return None
    return ident.name.lower() if _r14_name_ok(ident.name.lower()) else None


def _r14_shape(tree: exp.Expression) -> tuple[_R14Shape | None, str]:
    """The R14 shape of a parsed Oracle query, or None and the reason it is outside R14."""
    if not isinstance(tree, exp.Select):
        return None, "not a plain SELECT"
    extra = sorted(k for k, v in tree.args.items() if v and k not in _R14_ARGS)
    if extra:
        return None, f"{', '.join(extra)} beside CONNECT BY"
    connect = tree.args["connect"]
    if connect.args.get("nocycle"):
        return None, "NOCYCLE"
    if connect.args.get("start") is None:
        return None, "no START WITH"
    source = tree.args["from_"].this if tree.args.get("from_") else None
    if not isinstance(source, exp.Table) or source.args.get("joins") or "@" in source.sql(dialect="oracle"):
        return None, "not exactly one table"
    if any(isinstance(part, exp.Identifier) and part.quoted for part in source.parts):
        return None, "quoted table name"
    if not all(_r14_name_ok(part.name.lower()) for part in source.parts) or (
            source.alias and not _r14_name_ok(source.alias.lower())):
        return None, "a table name or alias PostgreSQL cannot take unquoted"
    table = ".".join(part.name for part in source.parts).lower()
    names = {source.name.lower(), *( [source.alias.lower()] if source.alias else [] )}

    cond = connect.args["connect"]
    if not isinstance(cond, exp.EQ):
        return None, "the CONNECT BY condition is not one PRIOR a = b"
    prior, other = (cond.this, cond.expression) if isinstance(cond.this, exp.Prior) else (cond.expression, cond.this)
    if not isinstance(prior, exp.Prior) or isinstance(other, exp.Prior):
        return None, "the CONNECT BY condition is not one PRIOR a = b"
    parent_key, child_key = _r14_column(prior.this, names), _r14_column(other, names)
    if parent_key is None or child_key is None:
        return None, "PRIOR a = b must compare two plain columns of the table"

    start = connect.args["start"].copy()
    for node in start.walk():
        if isinstance(node, (exp.Prior, exp.Subquery, exp.Select, exp.Connect)):
            return None, "START WITH uses PRIOR or a subquery"
        if isinstance(node, (exp.CurrentTime, exp.CurrentUser)):   # columns in Oracle, reserved in PostgreSQL
            return None, "START WITH uses current_time or current_user"
        if isinstance(node, exp.Column):
            if node.name.upper() in ("LEVEL", "ROWNUM", "CONNECT_BY_ISLEAF", "CONNECT_BY_ISCYCLE"):
                return None, f"START WITH uses {node.name.upper()}"
            if node.name.upper() in _R14_PSEUDO:
                continue   # SYSDATE, USER ...: values, translated by the SQL rules below
            if _r14_column(node, names) is None:
                return None, "START WITH uses a column of another table"
            node.set("table", None)
        if isinstance(node, exp.Anonymous) and node.name.upper().startswith(("SYS_CONNECT_BY", "CONNECT_BY")):
            return None, "START WITH uses a hierarchical function"

    outputs: list[tuple[str, str, str | None]] = []
    path_column = separator = None
    for item in tree.expressions:
        alias = item.alias.lower() if isinstance(item, exp.Alias) else None
        if isinstance(item, exp.Alias) and (not isinstance(item.args.get("alias"), exp.Identifier)
                                            or item.args["alias"].quoted):
            return None, "quoted column alias"
        if alias is not None and not _r14_name_ok(alias):
            return None, "a column alias PostgreSQL cannot take unquoted"
        node = item.this if isinstance(item, exp.Alias) else item
        if isinstance(node, exp.Column) and node.name.upper() == "LEVEL" and not node.table:
            if alias is None:
                return None, "LEVEL needs a column alias"
            outputs.append(("level", "level", alias))
            continue
        if isinstance(node, exp.Anonymous) and node.name.upper() == "SYS_CONNECT_BY_PATH":
            if path_column is not None:
                return None, "more than one SYS_CONNECT_BY_PATH"
            if alias is None:
                return None, "SYS_CONNECT_BY_PATH needs a column alias"
            args = node.expressions
            column = _r14_column(args[0], names) if len(args) == 2 else None
            sep = args[1] if len(args) == 2 else None
            if column is None or not isinstance(sep, exp.Literal) or not sep.is_string or sep.this == "":
                return None, "SYS_CONNECT_BY_PATH needs a plain column and a non-empty literal separator"
            path_column, separator = column, sep.this
            outputs.append(("path", column, alias))
            continue
        column = _r14_column(node, names)
        if column is None:
            return None, "a select-list item is not a plain column, LEVEL or SYS_CONNECT_BY_PATH"
        outputs.append(("column", column, alias))
    output_names = [alias or column for _kind, column, alias in outputs]
    if len(set(output_names)) != len(output_names):
        return None, "two output columns with the same name"
    return _R14Shape(table, parent_key, child_key, start, tuple(outputs), path_column, separator), ""


def _r14(tree: exp.Expression, ctx: _Context) -> tuple[str | None, list[str]]:
    """R14: the recursive CTE for a query in the R14 shape; (None, []) for any other query.

    Oracle behaviour kept (H3, 16 Nov; D2 option a, 8 Dec):

    * ``LEVEL`` counts from 1 at the START WITH rows; the path starts with the separator.
    * A value holding the separator makes any query that returns the path fail with ORA-30004,
      for the whole hierarchy: the window ``bool_or(has_sep) OVER ()`` sees every row before an
      outer filter, and ``connect_by_path_checked`` raises PV001. A query that does not return the
      path does not evaluate the (STABLE) helper, so it succeeds, as in Oracle (decision H3-1).
    * A loop reached from the START WITH rows makes every query of the view fail with ORA-01436:
      the ``CYCLE`` clause stops the recursion and marks the row that closes the loop, the window
      ``bool_or(is_cycle) OVER ()`` sees the whole hierarchy, and the outer WHERE (never pruned)
      calls ``connect_by_no_cycle``, which raises PV002. A loop not reachable from the START WITH
      rows is never visited, in Oracle or here, so it raises nothing.
    * A NULL value adds the separator alone to the path (Oracle treats NULL as '').

    Unverified, so not claimed (review of PR #20): a CHAR(n) path column. PostgreSQL drops a char(n)
    value's trailing blanks when it becomes text; Oracle is believed to keep them in SYS_CONNECT_BY_PATH,
    which has not been recorded. R14 has no CHAR type information to refuse such a column, so the path of
    a CHAR(n) column may differ from Oracle's. M2 must not route views to R14 until this is resolved or
    accepted by Aarsh. VARCHAR2 columns (the sample's org_chart) are not affected.
    """
    if not tree.find(exp.Connect):
        return None, []
    shape, _reason = _r14_shape(tree)
    if shape is None:
        return None, []
    if shape.path_column and shape.path_column in (ctx.date_names | ctx.number_names):
        return None, [f"SYS_CONNECT_BY_PATH over {shape.path_column}, a date or number: Oracle's implicit "
                      "TO_CHAR format has no rule (R14 covers text columns)."]

    start = translate_sql(
        f"SELECT 1 FROM {shape.table} WHERE {shape.start.sql(dialect='oracle')}",
        date_names=ctx.date_names, number_names=ctx.number_names, known_functions=ctx.known_functions,
        function_renames=ctx.function_renames, constants=ctx.constants,
        schema_map=ALREADY_MAPPED,     # shape.table comes from the tree the map was applied to
    )
    if not start.successful:
        return None, [f"R14: START WITH condition: {problem}" for problem in start.unsupported_features]
    try:
        start_sql = _pg(start.target_sql).args["where"].this.sql(dialect="postgres")
    except sqlglot.errors.ParseError:   # never crash the translator: outside R14, reported as before
        return None, []

    carried = []
    for _kind, column, _alias in shape.outputs:
        if _kind == "column" and column not in carried:
            carried.append(column)
    for column in (shape.parent_key, shape.child_key, shape.path_column):
        if column and column not in carried:
            carried.append(column)

    base = [*carried, "1 AS pv_depth"]
    step = [*(f"pv_c.{c}" for c in carried), "pv_p.pv_depth + 1"]
    checked = [*carried, "pv_depth"]
    if shape.path_column:
        sep = "'" + shape.separator.replace("'", "''") + "'"
        value = f"COALESCE(CAST({{t}}{shape.path_column} AS TEXT), '')"
        has_sep = f"COALESCE(STRPOS(CAST({{t}}{shape.path_column} AS TEXT), {sep}) > 0, FALSE)"
        base += [f"CAST({sep} || {value.format(t='')} AS TEXT) AS pv_path", f"{has_sep.format(t='')} AS pv_has_sep"]
        step += [f"pv_p.pv_path || {sep} || {value.format(t='pv_c.')}", has_sep.format(t="pv_c.")]
        checked += ["pv_path", "pv_has_sep"]

    outputs = []
    for kind, column, alias in shape.outputs:
        if kind == "level":
            outputs.append(f"pv_depth AS {alias}")
        elif kind == "path":
            outputs.append(f"{R14_PATH_CHECK}(pv_path, BOOL_OR(pv_has_sep) OVER ()) AS {alias}")
        else:
            outputs.append(f"{column} AS {alias}" if alias and alias != column else column)

    sql = (
        f"WITH RECURSIVE pv_tree AS (SELECT {', '.join(base)} FROM {shape.table} WHERE {start_sql} "
        f"UNION ALL SELECT {', '.join(step)} FROM {shape.table} AS pv_c "
        f"JOIN pv_tree AS pv_p ON pv_c.{shape.child_key} = pv_p.{shape.parent_key}) "
        f"CYCLE {shape.parent_key} SET pv_is_cycle USING pv_cycle_path, "
        f"pv_checked AS (SELECT {', '.join(checked)}, pv_is_cycle, BOOL_OR(pv_is_cycle) OVER () AS pv_any_cycle "
        f"FROM pv_tree) "
        f"SELECT {', '.join(outputs)} FROM pv_checked "
        f"WHERE {R14_CYCLE_CHECK}(pv_any_cycle) AND NOT pv_is_cycle"
    )
    return sql, []


def connect_by_rule_applies(view_source: str) -> bool:
    """Whether a CREATE VIEW's query is in the R14 shape (feature detection routes it to the rules).

    Syntax only: the translator can still refuse it for a type reason (a date or number path
    column), which then shows as a translator gap, like TRUNC of an unknown type.
    """
    match = _R14_VIEW.match(view_source or "")
    if not match:
        return False
    try:
        tree = sqlglot.parse_one(match.group(1), read="oracle", error_level=sqlglot.ErrorLevel.RAISE)
    except sqlglot.errors.ParseError:
        return False
    return tree is not None and tree.find(exp.Connect) is not None and _r14_shape(tree)[0] is not None


def _leftovers(target_sql: str) -> list[str]:
    masked = re.sub(r"'(?:[^']|'')*'", "''", target_sql)
    names = sorted({(m.group(1) or m.group(2) or "CONNECT BY").upper() for m in _ORACLE_LEFTOVERS.finditer(masked)})
    return [f"PostgreSQL output still contains Oracle-only {name}." for name in names]


#: translate_sql(schema_map=ALREADY_MAPPED): the SQL is a piece of a query whose schemas were mapped.
ALREADY_MAPPED: Mapping[str, str] = MappingProxyType({})


def translate_sql(
    source_sql: str,
    *,
    date_names: Iterable[str] = (),
    number_names: Iterable[str] = (),
    known_functions: Iterable[str] = (),
    function_renames: Mapping[str, str] | None = None,
    constants: Mapping[str, str] | None = None,
    schema_map: Mapping[str, str] | None = None,
    bare_functions: Iterable[str] = (),
) -> TranslationResult:
    """Translate one Oracle SQL statement into PostgreSQL SQL.

    Schema qualifiers are resolved through ``schema_map`` (default: the run's map in force,
    app.schema.active): a mapped Oracle schema becomes its PostgreSQL schema, an unmapped one is
    reported (the object goes to REVIEW), never silently left as the Oracle name or sent to public.

    ``bare_functions``: uploaded functions without parameters (``f``, ``pkg.f``) that Oracle lets code
    call without brackets (``RETURN fin_total + hr_total``); written as calls, ``f()``, because
    PostgreSQL reads a bare name as a column or a variable. The caller leaves out names a column, a
    variable or a parameter shadows (Oracle resolves those first); a name used as an alias in the
    statement is left alone too.

    Unsupported constructs are reported rather than silently treated as
    successfully translated.
    """
    if not source_sql or not source_sql.strip():
        raise ValueError("source_sql must not be empty")

    ctx = _Context(
        date_names=frozenset(n.lower() for n in date_names),
        number_names=frozenset(n.lower() for n in number_names),
        known_functions=frozenset(n.lower() for n in known_functions),
        function_renames={k.lower(): v for k, v in (function_renames or {}).items()},
        constants={k.lower(): v for k, v in (constants or {}).items()},
        bare_functions=frozenset(n.lower() for n in bare_functions),
    )
    warnings: list[str] = []
    unsupported: list[str] = []

    try:
        statements = sqlglot.parse(
            source_sql,
            read="oracle",
            error_level=sqlglot.ErrorLevel.RAISE,
        )
    except sqlglot.errors.ParseError as exc:
        return TranslationResult(
            source_sql=source_sql,
            target_sql="",
            unsupported_features=[f"Oracle SQL parsing failed: {exc}"],
        )

    if len(statements) != 1 or statements[0] is None:
        return TranslationResult(
            source_sql=source_sql,
            target_sql="",
            unsupported_features=[
                "Expected exactly one SQL statement. "
                "Translate multiple statements individually."
            ],
        )

    tree = statements[0]
    if schema_map is None:
        from app.schema.active import active_schema_map

        schema_map = active_schema_map()
    if schema_map is not ALREADY_MAPPED:
        packages = frozenset(name.split(".", 1)[0] for name in
                             (*ctx.constants, *ctx.known_functions, *ctx.function_renames) if "." in name)
        unsupported.extend(_map_schemas(tree, schema_map, packages))

    _bare_calls(tree, ctx)

    # R14 replaces the whole query; outside its shape CONNECT BY is reported by _check as before.
    r14_sql, r14_problems = _r14(tree, ctx)
    if r14_sql is not None or r14_problems:
        if r14_problems:
            return TranslationResult(source_sql=source_sql, target_sql="", unsupported_features=unsupported + r14_problems,
                                     warnings=["Generated SQL is provisional and must not be deployed until "
                                               "unsupported features are resolved."])
        return TranslationResult(source_sql=source_sql, target_sql=r14_sql,
                                 unsupported_features=unsupported + _leftovers(r14_sql))

    unsupported.extend(_check(tree, ctx))

    # Rules first, then top-N: the LIMIT it adds is already PostgreSQL and must not be rewritten.
    tree = _apply_rules(tree, ctx, unsupported)
    _apply_top_n(tree)
    if _contains_rownum(tree):
        unsupported.append(
            "ROWNUM requires query-specific pagination/order analysis; "
            "automatic conversion is not enabled."
        )

    _remove_dual(tree)

    try:
        # RAISE: SQLGlot must refuse what PostgreSQL can't express (it would otherwise
        # drop an Oracle (+) and turn an outer join into an inner join).
        target_sql = tree.sql(dialect="postgres", unsupported_level=sqlglot.ErrorLevel.RAISE)
    except Exception as exc:
        return TranslationResult(
            source_sql=source_sql,
            target_sql="",
            warnings=warnings,
            unsupported_features=unsupported + [
                f"PostgreSQL SQL generation failed: {type(exc).__name__}: {exc}"
            ],
        )

    if not unsupported:
        # Safety net: nothing Oracle-only may reach PostgreSQL unnoticed.
        unsupported.extend(_leftovers(target_sql))

    if unsupported:
        warnings.append(
            "Generated SQL is provisional and must not be deployed until "
            "unsupported features are resolved."
        )

    return TranslationResult(
        source_sql=source_sql,
        target_sql=target_sql,
        warnings=warnings,
        unsupported_features=unsupported,
    )


def translate_expression(expression: str, **context) -> TranslationResult:
    """Translate one Oracle expression (for PL/SQL assignments, conditions, RETURN values)."""
    result = translate_sql(f"SELECT {expression} FROM dual", **context)
    if result.target_sql:
        result.target_sql = re.sub(r"^SELECT\s+", "", result.target_sql, count=1)
    result.source_sql = expression
    return result
