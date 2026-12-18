"""Read a Tableau → Databricks table mapping written in any reasonable shape.

The workflow only needs, for each Tableau table, the Databricks tables that replace it.
Users can write that as YAML, JSON, or CSV, with flexible key or column names, in one or
several files. Everything is normalized to one internal document:

    {"version": "1.0", "table_mappings": [{"source": {...}, "target": {...}}], "relationships": [...]}

Accepted shapes include:

* rows under any list whose items name a source and a target table: ``table_mappings``, ``mappings``,
  ``tables``, the dashboard workflow's ``dataset_mappings``, or a list under another name
* a list of flat rows: ``[{source_table: Orders, target_table: main.sales.orders}]``
* a simple map: ``{Orders: main.sales.orders}``
* a CSV with columns such as ``source_table,target_table`` (header names are flexible), with one row
  per table or one row per column

A row's ``columns`` may be a map (``{Order ID: order_id}``) or a list of column rows
(``[{source_column: Order ID, target_column: order_id}]``); a column given as an expression becomes a
unit conversion. Rows for the same pair of tables are merged. A row's ``relationship`` is passed on as it is.

A file or row that cannot be used is left out and listed with its file, place, and reason; reading
fails only when no usable row is left. Metadata such as ``domain: superstore`` is never read as a table
pair: a target counts only when it is a full Databricks name and, when the caller can check, a table that
exists.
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

MAPPING_SUFFIXES = {".yaml", ".yml", ".json", ".csv"}

# Accepted names for each field in flat rows and CSV headers (compared after normalizing).
SOURCE_TABLE_KEYS = ("source_table", "tableau_table", "source", "from", "from_table", "tableau", "table")
TARGET_TABLE_KEYS = ("target_table", "databricks_table", "target", "to", "to_table", "databricks", "uc_table")
SOURCE_FIELD_KEYS = {
    "datasource": ("datasource", "source_datasource", "tableau_datasource", "data_source"),
    "grain": ("source_grain",),
    "business_domain": ("business_domain", "domain"),
    "display_name": ("display_name",),
}
TARGET_FIELD_KEYS = {
    "grain": ("target_grain", "grain"),
    "business_keys": ("business_keys", "keys", "target_keys", "primary_keys"),
    "event_date": ("event_date", "date_column"),
    "temporal_model": ("temporal_model", "temporal_mode"),
}
# A flat row may also name one column pair (one CSV row per column) or a column computed by an expression.
ROW_COLUMN_SOURCE_KEYS = ("source_field", "source_column", "tableau_field", "tableau_column", "legacy_field")
ROW_COLUMN_TARGET_KEYS = ("target_field", "target_column", "databricks_field", "databricks_column")
# The same inside a row's list of columns, where source and target mean columns.
COLUMN_SOURCE_KEYS = (*ROW_COLUMN_SOURCE_KEYS, "source", "from", "tableau", "field", "column")
COLUMN_TARGET_KEYS = (*ROW_COLUMN_TARGET_KEYS, "target", "to", "databricks")
COLUMN_EXPRESSION_KEYS = ("target_expression", "expression")
COLUMN_NOTE_KEYS = ("conversion", "notes")
# Other names for fields a source or target block holds.
BLOCK_ALIASES = {
    "keys": "business_keys",
    "primary_keys": "business_keys",
    "target_keys": "business_keys",
    "temporal_mode": "temporal_model",
    "date_column": "event_date",
}
SUPPORTED_VERSIONS = {"1", "1.0"}
NOT_A_TABLE = "is not a full Databricks table name (catalog.schema.table)"
NOT_FOUND = "was not found in Unity Catalog, or the Job cannot read it"

_NAME_PART = r"(?:`[^`]+`|[\w-]*[A-Za-z_][\w-]*)"
_DATABRICKS_TABLE = re.compile(rf"({_NAME_PART})\.({_NAME_PART})\.({_NAME_PART})")
_PLAIN_COLUMN = re.compile(r"`?([A-Za-z_]\w*)`?")
# A column name, possibly with spaces or backticks; anything else (operators, quotes, brackets) is an expression.
_COLUMN_NAME = re.compile(r"`[^`]+`|[\w ]+")


class TableMappingError(ValueError):
    """The mapping could not be read; the message says what to fix."""


def _key(name: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().casefold()).strip("_")


def _first(row: dict[str, Any], names: tuple[str, ...]) -> Any:
    for name in names:
        value = row.get(name)
        if value not in (None, ""):
            return value
    return None


def _text(value: Any) -> str | None:
    text = str(value).strip() if value not in (None, "") else ""
    return text or None


def _keys_list(value: Any) -> list[str] | None:
    if value in (None, ""):
        return None
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in re.split(r"[;|,]", str(value)) if item.strip()]


def _table_name(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("table") or value.get("name")
    return _text(value)


def databricks_table_name(value: Any) -> str | None:
    """``value`` as a full Databricks table name, ``catalog.schema.table``, or None when it is not one.

    Backticks are dropped from plain parts. Look-alikes such as ``1.0.0``, ``orders.csv``, or a word are not names.
    """
    found = _DATABRICKS_TABLE.fullmatch(value.strip()) if isinstance(value, str) else None
    if not found:
        return None
    parts = []
    for part in found.groups():
        bare = part[1:-1] if part.startswith("`") else part
        parts.append(bare if re.fullmatch(r"\w+", bare) else f"`{bare}`")
    return ".".join(parts)


def problem_text(problem: dict[str, Any]) -> str:
    """One skipped row or file as a sentence: ``superstore.yaml, line 9: ...``."""
    place = ", ".join(part for part in (problem.get("file"), problem.get("where")) if part)
    return f"{place}: {problem['reason']}" if place else str(problem["reason"])


def _block(value: Any) -> dict[str, Any]:
    """A source or target block, with fields this workflow reads under their usual names."""
    block = dict(value) if isinstance(value, dict) else {"table": value}
    for alias, name in BLOCK_ALIASES.items():
        if alias in block:
            aliased = block.pop(alias)
            block.setdefault(name, aliased)
    if "business_keys" in block:
        keys = _keys_list(block["business_keys"])
        if keys:
            block["business_keys"] = keys
        else:
            block.pop("business_keys")
    block["table"] = _table_name(block.get("table"))
    return block


def _add_column(
    pairs: dict[str, str],
    conversions: list[dict[str, Any]],
    source: Any,
    target: Any,
    expression: Any,
    notes: dict[str, Any],
) -> None:
    """One Tableau column read from a Databricks column, or computed by an expression (a unit conversion)."""
    source, target, expression = _text(source), _text(target), _text(expression)
    if not source:
        return
    if target is not None and not _COLUMN_NAME.fullmatch(target):
        # A target column written as an expression ("net_amount_cents / 100.0") is a conversion.
        target, expression = None, expression or target
    if target is None and expression and (plain := _PLAIN_COLUMN.fullmatch(expression)):
        target = plain.group(1)
    if target is not None:
        pairs.setdefault(source, target)
    elif expression and all(item.get("source_field") != source for item in conversions):
        conversions.append({"source_field": source, "target_expression": expression, **notes})


def _columns(value: Any) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """A row's column pairs and unit conversions, from a map or from a list of column rows."""
    pairs: dict[str, str] = {}
    conversions: list[dict[str, Any]] = []
    if isinstance(value, dict):
        for source, target in value.items():
            if isinstance(target, (str, int, float)):
                _add_column(pairs, conversions, source, target, None, {})
    elif isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                continue
            flat = {_key(name): column for name, column in item.items()}
            notes = {name: str(note).strip() for name in COLUMN_NOTE_KEYS if _text(note := flat.get(name))}
            _add_column(
                pairs,
                conversions,
                _first(flat, COLUMN_SOURCE_KEYS),
                _first(flat, COLUMN_TARGET_KEYS),
                _first(flat, COLUMN_EXPRESSION_KEYS),
                notes,
            )
    return pairs, conversions


def _entry_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """One mapping entry from either the full shape or a flat row; raises when the row has no usable table pair."""
    pairs: dict[str, str] = {}
    conversions: list[dict[str, Any]] = []
    if isinstance(row.get("source"), dict) or isinstance(row.get("target"), dict):
        source = _block(row.get("source"))
        target = _block(row.get("target"))
        extra = {key: value for key, value in row.items() if key not in {"source", "target"}}
        pairs, conversions = _columns(extra.pop("columns", None))
        for conversion in extra.pop("unit_conversions", None) or []:
            if (
                isinstance(conversion, dict)
                and conversion.get("source_field")
                and all(item.get("source_field") != conversion["source_field"] for item in conversions)
            ):
                conversions.append(conversion)
    else:
        flat = {_key(name): value for name, value in row.items()}
        source = {"table": _table_name(_first(flat, SOURCE_TABLE_KEYS))}
        target = {"table": _table_name(_first(flat, TARGET_TABLE_KEYS))}
        for field, names in SOURCE_FIELD_KEYS.items():
            if (value := _first(flat, names)) is not None:
                source[field] = str(value).strip()
        for field, names in TARGET_FIELD_KEYS.items():
            if (value := _first(flat, names)) is not None:
                target[field] = _keys_list(value) if field == "business_keys" else str(value).strip()
        notes = {name: str(note).strip() for name in COLUMN_NOTE_KEYS if _text(note := flat.get(name))}
        _add_column(
            pairs,
            conversions,
            _first(flat, ROW_COLUMN_SOURCE_KEYS),
            _first(flat, ROW_COLUMN_TARGET_KEYS),
            _first(flat, COLUMN_EXPRESSION_KEYS),
            notes,
        )
        extra = {}
    if not source["table"] or not target["table"]:
        missing = "Tableau (source) table" if not source["table"] else "Databricks (target) table"
        raise TableMappingError(f"missing the {missing}. Each row needs both a source and a target table.")
    name = databricks_table_name(target["table"])
    if not name:
        raise TableMappingError(f"'{target['table']}' {NOT_A_TABLE}.")
    target["table"] = name
    entry: dict[str, Any] = {"source": source, "target": target}
    if pairs:
        entry["columns"] = pairs
    if conversions:
        entry["unit_conversions"] = conversions
    entry.update(extra)
    return entry


def _merge_entry(entry: dict[str, Any], other: dict[str, Any]) -> None:
    """Fold a second row for the same tables into ``entry``: columns and fields it does not have yet."""
    for side in ("source", "target"):
        for field, value in other[side].items():
            entry[side].setdefault(field, value)
    columns = entry.setdefault("columns", {})
    for source, target in (other.get("columns") or {}).items():
        columns.setdefault(source, target)
    if not columns:
        entry.pop("columns")
    conversions = entry.setdefault("unit_conversions", [])
    for conversion in other.get("unit_conversions") or []:
        if all(item.get("source_field") != conversion.get("source_field") for item in conversions):
            conversions.append(conversion)
    if not conversions:
        entry.pop("unit_conversions")
    for field, value in other.items():
        if field not in {"source", "target", "columns", "unit_conversions"}:
            entry.setdefault(field, value)


def _relationship(item: Any) -> dict[str, Any]:
    """A top-level join between two Databricks tables, checked so the build can profile it."""
    if not isinstance(item, dict):
        raise TableMappingError("a relationship needs a left and a right table.")
    sides = {}
    for side in ("left", "right"):
        block = item.get(side)
        table = databricks_table_name(block.get("table")) if isinstance(block, dict) else None
        if not table:
            raise TableMappingError(f"the relationship's {side} side needs a full Databricks table name.")
        columns = _keys_list(block.get("columns"))
        if not columns:
            raise TableMappingError(f"the relationship's {side} side needs the columns it joins on.")
        sides[side] = {**block, "table": table, "columns": columns}
    if len(sides["left"]["columns"]) != len(sides["right"]["columns"]):
        raise TableMappingError("the relationship joins a different number of columns on each side.")
    name = _text(item.get("name")) or (
        f"{sides['left']['table'].split('.')[-1]}_to_{sides['right']['table'].split('.')[-1]}"
    )
    return {**item, "name": name, **sides, "cardinality": _text(item.get("cardinality")) or "many_to_one"}


def _parse(text: str, suffix: str) -> tuple[Any, dict[Any, Any]]:
    """The parsed YAML or JSON document and, for YAML, the line of each list item and top-level key."""
    if suffix == ".json":
        return json.loads(text), {}
    loader = yaml.SafeLoader(text)
    try:
        node = loader.get_single_node()
        document = loader.construct_document(node) if node is not None else None
    finally:
        loader.dispose()
    lines: dict[Any, Any] = {}
    if isinstance(node, yaml.SequenceNode):
        lines[None] = [item.start_mark.line + 1 for item in node.value]
    elif isinstance(node, yaml.MappingNode):
        for key_node, value_node in node.value:
            key = getattr(key_node, "value", None)
            lines[("key", key)] = key_node.start_mark.line + 1
            if isinstance(value_node, yaml.SequenceNode):
                lines[key] = [item.start_mark.line + 1 for item in value_node.value]
            elif isinstance(value_node, yaml.MappingNode):
                for entry_node, _ in value_node.value:
                    lines[("key", key, getattr(entry_node, "value", None))] = entry_node.start_mark.line + 1
    return document, lines


def _where(lines: dict[Any, Any], list_name: str | None, index: int) -> str:
    item_lines = lines.get(list_name)
    if item_lines and index < len(item_lines):
        return f"line {item_lines[index]}"
    return f"{list_name} entry {index + 1}" if list_name else f"entry {index + 1}"


def _looks_like_row(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    if "source" in item and "target" in item:
        return True
    names = {_key(name) for name in item}
    return bool(names & set(SOURCE_TABLE_KEYS)) and bool(names & set(TARGET_TABLE_KEYS))


def _document_rows(document: Any, lines: dict[Any, Any]) -> tuple[list[tuple[Any, str]], list[tuple[Any, str]]]:
    """Rows and top-level relationships of a parsed document, each with where it is in the file."""
    if isinstance(document, list):
        return [(row, _where(lines, None, index)) for index, row in enumerate(document) if isinstance(row, dict)], []
    if not isinstance(document, dict):
        return [], []
    relationship_items = document.get("relationships") if isinstance(document.get("relationships"), list) else []
    relationships = [(item, _where(lines, "relationships", index)) for index, item in enumerate(relationship_items)]
    row_lists = [
        (name, items)
        for name, items in document.items()
        if name != "relationships" and isinstance(items, list) and any(_looks_like_row(item) for item in items)
    ]
    if row_lists:
        rows = [
            (row, _where(lines, name, index))
            for name, items in row_lists
            for index, row in enumerate(items)
            if isinstance(row, dict)
        ]
        return rows, relationships
    # A simple map, {Orders: main.sales.orders}: every scalar value, or block with a table, is a candidate pair.
    rows = []
    for name, value in document.items():
        if name in {"version", "relationships"} or isinstance(value, list):
            continue
        if isinstance(value, dict) and not _table_name(value):
            continue
        line = lines.get(("key", name))
        rows.append(
            (
                {"source": {"table": name}, "target": value if isinstance(value, dict) else {"table": value}},
                f"line {line}" if line else f"'{name}'",
            )
        )
    return rows, relationships


def _file_rows(path: Path) -> tuple[list[tuple[Any, str]], list[tuple[Any, str]]]:
    """Rows and relationships of one mapping file; raises when the file cannot be read at all."""
    suffix = path.suffix.casefold()
    if suffix not in MAPPING_SUFFIXES:
        raise TableMappingError("use a .yaml, .yml, .json, or .csv file.")
    try:
        text = path.read_text(encoding="utf-8").lstrip("﻿")
    except UnicodeDecodeError as error:
        raise TableMappingError("not a text file.") from error
    if suffix == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        rows = [
            ({name: value for name, value in row.items() if name}, f"row {index}")
            for index, row in enumerate(reader, start=2)
            if any(str(value or "").strip() for value in row.values())
        ]
        return rows, []
    try:
        document, lines = _parse(text, suffix)
    except (json.JSONDecodeError, yaml.YAMLError) as error:
        raise TableMappingError(f"not valid {suffix.lstrip('.').upper()} ({error}).") from error
    if isinstance(document, dict) and (version := document.get("version")) is not None:
        if str(version).strip() not in SUPPORTED_VERSIONS:
            raise TableMappingError(f"unsupported mapping version '{version}'; this workflow reads version 1.")
    return _document_rows(document, lines)


def read_table_mappings(
    paths: str | Path | Iterable[str | Path],
    *,
    table_exists: Callable[[str], bool] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The usable rows of one or more mapping files, merged, and what was left out.

    Returns the internal mapping document and the skipped files and rows, each ``{file, where, reason}``.
    ``table_exists``, when given, is asked once per Databricks table; a row whose table it does not find is left out.
    """
    path_list = [Path(paths)] if isinstance(paths, (str, Path)) else [Path(path) for path in paths]
    mapping: dict[str, Any] = {"version": "1.0", "table_mappings": [], "relationships": []}
    skipped: list[dict[str, Any]] = []
    by_tables: dict[tuple[str, str, str], dict[str, Any]] = {}
    found: dict[str, bool] = {}
    for path in path_list:
        if not path.is_file():
            skipped.append({"file": path.name, "where": "", "reason": "the file does not exist."})
            continue
        try:
            rows, relationships = _file_rows(path)
        except TableMappingError as error:
            skipped.append({"file": path.name, "where": "", "reason": str(error)})
            continue
        for row, where in rows:
            try:
                entry = _entry_from_row(row)
            except TableMappingError as error:
                skipped.append({"file": path.name, "where": where, "reason": str(error)})
                continue
            table = entry["target"]["table"]
            if table_exists is not None:
                if table not in found:
                    found[table] = bool(table_exists(table))
                if not found[table]:
                    skipped.append({"file": path.name, "where": where, "reason": f"{table} {NOT_FOUND}."})
                    continue
            key = (_key(entry["source"]["table"]), _key(entry["source"].get("datasource") or ""), table.casefold())
            if key in by_tables:
                _merge_entry(by_tables[key], entry)
            else:
                by_tables[key] = entry
                mapping["table_mappings"].append(entry)
        for item, where in relationships:
            try:
                mapping["relationships"].append(_relationship(item))
            except TableMappingError as error:
                skipped.append({"file": path.name, "where": where, "reason": str(error)})
    return mapping, skipped


def no_usable_mapping_message(skipped: list[dict[str, Any]], limit: int = 5) -> str:
    message = (
        "No table mappings found. List the Databricks schemas or tables to use (a line 'main.sales'), or give each "
        "Tableau table its Databricks table, e.g. 'source_table,target_table' in CSV or 'Orders: main.sales.orders' in YAML."
    )
    if skipped:
        listed = " | ".join(problem_text(problem) for problem in skipped[:limit])
        more = f" (and {len(skipped) - limit} more)" if len(skipped) > limit else ""
        message += f" Left out: {listed}{more}"
    return message


def load_table_mapping(
    paths: str | Path | Iterable[str | Path],
    *,
    table_exists: Callable[[str], bool] | None = None,
    allow_empty: bool = False,
) -> dict[str, Any]:
    """Load and merge one or more mapping files into the internal mapping document.

    Rows that cannot be used are left out; it raises when no usable row is left, unless ``allow_empty``: the run's
    normalized mapping after table matching, which is empty when no datasource's tables were found (Propose then
    groups the datasources and step 2 asks for their tables).
    """
    mapping, skipped = read_table_mappings(paths, table_exists=table_exists)
    if not mapping["table_mappings"] and not allow_empty:
        raise TableMappingError(no_usable_mapping_message(skipped))
    return mapping


NORMALIZED_MAPPING_FILE = "table-mapping.normalized.yaml"
MAPPING_CHECK_FILE = "table-mapping-check.json"
TABLE_LIST_FILE = "table-matching/table-list.json"


def check_table_mappings(
    mapping_files: list[str],
    *,
    mappings_path: str,
    internal_root: str | Path,
    table_exists: Callable[[str], bool] | None = None,
    schema_exists: Callable[[str], bool] | None = None,
    excluded_schemas: Iterable[str] = (),
    column_exists: Callable[[str, str], bool] | None = None,
) -> dict[str, Any]:
    """Read the table list and any detailed mappings once, when a run starts: save what is usable and what was left out.

    Every file is read as a table list (the Databricks schemas and tables it names, checked in Unity Catalog), and
    YAML, JSON, and CSV files also as a detailed mapping. A file with no usable mapping row is a table list, so its
    rows are not reported as broken. Writes ``table-mapping.normalized.yaml`` (the detailed rows; table matching adds
    the rest), ``table-matching/table-list.json``, and ``table-mapping-check.json``. Raises when nothing names a
    usable Databricks table or schema, so such a run stops within a minute.
    """
    from .table_list import check_table_list, read_table_list  # table_list reads YAML with this module's parser

    if not mapping_files:
        raise TableMappingError(
            f"No table list found at {mappings_path}. Add a file that lists the Databricks schemas or tables to use, "
            "for example a line 'main.sales'."
        )
    found: dict[str, bool] = {}

    def cached_exists(name: str) -> bool:
        if name not in found:
            found[name] = bool(table_exists(name)) if table_exists is not None else True
        return found[name]

    structured = [path for path in mapping_files if Path(path).suffix.casefold() in MAPPING_SUFFIXES]
    mapping, skipped = read_table_mappings(structured, table_exists=cached_exists)
    table_list = check_table_list(
        read_table_list(mapping_files),
        table_exists=cached_exists,
        schema_exists=schema_exists or (lambda name: True),
        excluded_schemas=excluded_schemas,
        column_exists=column_exists,
    )
    rows_by_file = {
        Path(path).name: len(read_table_mappings([path], table_exists=cached_exists)[0]["table_mappings"])
        for path in structured
    }
    named_files = {line["file"] for line in table_list["lines"]}
    # Genie Code gets the table lists' own words as notes; a detailed mapping is passed on as the mapping itself.
    table_list["notes"] = [note for note in table_list.get("notes") or [] if not rows_by_file.get(note["file"])]
    skipped = [
        problem
        for problem in skipped
        if rows_by_file.get(problem["file"]) or problem["file"] not in named_files
    ] + [
        # A detailed mapping's rows already report its tables that cannot be used.
        {"file": item["file"], "where": item["where"], "reason": f"{item['name']} {item['reason']}"}
        for item in table_list["ignored"]
        if not rows_by_file.get(item["file"])
    ] + list(table_list.get("unreadable") or [])
    check = {
        "schema_version": "1.0",
        "files": [Path(path).name for path in mapping_files],
        "row_count": len(mapping["table_mappings"]),
        "relationship_count": len(mapping["relationships"]),
        "target_tables": sorted({entry["target"]["table"] for entry in mapping["table_mappings"]}),
        "listed_schemas": table_list["schemas"],
        "listed_tables": table_list["tables"],
        "skipped": skipped,
    }
    root = Path(internal_root)
    (root / "table-matching").mkdir(parents=True, exist_ok=True)
    (root / MAPPING_CHECK_FILE).write_text(json.dumps(check, indent=2) + "\n", encoding="utf-8")
    (root / TABLE_LIST_FILE).write_text(json.dumps(table_list, indent=2) + "\n", encoding="utf-8")
    if not mapping["table_mappings"] and not table_list["schemas"] and not table_list["tables"]:
        raise TableMappingError(no_usable_mapping_message(skipped))
    (root / NORMALIZED_MAPPING_FILE).write_text(yaml.safe_dump(mapping, sort_keys=False), encoding="utf-8")
    return check


def normalized_mapping_path(internal_root: str | Path, mapping_files: list[str]) -> Path:
    """The run's normalized mapping. Runs started before the first task wrote it read the mapping files now."""
    path = Path(internal_root) / NORMALIZED_MAPPING_FILE
    if not path.is_file():
        path.write_text(yaml.safe_dump(load_table_mapping(mapping_files), sort_keys=False), encoding="utf-8")
    return path


def skipped_mapping_rows(internal_root: str | Path) -> list[dict[str, Any]]:
    """What the run's first task left out of the table mapping, or nothing for runs started before it checked."""
    path = Path(internal_root) / MAPPING_CHECK_FILE
    if not path.is_file():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).get("skipped") or [])
