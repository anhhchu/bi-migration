"""Read the table list: which Databricks schemas or tables hold the migration's data, in any wording.

A table list is any ``.txt``, ``.csv``, ``.yaml``, ``.yml``, or ``.json`` file in ``mappings/``. It is read without
Genie Code, because only two kinds of names matter and both can be checked:

* **Databricks names** have a fixed shape: ``catalog.schema.table``, ``catalog.schema``, or ``catalog.schema.*``,
  with backticks allowed. A name is kept only when it exists in Unity Catalog and the Job may read it; look-alikes
  (``orders.csv``, a schema that does not exist) are listed as ignored.
* **Tableau names** come from a known list: the datasources and tables in the uploaded Tableau files. A line that
  names one of them says that it reads the Databricks tables on the same line.

    main.sales                                            -> search main.sales
    Superstore: main.sales.orders, main.sales.customers
    Returns: main.sales.order_returns
    Sales: main.sales.orders.net_amount_usd                -> the Tableau column Sales is net_amount_usd
    Orders.Order Date: main.sales.orders.order_dt         -> the same, for the Orders table only

A four-part name is a Databricks column. A line pairing a Tableau column with one (a renamed column) is checked like
the other names: the table must exist and hold the column. Its table is searched, table matching counts the Tableau
column as found there, and the pair goes on the mapping row, so Genie Code and the number check read exactly that
column. A datasource or Tableau table named on the line narrows the pair to it.

YAML and JSON are read item by item (each list item, each key with its values, and each entry of a section such as
``renamed_columns: {Sales: ..., Profit: ...}`` is one line), so a one-line JSON file does not pair everything with
everything. A text or CSV line starting with ``#`` is a heading or a comment and is never read for names. The files'
text is also passed to Genie Code as the user's notes.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import yaml

from .table_mapping import _parse

TABLE_LIST_SUFFIXES = {".txt", ".csv", ".yaml", ".yml", ".json"}
NOTES_LIMIT = 20_000

# A name part: backticked, or a word of at least two characters with a letter (so `e.g` and `1.0.0` are not names).
_PART = r"(?:`[^`]+`|(?=[\w-]*[A-Za-z_])[\w-]{2,})"
# catalog.schema, catalog.schema.*, catalog.schema.table, or catalog.schema.table.column (a column may be one letter).
_DATABRICKS_NAME = re.compile(
    rf"(?<![\w.`/@-])({_PART})\.({_PART})(?:\.({_PART}|\*)(?:\.(`[^`]+`|[A-Za-z_]\w*))?)?(?![\w`]|\.[\w`*])"
)


def _bare(part: str) -> str:
    bare = part[1:-1] if part.startswith("`") else part
    return bare if re.fullmatch(r"\w+", bare) else f"`{bare}`"


def databricks_names(text: str) -> list[tuple[str, str]]:
    """The Databricks names in ``text``, each as ``(kind, name)``: ``("table", "main.sales.orders")``,
    ``("schema", "main.sales")`` for ``main.sales`` and ``main.sales.*``, or ``("column", "main.sales.orders.amount")``.
    """
    names = []
    for found in _DATABRICKS_NAME.finditer(text):
        catalog, schema, table, column = found.groups()
        prefix = f"{_bare(catalog)}.{_bare(schema)}"
        if column and table and table != "*":
            names.append(("column", f"{prefix}.{_bare(table)}.{_bare(column)}"))
        elif table and table != "*":
            names.append(("table", f"{prefix}.{_bare(table)}"))
        elif not column:
            names.append(("schema", prefix))
    return names


def split_column(name: str) -> tuple[str, str]:
    """``main.sales.orders.amount`` as its table and column: ``("main.sales.orders", "amount")``."""
    table, column = name.rsplit(".", 1)
    return table, column.strip("`")


def _without_names(text: str) -> str:
    return _DATABRICKS_NAME.sub(" ", text)


def _flatten(value: Any) -> str:
    """Every key and scalar of a YAML or JSON value on one line."""
    if isinstance(value, dict):
        return "; ".join(f"{key}: {_flatten(item)}" for key, item in value.items())
    if isinstance(value, list):
        return ", ".join(_flatten(item) for item in value)
    return "" if value is None else str(value)


def _structured_lines(document: Any, lines: dict[Any, Any]) -> list[tuple[str, str]]:
    """``(where, text)`` lines of a parsed YAML or JSON document: each list item, and each key with its values."""

    def where(list_name: Any, index: int) -> str:
        item_lines = lines.get(list_name)
        return f"line {item_lines[index]}" if item_lines and index < len(item_lines) else f"entry {index + 1}"

    if isinstance(document, list):
        return [(where(None, index), _flatten(item)) for index, item in enumerate(document)]
    if not isinstance(document, dict):
        return [("line 1", _flatten(document))] if document not in (None, "") else []
    result = []
    for key, value in document.items():
        if isinstance(value, list) and any(isinstance(item, (dict, list)) for item in value):
            result.extend((where(key, index), f"{key}: {_flatten(item)}") for index, item in enumerate(value))
        elif isinstance(value, dict) and value:
            # A section (renamed_columns: {Sales: ..., Profit: ...}): each entry is one line, after the section's name,
            # so two renamed columns, or two datasources and their tables, are never read as one line.
            for entry, item in value.items():
                line = lines.get(("key", key, entry))
                result.append((f"line {line}" if line else f"'{key}' / '{entry}'", f"{key}: {entry}: {_flatten(item)}"))
        else:
            line = lines.get(("key", key))
            result.append((f"line {line}" if line else f"'{key}'", f"{key}: {_flatten(value)}"))
    return result


def _file_lines(path: Path) -> tuple[str, list[tuple[str, str]]]:
    """The file's text and its ``(where, text)`` lines; YAML and JSON item by item, other files line by line."""
    text = path.read_text(encoding="utf-8").lstrip("﻿")
    suffix = path.suffix.casefold()
    if suffix in {".yaml", ".yml", ".json"}:
        try:
            document, lines = _parse(text, suffix)
            return text, _structured_lines(document, lines)
        except (json.JSONDecodeError, yaml.YAMLError):
            pass  # Read it as plain text.
    # A line (or row) starting with # is a heading or a comment: never read for names, but still part of the notes.
    if suffix == ".csv":
        rows = csv.reader(io.StringIO(text))
        return text, [
            (f"row {index}", ", ".join(row))
            for index, row in enumerate(rows, start=1)
            if any(row) and not row[0].lstrip().startswith("#")
        ]
    return text, [
        (f"line {index}", line)
        for index, line in enumerate(text.splitlines(), start=1)
        if line.strip() and not line.lstrip().startswith("#")
    ]


def read_table_list(paths: Iterable[str | Path]) -> dict[str, Any]:
    """Every line of the table list files that names a Databricks schema or table, before any name is checked.

    Returns ``{"lines": [{file, where, names: [[kind, name]], rest}], "notes": [{file, text}], "unreadable": [...]}``;
    ``rest`` is the line without its Databricks names, where Tableau names are looked for later.
    """
    document: dict[str, Any] = {"lines": [], "notes": [], "unreadable": []}
    for path in (Path(item) for item in paths):
        if path.suffix.casefold() not in TABLE_LIST_SUFFIXES or not path.is_file():
            continue
        try:
            text, lines = _file_lines(path)
        except UnicodeDecodeError:
            document["unreadable"].append({"file": path.name, "where": "", "reason": "not a text file."})
            continue
        document["notes"].append({"file": path.name, "text": text[:NOTES_LIMIT]})
        for where, line in lines:
            names = databricks_names(line)
            if names:
                document["lines"].append(
                    {
                        "file": path.name,
                        "where": where,
                        "names": [list(name) for name in names],
                        "rest": _without_names(line),
                        "text": line,
                    }
                )
    return document


def check_table_list(
    document: dict[str, Any],
    *,
    table_exists: Callable[[str], bool],
    schema_exists: Callable[[str], bool],
    excluded_schemas: Iterable[str] = (),
    column_exists: Callable[[str, str], bool] | None = None,
) -> dict[str, Any]:
    """Keep the Databricks names that exist and the Job may read; list the others as ignored.

    ``excluded_schemas`` are the workflow's own schemas (candidate Metric Views, staging copies of Tableau extracts),
    which are never searched: the extract copies would match every column and be wrong. A column's table must exist
    and, when ``column_exists`` can check, hold the column; its table is then searched like a listed table.
    """
    excluded = {name.casefold() for name in excluded_schemas}
    found: dict[tuple[str, str], bool] = {}
    schemas: list[str] = []
    tables: list[str] = []
    ignored: list[dict[str, Any]] = []
    lines = []
    for line in document["lines"]:
        kept = []
        # A two-part name that is not a schema, before a name the line keeps, is the line's Tableau side
        # ("sales.OrderLine: main.gold.fact_sales", "Orders.Order Date: main.sales.orders.order_dt").
        missing_schemas: list[tuple[int, dict[str, Any]]] = []
        first_kept: int | None = None
        for position, (kind, name) in enumerate(line["names"]):
            table = split_column(name)[0] if kind == "column" else name
            schema = name if kind == "schema" else table.rsplit(".", 1)[0]
            if schema.casefold() in excluded:
                ignored.append({**_place(line), "name": name, "reason": "is the workflow's own schema, never searched."})
                continue
            lookup = ("table", table) if kind == "column" else (kind, name)
            if lookup not in found:
                found[lookup] = bool(table_exists(lookup[1]) if lookup[0] == "table" else schema_exists(lookup[1]))
            if not found[lookup]:
                reason = (
                    f"is a column of {table}, which is not a table in Unity Catalog, or the Job cannot read it."
                    if kind == "column"
                    else f"is not a {kind} in Unity Catalog, or the Job cannot read it."
                )
                problem = {**_place(line), "name": name, "reason": reason}
                if kind == "schema":
                    missing_schemas.append((position, problem))
                else:
                    ignored.append(problem)
                continue
            if kind == "column" and column_exists is not None and not column_exists(*split_column(name)):
                ignored.append({**_place(line), "name": name, "reason": f"is not a column of {table}."})
                continue
            kept.append([kind, name])
            first_kept = position if first_kept is None else first_kept
            (schemas if kind == "schema" else tables).append(table)
        tableau_side = [problem for position, problem in missing_schemas if first_kept is not None and position < first_kept]
        ignored.extend(problem for position, problem in missing_schemas if first_kept is None or position > first_kept)
        if tableau_side and line.get("text"):
            kept_names = {name for _, name in kept}
            rest = _DATABRICKS_NAME.sub(
                lambda found: " " if any(name in kept_names for _, name in databricks_names(found.group(0))) else found.group(0),
                line["text"],
            )
            line = {**line, "rest": rest}
        if kept:
            lines.append({**line, "names": kept})
    return {
        **document,
        "lines": lines,
        "schemas": list(dict.fromkeys(schemas)),
        "tables": list(dict.fromkeys(tables)),
        "ignored": ignored,
    }


def _place(line: dict[str, Any]) -> dict[str, Any]:
    return {"file": line["file"], "where": line["where"]}


def _words(text: str) -> str:
    """Text compared word by word: lower case, every run of other characters one space, padded."""
    return f" {' '.join(re.findall(r'[a-z0-9]+', text.casefold()))} "


def tableau_names(datasources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Names a table list line may use for each datasource: its name, its file's name, and its tables' names.

    Each datasource is ``{datasource_id, datasource_name, file_name, tables: [name, ...]}``; each name is
    ``{words, datasource_id, table}`` with ``table`` None for the datasource itself.
    """
    names = []
    for datasource in datasources:
        for label in {datasource.get("datasource_name"), Path(str(datasource.get("file_name") or "")).stem}:
            if label and _words(label).strip():
                names.append({"words": _words(label), "datasource_id": datasource["datasource_id"], "table": None})
        for table in datasource.get("tables") or []:
            if _words(table).strip():
                names.append({"words": _words(table), "datasource_id": datasource["datasource_id"], "table": table})
    return names


def pair_table_list(checked: dict[str, Any], names: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What each line says a datasource or Tableau table reads.

    A line naming a datasource pairs it with the line's tables (or schemas, to search); naming a datasource and one
    of its tables pairs that table; naming only a table name pairs it in every datasource that has a table by that
    name. Returns ``[{file, where, datasource_id, table (None: the whole datasource), tables, schemas}]``.
    """
    pairs = []
    for line in checked["lines"]:
        matched = _named(line["rest"], names)
        if not matched:
            continue
        tables = [name for kind, name in line["names"] if kind == "table"]
        schemas = [name for kind, name in line["names"] if kind == "schema"]
        if not tables and not schemas:
            continue  # Only columns: pair_columns reads the line.
        datasource_ids = {name["datasource_id"] for name in matched if name["table"] is None}
        table_names = {(name["datasource_id"], name["table"]) for name in matched if name["table"] is not None}
        if datasource_ids:
            scoped = {(source, table) for source, table in table_names if source in datasource_ids}
            targets = scoped or {(source, None) for source in datasource_ids}
        else:
            targets = table_names
        for datasource_id, table in sorted(targets, key=lambda item: (item[0], item[1] or "")):
            pairs.append(
                {**_place(line), "datasource_id": datasource_id, "table": table, "tables": tables, "schemas": schemas}
            )
    return pairs


def pair_columns(checked: dict[str, Any], datasources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The renamed columns the table list gives: each Databricks column a line names, with the source column it names
    (the remote field name: the original column name coming from the underlying database or data source; for custom
    SQL, the column of the table the SQL reads, never the name after ``AS``).

    ``datasources`` are ``table_matching.datasource_columns`` results. The Tableau column is the longest column name on
    the line that a datasource has; a datasource or Tableau table also named on the line narrows the pair to it, and
    otherwise the pair holds for every datasource with that column. Returns ``[{file, where, datasource_id, table
    (the Tableau table, or None for any), column, target_table, target_column}]``.
    """
    names = tableau_names([{**item, "tables": []} for item in datasources])
    # A table by any of its names (a custom SQL's table also by schema.table and its bare name, OrderLine), each
    # standing for the table itself, so "OrderLine / NetAmountUSD" narrows the pair to that table.
    names.extend(
        {"words": _words(name), "datasource_id": item["datasource_id"], "table": table["name"]}
        for item in datasources
        for table in item["tables"].values()
        for name in dict.fromkeys(table.get("names") or [table["name"]])
        if _words(name).strip()
    )
    columns = [
        {"words": _words(column), "datasource_id": item["datasource_id"], "table": table["name"], "column": column}
        for item in datasources
        for table in item["tables"].values()
        for column in dict.fromkeys(table["columns"])
        if _words(column).strip()
    ]
    pairs = []
    # Pairs a line narrows to a datasource or one of its tables, with the Tableau table their column is in.
    narrowed: list[tuple[dict[str, Any], str]] = []
    for line in checked["lines"]:
        targets = [split_column(name) for kind, name in line["names"] if kind == "column"]
        if len(targets) != 1:
            continue  # One Databricks column per line: two on one line pair nothing.
        target_table, target_column = targets[0]
        named_columns = _longest(line["rest"], columns)
        if not named_columns:
            continue
        # The column's own words name no datasource or table: "Usage Day" does not also name a table "usage".
        words = re.findall(r"[a-z0-9]+", line["rest"].casefold())
        column_spans = [
            (start, start + len(wanted))
            for wanted in {tuple(item["words"].split()) for item in named_columns}
            for start in range(len(words) - len(wanted) + 1)
            if tuple(words[start : start + len(wanted)]) == wanted
        ]
        scope = [
            name for name in _named(line["rest"], names, inside=column_spans)
            if name["words"] not in {item["words"] for item in named_columns}
        ]
        datasource_scope = {name["datasource_id"] for name in scope if name["table"] is None}
        table_scope = {(name["datasource_id"], name["table"]) for name in scope if name["table"] is not None}
        for item in named_columns:
            if datasource_scope and item["datasource_id"] not in datasource_scope:
                continue
            if table_scope and (item["datasource_id"], item["table"]) not in table_scope:
                continue
            pair = {
                **_place(line),
                "datasource_id": item["datasource_id"],
                "table": item["table"] if table_scope else None,
                "column": item["column"],
                "target_table": target_table,
                "target_column": target_column,
            }
            pairs.append(pair)
            if datasource_scope or table_scope:
                narrowed.append((pair, item["table"]))
    unique = {(pair["datasource_id"], pair["table"], pair["column"].casefold()): pair for pair in pairs}
    return list(unique.values()) + _same_table_pairs(narrowed, pairs, columns, datasources)


def _same_table_pairs(
    narrowed: list[tuple[dict[str, Any], str]],
    pairs: list[dict[str, Any]],
    columns: list[dict[str, Any]],
    datasources: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """A source column is one physical column: a pair a line narrows to one datasource also holds for every other
    datasource with that column in the same physical table (``table_matching.table_identity``), unless a line pairs
    that column for that datasource itself."""
    identity = {
        (item["datasource_id"], table["name"]): table.get("identity")
        for item in datasources
        for table in item["tables"].values()
    }
    paired = {(pair["datasource_id"], pair["column"].casefold()) for pair in pairs}
    shared: dict[tuple[str, str], dict[str, Any]] = {}
    for pair, table in narrowed:
        source = identity.get((pair["datasource_id"], table))
        if not source:
            continue
        for column in columns:
            key = (column["datasource_id"], column["column"].casefold())
            if (
                column["datasource_id"] == pair["datasource_id"]
                or key in paired
                or identity.get((column["datasource_id"], column["table"])) != source
                or column["words"] != _words(pair["column"])
            ):
                continue
            shared.setdefault(
                key,
                {
                    **pair,
                    "datasource_id": column["datasource_id"],
                    "table": column["table"] if pair["table"] else None,
                    "column": column["column"],
                },
            )
    return list(shared.values())


def _longest(text: str, columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The columns of the longest column name in ``text`` (``Order Date`` rather than ``Date``)."""
    words = re.findall(r"[a-z0-9]+", text.casefold())
    best = 0
    found: list[dict[str, Any]] = []
    for column in columns:
        wanted = column["words"].split()
        if len(wanted) < best:
            continue
        if any(words[start : start + len(wanted)] == wanted for start in range(len(words) - len(wanted) + 1)):
            if len(wanted) > best:
                best, found = len(wanted), []
            found.append(column)
    return found


def _named(
    text: str, names: list[dict[str, Any]], *, inside: list[tuple[int, int]] | None = None
) -> list[dict[str, Any]]:
    """The Tableau names a line uses. A name inside a longer one on the line does not count on its own ("Returns" in
    "Returns Tracker"), nor one inside the word spans ``inside`` (a column the line names), and a datasource named
    like a table counts as the table (a line "Returns: ..." means the Returns tables, also when a file is called
    Returns.tdsx)."""
    words = re.findall(r"[a-z0-9]+", text.casefold())
    spans = []
    for name in names:
        wanted = name["words"].split()
        spans.extend(
            (start, start + len(wanted), name)
            for start in range(len(words) - len(wanted) + 1)
            if words[start : start + len(wanted)] == wanted
            and not any(low <= start and start + len(wanted) <= high for low, high in inside or [])
        )
    kept = [
        span
        for span in spans
        if not any(other[0] <= span[0] and span[1] <= other[1] and other[1] - other[0] > span[1] - span[0] for other in spans)
    ]
    table_spans = {(start, end) for start, end, name in kept if name["table"] is not None}
    return [name for start, end, name in kept if name["table"] is not None or (start, end) not in table_spans]


def table_list_notes(document: dict[str, Any]) -> str:
    """The table list files' text, for Genie Code as the user's notes ("use only current rows")."""
    return "\n\n".join(f"# {note['file']}\n{note['text'].strip()}" for note in document.get("notes") or [] if note["text"].strip())
