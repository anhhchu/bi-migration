"""The tables a group's Metric View reads, as facts a reviewer reads once: how many rows, what one row is, whether it
keeps versions of each row, and which BI fields each column gives. Nothing here is a question."""

from __future__ import annotations

from typing import Any


def _short(table: str) -> str:
    return str(table).split(".")[-1].strip("`").casefold()


def _column_names(columns: Any) -> list[str]:
    """A target profile's columns: a {name: type} map, or a list of names."""
    if isinstance(columns, dict):
        return list(columns)
    return [str(column.get("name") if isinstance(column, dict) else column) for column in columns or []]


def table_facts(target_profile: dict[str, Any] | None, column_reads: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """One entry per table of the target profile, in its order: the table, its row count, the key that makes a row
    unique (without the versioning columns of a versioned table), whether it keeps versions, why no key was found,
    and each column the Metric View reads with the BI fields it gives."""
    reads: dict[str, dict[str, list[str]]] = {}
    for read in column_reads or []:
        field = str(read.get("field") or read.get("column") or "")
        for target in read.get("reads") or []:
            if not field or not target.get("table") or not target.get("column"):
                continue
            fields = reads.setdefault(_short(target["table"]), {}).setdefault(str(target["column"]), [])
            if field not in fields:
                fields.append(field)
    facts = []
    seen: set[str] = set()
    for target in (target_profile or {}).get("targets") or []:
        table = str(target.get("table") or "")
        if not table or table.casefold() in seen:
            continue
        seen.add(table.casefold())
        versioned = target.get("versioned") or {}
        # The start of each period is part of a versioned table's key; people know the row by the rest.
        starts = {str(period[0]) for period in versioned.get("periods") or [] if period}
        key = [str(column) for column in target.get("worked_out_key") or target.get("declared_key") or [] if str(column) not in starts]
        entry: dict[str, Any] = {
            "table": table,
            "row_count": target.get("row_count"),
            "key": key,
            "versioned": bool(versioned),
            "columns": [
                {"column": column, "fields": fields}
                for column, fields in sorted(reads.get(_short(table), {}).items())
            ],
            # Every column, for an answer that names the column holding a field.
            "all_columns": sorted(str(column) for column in _column_names(target.get("columns"))),
        }
        if not key and target.get("key_evidence"):
            entry["key_evidence"] = str(target["key_evidence"])
        facts.append(entry)
    return facts
