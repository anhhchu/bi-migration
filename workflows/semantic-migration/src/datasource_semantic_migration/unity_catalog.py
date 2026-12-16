"""Read-only Unity Catalog lookups for table matching, through the Unity Catalog API (no SQL warehouse).

Each answer includes a table's columns, comment, and declared keys. The API shows only what the Job's identity may
read, so a table it cannot read is never proposed. The Databricks SDK client is passed in, so this module imports
nothing from it and tests use a fake.

The REST answers are read as they come (``client.api_client.do``), not through the SDK's typed classes: an older SDK
turns a table type it does not know, such as ``METRIC_VIEW``, into ``None``, and a Metric View must never be taken
for a source table.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

# Errors that mean "not there, or not visible to the Job", by the SDK's error class or its message.
_MISSING_ERRORS = {"NotFound", "ResourceDoesNotExist", "PermissionDenied", "Unauthenticated", "BadRequest"}
_MISSING_TEXT = ("NOT_FOUND", "DOES_NOT_EXIST", "does not exist", "PERMISSION_DENIED", "INVALID_PARAMETER_VALUE")
TABLES_API = "/api/2.1/unity-catalog/tables"
SCHEMAS_API = "/api/2.1/unity-catalog/schemas"


def _missing(error: Exception) -> bool:
    return type(error).__name__ in _MISSING_ERRORS or any(text in str(error) for text in _MISSING_TEXT)


def _plain(name: str) -> str:
    """A name as the API takes it: parts without backticks."""
    return ".".join(part.strip("`") for part in name.split("."))


def table_record(info: dict[str, Any]) -> dict[str, Any]:
    """The parts of a Unity Catalog table answer that matching and Genie Code use."""
    primary_key: list[str] = []
    foreign_keys = []
    for constraint in info.get("table_constraints") or []:
        if primary := constraint.get("primary_key_constraint"):
            primary_key = list(primary.get("child_columns") or [])
        if foreign := constraint.get("foreign_key_constraint"):
            foreign_keys.append(
                {
                    "columns": list(foreign.get("child_columns") or []),
                    "references": foreign.get("parent_table"),
                    "referenced_columns": list(foreign.get("parent_columns") or []),
                }
            )
    return {
        "table": info["full_name"],
        "name": info.get("name") or info["full_name"].split(".")[-1],
        "schema": f"{info.get('catalog_name')}.{info.get('schema_name')}",
        "table_type": str(info.get("table_type") or ""),
        "comment": info.get("comment"),
        "columns": [
            {"name": column["name"], "type": column.get("type_text"), "comment": column.get("comment")}
            for column in info.get("columns") or []
            if column.get("name")
        ],
        "primary_key": primary_key,
        "foreign_keys": foreign_keys,
    }


class UnityCatalog:
    """Tables and schemas the Job may read. ``client`` is a ``databricks.sdk.WorkspaceClient``."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self._columns: dict[str, set[str] | None] = {}

    def _get(self, path: str, query: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.client.api_client.do("GET", path, query=query) or {}

    def get_table(self, name: str) -> dict[str, Any] | None:
        try:
            return table_record(self._get(f"{TABLES_API}/{quote(_plain(name), safe='')}"))
        except Exception as error:  # noqa: BLE001  (the SDK raises its own error types)
            if _missing(error):
                return None
            raise

    def table_exists(self, name: str) -> bool:
        return self.get_table(name) is not None

    def column_exists(self, table: str, column: str) -> bool:
        """Whether ``table`` holds ``column`` (case does not matter), for the table list's renamed columns."""
        if table not in self._columns:  # One lookup per table, however many of its columns the list names.
            record = self.get_table(table)
            self._columns[table] = (
                {str(item["name"]).casefold() for item in record.get("columns") or []} if record is not None else None
            )
        held = self._columns[table]
        return held is not None and column.casefold() in held

    def schema_exists(self, name: str) -> bool:
        try:
            self._get(f"{SCHEMAS_API}/{quote(_plain(name), safe='')}")
            return True
        except Exception as error:  # noqa: BLE001
            if _missing(error):
                return False
            raise

    def list_tables(self, schema: str) -> list[dict[str, Any]]:
        catalog_name, schema_name = _plain(schema).split(".", 1)
        records: list[dict[str, Any]] = []
        page_token = None
        try:
            while True:
                query = {"catalog_name": catalog_name, "schema_name": schema_name, "max_results": 0,
                         "omit_properties": "true", "omit_username": "true"}
                if page_token:
                    query["page_token"] = page_token
                answer = self._get(TABLES_API, query)
                records.extend(table_record(info) for info in answer.get("tables") or [] if info.get("full_name"))
                page_token = answer.get("next_page_token")
                if not page_token:
                    return records
        except Exception as error:  # noqa: BLE001
            if _missing(error):
                return records
            raise
