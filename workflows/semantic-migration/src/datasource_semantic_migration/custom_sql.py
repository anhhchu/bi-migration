"""Read custom SQL: the tables a query reads and where each output column comes from.

Works for any BI tool. Callers pass the SQL as the database runs it (the tool's own escaping already undone),
its sqlglot dialect, the connection's default database and schema, and any setup SQL that runs first on the
same connection (Tableau's Initial SQL). Temp tables the setup SQL builds are followed back to the tables they
read. Nothing is translated: Genie Code writes the Databricks SQL.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.lineage import lineage
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.tokens import TokenType

# Words that begin a new statement when they appear outside parentheses (scripts often omit semicolons).
STATEMENT_WORDS = {
    "CREATE", "DECLARE", "DROP", "INSERT", "UPDATE", "DELETE", "EXEC", "EXECUTE", "IF", "TRUNCATE", "MERGE",
    "PRINT", "GO", "BEGIN", "SET", "WITH", "SELECT",
}
TEMP_PREFIX = "__temp_table__"
# Changes that do not change which rows a statement returns, but that sqlglot does not read.
_TABLE_OPTIONS = re.compile(r"(?is)(create\s+table\s+[#\w.\[\]\"]+\s*)with\s*\((?:[^()]|\([^()]*\))*\)\s*(as\b)")
_QUERY_HINTS = re.compile(r"(?is)\boption\s*\((?:[^()]|\([^()]*\))*\)")
_DROP_GUARDS = re.compile(
    r"(?is)\bif\s+object_id\s*\([^)]*\)\s+is\s+not\s+null\s*(?:begin\s*)?drop\s+table\s+[#\w.\[\]\"]+\s*;?\s*(?:end\b)?"
)


@dataclass
class SetupRead:
    """What setup SQL (Tableau's Initial SQL) builds: temp tables by name, and what could not be read."""

    statements: int = 0
    temp_tables: dict[str, dict[str, Any]] = field(default_factory=dict)
    variable_tables: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _first_line(error: Exception) -> str:
    return (str(error).strip().splitlines() or [type(error).__name__])[0][:200]


def _is_temp(table: exp.Table) -> bool:
    identifier = table.this
    return isinstance(identifier, exp.Identifier) and bool(
        identifier.args.get("temporary") or identifier.args.get("global_")
    )


def _temp_name(table: exp.Table) -> str:
    prefix = "##" if table.this.args.get("global_") else "#"
    return f"{prefix}{table.name}"


def clean_setup_sql(sql: str) -> str:
    """Remove table options, query hints, and drop guards: they change no rows and sqlglot does not read them."""
    sql = _TABLE_OPTIONS.sub(r"\1\2", sql)
    sql = _QUERY_HINTS.sub("", sql)
    return _DROP_GUARDS.sub(";", sql)


def split_statements(sql: str, dialect: str | None) -> list[str]:
    """Statements of a script, also when they are not separated by semicolons.

    Text in quotes and comments is never split, because the dialect's tokenizer reads them. Outside parentheses,
    a semicolon or a word that starts a statement ends the statement before it. A SELECT continues the statement
    after UNION, EXCEPT, INTERSECT, or AS, and is the body of a WITH or INSERT that has none yet; SET belongs to an
    UPDATE; WITH after AS starts the body of a CREATE TABLE ... AS.
    """
    try:
        tokens = sqlglot.Dialect.get_or_raise(dialect).tokenize(sql)
    except SqlglotError:
        return [sql.strip()] if sql.strip() else []
    starts, depth = [0], 0
    head: str | None = None
    previous: str | None = None
    body_select = False
    for token in tokens:
        word = token.text.upper()
        if token.token_type == TokenType.L_PAREN:
            depth += 1
        elif token.token_type == TokenType.R_PAREN:
            depth = max(0, depth - 1)
            previous = ")"
            continue
        if depth:
            continue
        if token.token_type == TokenType.SEMICOLON:
            starts.append(token.end + 1)
            head, previous, body_select = None, None, False
            continue
        begins = False
        if head is not None and word in STATEMENT_WORDS:
            if word == "SELECT":
                joined = previous in {"UNION", "ALL", "DISTINCT", "EXCEPT", "INTERSECT", "AS"} or (
                    head in {"WITH", "INSERT"} and not body_select
                )
                begins = not joined
            elif word == "SET":
                begins = head != "UPDATE"
            elif word == "WITH":
                begins = previous != "AS"
            else:
                begins = True
        if begins:
            starts.append(token.start)
            head, body_select = word, word == "SELECT"
        elif head is None:
            head, body_select = word, word == "SELECT"
        elif word == "SELECT":
            body_select = True
        previous = word
    starts.append(len(sql))
    parts = [sql[start:end].strip().strip(";").strip() for start, end in zip(starts, starts[1:])]
    return [part for part in parts if part]


def _has_tokens(sql: str, dialect: str | None) -> bool:
    try:
        return bool(sqlglot.Dialect.get_or_raise(dialect).tokenize(sql))
    except SqlglotError:
        return True


def _without_into(query: exp.Expression) -> exp.Expression:
    copied = query.copy()
    into = copied.find(exp.Into)
    if into is not None:
        into.pop()
    return copied


def _insert_query(statement: exp.Insert) -> exp.Expression | None:
    query = statement.expression
    if not isinstance(query, exp.Query):
        return None
    target = statement.this
    columns = target.expressions if isinstance(target, exp.Schema) else []
    if columns and isinstance(query, exp.Select) and len(columns) == len(query.selects):
        query = query.copy()
        query.set(
            "expressions",
            [exp.alias_(projection.unalias(), column.name) for projection, column in zip(query.selects, columns)],
        )
    return query


def read_setup_sql(sql: str | None, dialect: str | None) -> SetupRead:
    """The temp tables a setup script builds, each defined by the query that fills it.

    ``CREATE TABLE #x AS <query>`` and ``SELECT ... INTO #x`` define ``#x``; ``INSERT INTO #x <query>`` adds rows
    (several inserts read as UNION ALL). Variables (``DECLARE @d = (SELECT ...)``) keep their tables as filter
    tables. A statement that cannot be read is recorded and skipped.
    """
    read = SetupRead()
    if not sql or not sql.strip():
        return read
    inserts: dict[str, list[exp.Expression]] = {}
    for position, part in enumerate(split_statements(clean_setup_sql(sql), dialect), start=1):
        if not _has_tokens(part, dialect):
            continue
        read.statements += 1
        try:
            statement = sqlglot.parse_one(part, read=dialect)
        except SqlglotError as error:
            read.errors.append(f"statement {position}: {_first_line(error)}")
            continue
        if isinstance(statement, exp.Create):
            target = statement.this.find(exp.Table) if statement.this is not None else None
            query = statement.expression
            if isinstance(query, exp.Subquery):
                query = query.unnest()
            if target is not None and _is_temp(target) and isinstance(query, exp.Query):
                read.temp_tables[_temp_name(target).casefold()] = {
                    "name": _temp_name(target), "query": query, "statement": position,
                }
            continue
        if isinstance(statement, exp.Query) and statement.find(exp.Into) is not None:
            target = statement.find(exp.Into).find(exp.Table)
            if target is not None and _is_temp(target):
                read.temp_tables[_temp_name(target).casefold()] = {
                    "name": _temp_name(target), "query": _without_into(statement), "statement": position,
                }
            continue
        if isinstance(statement, exp.Insert):
            target = statement.this.find(exp.Table) if statement.this is not None else None
            query = _insert_query(statement)
            if target is not None and _is_temp(target) and query is not None:
                inserts.setdefault(_temp_name(target).casefold(), []).append(query)
            continue
        if isinstance(statement, (exp.Update, exp.Delete, exp.Merge)):
            target = statement.this.find(exp.Table) if statement.this is not None else None
            if target is not None and _is_temp(target):
                read.notes.append(f"{_temp_name(target)} is changed after it is built (statement {position})")
            continue
        if isinstance(statement, (exp.Declare, exp.Set)):
            read.variable_tables.update(table.sql(dialect=dialect) for table in statement.find_all(exp.Table))
            continue
        if isinstance(statement, exp.Execute) or (
            isinstance(statement, exp.Command) and str(statement.this or "").upper().startswith("EXEC")
        ):
            read.notes.append(f"statement {position} runs a stored procedure, whose tables are not known")
    for key, queries in inserts.items():
        existing = read.temp_tables.get(key)
        branches = ([existing["query"]] if existing else []) + queries
        combined = branches[0]
        for branch in branches[1:]:
            combined = exp.union(combined, branch, distinct=False)
        read.temp_tables[key] = {
            "name": existing["name"] if existing else key,
            "query": combined,
            "statement": existing["statement"] if existing else None,
        }
    return read


def _spellings(expressions: list[exp.Expression]) -> dict[str, str]:
    """The first spelling of every name, because qualify lowercases names in case-insensitive dialects. Tables and the
    columns they are read from come first, so an output name (``s.Region AS region``) never respells its column."""
    spellings: dict[str, str] = {}
    for expression in expressions:
        for node in expression.find_all(exp.Table, exp.Column):
            for part in ("this", "db", "catalog") if isinstance(node, exp.Table) else ("this",):
                identifier = node.args.get(part)
                if isinstance(identifier, exp.Identifier):
                    spellings.setdefault(identifier.name.casefold(), identifier.name)
    for expression in expressions:
        for identifier in expression.find_all(exp.Identifier):
            spellings.setdefault(identifier.name.casefold(), identifier.name)
    return spellings


def _full_name(table: exp.Table, defaults: dict[str, str | None], spellings: dict[str, str]) -> str:
    def spelled(value: str | None) -> str | None:
        return spellings.get(value.casefold(), value) if value else value

    catalog, database, name = spelled(table.catalog), spelled(table.db), spelled(table.name)
    if database and not catalog:
        catalog = defaults.get("catalog")
    elif not database and defaults.get("database"):
        database, catalog = defaults.get("database"), defaults.get("catalog")
    return ".".join(part for part in (catalog, database, name) if part)


def _rename_temp_tables(expression: exp.Expression) -> list[str]:
    """Give each temp table a plain unique name, so a real table with the same bare name is never replaced."""
    names = []
    for table in list(expression.find_all(exp.Table)):
        if _is_temp(table):
            key = _temp_name(table).casefold()
            names.append(key)
            alias = table.args.get("alias")
            replacement = exp.Table(this=exp.to_identifier(TEMP_PREFIX + re.sub(r"\W", "_", key)))
            if alias is None:
                alias = exp.TableAlias(this=exp.to_identifier(table.name))
            replacement.set("alias", alias)
            table.replace(replacement)
    return names


def _physical_tables(expression: exp.Expression) -> list[exp.Table]:
    cte_names = {cte.alias_or_name.casefold() for cte in expression.find_all(exp.CTE)}
    return [
        table
        for table in expression.find_all(exp.Table)
        if table.name and not (not table.db and table.name.casefold() in cte_names)
        and not table.name.startswith(TEMP_PREFIX)
    ]


def _inferred_schema(expression: exp.Expression) -> dict[str, Any]:
    """Columns per table as the SQL itself names them: ``alias.column``, and bare columns of one-table queries."""
    flat: dict[tuple[str, ...], dict[str, str]] = {}
    for scope in traverse_scope(expression):
        tables = {name: source for name, source in scope.sources.items() if isinstance(source, exp.Table)}
        only = next(iter(tables.values())) if len(tables) == 1 and len(scope.sources) == 1 else None
        for column in scope.columns:
            source = tables.get(column.table) if column.table else only
            if source is None:
                continue
            key = tuple(part for part in (source.catalog, source.db, source.name) if part)
            flat.setdefault(key, {})[column.name] = "UNKNOWN"
    depth = max((len(key) for key in flat), default=1)
    nested: dict[str, Any] = {}
    for key, columns in flat.items():
        padded = ("_",) * (depth - len(key)) + key
        level = nested
        for part in padded[:-1]:
            level = level.setdefault(part, {})
        level[padded[-1]] = columns
    return nested


def _resolve_struct_paths(expression: exp.Expression) -> exp.Expression:
    """Read a struct field as its top-level column: in ``p.pricing.default``, ``p`` is the table's alias, ``pricing``
    the column, and ``default`` a field inside it. Without a schema, sqlglot reads it as column ``default`` of a table
    ``pricing`` in a database ``p``, so the column and the table are lost. A path whose first part names no table of
    its query keeps that reading, unless the query reads one table: then the first part is that table's column."""
    try:
        scopes = list(traverse_scope(expression))
    except (SqlglotError, RecursionError):
        return expression
    replacements = []
    for scope in scopes:
        sources = {name.casefold() for name in scope.sources}
        for column in scope.columns:
            parts = [part for part in (column.args.get(key) for key in ("catalog", "db", "table", "this")) if part is not None]
            if len(parts) < 2 or not all(isinstance(part, exp.Identifier) for part in parts):
                continue
            if column.table and column.table.casefold() in sources:
                continue  # alias.column, as usual
            start = next((index for index, part in enumerate(parts[:-1]) if part.name.casefold() in sources), None)
            if start is not None and start + 1 < len(parts):
                alias, name, path = parts[start], parts[start + 1], parts[start + 2 :]
            elif start is None and len(scope.sources) == 1:
                alias, name, path = None, parts[0], parts[1:]
            else:
                continue
            if not path:
                continue
            base = exp.Column(this=name.copy(), table=alias.copy() if alias is not None else None)
            replacements.append((column, exp.Dot.build([base, *(part.copy() for part in path)])))
    for column, replacement in replacements:
        column.replace(replacement)
    return expression


def _columns_by_table(
    expression: exp.Expression, defaults: dict[str, str | None], spellings: dict[str, str]
) -> dict[str, list[str]]:
    """Every column the query reads from each table, also in joins, filters, and GROUP BY: ``alias.column``, and bare
    columns of one-table queries. A bare column in a query over several tables is left out (its table is unknown)."""
    found: dict[str, list[str]] = {}
    try:
        scopes = list(traverse_scope(expression))
    except (SqlglotError, RecursionError):
        return found
    for scope in scopes:
        tables = {name: source for name, source in scope.sources.items() if isinstance(source, exp.Table)}
        only = next(iter(tables.values())) if len(tables) == 1 and len(scope.sources) == 1 else None
        for column in scope.columns:
            source = tables.get(column.table) if column.table else only
            if source is None or source.name.startswith(TEMP_PREFIX):
                continue
            name = spellings.get(column.name.casefold(), column.name)
            columns = found.setdefault(_full_name(source, defaults, spellings), [])
            if name.casefold() not in {item.casefold() for item in columns}:
                columns.append(name)
    return found


def _column_kind(node: Any, output: str, reads: list[dict[str, str]]) -> str:
    projections = [step.expression for step in node.walk()]
    if not reads:
        return "constant"
    if any(isinstance(item, exp.Expression) and item.find(exp.AggFunc) for item in projections):
        return "aggregate"
    for item in projections:
        inner = item.unalias() if isinstance(item, exp.Alias) else item
        if isinstance(inner, exp.Expression) and not isinstance(inner, (exp.Column, exp.Table, exp.Star)):
            return "computed"
    if len(reads) == 1 and reads[0]["column"].casefold() == output.casefold():
        return "column"
    return "renamed"


def _trace_columns(
    query: exp.Expression, dialect: str | None, defaults: dict[str, str | None], spellings: dict[str, str]
) -> tuple[list[dict[str, Any]], str | None]:
    try:
        qualified = qualify(
            query.copy(), dialect=dialect, schema=_inferred_schema(query), validate_qualify_columns=False,
            identify=False,
        )
    except RecursionError:
        return [], "the query is too deeply nested to trace its columns"
    except (SqlglotError, KeyError, ValueError) as error:
        return [], f"columns not traced: {_first_line(error)}"
    # Output names as the SQL writes them (qualify lowercases them in case-insensitive dialects): "AS store" stays
    # store, never respelled after a table or column of that name (ref.Store).
    own = {
        projection.alias_or_name.casefold(): projection.alias_or_name
        for projection in getattr(query, "selects", [])
        if projection.alias_or_name
    }

    def output_name(output: str) -> str:
        return own.get(output.casefold()) or spellings.get(output.casefold(), output)

    columns = []
    for projection in getattr(qualified, "selects", []):
        output = projection.alias_or_name
        if isinstance(projection, exp.Star) or projection.find(exp.Star) is not None and not output:
            columns.append({"name": "*", "kind": "star", "reads": []})
            continue
        try:
            node = lineage(output, qualified, None, dialect=dialect)
        except RecursionError:
            return columns, "the query is too deeply nested to trace its columns"
        except (SqlglotError, KeyError, ValueError):
            columns.append({"name": output_name(output), "kind": "unknown", "reads": []})
            continue
        reads, seen = [], set()
        for step in node.walk():
            if step.downstream or not isinstance(step.source, exp.Table):
                continue
            table = _full_name(step.source, defaults, spellings)
            column = step.name.split(".")[-1].strip('"')
            column = spellings.get(column.casefold(), column)
            if (table, column) not in seen and not table.split(".")[-1].startswith(TEMP_PREFIX):
                seen.add((table, column))
                reads.append({"table": table, "column": column})
        name = output_name(output)
        expression = projection.unalias() if isinstance(projection, exp.Alias) else projection
        columns.append(
            {
                "name": name,
                "kind": _column_kind(node, output, reads),
                "reads": reads,
                "expression": expression.sql(dialect=dialect)[:500],
            }
        )
    return columns, None


def row_shape(expression: exp.Expression, dialect: str | None) -> dict[str, Any]:
    """How the rows a query returns differ from the rows of the tables it reads, also through temp tables: the
    columns it groups by (``GROUP BY``, or aggregates without one), its fixed filters (a column compared with a
    value or a variable, in any ``WHERE``), ``DISTINCT``, and a row limit (``LIMIT``, ``TOP``). Joins are not filters here. Empty
    when the query returns its tables' rows as they are."""
    shape: dict[str, Any] = {}
    select = expression if isinstance(expression, exp.Select) else expression.find(exp.Select)
    if select is not None:
        group = select.args.get("group")
        if group is not None:
            # An output column's name by its expression: GROUP BY w.workspace_name is the output workspace_name.
            outputs = {
                (projection.unalias() if isinstance(projection, exp.Alias) else projection).sql(dialect=dialect):
                projection.alias_or_name
                for projection in select.expressions
                if projection.alias_or_name
            }

            def grouped(item: exp.Expression) -> str:
                # GROUP BY 1, 2: the output column at that position, by its name.
                if isinstance(item, exp.Literal) and item.is_int and 0 < int(item.this) <= len(select.expressions):
                    return select.expressions[int(item.this) - 1].alias_or_name or item.sql(dialect=dialect)
                return outputs.get(item.sql(dialect=dialect)) or item.sql(dialect=dialect)

            # GROUP BY ALL groups by every output column that is not an aggregate.
            shape["groups_by"] = [grouped(item) for item in group.expressions][:12] or [
                projection.alias_or_name for projection in select.expressions
                if projection.find(exp.AggFunc) is None and projection.alias_or_name
            ][:12]
        elif any(
            projection.find(exp.AggFunc) is not None and projection.find(exp.Window) is None
            for projection in select.expressions
        ):
            shape["groups_by"] = []
        if select.args.get("distinct") is not None:
            shape["distinct"] = True
        if select.args.get("limit") is not None:
            shape["limit"] = True
    filters = []
    for where in expression.find_all(exp.Where):
        conditions = [where.this]
        while conditions:
            condition = conditions.pop(0)
            if isinstance(condition, exp.And):
                conditions.extend([condition.left, condition.right])
                continue
            if isinstance(condition, exp.Paren):
                conditions.append(condition.this)
                continue
            columns = list(condition.find_all(exp.Column))
            # A value: a literal, or a variable the Initial SQL sets (@AsOf) or a parameter.
            literals = list(condition.find_all(exp.Literal, exp.Boolean, exp.Null, exp.Placeholder, exp.Parameter))
            # A column compared with a value; a condition between two tables' columns is a join, not a filter.
            if columns and literals and not condition.find(exp.Subquery):
                text = condition.sql(dialect=dialect)
                if text not in filters:
                    filters.append(text[:200])
    if filters:
        shape["filters"] = filters[:12]
    return shape


def normalized_sql_hash(sql: str, setup_sql: str | None = None) -> str:
    """Same text, ignoring case and spacing, gives the same hash; setup SQL counts when the query depends on it."""
    text = re.sub(r"\s+", " ", sql).strip().casefold()
    if setup_sql:
        text += "\n--setup--\n" + re.sub(r"\s+", " ", setup_sql).strip().casefold()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_query(
    sql: str,
    dialect: str | None,
    *,
    defaults: dict[str, str | None] | None = None,
    setup: SetupRead | None = None,
    setup_sql: str | None = None,
) -> dict[str, Any]:
    """Tables a query reads, also through temp tables the setup SQL builds, and each output column's source.

    Returns ``{tables, table_columns, temp_tables, variable_tables, columns, sql_hash, readable, error, notes}``.
    ``tables`` are full names completed with ``defaults`` (``catalog``, ``database``); ``table_columns`` holds every
    column read from each of them; ``readable`` is False when the tables are not known; ``error`` alone (with
    ``readable`` True) means only the column trace is missing.
    """
    defaults = defaults or {}
    setup = setup or SetupRead()
    result: dict[str, Any] = {
        "tables": [], "table_columns": {}, "temp_tables": [], "variable_tables": [], "columns": [], "readable": False,
        "error": None,
        "notes": list(setup.notes),
    }
    try:
        statements = [statement for statement in sqlglot.parse(sql, read=dialect) if statement is not None]
    except SqlglotError as error:
        result["error"] = f"the SQL could not be read: {_first_line(error)}"
        result["sql_hash"] = normalized_sql_hash(sql)
        return result
    if len(statements) != 1:
        result["error"] = f"the SQL holds {len(statements)} statements; only one query can be read"
        result["sql_hash"] = normalized_sql_hash(sql)
        return result
    query = statements[0]
    if not isinstance(query, exp.Query):
        result["error"] = "the SQL is not a query (for example a stored procedure call), so its tables are not known"
        result["sql_hash"] = normalized_sql_hash(sql)
        return result

    temps_read = sorted({_temp_name(table).casefold() for table in query.find_all(exp.Table) if _is_temp(table)})
    result["sql_hash"] = normalized_sql_hash(sql, setup_sql if temps_read else None)
    missing = [name for name in temps_read if name not in setup.temp_tables]
    spellings = _spellings([query, *(item["query"] for item in setup.temp_tables.values())])

    sources: dict[str, exp.Expression] = {}
    for key, item in setup.temp_tables.items():
        definition = item["query"].copy()
        _rename_temp_tables(definition)
        sources[TEMP_PREFIX + re.sub(r"\W", "_", key)] = definition
    working = query.copy()
    _rename_temp_tables(working)
    try:
        expanded = exp.expand(working, sources, dialect=dialect) if sources else working
    except (SqlglotError, RecursionError) as error:
        expanded = working
        result["notes"].append(f"temp tables not followed: {_first_line(error)}")

    expanded = _resolve_struct_paths(expanded)
    tables = []
    for table in _physical_tables(expanded):
        name = _full_name(table, defaults, spellings)
        if name not in tables:
            tables.append(name)
    for key in missing:
        tables.append(key)
    result["tables"] = tables
    result["table_columns"] = _columns_by_table(expanded, defaults, spellings)
    # Grouping keeps a query that aggregates or filters apart from datasources reading its tables as they are.
    result["shape"] = row_shape(expanded, dialect)

    def temp_entry(key: str) -> dict[str, Any]:
        item = setup.temp_tables.get(key)
        if item is None:
            return {"name": key, "tables": [], "built": False}
        definition = item["query"].copy()
        _rename_temp_tables(definition)
        expanded_definition = exp.expand(definition, sources, dialect=dialect) if sources else definition
        return {
            "name": item["name"],
            "statement": item["statement"],
            "tables": sorted({_full_name(table, defaults, spellings) for table in _physical_tables(expanded_definition)}),
            "built": True,
        }

    result["temp_tables"] = [temp_entry(key) for key in temps_read]
    if temps_read:
        result["variable_tables"] = sorted(setup.variable_tables)
    if missing:
        result["error"] = (
            f"the SQL reads {', '.join(missing)}, which the Initial SQL does not build"
            + (f" ({'; '.join(setup.errors)})" if setup.errors else "")
        )
        return result
    result["readable"] = True
    columns, column_error = _trace_columns(expanded, dialect, defaults, spellings)
    result["columns"] = columns
    result["error"] = column_error
    return result
