"""Find which Databricks tables hold each datasource's data.

The unit is the datasource, not the Tableau table: the Databricks tables may split one Tableau table (order lines,
customers, products) or keep it at another grain. Column names are evidence for finding tables; they are never
written as a column mapping. Genie Code decides columns, joins, and grain when it builds the Metric View, and the
number check compares the result with Tableau.

For each datasource:

1. Lines of the table list come first: tables a line pairs with the datasource or one of its tables are used.
2. Each listed table is scored by which of the datasource's columns it has, by name (case, spaces, ``_``, and
   camelCase do not matter; ``Order ID`` also finds ``sales_order_id``).
3. The smallest covering set: the table with the most columns not yet covered, then the next, while a table still
   adds a fair share of what is left. Identifier columns alone do not count, so a lookup table that merely shares an
   ``id`` is not added.
4. The outcome: ``given`` (the table list or a detailed mapping names its tables), ``found`` (no other table could
   replace one in the set about as well, and the set covers most columns or is clearly ahead of the next best),
   ``needs_choice`` (a copy, archive, or view covers the same columns, or no set is clearly ahead), or ``not_found``.

The rule is relative on purpose: migrated columns are often renamed, so even the right table may match only half of
the columns by name; the table list narrows the search to a few schemas, so a set clearly ahead is strong evidence.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from .semantic_groups import _relation_name

# Starting values, to tune on the first real migrations (plan section 4.4).
MIN_COLUMNS = 3  # a table must have this many of the datasource's columns to be a candidate at all
COLUMN_SHARE = 0.10  # later tables must add 3 columns, or this share of what is left, whichever is smaller
FOUND_COVERAGE = 0.80  # a set covering this share of the columns is found
AHEAD_RATIO = 2.0  # or a set with twice the columns of the next best set ...
AHEAD_COVERAGE = 0.30  # ... and at least this share of the columns
SAME_AS = 0.90  # another table with this share of a member's columns could replace it

# A column named only "id" or "key" says nothing about which table holds the data.
BARE_IDENTIFIERS = {("id",), ("key",)}
# One-word Databricks names too generic to stand for a longer Tableau name ("date" is not "Order Date"); they still
# match a Tableau column of exactly that name.
GENERIC_WORDS = {
    "date", "time", "timestamp", "name", "type", "code", "amount", "value", "category", "region", "status", "year",
    "month", "day", "quarter", "week", "number", "count", "total", "description", "label", "flag", "key", "id",
}
# Shared one-word generic columns ("date", "id") tie tables together only within one schema; across schemas the
# shared column must say more ("customer_id"). A shared "region" or "category" is often a real key, so it counts.
UNLINKING_WORDS = GENERIC_WORDS - {"region", "category"}
AUDIT_WORDS = {"created", "updated", "modified", "loaded", "ingested", "inserted", "etl", "batch", "rescued"}
# Words Databricks column names often add to the Tableau name: city -> city_name, returned -> returned_flag,
# discount -> discount_amount_cents. Dropped from Databricks names when comparing.
SUFFIX_WORDS = {
    "name", "code", "flag", "amount", "amt", "cents", "value", "val", "label", "text", "desc", "description",
    "number", "num", "nbr", "no", "count", "cnt", "qty", "pct", "percent", "rate", "ind", "indicator", "type", "cd", "nm",
}
VERSION_COLUMNS = (
    ("valid_from", "valid_to"),
    ("effective_from", "effective_to"),
    ("business_valid_from", "business_valid_to"),
    ("system_recorded_from", "system_recorded_to"),
    ("start_date", "end_date"),
)
CURRENT_FLAGS = ("is_current", "current_flag", "is_active")
# How many candidate tables step 2 shows for a datasource, most columns first.
CANDIDATES_SHOWN = 8
# Table types a schema search never proposes; a view named on its own table list line is still used.
SEARCH_SKIPS = {"METRIC_VIEW", "VIEW"}


def column_words(name: Any) -> tuple[str, ...]:
    """A column name as words: ``OrderDate``, ``Order Date``, and ``order_date`` are all ``(order, date)``."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name or ""))
    return tuple(re.findall(r"[a-z0-9]+", spaced.casefold()))


def _inside(small: tuple[str, ...], large: tuple[str, ...]) -> bool:
    """``small``'s words inside ``large``'s: a one-word name only as the last word (``region`` in ``sales region``,
    never ``sales`` in ``sales order id``), longer names anywhere (``order id`` in ``sales order id``); words may be
    joined differently (``sub category`` and ``subcategory``)."""
    if small == large:
        return True
    joined = "".join(small)
    for end in range(len(large), 0, -1):
        for start in range(end):
            piece = large[start:end]
            if len(small) == 1 and end != len(large):
                continue
            if piece == small or ("".join(piece) == joined and (len(piece) > 1 or len(small) > 1)):
                return True
    return False


def same_column(tableau: tuple[str, ...], databricks: tuple[str, ...]) -> bool:
    """Whether a Tableau and a Databricks column name name the same thing: the same words, or one's words inside the
    other's, also after dropping words Databricks names often add (``city`` and ``city_name``, ``returned`` and
    ``returned_flag``)."""
    if not tableau or not databricks:
        return False
    if tableau in BARE_IDENTIFIERS or databricks in BARE_IDENTIFIERS:
        # A column named only "id" is every table's own key: it matches only another bare "id", never "Order ID".
        return tableau == databricks
    core = tuple(word for word in databricks if word not in SUFFIX_WORDS) or databricks
    for other in dict.fromkeys((databricks, core)):
        if other == tableau:
            return True
        if len(other) == 1 and other[0] in GENERIC_WORDS and len(tableau) > 1:
            continue  # "date" does not stand for "Order Date"
        small, large = sorted((tableau, other), key=len)
        if _inside(small, large):
            return True
    return False


def _link_words(table: dict[str, Any], *, generic: bool = False) -> set[tuple[str, ...]]:
    """Column names that can tie a table to another, leaving out load bookkeeping: the specific ones, or with
    ``generic`` the one-word generic ones ("date"), which count only between tables of one schema."""
    words = set()
    for column in table.get("columns") or []:
        name = column_words(column["name"])
        if not name or set(name) & AUDIT_WORDS:
            continue
        if (len(name) == 1 and name[0] in UNLINKING_WORDS) == generic:
            words.add(name)
    return words


def _is_identifier(words: tuple[str, ...]) -> bool:
    return words in BARE_IDENTIFIERS


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _name_score(table_name: str, tableau_tables: list[str]) -> float:
    """How close a Databricks table's name is to one of the datasource's Tableau table names (0 to 1)."""
    words = {_stem(word) for word in column_words(table_name)}
    best = 0.0
    for tableau in tableau_tables:
        other = {_stem(word) for word in column_words(tableau)}
        if words and other:
            best = max(best, len(words & other) / len(words | other))
    return best


def table_metadata(table: dict[str, Any]) -> dict[str, Any]:
    """What table metadata alone says, at no cost: a declared key, and whether the table looks versioned."""
    names = {str(column["name"]).casefold(): column["name"] for column in table.get("columns") or []}
    info: dict[str, Any] = {}
    if table.get("primary_key"):
        info["key"] = list(table["primary_key"])
    for start, end in VERSION_COLUMNS:
        if start in names and end in names:
            info["versioned"] = {"from": names[start], "to": names[end], "current_rows": f"{names[end]} is null"}
            break
    else:
        flag = next((names[name] for name in CURRENT_FLAGS if name in names), None)
        if flag:
            info["versioned"] = {"flag": flag, "current_rows": f"{flag} is true"}
    return info


def table_identity(server: str | None, database: str | None, table: str | None) -> str | None:
    """The physical table a Tableau table reads: server, database, and schema.table, the same for a plain Tableau
    table ([dbo].[Orders] on database SalesDW) and a table custom SQL reads (SalesDW.dbo.Orders). None when neither
    the server nor the database is known, so two unknown Orders tables are never taken for one."""
    parts = [part.strip().strip("[]`\"") for part in str(table or "").split(".") if part.strip()]
    if not parts:
        return None
    database = parts[-3] if len(parts) >= 3 else (database or "")
    # A file's path is its author's local path; its name is what is the same for everyone.
    database = re.split(r"[\\/]", database)[-1]
    if not (server or database):
        return None
    return "|".join((server or "", database, ".".join(parts[-2:]))).casefold()


def _sql_tables(relation: dict[str, Any], server: str | None = None, database: str | None = None) -> list[dict[str, Any]]:
    """The tables a readable custom SQL relation reads, each with the columns the SQL reads from it (CUSTOM-SQL-PLAN
    section 5): under their names in that table, not under the SQL's output names, also through temp tables."""
    read = relation.get("custom_sql_read") or {}
    if relation.get("relation_type") != "text" or not read.get("readable"):
        return []
    via_temp = {table for temp in read.get("temp_tables") or [] for table in temp.get("tables") or []}
    columns = read.get("table_columns") or {}
    for column in read.get("columns") or []:
        for item in column.get("reads") or []:
            columns.setdefault(item["table"], [])
            if item["column"].casefold() not in {name.casefold() for name in columns[item["table"]]}:
                columns[item["table"]].append(item["column"])
    entries = []
    for table in read.get("tables") or []:
        if table.startswith("#"):
            continue  # A temp table the Initial SQL does not build: its columns are unknown.
        parts = table.split(".")
        entries.append(
            {
                "name": table,
                # A table list line may name it fully, as schema.table, or by its bare name.
                "names": list(dict.fromkeys([table, ".".join(parts[-2:]), parts[-1]])),
                "columns": list(columns.get(table) or []),
                "schemas": parts[:-1],
                "identity": table_identity(server, database, table),
                "custom_sql": {
                    "relation": relation.get("name"),
                    "dialect": read.get("dialect"),
                    "case": read.get("case"),
                    "through_temp_table": table in via_temp,
                    "server": server,
                },
            }
        )
    return entries


def datasource_columns(datasource_ir: dict[str, Any]) -> dict[str, Any]:
    """The Tableau side of one datasource: its tables, their columns, and any schema or database they record.

    A readable custom SQL relation stands for the tables its SQL reads (``_sql_tables``); its output names are aliases,
    so its fields are not added. Unreadable custom SQL is kept as one table with its output columns, as before.
    """
    tables: dict[str, dict[str, Any]] = {}
    read_through_sql: set[str] = set()
    connections = {item.get("name"): item for item in datasource_ir.get("connections") or [] if item.get("name")}
    servers = {name: (item.get("attributes") or {}).get("server") for name, item in connections.items()}
    databases = {name: (item.get("attributes") or {}).get("dbname") for name, item in connections.items()}
    relations = datasource_ir.get("relations") or []
    # Tableau's extract keeps a copy of the datasource's columns under their field names (relation Extract, read
    # from no connection or the extract's). For custom SQL those are the SQL's output names, so they are left out.
    reads_sql = any(_sql_tables(relation) for relation in relations)
    extract_copies: set[str] = set()
    for relation in relations:
        sql_tables = _sql_tables(relation, servers.get(relation.get("connection")), databases.get(relation.get("connection")))
        if sql_tables:
            read_through_sql.add(_relation_name(relation.get("name")))
            for item in sql_tables:
                entry = tables.setdefault(
                    _relation_name(item["name"]), {**item, "columns": [], "names": list(item["names"])}
                )
                entry["columns"].extend(item["columns"])
            continue
        key = _relation_name(relation.get("name") or relation.get("table"))
        if not key:
            continue
        connection_class = str((connections.get(relation.get("connection")) or {}).get("class") or "").casefold()
        if reads_sql and relation.get("relation_type") == "table" and (
            not relation.get("connection") or connection_class in {"hyper", "dataengine"}
        ):
            extract_copies.add(key)
            continue
        entry = tables.setdefault(
            key,
            {
                "name": str(relation.get("name") or relation.get("table")),
                "columns": [],
                "schemas": [],
                "identity": table_identity(
                    servers.get(relation.get("connection")),
                    databases.get(relation.get("connection")),
                    relation.get("table") or relation.get("name"),
                ),
            },
        )
        entry["columns"].extend(str(column.get("name")) for column in relation.get("columns") or [] if column.get("name"))
        attributes = relation.get("attributes") or {}
        entry["schemas"].extend(str(attributes[name]) for name in ("schema", "database", "catalog") if attributes.get(name))
    for field in datasource_ir.get("fields") or []:
        if field.get("kind") != "physical" or not field.get("remote_name"):
            continue
        key = _relation_name(field.get("relation_name"))
        if key in read_through_sql or key in extract_copies:
            continue  # An output name of custom SQL: its table columns are already listed.
        entry = tables.get(key) or (next(iter(tables.values())) if len(tables) == 1 else None)
        if entry is not None:
            entry["columns"].append(str(field["remote_name"]))
    for entry in tables.values():
        entry["columns"] = list(dict.fromkeys(entry["columns"]))
        entry["schemas"] = list(dict.fromkeys(entry["schemas"]))
    return {
        "datasource_id": datasource_ir["datasource_id"],
        "datasource_name": datasource_ir.get("datasource_name"),
        "file_name": Path(str(datasource_ir.get("source_path") or "")).name,
        "tables": tables,
        # The name people gave a column in Tableau, by its column name, for step 2 to show beside it.
        "captions": {
            str(field["remote_name"]): str(field["caption"])
            for field in datasource_ir.get("fields") or []
            if field.get("kind") == "physical" and field.get("remote_name") and field.get("caption")
        },
    }


class _Datasource:
    """One datasource's columns as words, and which Tableau tables have each; ``column_pairs`` are the renamed
    columns the table list gives (``table_list.pair_columns``)."""

    def __init__(self, columns: dict[str, Any], column_pairs: list[dict[str, Any]] | None = None) -> None:
        self.id = columns["datasource_id"]
        self.name = columns.get("datasource_name")
        self.tables = columns["tables"]
        self.words: dict[tuple[str, ...], set[str]] = {}
        self.labels: dict[tuple[str, ...], str] = {}
        for key, table in self.tables.items():
            for column in table["columns"]:
                words = column_words(column)
                if words:
                    self.words.setdefault(words, set()).add(key)
                    self.labels.setdefault(words, column)
        self.names = [table["name"] for table in self.tables.values()] + ([str(self.name)] if self.name else [])
        self.schema_words = {
            words for table in self.tables.values() for schema in table["schemas"] if (words := column_words(schema))
        }
        # Databricks table -> {Tableau column words: the Databricks column the table list pairs it with}.
        self.paired: dict[str, dict[tuple[str, ...], str]] = {}
        for pair in column_pairs or []:
            if (words := column_words(pair["column"])) in self.words:
                self.paired.setdefault(_plain_name(pair["target_table"]).casefold(), {})[words] = pair["target_column"]

    def pairs_in(self, table: dict[str, Any]) -> dict[tuple[str, ...], str]:
        """The table list's renamed columns that ``table`` holds."""
        held = {str(column["name"]).casefold(): str(column["name"]) for column in table.get("columns") or []}
        paired = self.paired.get(_plain_name(table.get("table") or "").casefold(), {})
        return {words: held[column.casefold()] for words, column in paired.items() if column.casefold() in held}

    def coverage(self, table: dict[str, Any]) -> set[tuple[str, ...]]:
        databricks = [column_words(column["name"]) for column in table.get("columns") or []]
        by_name = {words for words in self.words if any(same_column(words, other) for other in databricks)}
        return by_name | set(self.pairs_in(table))


def _cover(
    datasource: _Datasource,
    columns: set[tuple[str, ...]],
    candidates: dict[str, dict[str, Any]],
    coverages: dict[str, set[tuple[str, ...]]],
    *,
    started: bool = False,
    excluded: set[str] = frozenset(),
) -> list[tuple[str, set[tuple[str, ...]]]]:
    """The smallest covering set for ``columns``: ``[(table, columns it adds)]``, greediest first."""
    chosen: list[tuple[str, set[tuple[str, ...]]]] = []
    covered: set[tuple[str, ...]] = set()
    tableau_names = datasource.names
    linked: set[str] = set()
    links: set[tuple[str, ...]] = set()
    schema_links: dict[str, set[tuple[str, ...]]] = {}
    while True:
        remaining = columns - covered
        if not remaining:
            break
        first = not chosen and not started
        options = []
        for name, table in candidates.items():
            if name in excluded or any(name == item for item, _ in chosen):
                continue
            if (
                chosen
                and name not in linked
                and not _link_words(table) & links
                and not _link_words(table, generic=True) & schema_links.get(str(table.get("schema")), set())
                and not _holds_a_table(datasource, coverages[name])
            ):
                # Tables of one set share a column (a key) or a declared foreign key with the set, or hold all the
                # columns of one of the datasource's Tableau tables (a map shape or scaffold table joins nothing).
                continue
            gain = coverages[name] & remaining
            counted = gain if first else {words for words in gain if not _is_identifier(words)}
            schema = column_words(table.get("schema", "").split(".")[-1])
            options.append(
                (
                    len(counted),
                    len(gain),
                    _name_score(table.get("name") or name, tableau_names),
                    schema in datasource.schema_words,
                    name in linked,
                    -len(table.get("columns") or []),
                    name,
                    gain,
                )
            )
        threshold = (
            min(MIN_COLUMNS, len(columns))
            if first
            else min(MIN_COLUMNS, max(1, math.ceil(COLUMN_SHARE * len(remaining))))
        )
        # A table counts when it adds enough columns, or (after the first) has half of what is left of one Tableau
        # table, so the tables of small Tableau tables (Returns: Order ID, Returned) are found too.
        counting = [
            option
            for option in options
            if option[0] >= threshold or (not first and option[0] and _fills_a_table(datasource, option[7], remaining))
        ]
        if not counting:
            break
        best = sorted(counting, key=lambda item: (-item[0], -item[1], -item[2], -item[3], -item[4], -item[5], item[6]))[0]
        chosen.append((best[6], best[7]))
        covered |= best[7]
        links |= _link_words(candidates[best[6]])
        schema_links.setdefault(str(candidates[best[6]].get("schema")), set()).update(
            _link_words(candidates[best[6]], generic=True)
        )
        for key in candidates[best[6]].get("foreign_keys") or []:
            linked.add(str(key.get("references")))
        linked.update(
            name
            for name, table in candidates.items()
            if any(str(key.get("references")) == best[6] for key in table.get("foreign_keys") or [])
        )
    return chosen


def _holds_a_table(datasource: "_Datasource", coverage: set[tuple[str, ...]]) -> bool:
    """Whether ``coverage`` holds every column of one Tableau table, one of them more than a generic word."""
    for key in datasource.tables:
        columns = {words for words, tables in datasource.words.items() if key in tables}
        specific = any(not (len(words) == 1 and words[0] in GENERIC_WORDS) for words in columns)
        if columns and specific and columns <= coverage:
            return True
    return False


def _fills_a_table(datasource: "_Datasource", gain: set[tuple[str, ...]], remaining: set[tuple[str, ...]]) -> bool:
    """Whether ``gain`` holds at least half of what is left of one Tableau table, with a column that is not a bare id."""
    if not any(not _is_identifier(words) for words in gain):
        return False
    for key in datasource.tables:
        left = {words for words in remaining if key in datasource.words[words]}
        if left and len(gain & left) * 2 >= len(left):
            return True
    return False


def _tableau_table_for(datasource: _Datasource, covered: set[tuple[str, ...]], fallback: str | None = None) -> str:
    """The Tableau table whose columns a Databricks table covers most, by its display name."""
    counts: dict[str, int] = {}
    for words in covered:
        for key in datasource.words.get(words, ()):
            counts[key] = counts.get(key, 0) + 1
    order = list(datasource.tables)
    if counts:
        key = sorted(counts, key=lambda item: (-counts[item], order.index(item)))[0]
    else:
        key = fallback if fallback in datasource.tables else (order[0] if order else None)
    return datasource.tables[key]["name"] if key else ""


def match_datasource(
    columns: dict[str, Any],
    candidates: dict[str, dict[str, Any]],
    *,
    given: list[dict[str, Any]] | None = None,
    mapped_tables: set[str] | None = None,
    search_schemas: list[str] | None = None,
    column_pairs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Which Databricks tables hold one datasource's data.

    ``columns`` is ``datasource_columns(ir)``; ``candidates`` maps each listed table's full name to its Unity
    Catalog record. ``given`` are the table list's pairs for this datasource (``{table: Tableau table or None,
    tables: [...]}``); ``mapped_tables`` are the normalized Tableau table names a detailed mapping already maps.
    ``search_schemas`` limits the search to schemas the table list pairs with this datasource. ``column_pairs`` are
    the table list's renamed columns for this datasource: a paired column counts as found in its table, and each
    table's ``paired_columns`` say which (Tableau column: Databricks column), for the mapping row.
    """
    datasource = _Datasource(columns, column_pairs)
    mapped = set(mapped_tables or ())
    given = list(given or [])
    all_columns = set(datasource.words)
    result: dict[str, Any] = {
        "datasource_id": datasource.id,
        "datasource_name": datasource.name,
        "column_count": len(all_columns),
        "column_names": sorted((datasource.labels[words] for words in all_columns), key=str.casefold),
        "column_captions": {
            label: caption
            for label in (datasource.labels[words] for words in all_columns)
            if (caption := (columns.get("captions") or {}).get(label))
        },
        "tables": [],
        "alternatives": [],
    }
    coverages = {name: datasource.coverage(table) for name, table in candidates.items()}
    ranked = sorted(
        (name for name, covered in coverages.items() if covered),
        key=lambda name: (-len(coverages[name]), -_name_score(candidates[name].get("name") or name, datasource.names), name),
    )
    result["candidates"] = [
        {
            "table": name,
            "columns": len(coverages[name]),
            "found_columns": sorted((datasource.labels[words] for words in coverages[name]), key=str.casefold),
            "tableau_table": _tableau_table_for(datasource, coverages[name]),
            "table_type": candidates[name].get("table_type"),
            **_paired_columns(datasource, candidates[name]),
            **table_metadata(candidates[name]),
        }
        for name in ranked[:CANDIDATES_SHOWN]
    ]

    given_tables: list[tuple[str, str | None, str]] = []
    whole = False
    for pair in given:
        whole = whole or pair.get("table") is None
        given_tables.extend(
            (table, pair.get("table"), pair.get("how") or "given") for table in pair.get("tables") or [] if table in candidates
        )
    given_tables = list(dict.fromkeys(given_tables))
    paired = mapped | {_relation_name(table) for _, table, _ in given_tables if table}
    covered: set[tuple[str, ...]] = set()
    for table, tableau, how in given_tables:
        covered |= coverages[table]
        result["tables"].append(
            {
                "table": table,
                "how": how,
                "tableau_table": (
                    datasource.tables[_relation_name(tableau)]["name"]
                    if tableau and _relation_name(tableau) in datasource.tables
                    else _tableau_table_for(datasource, coverages[table])
                ),
                "columns": sorted(datasource.labels[words] for words in coverages[table]),
                **_paired_columns(datasource, candidates[table]),
                **_sql_origin(datasource, tableau, coverages[table]),
                **table_metadata(candidates[table]),
            }
        )
    whole = whole and bool(given_tables)
    open_tables = [key for key in datasource.tables if key not in paired]
    if not all_columns:
        result.update(outcome="not_found", covered_count=0, coverage=0.0,
                      reason="This datasource has no columns to match (a published datasource: upload its .tdsx).")
        return result
    if whole or (given_tables or mapped) and not open_tables:
        covered_all = covered or set()
        from_sql = given_tables and all(how == "named_in_sql" for _, _, how in given_tables) and not mapped
        result.update(outcome="given", covered_count=len(covered_all), coverage=_share(covered_all, all_columns),
                      reason="Its custom SQL names its tables." if from_sql else "The table list names its tables.")
        return result

    search_columns = {words for words in all_columns if datasource.words[words] & set(open_tables)} - covered
    pool = {
        name: table
        for name, table in candidates.items()
        if name not in {table for table, _, _ in given_tables}
        and (not search_schemas or table.get("schema") in search_schemas or name in set().union(*(pair.get("tables") or [] for pair in given)))
    }
    started = bool(given_tables or mapped)
    chosen = _cover(datasource, search_columns, pool, coverages, started=started)
    for table, adds in chosen:
        covered |= adds
        result["tables"].append(
            {
                "table": table,
                "how": "found",
                "tableau_table": _tableau_table_for(datasource, coverages[table]),
                "columns": sorted(datasource.labels[words] for words in coverages[table] & all_columns),
                **_paired_columns(datasource, candidates[table]),
                **_sql_origin(datasource, None, coverages[table]),
                **table_metadata(candidates[table]),
            }
        )
    found_count = len(set().union(*(adds for _, adds in chosen))) if chosen else 0
    result["covered_count"] = len(covered)
    result["coverage"] = _share(covered, all_columns)

    if not chosen:
        if started:
            result.update(outcome="given", reason="The table list names its tables.")
        else:
            result.update(
                outcome="not_found",
                reason=f"No listed table has {min(MIN_COLUMNS, len(all_columns))} or more of its columns.",
            )
        return result

    chosen_names = {table for table, _ in chosen}
    for table, adds in chosen:
        name_score = _name_score(candidates[table].get("name") or table, datasource.names)
        for other, other_columns in coverages.items():
            if other in chosen_names or other not in pool or not adds:
                continue
            # A copy, archive, or view the names cannot tell apart (pos_transactions is not web_transactions).
            if _name_score(candidates[other].get("name") or other, datasource.names) < name_score:
                continue
            if len(other_columns & adds) >= SAME_AS * len(adds):
                result["alternatives"].append(
                    {"instead_of": table, "table": other, "columns": len(other_columns & all_columns)}
                )
    # The next best set uses none of these tables: a copy in an archive schema, or a different set altogether.
    runner_up = _cover(datasource, search_columns, pool, coverages, started=started, excluded=chosen_names)
    next_count = len(set().union(*(adds for _, adds in runner_up))) if runner_up else 0
    result["next_best"] = {"tables": [table for table, _ in runner_up], "covered_count": next_count}
    coverage = _share(set().union(*(adds for _, adds in chosen)), search_columns)
    ahead = found_count >= AHEAD_RATIO * next_count and coverage >= AHEAD_COVERAGE
    if result["alternatives"]:
        result.update(outcome="needs_choice", reason="Another listed table has the same columns.")
    elif coverage >= FOUND_COVERAGE or ahead:
        result.update(outcome="given" if started else "found", reason="Its columns were found in these tables.")
    else:
        result.update(outcome="needs_choice", reason="No set of listed tables is clearly ahead of the others.")
    return result


def _sql_origin(datasource: _Datasource, tableau: str | None, covered: set[tuple[str, ...]]) -> dict[str, Any]:
    """``{"custom_sql": {...}}`` when the Tableau-side table is one a custom SQL reads (for the mapping row)."""
    key = _relation_name(tableau) if tableau and _relation_name(tableau) in datasource.tables else None
    if key is None:
        name = _tableau_table_for(datasource, covered)
        key = next((item for item, table in datasource.tables.items() if table["name"] == name), None)
    origin = datasource.tables[key].get("custom_sql") if key else None
    return {"custom_sql": dict(origin)} if origin else {}


def _paired_columns(datasource: _Datasource, table: dict[str, Any]) -> dict[str, Any]:
    """``{"paired_columns": {Tableau column: Databricks column}}`` for the table list's renamed columns in ``table``."""
    pairs = datasource.pairs_in(table)
    return {"paired_columns": {datasource.labels[words]: column for words, column in sorted(pairs.items())}} if pairs else {}


def _share(covered: set[Any], columns: set[Any]) -> float:
    return round(len(covered & columns) / len(columns), 3) if columns else 0.0


def mapping_rows(match: dict[str, Any]) -> list[dict[str, Any]]:
    """Table mapping rows for a datasource's matched tables, one per (Tableau table, Databricks table).

    Only the renamed columns the table list gives are written (``columns``); Genie Code decides the others. ``match``
    records how the table was found.
    """
    rows = []
    for table in match["tables"]:
        rows.append(
            {
                "source": {"table": table["tableau_table"], "datasource": match["datasource_name"]},
                "target": {"table": table["table"]},
                # Renamed columns the table list gives: Genie Code and the number check read exactly these.
                **({"columns": dict(table["paired_columns"])} if table.get("paired_columns") else {}),
                "match": {
                    "outcome": match["outcome"],
                    "how": table["how"],
                    "coverage": match.get("coverage"),
                    "provisional": match["outcome"] == "needs_choice",
                    **(
                        {"custom_sql": True, "through_temp_table": bool(table["custom_sql"].get("through_temp_table"))}
                        if table.get("custom_sql")
                        else {}
                    ),
                },
            }
        )
    return rows


def candidate_hints(match: dict[str, Any]) -> list[str]:
    """Plain hints for Genie Code from one datasource's match; Genie Code may ignore them."""
    hints = []
    for table in match["tables"]:
        shown = ", ".join(table["columns"][:12]) + (" …" if len(table["columns"]) > 12 else "")
        if shown:
            hints.append(f"Tableau columns {shown} were found by name in {table['table']}.")
        if versioned := table.get("versioned"):
            hints.append(f"{table['table']} looks versioned (current rows: {versioned['current_rows']}).")
        if table.get("key"):
            hints.append(f"{table['table']} declares the key {', '.join(table['key'])}.")
    return hints


def _plain_name(name: str) -> str:
    return ".".join(part.strip("`") for part in str(name).split("."))


def run_table_matching(
    *,
    datasource_irs: list[dict[str, Any]],
    table_list: dict[str, Any],
    mapping: dict[str, Any],
    catalog: Any,
    workspace_host: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Find every datasource's tables and add them to the normalized mapping.

    ``table_list`` is the checked table list (``table_list.check_table_list``); ``mapping`` holds the detailed rows,
    which stay as they are; ``catalog`` is a ``unity_catalog.UnityCatalog``. Returns the mapping with a row per
    matched (Tableau table, Databricks table) pair, and the evidence for ``matches.json``.

    A table that Databricks SQL in a custom SQL names (case A) is looked up in Unity Catalog directly and used without
    a question (``how: named_in_sql``); when the Tableau connection points at another workspace than
    ``workspace_host``, the match says so (``other_workspace``). Tables named in SQL for another database (case B) are
    paired through the table list, by their full name, ``schema.table``, or bare name.
    """
    from .semantic_groups import _mapping_targets, tables_read
    from .table_list import pair_columns, pair_table_list, table_list_notes, tableau_names

    columns = [datasource_columns(ir) for ir in datasource_irs]
    names = tableau_names(
        [
            {**item, "tables": [name for table in item["tables"].values() for name in table.get("names") or [table["name"]]]}
            for item in columns
        ]
    )
    pairs = pair_table_list(table_list, names)
    column_pairs = pair_columns(table_list, columns)
    candidates: dict[str, dict[str, Any]] = {}
    for schema in table_list.get("schemas") or []:
        for record in catalog.list_tables(schema):
            # A schema search proposes tables only: Metric Views are outputs, and a Metric View is never built on a
            # view unless a person names it (copies of Tableau extracts are often kept as views).
            if str(record.get("table_type") or "").upper() not in SEARCH_SKIPS:
                candidates[_plain_name(record["table"])] = record
    for name in table_list.get("tables") or []:
        record = catalog.get_table(name) if _plain_name(name) not in candidates else None
        if record is not None and str(record.get("table_type") or "").upper() != "METRIC_VIEW":
            candidates[_plain_name(name)] = record

    # Case A first, for every datasource, so a table a custom SQL names is a candidate for all of them alike.
    looked_up: dict[str, dict[str, Any] | None] = {}
    named_in_sql = {item["datasource_id"]: _named_in_sql(item, catalog, looked_up, workspace_host) for item in columns}
    for name, record in looked_up.items():
        if record is not None:
            candidates.setdefault(name, record)

    rows: list[dict[str, Any]] = []
    matches = []
    for ir, item in zip(datasource_irs, columns, strict=True):
        selected, _ = _mapping_targets(mapping, ir)
        mapped = {_relation_name(entry["source"]["table"]) for entry in selected}
        named, other_workspaces = named_in_sql[item["datasource_id"]]
        mine = [
            *named,
            *(
                {**pair, "tables": [_plain_name(table) for table in pair["tables"]]}
                for pair in pairs
                if pair["datasource_id"] == item["datasource_id"]
            ),
        ]
        search_schemas = sorted({schema for pair in mine for schema in pair["schemas"]})
        match = match_datasource(
            item,
            candidates,
            given=mine,
            mapped_tables=mapped,
            search_schemas=search_schemas or None,
            column_pairs=[pair for pair in column_pairs if pair["datasource_id"] == item["datasource_id"]],
        )
        match["table_list_lines"] = [
            {"file": pair["file"], "where": pair["where"]} for pair in mine if pair.get("how") != "named_in_sql"
        ]
        if other_workspaces:
            match["other_workspace"] = sorted(other_workspaces)
        shown, initial_sql = custom_sql_shown(ir)
        if shown:
            match["custom_sql"] = shown
        # The source tables it reads (Tableau tables, and the tables its custom SQL reads): step 2 compares them when
        # it checks that one Metric View can serve a group, also before any Databricks table is found.
        match["source_tables"] = sorted({item["table"] for item in tables_read(ir)})
        if initial_sql:
            match["initial_sql"] = initial_sql
        match["detailed_mapping_tables"] = sorted(mapped)
        rows.extend(row for row in mapping_rows(match) if _relation_name(row["source"]["table"]) not in mapped)
        matches.append(match)

    summary: dict[str, int] = {}
    for match in matches:
        summary[match["outcome"]] = summary.get(match["outcome"], 0) + 1
    evidence = {
        "schema_version": "1.0",
        "summary": summary,
        "searched_schemas": list(table_list.get("schemas") or []),
        "listed_tables": list(table_list.get("tables") or []),
        "candidate_count": len(candidates),
        "datasources": matches,
        "user_notes": table_list_notes(table_list),
    }
    return {**mapping, "table_mappings": [*mapping.get("table_mappings", []), *rows]}, evidence


def _custom_sql_relations(datasource_ir: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [
        (relation, relation.get("custom_sql_read") or {})
        for relation in datasource_ir.get("relations") or []
        if relation.get("relation_type") == "text" and relation.get("custom_sql")
    ]


def custom_sql_shown(datasource_ir: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Each custom SQL relation as Tableau's Custom SQL dialog shows it, for step 2: ``[{relation, dialect, sql}]``,
    with ``reason`` when its tables could not be read, ``rows`` when its rows differ from its tables' rows
    (``custom_sql.row_shape``: step 2 checks that a group can be one Metric View), and ``query_id`` (copies of one
    query share it); and the Initial SQL of the connections whose custom SQL reads temp tables it builds, each once."""
    shown, initial_sql = [], []
    for relation, read in _custom_sql_relations(datasource_ir):
        shown.append(
            {
                "relation": relation.get("name"),
                "dialect": read.get("dialect"),
                "sql": read.get("dialog_sql") or read.get("sql") or relation["custom_sql"],
                **({"query_id": str(read["sql_hash"])[:12]} if read.get("sql_hash") else {}),
                **({"rows": read["shape"]} if read.get("shape") else {}),
                **({"reason": read["error"]} if not read.get("readable") and read.get("error") else {}),
            }
        )
        if read.get("temp_tables") and read.get("initial_sql") and read["initial_sql"] not in initial_sql:
            initial_sql.append(read["initial_sql"])
    return shown, initial_sql


def _same_table(left: str | None, right: str | None) -> bool:
    """Whether two names written for one table name it: the full name, or else the bare name, without case."""
    def plain(name: str | None) -> str:
        return ".".join(part.strip("[]`\"") for part in str(name or "").split(".")).casefold()

    return plain(left) == plain(right) or _relation_name(left) == _relation_name(right)


def custom_sql_context(datasource_irs: list[dict[str, Any]], mapping: dict[str, Any] | None,
                       other_workspaces: dict[str, list[str]] | None = None) -> list[dict[str, Any]]:
    """What Genie Code needs to write a Metric View source from custom SQL (CUSTOM-SQL-PLAN section 7), one entry per
    relation: the SQL as Tableau runs it, its dialect and parameters, the connection's Initial SQL and the temp tables
    it builds, each table the SQL reads with the Databricks tables the group's mapping chose for it, and where each
    output column comes from."""
    rows = list((mapping or {}).get("table_mappings") or [])
    entries = []
    for ir in datasource_irs:
        name = str(ir.get("datasource_name") or "")
        mine = [
            row for row in rows
            if not row.get("source", {}).get("datasource")
            or re.sub(r"\s+", " ", str(row["source"]["datasource"])).strip().casefold() == name.strip().casefold()
        ]
        for relation, read in _custom_sql_relations(ir):
            via_temp = {table for temp in read.get("temp_tables") or [] for table in temp.get("tables") or []}

            def chosen(table: str | None) -> list[str]:
                exact = [row for row in mine if _same_table(row["source"].get("table"), table)]
                return sorted({row["target"]["table"] for row in exact})

            entry = {
                "datasource": name,
                "relation": relation.get("name"),
                "dialect": read.get("dialect"),
                "case": read.get("case"),
                "sql": read.get("sql") or relation["custom_sql"],
                "parameters": read.get("parameters") or [],
                "initial_sql": read.get("initial_sql"),
                "temp_tables": [
                    {key: temp[key] for key in ("name", "statement", "tables") if key in temp}
                    for temp in read.get("temp_tables") or []
                ],
                "variable_tables": read.get("variable_tables") or [],
                "tables": [
                    {"table": table, "databricks_tables": chosen(table), "through_temp_table": table in via_temp}
                    for table in read.get("tables") or []
                ],
                "columns": read.get("columns") or [],
                "readable": bool(read.get("readable")),
                "error": read.get("error"),
            }
            # A detailed mapping may name the relation itself ("Custom SQL Query" or the author's label).
            if relation_tables := chosen(relation.get("name")):
                entry["databricks_tables"] = relation_tables
            if hosts := (other_workspaces or {}).get(ir.get("datasource_id")):
                entry["other_workspace"] = hosts
            entries.append(entry)
    return entries


def _host(value: str | None) -> str:
    """A server or workspace URL as its host, lower case: ``https://Abc.cloud.databricks.com/`` is ``abc.cloud...``."""
    text = re.sub(r"^[a-z]+://", "", str(value or "").strip().casefold())
    return text.split("/")[0].split(":")[0]


def _named_in_sql(
    columns: dict[str, Any], catalog: Any, looked_up: dict[str, dict[str, Any] | None], workspace_host: str | None
) -> tuple[list[dict[str, Any]], set[str]]:
    """Case A: the tables a datasource's Databricks custom SQL names, found in Unity Catalog under that name, as given
    pairs; and the other workspaces the SQL read them in. A name that is not found is matched like case B."""
    pairs, other = [], set()
    for table in columns["tables"].values():
        origin = table.get("custom_sql") or {}
        name = _plain_name(table["name"])
        if origin.get("case") != "A" or len(name.split(".")) != 3:
            continue
        if name not in looked_up:
            record = catalog.get_table(name)
            looked_up[name] = record if record and str(record.get("table_type") or "").upper() != "METRIC_VIEW" else None
        if looked_up[name] is None:
            continue
        pairs.append(
            {"file": "custom SQL", "where": str(origin.get("relation") or ""), "datasource_id": columns["datasource_id"],
             "table": table["name"], "tables": [name], "schemas": [], "how": "named_in_sql"}
        )
        server = _host(origin.get("server"))
        if server and workspace_host and server != _host(workspace_host):
            other.add(server)
    return pairs, other


def match_summary_text(evidence: dict[str, Any]) -> str:
    """One plain sentence about the matches: "4 datasources: 3 found, 1 needs a choice"."""
    labels = {"given": "given", "found": "found", "needs_choice": "need a choice", "not_found": "not found"}
    total = sum(evidence["summary"].values())
    parts = [f"{count} {labels.get(outcome, outcome)}" for outcome, count in sorted(evidence["summary"].items())]
    return f"{total} datasource{'s' if total != 1 else ''}: " + ", ".join(parts)


MATCHES_FILE = "table-matching/matches.json"
OUTCOME_LABELS = {
    "needs_choice": "Needs a choice",
    "not_found": "Not found",
    "found": "Found",
    "given": "Named in the table list",
}


def table_match_summary(internal_root: str | Path) -> list[dict[str, Any]]:
    """Each datasource's tables and how they were found, unclear ones first, for the grouping review and the App."""
    path = Path(internal_root) / MATCHES_FILE
    if not path.is_file():
        return []
    import json

    evidence = json.loads(path.read_text(encoding="utf-8"))
    order = list(OUTCOME_LABELS)
    items = [
        {
            "datasource_id": match["datasource_id"],
            "datasource_name": match["datasource_name"],
            "outcome": match["outcome"],
            "coverage": match.get("coverage"),
            "column_count": match.get("column_count"),
            "column_names": match.get("column_names") or [],
            "column_captions": match.get("column_captions") or {},
            "covered_count": match.get("covered_count"),
            "tables": [
                {
                    "table": table["table"],
                    "how": table["how"],
                    "columns": len(table.get("columns") or []),
                    "found_columns": list(table.get("columns") or []),
                    **{key: table[key] for key in ("versioned", "key", "paired_columns") if table.get(key)},
                    # A table custom SQL reads: the name the SQL uses for it, and which relation reads it.
                    **(
                        {
                            "tableau_table": table.get("tableau_table"),
                            "custom_sql": {
                                key: table["custom_sql"].get(key) for key in ("relation", "case", "through_temp_table")
                            },
                        }
                        if table.get("custom_sql")
                        else {}
                    ),
                }
                for table in match["tables"]
            ],
            "alternatives": [item["table"] for item in match.get("alternatives") or []],
            "candidates": match.get("candidates") or [],
            "detailed_mapping_tables": match.get("detailed_mapping_tables") or [],
            "reason": match.get("reason"),
            **{key: match[key] for key in ("custom_sql", "initial_sql", "other_workspace", "source_tables") if match.get(key)},
        }
        for match in evidence.get("datasources") or []
    ]
    return sorted(items, key=lambda item: (order.index(item["outcome"]) if item["outcome"] in order else 9,
                                           str(item["datasource_name"]).casefold()))


def genie_context(
    internal_root: str | Path,
    datasource_ids: list[str],
    *,
    datasource_irs: list[dict[str, Any]] = (),
    mapping: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """What table matching tells Genie Code about a group: hints from the matches of its datasources, the table
    list's text as the user's notes, and, when a datasource is built on custom SQL, ``custom_sql``
    (``custom_sql_context``, with the group's ``mapping``). Hints are not a mapping; Genie Code may ignore them."""
    import json

    path = Path(internal_root) / MATCHES_FILE
    evidence = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    wanted = set(datasource_ids)
    hints: list[str] = []
    other_workspaces: dict[str, list[str]] = {}
    for match in evidence.get("datasources") or []:
        if match["datasource_id"] in wanted:
            hints.extend(hint for hint in candidate_hints(match) if hint not in hints)
            if match.get("other_workspace"):
                other_workspaces[match["datasource_id"]] = match["other_workspace"]
    context: dict[str, Any] = {"matching_hints": hints, "user_notes": evidence.get("user_notes") or ""}
    if custom_sql := custom_sql_context(
        [ir for ir in datasource_irs if ir.get("datasource_id") in wanted], mapping, other_workspaces
    ):
        context["custom_sql"] = custom_sql
    return context
