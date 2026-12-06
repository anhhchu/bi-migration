"""Read-only Unity Catalog lookups for table matching, through the Unity Catalog API (no SQL warehouse).

Each answer includes a table's columns, comment, and declared keys. The API shows only what the Job's identity may
read, so a table it cannot read is never proposed. The Databricks SDK client is passed in, so this module imports
nothing from it and tests use a fake.
"""

from __future__ import annotations

from typing import Any

# Errors that mean "not there, or not visible to the Job", by the SDK's error class or its message.
_MISSING_ERRORS = {"NotFound", "ResourceDoesNotExist", "PermissionDenied", "Unauthenticated", "BadRequest"}
_MISSING_TEXT = ("NOT_FOUND", "DOES_NOT_EXIST", "does not exist", "PERMISSION_DENIED", "INVALID_PARAMETER_VALUE")


def _missing(error: Exception) -> bool:
    return type(error).__name__ in _MISSING_ERRORS or any(text in str(error) for text in _MISSING_TEXT)


def _plain(name: str) -> str:
    """A name as the API takes it: parts without backticks."""
    return ".".join(part.strip("`") for part in name.split("."))


def _value(item: Any) -> Any:
    return getattr(item, "value", item)


def table_record(info: Any) -> dict[str, Any]:
    """The parts of a TableInfo that matching and Genie Code use."""
    primary_key: list[str] = []
    foreign_keys = []
    for constraint in getattr(info, "table_constraints", None) or []:
        if (primary := getattr(constraint, "primary_key_constraint", None)) is not None:
            primary_key = list(primary.child_columns or [])
        if (foreign := getattr(constraint, "foreign_key_constraint", None)) is not None:
            foreign_keys.append(
                {
                    "columns": list(foreign.child_columns or []),
                    "references": foreign.parent_table,
                    "referenced_columns": list(foreign.parent_columns or []),
                }
            )
    return {
        "table": info.full_name,
        "name": info.name,
        "schema": f"{info.catalog_name}.{info.schema_name}",
        "table_type": str(_value(getattr(info, "table_type", None)) or ""),
        "comment": getattr(info, "comment", None),
        "columns": [
            {"name": column.name, "type": getattr(column, "type_text", None), "comment": getattr(column, "comment", None)}
            for column in getattr(info, "columns", None) or []
        ],
        "primary_key": primary_key,
        "foreign_keys": foreign_keys,
    }


class UnityCatalog:
    """Tables and schemas the Job may read. ``client`` is a ``databricks.sdk.WorkspaceClient``."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def get_table(self, name: str) -> dict[str, Any] | None:
        try:
            return table_record(self.client.tables.get(full_name=_plain(name)))
        except Exception as error:  # noqa: BLE001  (the SDK raises its own error types)
            if _missing(error):
                return None
            raise

    def table_exists(self, name: str) -> bool:
        return self.get_table(name) is not None

    def schema_exists(self, name: str) -> bool:
        try:
            self.client.schemas.get(full_name=_plain(name))
            return True
        except Exception as error:  # noqa: BLE001
            if _missing(error):
                return False
            raise

    def list_tables(self, schema: str) -> list[dict[str, Any]]:
        catalog_name, schema_name = _plain(schema).split(".", 1)
        try:
            return [
                table_record(info)
                for info in self.client.tables.list(catalog_name=catalog_name, schema_name=schema_name)
            ]
        except Exception as error:  # noqa: BLE001
            if _missing(error):
                return []
            raise
