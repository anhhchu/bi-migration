"""Number checks: compare a candidate Metric View with reference values computed on the same extract data.

The shadow Metric View is the candidate with its `source` replaced by a query over the extract, renaming
extract columns to the names the candidate's measures and dimensions use. Measures, dimensions, and filters
are unchanged, so the comparison tests their logic on identical data; it does not test the candidate's own
source query (remodeling, joins), which reads different data.

Reference values come only from the parsed source definition, through a source-specific reference builder
(for Tableau, a deterministic formula translation), never from the candidate. Everything here is pure; the
number-check notebook runs the SQL.
"""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path
from collections.abc import Callable, Iterable
from typing import Any

from .metric_repair import FQN_PATTERN, exact_name, normalized_name, pair_measures, renamed_measures, target_lineage  # noqa: F401 - re-exported

# Counts must match exactly; sums and averages within a relative tolerance for engine differences.
RELATIVE_TOLERANCE = 1e-4
# Below this relative difference two numbers are the same (engine rounding is around 1e-14). Between it and
# RELATIVE_TOLERANCE the measure still matches, but as a rounding difference that the report names.
EXACT_RELATIVE_TOLERANCE = 1e-9
EXACT_FAMILIES = {"ROW_COUNT", "COUNT", "COUNT_DISTINCT"}
MAXIMUM_GROUP_VALUES = 50
MAXIMUM_DIMENSIONS = 2
SELECT_ALIAS_PATTERN = re.compile(
    r"(?:(?<![\w`])(`?[A-Za-z_]\w*`?)\.)?(`[^`]+`|[A-Za-z_]\w*)\s+AS\s+(`[^`]+`|[A-Za-z_]\w*)", re.IGNORECASE
)


def column_key(name: str | None) -> str:
    """Comparable form of a column or field name: Business Unit, business_unit, BUSINESS-UNIT."""
    return re.sub(r"[^a-z0-9]+", "_", (name or "").casefold()).strip("_")


def safe_column_names(names: list[str]) -> dict[str, str]:
    """Delta-safe snake_case name for each extract column (Business Unit -> business_unit), unique.

    Delta rejects spaces and ' ,;{}()=' in column names without column mapping; matching already
    compares names in this normalized form, so nothing is lost.
    """
    result: dict[str, str] = {}
    used: set[str] = set()
    for name in names:
        base = column_key(name) or "column"
        if base[0].isdigit():
            base = f"c_{base}"
        safe, suffix = base, 2
        while safe in used:
            safe, suffix = f"{base}_{suffix}", suffix + 1
        used.add(safe)
        result[name] = safe
    return result


def quote(identifier: str) -> str:
    return "`" + identifier.replace("`", "``") + "`"


def _unquote(identifier: str) -> str:
    return identifier[1:-1].replace("``", "`") if identifier.startswith("`") else identifier


def source_lineage(source_sql: str) -> dict[str, str]:
    """Output column -> the column it is read from, for plain `[alias.]column AS output` select items."""
    return {
        column_key(_unquote(output)): column_key(_unquote(column))
        for _, column, output in SELECT_ALIAS_PATTERN.findall(source_sql or "")
    }


SQL_WORDS = {
    "case", "when", "then", "else", "end", "and", "or", "not", "null", "true", "false", "is", "in", "as", "over",
    "partition", "by", "order", "asc", "desc", "between", "like", "distinct", "interval", "day", "month", "year",
    "date", "timestamp", "cast", "rows", "range", "unbounded", "preceding", "following", "current", "row",
    "string", "int", "bigint", "double", "decimal", "boolean", "filter", "where",
}


def _split_top_level(text: str, separator: str = ",") -> list[str]:
    """Split on a separator outside parentheses and quotes."""
    items, depth, quote_character, start = [], 0, None, 0
    for index, character in enumerate(text):
        if quote_character:
            if character == quote_character:
                quote_character = None
        elif character in "'`\"":
            quote_character = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif character == separator and depth == 0:
            items.append(text[start:index])
            start = index + 1
    items.append(text[start:])
    return [item.strip() for item in items if item.strip()]


def _select_list(source_sql: str) -> list[str]:
    """Items of the outermost SELECT list, or [] when the source is not a plain SELECT."""
    match = re.match(r"\s*SELECT\s+(?:DISTINCT\s+)?", source_sql or "", flags=re.IGNORECASE)
    if not match:
        return []
    text, depth, quote_character = source_sql[match.end():], 0, None
    for index, character in enumerate(text):
        if quote_character:
            if character == quote_character:
                quote_character = None
        elif character in "'`\"":
            quote_character = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif depth == 0 and re.match(r"\bFROM\b", text[index:index + 5], flags=re.IGNORECASE) and (
            index == 0 or not (text[index - 1].isalnum() or text[index - 1] == "_")
        ):
            return _split_top_level(text[:index])
    return []


def _top_level_keyword_positions(text: str, pattern: str) -> list[tuple[int, int]]:
    """(start, end) of a keyword pattern outside parentheses and quotes."""
    positions, depth, quote_character, index = [], 0, None, 0
    regex = re.compile(pattern, flags=re.IGNORECASE)
    while index < len(text):
        character = text[index]
        if quote_character:
            if character == quote_character:
                quote_character = None
        elif character in "'`\"":
            quote_character = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif depth == 0:
            match = regex.match(text, index)
            if match and (index == 0 or not (text[index - 1].isalnum() or text[index - 1] == "_")):
                positions.append((match.start(), match.end()))
                index = match.end()
                continue
        index += 1
    return positions


def union_branches(source_sql: str) -> list[str]:
    """The SELECT branches of a UNION ALL source (inside an optional SELECT * FROM (...) wrapper), or []."""
    text = (source_sql or "").strip().rstrip(";").strip()
    wrapper = re.fullmatch(
        r"SELECT\s+\*\s+FROM\s*\((?P<inner>.*)\)\s*(?:AS\s+)?(?:`[^`]+`|[A-Za-z_]\w*)?", text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if wrapper:
        text = wrapper.group("inner").strip()
    positions = _top_level_keyword_positions(text, r"UNION\s+ALL\b")
    if not positions:
        return []
    bounds = [0, *(edge for start, end in positions for edge in (start, end)), len(text)]
    return [text[bounds[index]:bounds[index + 1]].strip() for index in range(0, len(bounds), 2)]


def branch_table(branch_sql: str) -> str | None:
    """The table a SELECT branch reads (the first item after its top-level FROM), unquoted."""
    positions = _top_level_keyword_positions(branch_sql, r"FROM\b")
    if not positions:
        return None
    match = re.match(r"\s*((?:`[^`]+`|[A-Za-z_][\w$]*)(?:\s*\.\s*(?:`[^`]+`|[A-Za-z_][\w$]*))*)", branch_sql[positions[0][1]:])
    if not match:
        return None
    return ".".join(_unquote(part.strip()) for part in re.split(r"\.(?=(?:[^`]*`[^`]*`)*[^`]*$)", match.group(1)))


LITERAL_ITEM = re.compile(
    r"('(?:[^'\\]|\\.)*'|-?\d+(?:\.\d+)?|TRUE|FALSE|NULL)\s+AS\s+(`[^`]+`|[A-Za-z_]\w*)", re.IGNORECASE | re.DOTALL
)


def branch_literals(branch_sql: str) -> dict[str, str]:
    """Output columns a SELECT branch sets to a constant, such as 'pos_transactions' AS source_table."""
    literals = {}
    for item in _select_list(branch_sql):
        match = LITERAL_ITEM.fullmatch(item.strip())
        if match:
            literals[_unquote(match.group(2))] = match.group(1)
    return literals


# Words that follow a closing bracket in SQL but are not the alias of a subquery.
_NOT_ALIASES = {"on", "where", "join", "cross", "left", "right", "inner", "full", "outer", "group", "order", "union",
                "having", "limit", "as", "and", "or", "then", "else", "end", "when", "over", "filter", "from", "select"}


def _subquery_aliases(sql: str) -> set[str]:
    """Aliases of the derived tables in a query: CROSS JOIN (SELECT ...) h names h."""
    found = re.finditer(r"\)\s*(?:AS\s+)?([A-Za-z_]\w*)\b", sql or "", flags=re.IGNORECASE)
    return {match.group(1).casefold() for match in found if match.group(1).casefold() not in _NOT_ALIASES}


def computed_outputs(source_sql: str) -> set[str]:
    """Output columns the source computes, by column key: any select item that is not a plain column of a table,
    including a column of a subquery it joins (h.mv AS max_volume_by_hour)."""
    branches = union_branches(source_sql) or [source_sql]
    computed = set()
    for branch in branches:
        derived = _subquery_aliases(branch)
        for item in _select_list(branch):
            alias = re.search(r"\s+AS\s+(`[^`]+`|[A-Za-z_]\w*)\s*$", item, flags=re.IGNORECASE)
            if not alias:
                continue
            expression = item[: alias.start()].strip()
            plain = re.fullmatch(r"(?:(\w+)\.)?`?\w+`?", expression)
            if not plain or (plain.group(1) and plain.group(1).casefold() in derived):
                computed.add(column_key(_unquote(alias.group(1))))
    return computed


def replace_tables(sql: str, replacements: dict[str, str]) -> str:
    """The SQL with each catalog.schema.table in replacements (by name, any case or quoting) read from another
    relation, outside quoted text."""
    wanted = {name.replace("`", "").casefold(): relation for name, relation in replacements.items()}

    def replace(match: re.Match) -> str:
        parts = [match.group(1) or match.group(2), match.group(3) or match.group(4), match.group(5) or match.group(6)]
        return wanted.get(".".join(parts).casefold(), match.group(0))

    pieces = re.split(r"('(?:[^'\\]|\\.)*')", sql or "")
    return "".join(piece if index % 2 else FQN_PATTERN.sub(replace, piece) for index, piece in enumerate(pieces))


def derived_columns(source_sql: str, bound: dict[str, str]) -> dict[str, str]:
    """Output columns the candidate computes in its source, rewritten to read the extract.

    An item such as DATE_ADD(s.business_valid_from, 1460) AS order_date_shifted is kept when every
    column it reads feeds a bound output column (s.business_valid_from feeds order_date, which the
    extract has). Its columns are replaced by the extract columns; otherwise it stays unbound.
    """
    lineage = source_lineage(source_sql)
    raw_to_extract = {raw: bound[output] for output, raw in lineage.items() if output in bound}
    raw_to_extract.update({column_key(output): extract for output, extract in bound.items()})
    # Expressions of other bound output columns (s.net_amount_cents / 100.0 AS sales): where an item repeats
    # one, it reads that column (SUM(s.net_amount_cents / 100.0) OVER (...) is SUM(sales) OVER (...)).
    known: list[tuple[int, str, str]] = []
    for item in _select_list(source_sql):
        alias = re.search(r"\s+AS\s+(`[^`]+`|[A-Za-z_]\w*)\s*$", item, flags=re.IGNORECASE)
        if not alias:
            continue
        output, expression = _unquote(alias.group(1)), item[: alias.start()].strip()
        if output in bound and not re.fullmatch(r"(?:\w+\.)?`?\w+`?", expression):
            pattern = r"(?<![\w.`])" + r"\s*".join(re.escape(token) for token in expression.split()) + r"(?![\w`])"
            known.append((len(expression), pattern, bound[output]))
    known.sort(reverse=True)
    derived = {}
    for item in _select_list(source_sql):
        alias_match = re.search(r"\s+AS\s+(`[^`]+`|[A-Za-z_]\w*)\s*$", item, flags=re.IGNORECASE)
        if not alias_match:
            continue
        output = _unquote(alias_match.group(1))
        expression = item[: alias_match.start()].strip()
        if output in bound or re.fullmatch(r"(?:\w+\.)?`?\w+`?", expression):
            continue
        unresolved = False
        # Stand-ins are string literals, so the column rewrite below leaves them alone.
        stand_ins: list[str] = []
        for _, pattern, column in known:
            def stand_in(match: re.Match, column: str = column, stand_ins: list[str] = stand_ins) -> str:
                stand_ins.append(quote(column))
                return f"'\x00{len(stand_ins) - 1}\x00'"

            expression = re.sub(pattern, stand_in, expression, flags=re.IGNORECASE)

        def replace(match: re.Match) -> str:
            nonlocal unresolved
            name = _unquote(match.group(2))
            key = column_key(name)
            if match.group(1) is None and (key in SQL_WORDS or match.string[match.end():].lstrip().startswith("(")):
                return match.group(0)
            if key in raw_to_extract:
                return quote(raw_to_extract[key])
            unresolved = True
            return match.group(0)

        # Leave string literals alone; rewrite [alias.]column references.
        pieces = re.split(r"('(?:[^'\\]|\\.)*')", expression)
        rewritten = "".join(
            piece if index % 2 else re.sub(r"(?<![\w`.])(`?[A-Za-z_]\w*`?\.)?(`[^`]+`|[A-Za-z_]\w*)(?![\w`])", replace, piece)
            for index, piece in enumerate(pieces)
        )
        rewritten = re.sub(r"'\x00(\d+)\x00'", lambda match, stand_ins=stand_ins: stand_ins[int(match.group(1))], rewritten)
        if not unresolved:
            derived[output] = rewritten
    return derived


def _bare_column(expression: str) -> str | None:
    match = re.fullmatch(r"\s*(?:source\.)?(`[^`]+`|[A-Za-z_]\w*)\s*", expression or "", flags=re.IGNORECASE)
    return _unquote(match.group(1)) if match else None


def bind_columns(
    output_columns: list[tuple[str, str]],
    extract_columns: list[str],
    *,
    metric_view: dict[str, Any],
    column_mappings: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Which extract column feeds each candidate source output column.

    In order: a user column mapping (Tableau field -> Databricks column, resolved through the source
    query's lineage), an equal normalized name, then a dimension or measure named after an extract
    column whose expression is that output column. Unbound columns are listed, never guessed.
    """
    extract_by_key = {column_key(name): name for name in extract_columns}
    mapped = {column_key(databricks): tableau for tableau, databricks in (column_mappings or {}).items()}
    lineage = source_lineage(str(metric_view.get("source") or ""))
    by_item_name: dict[str, str] = {}
    for item in [*metric_view.get("dimensions", []), *metric_view.get("measures", [])]:
        column = _bare_column(str(item.get("expr", "")))
        if column and column_key(item.get("name")) in extract_by_key:
            by_item_name.setdefault(column_key(column), extract_by_key[column_key(item.get("name"))])
    bound: dict[str, str] = {}
    how: dict[str, str] = {}
    for name, _ in output_columns:
        key = column_key(name)
        read_from = lineage.get(key, key)
        tableau = mapped.get(read_from) or mapped.get(key)
        if tableau and column_key(tableau) in extract_by_key:
            bound[name], how[name] = extract_by_key[column_key(tableau)], "column mapping"
        elif key in extract_by_key:
            bound[name], how[name] = extract_by_key[key], "same name"
        elif key in by_item_name:
            bound[name], how[name] = by_item_name[key], "named item"
    source_text = str(metric_view.get("source") or "")
    branches = union_branches(source_text)
    if branches:
        # A UNION ALL: a computed column is rebuilt only when every branch computes it the same way
        # ('employee' AS record_type in one branch and 'store' in another is a label, not one expression).
        per_branch = [derived_columns(branch, bound) for branch in branches]
        candidates = {
            name: expression for name, expression in per_branch[0].items()
            if all(other.get(name) == expression for other in per_branch[1:])
        }
    else:
        candidates = derived_columns(source_text, bound)
    derived = {name: expression for name, expression in candidates.items() if name in {output for output, _ in output_columns}}
    unbound = [name for name, _ in output_columns if name not in bound and name not in derived]
    computed = computed_outputs(str(metric_view.get("source") or ""))
    return {
        "bound": bound,
        "how": how,
        "derived": derived,
        "unbound": unbound,
        # Unbound columns the source computes (labels, expressions): a column mapping cannot supply them.
        "computed": [name for name in unbound if column_key(name) in computed],
    }


def shadow_source_sql(extract_table: str, output_columns: list[tuple[str, str]], binding: dict[str, Any]) -> str:
    """The candidate's source replaced by the extract: same output columns, extract data.

    Derived columns run the candidate's own expression on extract columns. Unbound columns are typed
    NULLs so the shadow view still compiles; measures using them are reported as not comparable.
    """
    derived = binding.get("derived", {})
    items = [
        f"{quote(binding['bound'][name])} AS {quote(name)}"
        if name in binding["bound"]
        else f"CAST(({derived[name]}) AS {data_type}) AS {quote(name)}"
        if name in derived
        else f"CAST(NULL AS {data_type}) AS {quote(name)}"
        for name, data_type in output_columns
    ]
    # Columns of the candidate's joined tables, read from the extract (see rewrite_join_references).
    items += [f"{quote(column)} AS {quote(name)}" for name, column in (binding.get("joined") or {}).items()]
    return "SELECT " + ", ".join(items) + f" FROM {extract_table}"


def with_parameter_defaults(sql: str, parameters: list[dict[str, Any]]) -> str:
    """The SQL with each Metric View parameter replaced by its default value, outside quoted text.

    A candidate's source may use its parameters (CASE WHEN metric_selection = 'Patients' ...); outside the
    Metric View, for example in DESCRIBE QUERY, they are unknown names.
    """
    defaults = {str(item.get("name")): str(item.get("default")) for item in parameters or [] if item.get("name") and item.get("default") is not None}
    if not defaults:
        return sql
    pattern = re.compile(r"(?<![\w`.])(" + "|".join(re.escape(name) for name in defaults) + r")(?![\w`(])", re.IGNORECASE)
    by_key = {name.casefold(): value for name, value in defaults.items()}
    pieces = re.split(r"('(?:[^'\\]|\\.)*'|`[^`]*`)", sql or "")
    return "".join(
        piece if index % 2 else pattern.sub(lambda match: f"({by_key[match.group(1).casefold()]})", piece)
        for index, piece in enumerate(pieces)
    )


YEAR_RANGE = range(1900, 2101)


def _shift_date_text(text: str, years: int) -> str | None:
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(.*)", text)
    if not match:
        return None
    year, month, day = int(match.group(1)) + years, int(match.group(2)), int(match.group(3))
    if (month, day) == (2, 29) and not (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)):
        day = 28
    return f"{year:04d}-{month:02d}-{day:02d}{match.group(4)}"


def shift_parameter_value(value: Any, years: int) -> str | None:
    """A date or year parameter value moved by whole years, in its own notation, or None for other values.

    Tableau writes #2021-10-01# or 2024; Metric Views write DATE'2021-10-01', '2021-10-01', or 2024.
    """
    text = str(value if value is not None else "").strip()
    for pattern, template in (
        (r"#(.+)#", "#{}#"), (r"DATE\s*'(.+)'", "DATE'{}'"), (r"TIMESTAMP\s*'(.+)'", "TIMESTAMP'{}'"), (r"'(.+)'", "'{}'"),
    ):
        match = re.fullmatch(pattern, text, flags=re.IGNORECASE)
        if match:
            shifted = _shift_date_text(match.group(1), years)
            return template.format(shifted) if shifted else None
    if re.fullmatch(r"\d{4}", text) and int(text) in YEAR_RANGE:
        return str(int(text) + years)
    return None


def pair_parameters(tableau_parameters: list[dict[str, Any]], metric_view_parameters: list[dict[str, Any]]) -> dict[str, str]:
    """Tableau parameter name -> Metric View parameter name, for date and year parameters only.

    By the same snake_case name, else by the one Metric View parameter with the same default value; a
    parameter with no single counterpart is left out, so its measures are not shifted on one side only.
    """
    def key(value: Any) -> str:
        return re.sub(r"[^a-z0-9]+", "_", str(value or "").casefold()).strip("_")

    def plain(value: Any) -> str:
        text = str(value if value is not None else "").strip()
        match = re.fullmatch(r"(?:DATE|TIMESTAMP)?\s*['#](.+)['#]", text, flags=re.IGNORECASE)
        return match.group(1) if match else text

    pairs = {}
    for parameter in tableau_parameters or []:
        if shift_parameter_value(parameter.get("default_value"), 0) is None:
            continue
        by_name = [item for item in metric_view_parameters or [] if key(item.get("name")) == key(parameter.get("name"))]
        by_value = [item for item in metric_view_parameters or [] if plain(item.get("default")) == plain(parameter.get("default_value"))]
        match = by_name if len(by_name) == 1 else by_value if len(by_value) == 1 else []
        if match:
            pairs[str(parameter.get("name"))] = str(match[0]["name"])
    return pairs


MEMBER_COLUMN = "_member"


def _quote_table(name: str) -> str:
    return ".".join(quote(part) for part in name.split("."))


def member_relation_sql(members: list[dict[str, Any]], columns: list[str], include: set[int] | None = None) -> str:
    """The rows of several member extracts as one relation, for groups that combine datasources.

    Columns are the first member's; other members supply the column with the same normalized name, or NULL.
    `_member` is each row's member position, so labels and reference values can tell the members apart.
    """
    selects = []
    for index, member in enumerate(members):
        if include is not None and index not in include:
            continue
        by_key = {column_key(name): name for name in member["columns"]}
        items = [
            f"{quote(by_key[column_key(name)])} AS {quote(name)}" if column_key(name) in by_key else f"NULL AS {quote(name)}"
            for name in columns
        ]
        selects.append(f"SELECT {', '.join(items)}, {index} AS {quote(MEMBER_COLUMN)} FROM {_quote_table(member['table'])}")
    return "(" + " UNION ALL ".join(selects) + ") AS extract_rows"


RELATION_ID = re.compile(r"^(?P<name>.*?)_(?P<guid>[0-9A-Fa-f]{32})$")


# The schemas a Tableau extract keeps its tables in; a table's own name may contain dots (Hospital ER.csv).
EXTRACT_SCHEMA = re.compile(r'^"?(Extract|public)"?\.', re.IGNORECASE)


def _relation_text(relation: str | None) -> str:
    """A table reference without its extract schema: Extract.Hospital ER.csv_F885... -> Hospital ER.csv_F885..."""
    return EXTRACT_SCHEMA.sub("", str(relation or "").strip()).strip('"')


def relation_name(relation: str | None) -> str:
    """A Tableau table's name from its object ID or extract table name: monthly!performance_E83B... -> monthly_performance."""
    text = _relation_text(relation)
    match = RELATION_ID.match(text)
    return normalized_name((match.group("name") if match else text).replace("!", "_"))


def same_relation(left: str | None, right: str | None) -> bool:
    """Whether two Tableau table references (object ID, extract table, or name) are the same table."""
    guids = [RELATION_ID.match(_relation_text(item)) for item in (left, right)]
    if all(guids):
        return guids[0].group("guid").casefold() == guids[1].group("guid").casefold()
    return bool(left and right) and relation_name(left) == relation_name(right)


def branch_members(source_sql: str, members: list[dict[str, Any]], group_mapping: dict[str, Any]) -> list[int | None]:
    """For each UNION ALL branch of the source, the member it reads, or None. [] when not a UNION ALL.

    The table mapping maps the branch's table to a source datasource and table; the member is that datasource,
    or that datasource's extract table when its extract holds several tables (members with a `relation`).
    """
    return [member_for_table(branch_table(branch), members, group_mapping) for branch in union_branches(source_sql)]


def member_for_table(table: str | None, members: list[dict[str, Any]], group_mapping: dict[str, Any]) -> int | None:
    """The member whose extract holds a Databricks table's rows, through the table mapping, or None.

    The mapping maps the table to a source datasource and table; the member is that datasource, or that datasource's
    extract table when its extract holds several tables (members with a `relation`, matched by Tableau's table id).
    """
    source_by_table: dict[str, tuple[str, str]] = {}
    for entry in (group_mapping or {}).get("table_mappings", []):
        mapped = str((entry.get("target") or {}).get("table") or "").replace("`", "").casefold()
        source = entry.get("source") or {}
        if mapped and source.get("datasource"):
            source_by_table[mapped] = (normalized_name(source.get("datasource")), str(source.get("table") or ""))
    table = str(table or "").replace("`", "").casefold()
    source = source_by_table.get(table) or next(
        (value for mapped, value in source_by_table.items() if table and mapped.split(".")[-1] == table.split(".")[-1]),
        None,
    )
    if not source:
        return None
    for index, member in enumerate(members):
        if normalized_name(member.get("datasource_name")) != source[0]:
            continue
        if member.get("relation") and not same_relation(member["relation"], source[1]):
            continue
        return index
    return None


def joined_members(
    metric_view: dict[str, Any], members: list[dict[str, Any]], group_mapping: dict[str, Any]
) -> dict[str, Any] | None:
    """For a candidate that joins tables of one datasource whose extract keeps each table apart: the member with the
    source's rows and the member of each join, or None.

    Tableau relationships store each table separately in the extract (Hospital ER.csv_F885..., another table's id,
    ...), so the extract has no joined rows; the check joins the extract tables as the candidate joins its tables.
    Only a source that reads one table and joins without nested joins qualify.
    """
    joins = [item for item in metric_view.get("joins") or [] if isinstance(item, dict)]
    if not joins or len(members) < 2 or not all(member.get("relation") for member in members):
        return None
    if any(item.get("joins") for item in joins):
        return None
    source_tables = target_lineage({"source": metric_view.get("source")})
    main = member_for_table(source_tables[0], members, group_mapping) if len(source_tables) == 1 else None
    if main is None:
        return None
    by_alias: dict[str, dict[str, Any]] = {}
    for join in joins:
        tables = target_lineage({"source": join.get("source")})
        index = member_for_table(tables[0], members, group_mapping) if len(tables) == 1 else None
        if index is None or index == main or not join.get("name"):
            return None
        by_alias[str(join["name"])] = {"member": index, "table": tables[0]}
    used = [main, *(item["member"] for item in by_alias.values())]
    if len({members[index].get("datasource_id") for index in used}) != 1:
        return None
    return {"main": main, "joins": by_alias}


def join_view_sql(
    member_table: str,
    member_columns: list[str],
    table_columns: list[tuple[str, str]],
    column_mappings: dict[str, str] | None = None,
) -> tuple[str, list[str]]:
    """A view of one extract table with a joined Databricks table's columns and types, and the columns it lacks.

    Each column reads the extract column of the same name, or the Tableau field the table mapping maps to it; a
    column the extract does not have is a typed NULL, and measures that read it are left out of the check.
    """
    binding = bind_columns(table_columns, member_columns, metric_view={}, column_mappings=column_mappings)
    items = [
        f"CAST({quote(binding['bound'][name])} AS {data_type}) AS {quote(name)}"
        if name in binding["bound"]
        else f"CAST(NULL AS {data_type}) AS {quote(name)}"
        for name, data_type in table_columns
    ]
    relation = ".".join(quote(part) for part in member_table.split("."))
    return "SELECT " + ", ".join(items) + f" FROM {relation}", [name for name, _ in table_columns if name not in binding["bound"]]


def shadow_with_joins(
    metric_view: dict[str, Any], views: dict[str, str], unbound: dict[str, list[str]]
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """The candidate with each join reading its extract view (alias -> view name) and every other part unchanged.

    Items that read a joined column the extract lacks (unbound: alias -> columns) are left out, with measures built
    on them; returns the view and what each left-out item misses.
    """
    view = copy.deepcopy(metric_view)
    for join in view.get("joins") or []:
        if str(join.get("name")) in views:
            join["source"] = views[str(join["name"])]
    missing: dict[str, list[str]] = {}
    lacking = {(alias.casefold(), column_key(column)) for alias, columns in unbound.items() for column in columns}
    if lacking:
        pattern = re.compile(
            r"(?<![\w`.])(" + "|".join(re.escape(alias) for alias in unbound) + r")\.(`[^`]+`|[A-Za-z_]\w*)", re.IGNORECASE
        )

        def scan(expression: str, owner: str) -> None:
            pieces = re.split(r"('(?:[^'\\]|\\.)*')", expression or "")
            for piece in pieces[::2]:
                for match in pattern.finditer(piece):
                    if (match.group(1).casefold(), column_key(_unquote(match.group(2)))) in lacking:
                        missing.setdefault(owner, []).append(f"{match.group(1)}.{_unquote(match.group(2))}")

        for section in ("dimensions", "measures"):
            for item in view.get(section, []):
                scan(str(item.get("expr", "")), str(item.get("name")))
        if view.get("filter"):
            scan(str(view["filter"]), "filter")
    return _leave_out(view, missing), missing


def combines_members(source_sql: str, members: list[dict[str, Any]], group_mapping: dict[str, Any]) -> bool:
    """Whether the candidate stacks the members' rows: a UNION ALL whose branches cover every member.

    Only then are the members' extracts checked together. Otherwise (a join, or one datasource) the first
    member's extract already holds the rows Tableau used.
    """
    if len(members) < 2:
        return False
    return {index for index in branch_members(source_sql, members, group_mapping) if index is not None} == set(range(len(members)))


def member_labels(
    source_sql: str, members: list[dict[str, Any]], group_mapping: dict[str, Any], columns: list[str]
) -> dict[str, str]:
    """For columns each UNION ALL branch of the source sets to a constant (such as 'pos_transactions' AS
    source_table): the constant for each member's rows, as an expression on `_member`.

    A branch belongs to the member whose datasource the table mapping maps to the branch's table. Only
    columns with a constant for every member are returned.
    """
    branches = union_branches(source_sql)
    if not branches:
        return {}
    values: dict[str, dict[int, set[str]]] = {}
    for branch, member in zip(branches, branch_members(source_sql, members, group_mapping)):
        if member is None:
            continue
        for column, literal in branch_literals(branch).items():
            values.setdefault(column_key(column), {}).setdefault(member, set()).add(literal)
    labels = {}
    for name in columns:
        found = values.get(column_key(name), {})
        # Several branches of one member with different constants (several tables of one datasource, each
        # labelled): one extract cannot tell those rows apart, so the column is not rebuilt.
        if any(len(literals) > 1 for literals in found.values()):
            continue
        per_member = {member: next(iter(literals)) for member, literals in found.items()}
        if per_member and len(per_member) == len(members):
            labels[name] = (
                per_member[0] if len(members) == 1
                else f"CASE {quote(MEMBER_COLUMN)} " + " ".join(f"WHEN {index} THEN {literal}" for index, literal in sorted(per_member.items())) + " END"
            )
    return labels


def rewrite_join_references(
    metric_view: dict[str, Any], extract_columns: list[str]
) -> tuple[dict[str, Any], dict[str, str], dict[str, list[str]]]:
    """The candidate with its joined tables' columns read from the extract, which holds Tableau's joined rows.

    Each alias.column in a dimension, measure, or filter becomes a shadow source column `alias__column` when the
    extract has a column of that name. Returns the rewritten view (joins removed), those columns (name -> extract
    column), and the joined columns the extract lacks, per dimension or measure. Items that use a missing joined
    column, and measures built on them, are left out of the view so the rest still compiles.
    """
    aliases = [str(item.get("name")) for item in metric_view.get("joins") or [] if item.get("name")]
    view = copy.deepcopy(metric_view)
    view.pop("joins", None)
    if not aliases:
        return view, {}, {}
    extract_by_key = {column_key(name): name for name in extract_columns}
    pattern = re.compile(
        r"(?<![\w`.])(" + "|".join(re.escape(alias) for alias in aliases) + r")\.(`[^`]+`|[A-Za-z_]\w*)", re.IGNORECASE
    )
    joined: dict[str, str] = {}
    missing: dict[str, list[str]] = {}

    def rewrite(expression: str, owner: str) -> str:
        def replace(match: re.Match) -> str:
            alias, column = match.group(1), _unquote(match.group(2))
            key = column_key(column)
            if key in extract_by_key:
                name = f"{alias}__{key}"
                joined[name] = extract_by_key[key]
                return quote(name)
            missing.setdefault(owner, []).append(f"{alias}.{column}")
            return match.group(0)

        pieces = re.split(r"('(?:[^'\\]|\\.)*')", expression or "")
        return "".join(piece if index % 2 else pattern.sub(replace, piece) for index, piece in enumerate(pieces))

    for section in ("dimensions", "measures"):
        for item in view.get(section, []):
            item["expr"] = rewrite(str(item.get("expr", "")), str(item.get("name")))
    if view.get("filter"):
        view["filter"] = rewrite(str(view["filter"]), "filter")
    return _leave_out(view, missing), joined, missing


def _leave_out(view: dict[str, Any], missing: dict[str, list[str]]) -> dict[str, Any]:
    """The view without the items that miss a joined column, nor measures built on them (missing gains those)."""
    removed = {name for name in missing if name != "filter"}
    changed = True
    while changed:
        changed = False
        for item in view.get("measures", []):
            name = str(item.get("name"))
            if name not in removed and any(
                re.search(rf"MEASURE\(\s*`?{re.escape(other)}`?\s*\)", str(item.get("expr", "")), flags=re.IGNORECASE)
                for other in removed
            ):
                removed.add(name)
                missing.setdefault(name, []).append("a measure that uses a missing joined column")
                changed = True
    for section in ("dimensions", "measures"):
        view[section] = [item for item in view.get(section, []) if str(item.get("name")) not in removed]
    return view


def shadow_metric_view(candidate: dict[str, Any], source_sql: str, join_views: Iterable[str] = ()) -> dict[str, Any]:
    """The candidate reading the extract: source_sql as its source, and only joins that read an extract view.

    join_views are the views of extract tables (see join_view_sql); any other join reads a Databricks table, so it
    is removed and a shadow view never reads the candidate's own tables.
    """
    shadow = copy.deepcopy(candidate)
    shadow["source"] = source_sql
    allowed = set(join_views)
    joins = [item for item in shadow.pop("joins", None) or [] if str(item.get("source")) in allowed]
    if joins:
        shadow["joins"] = joins
    return shadow


def expression_columns(expression: str, output_names: list[str]) -> set[str]:
    """Source output columns an expression reads."""
    used = set()
    for name in output_names:
        pattern = rf"(?<![\w`])(?:source\.)?(?:{re.escape(name)}|`{re.escape(name)}`)(?![\w`])"
        if re.search(pattern, expression or "", flags=re.IGNORECASE):
            used.add(name)
    return used


def plan_measures(
    *,
    metric_view: dict[str, Any],
    source_measures: list[dict[str, Any]],
    output_columns: list[tuple[str, str]],
    binding: dict[str, Any],
    reference_for: Callable[[dict[str, Any]], tuple[Any, ...]],
    renamed: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """For every candidate measure: the reference expression, or why it cannot be compared.

    renamed pairs Metric View names the import changed with the source measure they came from.

    reference_for turns a parsed source measure into (reference SQL over the extract, aggregate family,
    optionally trusted); the source system supplies it and raises ValueError, with the reason, when it
    cannot. Only trusted references may drive automatic fixes.
    """
    output_names = [name for name, _ in output_columns]
    # The first definition of a name wins, so callers list the preferred datasource first. Names pair exactly
    # first and only then ignoring case, so patients (a column sum) never stands in for Patients (a count).
    by_exact: dict[str, dict[str, Any]] = {}
    for item in source_measures:
        by_exact.setdefault(exact_name(item.get("display_name")), item)
    pairing = pair_measures(by_exact, [str(measure.get("name")) for measure in metric_view.get("measures", [])])
    sources: dict[str, dict[str, Any]] = {normalized_name(target): by_exact[source] for source, target in pairing.items()}
    # Measures the import renamed (Profit Cy (Financial Insights)), paired with their own definition.
    sources.update({normalized_name(name): item for name, item in (renamed or {}).items()})
    unbound = set(binding["unbound"])
    plans = []
    for measure in metric_view.get("measures", []):
        name = str(measure.get("name"))
        plan = {
            "measure": name, "comparable": False, "reason": None, "reason_code": None, "reference_sql": None, "family": None,
            "trusted": False, "candidate_expression": str(measure.get("expr", "")),
        }
        source = sources.get(normalized_name(name))
        plan["source_measure"] = source.get("display_name") if source else None
        plan["source_definition"] = source.get("_definition") if source else None
        # Tableau's automatic count of a table's rows, named after the table (Orders.csv, shown as Orders.csv (Count)).
        if source and str((source.get("expression") or {}).get("field_id") or "").startswith("[__tableau_internal_object_id__]"):
            plan["table_row_count"] = True
        missing = sorted(expression_columns(str(measure.get("expr", "")), output_names) & unbound)
        computed = [name for name in missing if name in set(binding.get("computed", []))]
        if missing and len(computed) == len(missing):
            plan["reason_code"] = "COMPUTED_COLUMN"
            plan["reason"] = (
                f"Column(s) {', '.join(missing)} are computed by the candidate's source query, not read from a "
                "Tableau field, and could not be rebuilt from the extract."
            )
        elif missing:
            fields = [name for name in missing if name not in computed]
            plan["reason_code"] = "MISSING_COLUMN"
            plan["reason"] = f"Column(s) {', '.join(fields)} not found in the extract; add a column mapping."
        elif source is None:
            plan["reason_code"] = "NO_SOURCE_MEASURE"
            plan["reason"] = "No matching measure in the source definition."
        else:
            try:
                reference = reference_for(source)
            except ValueError as error:
                plan["reason_code"] = "NO_REFERENCE"
                plan["reason"] = f"No reference value: {error}."
            else:
                trusted = bool(reference[2]) if len(reference) > 2 else False
                plan.update(comparable=True, family=reference[1], reference_sql=reference[0], trusted=trusted)
        plans.append(plan)
    return plans


def candidate_dimensions(metric_view: dict[str, Any], binding: dict[str, Any]) -> list[dict[str, str]]:
    """Dimensions that are a single bound column, so both sides can group by the same values."""
    result = []
    for dimension in metric_view.get("dimensions", []):
        column = _bare_column(str(dimension.get("expr", "")))
        output = next((name for name in binding["bound"] if column and name.casefold() == column.casefold()), None)
        if output:
            result.append({"dimension": str(dimension["name"]), "extract_column": binding["bound"][output]})
    return result


def choose_dimensions(dimensions: list[dict[str, str]], distinct_counts: dict[str, int]) -> list[dict[str, str]]:
    """Up to two low-cardinality dimensions, so a grouped comparison stays small and readable."""
    usable = [
        item for item in dimensions if 2 <= distinct_counts.get(item["extract_column"], 0) <= MAXIMUM_GROUP_VALUES
    ]
    usable.sort(key=lambda item: (distinct_counts[item["extract_column"]], item["dimension"].casefold()))
    chosen, seen = [], set()
    for item in usable:
        if item["extract_column"] not in seen:
            chosen.append(item)
            seen.add(item["extract_column"])
        if len(chosen) == MAXIMUM_DIMENSIONS:
            break
    return chosen


def comparison_queries(
    *,
    shadow_view: str,
    extract_table: str,
    plans: list[dict[str, Any]],
    dimension: dict[str, str] | None,
) -> dict[str, str]:
    """One query per side for every comparable measure, at the total or grouped by one dimension."""
    comparable = [plan for plan in plans if plan["comparable"]]
    candidate_items = [f"MEASURE({quote(plan['measure'])}) AS m{index}" for index, plan in enumerate(comparable)]
    reference_items = [f"{plan['reference_sql']} AS m{index}" for index, plan in enumerate(comparable)]
    if dimension is None:
        return {
            "candidate": f"SELECT {', '.join(candidate_items)} FROM {shadow_view}",
            "reference": f"SELECT {', '.join(reference_items)} FROM {extract_table}",
        }
    return {
        "candidate": (
            f"SELECT {quote(dimension['dimension'])} AS g, {', '.join(candidate_items)} FROM {shadow_view} GROUP BY ALL"
        ),
        "reference": (
            f"SELECT {quote(dimension['extract_column'])} AS g, {', '.join(reference_items)} "
            f"FROM {extract_table} GROUP BY ALL"
        ),
    }


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _comparable(value: Any) -> Any:
    """A number as float; text, booleans, and dates (as ISO text) as themselves, compared by equality."""
    if value is None or isinstance(value, (bool, str)):
        return value
    number = _number(value)
    return number if number is not None else _plain(value)


NUMBER_IN_TEXT = re.compile(r"\d+(?:\.\d+)?")


def _same_shown_number(left: str, right: str) -> bool:
    """Whether two written numbers are the same number, one shown with fewer decimals (23 and 23.0 or 23.04; 0.3274
    and 0.327443), or equal within the numbers' rounding tolerance."""
    from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

    a, b = Decimal(left), Decimal(right)
    if a == b or math.isclose(float(a), float(b), rel_tol=RELATIVE_TOLERANCE, abs_tol=1e-12):
        return True
    shorter, longer = (a, b) if -a.as_tuple().exponent <= -b.as_tuple().exponent else (b, a)
    places = Decimal(1).scaleb(shorter.as_tuple().exponent)
    return any(longer.quantize(places, rounding=mode) == shorter for mode in (ROUND_HALF_UP, ROUND_HALF_EVEN))


def same_numbers_in_text(candidate: Any, reference: Any) -> bool:
    """Whether two different texts say the same thing with their numbers written differently: '23% of orders' and
    '23.0% of orders', '0.3274' and '0.327443'. Every other character must be equal, and each number the same number
    (shown with more or fewer decimals)."""
    if not isinstance(candidate, str) or not isinstance(reference, str) or candidate == reference:
        return False
    if NUMBER_IN_TEXT.split(candidate) != NUMBER_IN_TEXT.split(reference):
        return False
    left, right = NUMBER_IN_TEXT.findall(candidate), NUMBER_IN_TEXT.findall(reference)
    return len(left) == len(right) and all(_same_shown_number(a, b) for a, b in zip(left, right, strict=True))


def values_match(candidate: Any, reference: Any, family: str) -> tuple[bool, bool]:
    """(matches, exactly) for one value pair; nulls and zero totals count as equal.

    Numbers match within the family's tolerance; dates and text must be equal.
    """
    left, right = _comparable(candidate), _comparable(reference)
    if left is None and right is None:
        return True, True
    if not all(value is None or isinstance(value, float) for value in (left, right)):
        return left == right, True
    if left is None or right is None:
        return (left or 0.0) == (right or 0.0), True
    if left == right or math.isclose(left, right, rel_tol=EXACT_RELATIVE_TOLERANCE, abs_tol=1e-12):
        return True, True
    if family in EXACT_FAMILIES:
        return False, False
    close = math.isclose(left, right, rel_tol=RELATIVE_TOLERANCE, abs_tol=1e-9)
    return close, False


def relative_difference(candidate: Any, reference: Any) -> float | None:
    """|candidate - reference| relative to the larger value, for two numbers; None otherwise."""
    left, right = _number(candidate), _number(reference)
    if left is None or right is None or isinstance(candidate, str) or isinstance(reference, str):
        return None
    scale = max(abs(left), abs(right))
    return abs(left - right) / scale if scale else 0.0


def _plain(value: Any) -> Any:
    """A JSON-safe copy of a query value: Spark returns Decimal for decimal columns, and dates."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    number = _number(value)
    if number is not None and not isinstance(value, (bytes, bytearray)):
        return int(number) if number.is_integer() and abs(number) < 2**53 else number
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _key(value: Any) -> str:
    return "∅" if value is None else str(value)


def compare_results(
    plans: list[dict[str, Any]],
    candidate_rows: list[dict[str, Any]],
    reference_rows: list[dict[str, Any]],
    *,
    grouped_by: str | None,
) -> dict[str, dict[str, Any]]:
    """Per comparable measure: whether every group (or the total) matches, with the first differences."""
    comparable = [plan for plan in plans if plan["comparable"]]
    candidate_by_group = {_key(row.get("g")): row for row in candidate_rows}
    reference_by_group = {_key(row.get("g")): row for row in reference_rows}
    groups = sorted(set(candidate_by_group) | set(reference_by_group)) if grouped_by else ["total"]
    if not grouped_by:
        candidate_by_group = {"total": candidate_rows[0] if candidate_rows else {}}
        reference_by_group = {"total": reference_rows[0] if reference_rows else {}}
    results = {}
    for index, plan in enumerate(comparable):
        column = f"m{index}"
        exact, differences, values, largest = True, [], [], 0.0
        for group in groups:
            candidate_value = candidate_by_group.get(group, {}).get(column)
            reference_value = reference_by_group.get(group, {}).get(column)
            matches, is_exact = values_match(candidate_value, reference_value, plan["family"])
            pair = {"group": group, "candidate": _plain(candidate_value), "reference": _plain(reference_value)}
            if not matches and same_numbers_in_text(pair["candidate"], pair["reference"]):
                # The same numbers, written differently in a text measure ('23%' and '23.0%'): the same value.
                matches, is_exact = True, True
            elif matches and not is_exact:
                largest = max(largest, relative_difference(candidate_value, reference_value) or 0.0)
            exact = exact and is_exact
            values.append(pair)
            if not matches:
                differences.append(pair)
        # Both sides empty everywhere would "match" without proving anything.
        all_empty = all(pair["candidate"] is None and pair["reference"] is None for pair in values)
        results[plan["measure"]] = {
            "grouped_by": grouped_by,
            "status": "EMPTY" if all_empty else "MISMATCH" if differences else ("EXACT" if exact else "WITHIN_TOLERANCE"),
            "groups_compared": len(groups),
            "values": values[:MAXIMUM_GROUP_VALUES],
            "differences": differences[:5],
            "difference_count": len(differences),
            # The largest rounding difference among matching groups (0 when every group is exact).
            "largest_rounding": largest,
        }
    return results


def measure_outcomes(plans: list[dict[str, Any]], comparisons: list[dict[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """One outcome per measure across the total and grouped comparisons, as scorecard statuses."""
    outcomes = []
    for plan in plans:
        name = plan["measure"]
        context = {
            "candidate_expression": plan.get("candidate_expression"),
            "reference_sql": plan.get("reference_sql"),
            "trusted_reference": plan.get("trusted", False),
            **({"table_row_count": True} if plan.get("table_row_count") else {}),
        }
        if not plan["comparable"]:
            outcomes.append(
                {"measure": name, "status": "NOT_COMPARABLE", "reason": plan["reason"],
                 "reason_code": plan.get("reason_code"), "checks": [], **context}
            )
            continue
        checks = [comparison[name] for comparison in comparisons if name in comparison]
        if checks and all(check["status"] == "EMPTY" for check in checks):
            outcomes.append({**context, "measure": name, "status": "NOT_COMPARABLE", "reason_code": "EMPTY_EVERYWHERE", "reason": (
                "No row of the extract gives this measure a value, in the source definition or the Metric View, so they "
                "agree but there was nothing to compare. That is expected for a measure that only has a value in some "
                "situations, such as growth that only shows when a number falls."), "checks": checks})
            continue
        checks = [check for check in checks if check["status"] != "EMPTY"] or checks
        if not checks:
            status, reason = "NOT_COMPARABLE", "The comparison query did not run."
        elif any(check["status"] == "MISMATCH" for check in checks):
            status, reason = "FAILED_VALUE", "Numbers differ from the extract."
        elif all(check["status"] == "EXACT" for check in checks):
            status, reason = "PASS_EXACT", None
        else:
            outcomes.append({**_close_match(name, checks), **context})
            continue
        outcomes.append({"measure": name, "status": status, "reason": reason, "checks": checks, **context})
    return outcomes


def _close_match(name: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    """A match that is not exact: a rounding difference, for example a ratio computed in DECIMAL."""
    largest = max((check.get("largest_rounding") or 0.0) for check in checks)
    return {
        "measure": name, "status": "PASS_WITH_TOLERANCE", "largest_rounding": largest, "checks": checks, "reason": (
            f"Matches except for a rounding difference of up to {largest:.2g} (relative), for example a ratio the "
            "Metric View computes in DECIMAL, which Databricks rounds to 6 decimal places."
        ),
    }


def with_number_formats(parity: dict[str, Any] | None) -> dict[str, Any] | None:
    """A saved number check with today's rule: a measure whose only differences are numbers a text writes
    differently ('23%' and '23.0%') matches exactly. Read from the values the check recorded, without running it
    again; a check that recorded fewer differences than it found is left as it is."""
    if not parity or not parity.get("outcomes"):
        return parity
    outcomes, changed = [], False
    for outcome in parity["outcomes"]:
        checks = outcome.get("checks") or []
        mismatches = [check for check in checks if check.get("status") == "MISMATCH"]
        if outcome.get("status") != "FAILED_VALUE" or not mismatches or not all(
            check.get("difference_count") == len(check.get("differences") or [])
            and all(same_numbers_in_text(pair.get("candidate"), pair.get("reference")) for pair in check["differences"])
            for check in mismatches
        ):
            outcomes.append(outcome)
            continue
        rechecked = [
            {**check, "status": "EXACT" if not check.get("largest_rounding") else "WITHIN_TOLERANCE",
             "differences": [], "difference_count": 0}
            if check in mismatches else check
            for check in checks
        ]
        context = {key: value for key, value in outcome.items() if key not in {"status", "reason", "checks", "measure"}}
        if all(check["status"] == "EXACT" for check in rechecked if check["status"] != "EMPTY"):
            outcomes.append({**context, "measure": outcome["measure"], "status": "PASS_EXACT", "reason": None, "checks": rechecked})
        else:
            outcomes.append({**_close_match(outcome["measure"], rechecked), **context})
        changed = True
    if not changed:
        return parity
    summary = parity.get("summary") or {}
    return {**parity, "outcomes": outcomes, "summary": {
        **summary, **parity_summary(outcomes, available=True, reason=summary.get("reason")),
    }}


def parity_summary(outcomes: list[dict[str, Any]], *, available: bool, reason: str | None = None) -> dict[str, Any]:
    """Counts and one status for the Parity stage."""
    counts = {status: sum(item["status"] == status for item in outcomes) for status in (
        "PASS_EXACT", "PASS_WITH_TOLERANCE", "FAILED_VALUE", "NOT_COMPARABLE"
    )}
    compared = counts["PASS_EXACT"] + counts["PASS_WITH_TOLERANCE"] + counts["FAILED_VALUE"]
    if not available or compared == 0:
        status = "NOT_COMPARABLE"
    elif counts["FAILED_VALUE"]:
        status = "MISMATCH"
    elif counts["NOT_COMPARABLE"]:
        status = "PARTIAL"
    else:
        status = "MATCH"
    return {"status": status, "reason": reason, "measure_count": len(outcomes), "compared_count": compared, **counts}


def load_parity(group_internal_path: str | Path) -> dict[str, Any] | None:
    """The group's latest number check result, if one ran."""
    path = Path(group_internal_path) / "parity" / "parity-results.json"
    return with_number_formats(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else None
