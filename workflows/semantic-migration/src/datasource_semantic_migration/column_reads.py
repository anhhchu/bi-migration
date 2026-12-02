"""Which Databricks table and column each BI column reads in the candidate Metric View.

Genie Code pairs BI columns with Databricks columns when it writes the Metric View (`c.city_name AS city`, a
dimension City whose expression is `city`). The pairing is recorded only in the Metric View, so the table mapping
form reads it from here: a person sees Genie Code's choice for every BI column and confirms or corrects it.

Read from the Metric View's source (a table, or a SELECT with aliases, derived tables, `*`, and UNION ALL
branches) and its joins; the target profile's column lists resolve unqualified columns and `*`. A column that is
computed (an expression, not a plain column) is reported with its expression. Nothing is guessed: a reference this
cannot resolve is left out.
"""

from __future__ import annotations

import re
from typing import Any

from .metric_repair import FQN_PATTERN, exact_name
from .parity import (
    _NOT_ALIASES,
    SQL_WORDS,
    _select_list,
    _top_level_keyword_positions,
    _unquote,
    column_key,
    relation_name,
    union_branches,
)

Read = tuple[str, str]  # (catalog.schema.table, column)
Output = dict[str, Any]  # {"name": str, "reads": list[Read], "expression": str | None}

IDENTIFIER = r"(?:`[^`]+`|[A-Za-z_]\w*)"
QUALIFIED = re.compile(rf"(?<![\w`.])({IDENTIFIER})\s*\.\s*({IDENTIFIER})(?![\w`]|\s*[.(])")
UNQUALIFIED = re.compile(rf"(?<![\w`.])({IDENTIFIER})(?![\w`]|\s*[.(])")
BARE_REFERENCE = re.compile(rf"\s*(?:({IDENTIFIER})\s*\.\s*)?({IDENTIFIER})\s*")
AS_ALIAS = re.compile(rf"\s+AS\s+({IDENTIFIER})\s*$", re.IGNORECASE)
ALIAS_AFTER = re.compile(rf"\s*(?:AS\s+)?({IDENTIFIER})", re.IGNORECASE)
STRING = re.compile(r"'(?:[^'\\]|\\.)*'")
CAST_TYPE = re.compile(r"\bAS\s+[A-Za-z_]\w*(?:\s*\([^()]*\))?(?=\s*\))", re.IGNORECASE)
# Words that are never a column. Others (date, year, month) can be; they count only when a table has that column.
KEYWORDS = {
    "case", "when", "then", "else", "end", "and", "or", "not", "null", "true", "false", "is", "in", "as", "over",
    "partition", "by", "order", "asc", "desc", "between", "like", "distinct", "interval", "rows", "range",
    "unbounded", "preceding", "following", "current", "row", "filter", "where", "cast", "exists", "any", "all",
}
MAX_DEPTH = 6


def _fqn(match: re.Match) -> str:
    return ".".join(match.group(index) or match.group(index + 1) for index in (1, 3, 5))


def _without_strings(text: str) -> str:
    """The expression without string literals and CAST target types, which are never columns."""
    return CAST_TYPE.sub(" ", STRING.sub("''", text or ""))


def _closing_bracket(text: str, start: int) -> int:
    """Position of the bracket closing the one at start, outside quotes; -1 when unbalanced."""
    depth, quote_character = 0, None
    for index in range(start, len(text)):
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
            if depth == 0:
                return index
    return -1


def _alias_after(text: str, position: int) -> str | None:
    match = ALIAS_AFTER.match(text, position)
    if not match or _unquote(match.group(1)).casefold() in _NOT_ALIASES:
        return None
    return _unquote(match.group(1))


class _Scope:
    """The relations one SELECT reads: tables and derived tables by alias, in FROM/JOIN order."""

    def __init__(self, select_sql: str, table_columns: dict[str, list[str]], depth: int):
        self.table_columns = table_columns
        self.tables: dict[str, str] = {}  # alias (casefolded) -> table
        self.derived: dict[str, dict[str, Any]] = {}  # alias (casefolded) -> {"outputs", "tables"}
        self.order: list[tuple[str, Any]] = []  # ("table", table) or ("derived", derived)
        for _, end in _top_level_keyword_positions(select_sql, r"(?:FROM|JOIN)\b"):
            start = end + len(select_sql[end:]) - len(select_sql[end:].lstrip())
            if select_sql[start:start + 1] == "(":
                close = _closing_bracket(select_sql, start)
                if close < 0:
                    continue
                inner = select_sql[start + 1:close]
                derived = {"outputs": _outputs(inner, table_columns, depth + 1), "tables": _scope_tables(inner)}
                alias = _alias_after(select_sql, close + 1)
                if alias:
                    self.derived[alias.casefold()] = derived
                self.order.append(("derived", derived))
                continue
            match = FQN_PATTERN.match(select_sql, start)
            if not match:
                continue
            table = _fqn(match)
            alias = _alias_after(select_sql, match.end())
            for name in {alias, table.split(".")[-1]} - {None}:
                self.tables[name.casefold()] = table
            self.order.append(("table", table))

    def columns_of(self, table: str) -> list[str] | None:
        return self.table_columns.get(table.casefold())

    def resolve(self, qualifier: str | None, column: str) -> Output | None:
        """What `[qualifier.]column` reads in this SELECT, or None when it cannot be told."""
        if qualifier:
            key = qualifier.casefold()
            if key in self.tables:
                return {"name": column, "reads": [(self.tables[key], column)], "expression": None}
            if key in self.derived:
                return _from_derived(self.derived[key], column)
            return None
        found = []
        for kind, relation in self.order:
            if kind == "table":
                columns = self.columns_of(relation)
                if columns is not None and column_key(column) in {column_key(name) for name in columns}:
                    found.append({"name": column, "reads": [(relation, column)], "expression": None})
            elif column_key(column) in relation["outputs"]:
                found.append(relation["outputs"][column_key(column)])
        if len(found) == 1:
            return found[0]
        # No column lists: an only table is the one an unqualified column comes from.
        if (
            not found
            and column.casefold() not in SQL_WORDS
            and len(self.order) == 1
            and self.order[0][0] == "table"
            and self.columns_of(self.order[0][1]) is None
        ):
            return {"name": column, "reads": [(self.order[0][1], column)], "expression": None}
        return None

    def star(self, qualifier: str | None) -> list[Output]:
        relations = self.order
        if qualifier:
            key = qualifier.casefold()
            relations = [("table", self.tables[key])] if key in self.tables else (
                [("derived", self.derived[key])] if key in self.derived else []
            )
        outputs = []
        for kind, relation in relations:
            if kind == "table":
                outputs += [
                    {"name": name, "reads": [(relation, name)], "expression": None} for name in self.columns_of(relation) or []
                ]
            else:
                outputs += list(relation["outputs"].values())
        return outputs


def _scope_tables(select_sql: str) -> list[str]:
    tables = []
    for _, end in _top_level_keyword_positions(select_sql, r"(?:FROM|JOIN)\b"):
        match = FQN_PATTERN.match(select_sql, end + len(select_sql[end:]) - len(select_sql[end:].lstrip()))
        if match:
            tables.append(_fqn(match))
    return tables


def _from_derived(derived: dict[str, Any], column: str) -> Output | None:
    if column_key(column) in derived["outputs"]:
        return derived["outputs"][column_key(column)]
    if len(derived["tables"]) == 1 and not derived["outputs"]:
        return {"name": column, "reads": [(derived["tables"][0], column)], "expression": None}
    return None


def _references(expression: str, resolve) -> list[Output]:
    """Every column reference in an expression that resolves, once each."""
    text = _without_strings(expression)
    found: dict[tuple[str | None, str], Output] = {}
    for match in QUALIFIED.finditer(text):
        qualifier, column = _unquote(match.group(1)), _unquote(match.group(2))
        resolved = resolve(qualifier, column)
        if resolved:
            found.setdefault((qualifier.casefold(), column_key(column)), resolved)
    for match in UNQUALIFIED.finditer(QUALIFIED.sub(" ", text)):
        column = _unquote(match.group(1))
        if column.casefold() in KEYWORDS:
            continue
        resolved = resolve(None, column)
        if resolved:
            found.setdefault((None, column_key(column)), resolved)
    return list(found.values())


def _combined(name: str, expression: str, references: list[Output]) -> Output:
    """One output from what its expression reads: a plain reference keeps what it reads; anything else is computed."""
    reads: list[Read] = []
    for reference in references:
        reads += [read for read in reference["reads"] if read not in reads]
    if len(references) == 1 and BARE_REFERENCE.fullmatch(expression):
        return {"name": name, "reads": reads, "expression": references[0]["expression"]}
    return {"name": name, "reads": reads, "expression": " ".join(expression.split())}


def _branch_outputs(select_sql: str, table_columns: dict[str, list[str]], depth: int) -> dict[str, Output]:
    scope = _Scope(select_sql, table_columns, depth)
    outputs: dict[str, Output] = {}
    for item in _select_list(select_sql):
        star = re.fullmatch(rf"\s*(?:({IDENTIFIER})\s*\.\s*)?\*\s*", item)
        if star:
            for output in scope.star(_unquote(star.group(1)) if star.group(1) else None):
                outputs.setdefault(column_key(output["name"]), output)
            continue
        alias = AS_ALIAS.search(item)
        if alias:
            name, expression = _unquote(alias.group(1)), item[: alias.start()].strip()
        else:
            bare = BARE_REFERENCE.fullmatch(item)
            if not bare:
                continue
            name, expression = _unquote(bare.group(2)), item.strip()
        outputs[column_key(name)] = _combined(name, expression, _references(expression, scope.resolve))
    return outputs


def _outputs(select_sql: str, table_columns: dict[str, list[str]], depth: int = 0) -> dict[str, Output]:
    """Output column (by column key) -> what it reads, for a SELECT or a UNION ALL of SELECTs."""
    if depth > MAX_DEPTH:
        return {}
    branches = union_branches(select_sql) or [select_sql]
    per_branch = [_branch_outputs(branch, table_columns, depth) for branch in branches]
    merged: dict[str, Output] = {}
    for key in dict.fromkeys(key for outputs in per_branch for key in outputs):
        found = [outputs[key] for outputs in per_branch if key in outputs]
        reads: list[Read] = []
        for output in found:
            reads += [read for read in output["reads"] if read not in reads]
        # Branches that read nothing (CAST(NULL AS STRING), a label) do not make a plain column computed.
        reading = [output for output in found if output["reads"]] or found
        expression = next((output["expression"] for output in reading if output["expression"]), None)
        merged[key] = {"name": found[0]["name"], "reads": reads, "expression": expression}
    return merged


def _join_tables(joins: Any, table_columns: dict[str, list[str]]) -> dict[str, dict[str, Any]]:
    """Metric View join name (casefolded) -> {"table"} or {"outputs"} for a join on a query, at any depth."""
    found: dict[str, dict[str, Any]] = {}
    for join in joins or []:
        if not isinstance(join, dict) or not join.get("name"):
            continue
        source = str(join.get("source") or "").strip()
        table = FQN_PATTERN.fullmatch(source)
        found[str(join["name"]).casefold()] = (
            {"table": _fqn(table)} if table else {"outputs": _outputs(source, table_columns), "tables": _scope_tables(source)}
        )
        found.update(_join_tables(join.get("joins"), table_columns))
    return found


def metric_view_reads(
    metric_view: dict[str, Any], table_columns: dict[str, list[str]]
) -> tuple[dict[str, Output], dict[str, list[dict[str, Any]]]]:
    """What the Metric View reads: its source's output columns, and each dimension and measure's references, both by
    column key (several fields can share one: Patients and patients)."""
    source = str((metric_view or {}).get("source") or "").strip()
    source_table = FQN_PATTERN.fullmatch(source)
    outputs: dict[str, Output] = {}
    if source_table:
        table = _fqn(source_table)
        outputs = {
            column_key(name): {"name": name, "reads": [(table, name)], "expression": None}
            for name in table_columns.get(table.casefold(), [])
        }
    elif source:
        outputs = _outputs(source, table_columns)
    joins = _join_tables((metric_view or {}).get("joins"), table_columns)

    def resolve(qualifier: str | None, column: str) -> Output | None:
        if qualifier is None or qualifier.casefold() == "source":
            if column_key(column) in outputs:
                return outputs[column_key(column)]
            unlisted = table_columns.get(_fqn(source_table).casefold()) is None if source_table else False
            if source_table and (qualifier or (unlisted and column.casefold() not in SQL_WORDS)):
                return {"name": column, "reads": [(_fqn(source_table), column)], "expression": None}
            return None
        join = joins.get(qualifier.casefold())
        if not join:
            return None
        if "table" in join:
            return {"name": column, "reads": [(join["table"], column)], "expression": None}
        return _from_derived(join, column)

    fields: dict[str, list[dict[str, Any]]] = {}
    for item in [*(metric_view or {}).get("dimensions", []), *(metric_view or {}).get("measures", [])]:
        name, expression = str(item.get("name") or ""), str(item.get("expr") or "")
        references = _references(expression, resolve)
        if name and references:
            fields.setdefault(column_key(name), []).append(
                {"name": name, "expression": expression, "references": references}
            )
    return outputs, fields


def _field_read(field: dict[str, Any], column: str) -> Output:
    """What a dimension or measure reads of one BI column. A field built on one column reads that column, whatever
    logic sits on top (CASE WHEN x = 'None' THEN ... ELSE x END, SUM(x)); of several, the one named like the BI
    column (doctors_on_shift counted once per date); otherwise the field's expression is what it computes."""
    references = field["references"]
    if len(references) > 1:
        named = [
            reference
            for reference in references
            if column_key(reference["name"]) == column_key(column)
            or any(column_key(read_column) == column_key(column) for _, read_column in reference["reads"])
        ]
        references = named[:1] or references
    if len(references) == 1:
        return {"name": field["name"], "reads": references[0]["reads"], "expression": references[0]["expression"]}
    return _combined(field["name"], field["expression"], references)


def _metric_field(candidates: list[dict[str, Any]], field: str, names: set[str]) -> dict[str, Any] | None:
    """The dimension or measure for a Tableau field: the one with its exact name; else one named like it (Business
    Unit, business_unit) whose name is not another Tableau field's. Tableau names are case-sensitive: the
    calculation Patients (COUNT of visits) is not the column patients."""
    exact = [item for item in candidates if exact_name(item["name"]) == exact_name(field)]
    if exact:
        return exact[0]
    return next((item for item in candidates if exact_name(item["name"]) not in names), None)


def _table_relations(relations: list[Any] | None) -> list[dict[str, Any]]:
    """The table relations; the parser lists every relation at the top level, with children as relation IDs."""
    tables = []
    for relation in relations or []:
        if not isinstance(relation, dict):
            continue
        if relation.get("relation_type") == "table" and relation.get("name"):
            tables.append(relation)
        tables += _table_relations(relation.get("children"))
    return tables


def column_reads(
    metric_view: dict[str, Any] | None,
    datasource_irs: list[dict[str, Any]],
    target_profile: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """For each BI table column the Metric View uses: the Tableau field, the Databricks columns it reads, and the
    expression when it is computed. Keyed by datasource, BI table, and column, as the mapping form lists them."""
    if not metric_view:
        return []
    table_columns = {
        str(target["table"]).casefold(): list(target.get("columns") or [])
        for target in (target_profile or {}).get("targets", [])
        if target.get("table")
    }
    outputs, metric_fields = metric_view_reads(metric_view, table_columns)
    rows: list[dict[str, Any]] = []
    seen = set()
    for ir in datasource_irs or []:
        fields = [field for field in ir.get("fields") or [] if field.get("remote_name") and field.get("name")]
        names = {exact_name(item.get("name")) for item in [*(ir.get("fields") or []), *(ir.get("calculations") or [])]}
        for relation in _table_relations(ir.get("relations")):
            table = str(relation["name"])
            for column in relation.get("columns") or []:
                name = str(column.get("name") or "")
                # Tableau names a column that two tables share after its table: date (mock_daily_utilization.csv).
                field = next(
                    (
                        str(item["name"])
                        for item in fields
                        if item["remote_name"] == name and relation_name(item.get("relation_name")) == relation_name(table)
                    ),
                    name,
                )
                # The source's own column first (Profit: (net - cost) / 100, not a measure that happens to be named
                # Profit); then the dimension or measure named after the field. A column Tableau renamed because
                # another table has one of that name (date (mock_daily_utilization.csv)) is found only by its field.
                found = outputs.get(column_key(name)) if field == name else None
                metric_field = _metric_field(metric_fields.get(column_key(field), []), field, names)
                if not found and metric_field:
                    found = _field_read(metric_field, name)
                identity = (ir.get("datasource_name"), table, name)
                if not name or not found or not found["reads"] or identity in seen:
                    continue
                seen.add(identity)
                rows.append(
                    {
                        "datasource": ir.get("datasource_name"),
                        "table": table,
                        "column": name,
                        "field": field,
                        "reads": [{"table": read_table, "column": read_column} for read_table, read_column in found["reads"]],
                        "expression": found["expression"],
                    }
                )
    return rows


def column_tables(metric_view: dict[str, Any] | None, target_profile: dict[str, Any] | None = None) -> dict[str, str]:
    """The Databricks table each column of the Metric View's source comes from, by column key (on_time_pct ->
    main.ops.deliveries), for columns read straight from one table."""
    table_columns = {
        str(target["table"]).casefold(): list(target.get("columns") or [])
        for target in (target_profile or {}).get("targets", [])
        if target.get("table")
    }
    outputs, _ = metric_view_reads(metric_view or {}, table_columns)
    found = {}
    for key, output in outputs.items():
        tables = {table for table, _ in output.get("reads") or []}
        if len(tables) == 1:
            found[key] = next(iter(tables))
    return found

