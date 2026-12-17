"""Tableau custom SQL: undo Tableau's escaping, pick the dialect, and read it with ``custom_sql.read_query``."""

from __future__ import annotations

import re
from typing import Any

from ...custom_sql import SetupRead, read_query, read_setup_sql

# Connection class -> sqlglot dialect. Case A is Databricks SQL; case B is any other database.
DIALECTS = {
    "databricks": "databricks",
    "snowflake": "snowflake",
    "sqlserver": "tsql",
    "azure_sqldb": "tsql",
    "azure_sql_dw": "tsql",
    "sybase": "tsql",
    "oracle": "oracle",
    "redshift": "redshift",
    "teradata": "teradata",
    "bigquery": "bigquery",
    "postgres": "postgres",
    "greenplum": "postgres",
    "vertica": "postgres",
    "netezza": "postgres",
    "mysql": "mysql",
    "presto": "presto",
    "athena": "athena",
    "hive": "hive",
    "clickhouse": "clickhouse",
    "exasol": "exasol",
    "dremio": "dremio",
}
DATABRICKS_HOSTS = (".cloud.databricks.com", ".azuredatabricks.net", ".gcp.databricks.com")
# Databases whose table names have a database part (database.schema.table); the connection's dbname fills it.
THREE_PART = {"tsql", "snowflake", "redshift", "databricks"}
PARAMETER_MARKER = re.compile(r"<\[Parameters\]\.\[([^\]]+)\]>")


def dialect_for(connection: dict[str, Any] | None) -> tuple[str | None, str]:
    """The sqlglot dialect and the case (A: Databricks SQL, B: another database) of a connection."""
    connection = connection or {}
    kind = str(connection.get("class") or "").casefold()
    server = str((connection.get("attributes") or {}).get("server") or "").casefold()
    if kind == "databricks" or (kind == "spark" and server.endswith(DATABRICKS_HOSTS)):
        return "databricks", "A"
    return DIALECTS.get(kind), "B"


def connection_defaults(connection: dict[str, Any] | None, dialect: str | None) -> dict[str, str | None]:
    """Default database and schema that complete short table names, per database (CUSTOM-SQL-PLAN section 3.1)."""
    attributes = (connection or {}).get("attributes") or {}
    dbname, schema = attributes.get("dbname"), attributes.get("schema")
    if dialect in THREE_PART:
        return {"catalog": dbname, "database": schema}
    if dialect in {"mysql", "teradata"}:
        return {"catalog": None, "database": dbname}
    return {"catalog": None, "database": schema}


def _literal(value: str | None) -> str:
    if value is None or value == "":
        return "NULL"
    text = value.strip()
    if text.startswith('"') and text.endswith('"') or text.startswith("#") and text.endswith("#"):
        return "'" + text[1:-1].replace("'", "''") + "'"
    if text.casefold() in {"true", "false"}:
        return text.upper()
    if re.fullmatch(r"-?\d+(\.\d+)?", text):
        return text
    return "'" + text.replace("'", "''") + "'"


def tableau_sql(raw: str, parameters: list[dict[str, Any]] | None = None) -> tuple[str, str, list[dict[str, Any]]]:
    """The SQL as Tableau's Custom SQL dialog shows it, the SQL to parse, and its parameter markers.

    Tableau doubles ``<`` and ``>`` in stored custom SQL to keep them apart from parameter markers
    (``<[Parameters].[Start Date]>``). For parsing, a marker becomes a literal of the parameter's default value.
    """
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    defaults = {
        str(item.get("parameter_id") or "").strip("[]").casefold(): item for item in parameters or []
    }
    markers: list[dict[str, Any]] = []
    held: list[str] = []

    def hold(match: re.Match[str]) -> str:
        name = match.group(1)
        parameter = defaults.get(name.casefold())
        if not any(item["marker"] == match.group(0) for item in markers):
            markers.append(
                {
                    "marker": match.group(0),
                    "parameter": (parameter or {}).get("name") or name,
                    "default_value": (parameter or {}).get("default_value"),
                }
            )
        held.append(match.group(0))
        return f"\x00{len(held) - 1}\x00"

    placeholder_text = PARAMETER_MARKER.sub(hold, text)
    unescaped = placeholder_text.replace("<<", "<").replace(">>", ">")

    def restore(for_parsing: bool) -> str:
        def put_back(match: re.Match[str]) -> str:
            marker = held[int(match.group(1))]
            if not for_parsing:
                return marker
            parameter = defaults.get(PARAMETER_MARKER.fullmatch(marker).group(1).casefold())
            return _literal((parameter or {}).get("default_value"))

        return re.sub(r"\x00(\d+)\x00", put_back, unescaped)

    return restore(False), restore(True), markers


def read_relation_sql(
    relation: dict[str, Any],
    connection: dict[str, Any] | None,
    parameters: list[dict[str, Any]] | None,
    setup_cache: dict[str, SetupRead],
) -> dict[str, Any]:
    """``custom_sql_read`` for one custom SQL relation (CUSTOM-SQL-PLAN section 3.4)."""
    dialect, case = dialect_for(connection)
    shown, parsed, markers = tableau_sql(str(relation.get("custom_sql") or ""), parameters)
    initial_sql = str(((connection or {}).get("attributes") or {}).get("one-time-sql") or "")
    key = f"{(connection or {}).get('name')}|{initial_sql}"
    if key not in setup_cache:
        setup_cache[key] = read_setup_sql(initial_sql, dialect)
    read = read_query(
        parsed,
        dialect,
        defaults=connection_defaults(connection, dialect),
        setup=setup_cache[key],
        setup_sql=initial_sql or None,
    )
    return {
        "relation": relation.get("name"),
        "connection_class": (connection or {}).get("class"),
        "dialect": dialect or "generic",
        "case": case,
        "sql": shown,
        # As Tableau's Custom SQL dialog shows it, for people (step 2): parameters as <Parameters.Start Date>.
        "dialog_sql": PARAMETER_MARKER.sub(lambda match: f"<Parameters.{match.group(1)}>", shown),
        "parameters": markers,
        "initial_sql": initial_sql or None,
        "initial_sql_errors": setup_cache[key].errors,
        **read,
    }
