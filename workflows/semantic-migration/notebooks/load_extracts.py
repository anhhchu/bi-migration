# Databricks notebook source
# Load the group's Tableau extract into the staging schema for number checks, while Genie builds the
# candidate. Cached by content key, so an unchanged extract is loaded once. A group without an extract
# records why; a failure here never stops the migration (repair then runs without number checks).
from pathlib import Path

from datasource_semantic_migration.notebook_results import format_notebook_result
from datasource_semantic_migration.number_check import prepare_extract

for widget_name in ("group_path", "catalog", "staging_schema"):
    dbutils.widgets.text(widget_name, "")
record = prepare_extract(
    spark,
    group_path=Path(dbutils.widgets.get("group_path").rstrip("/")),
    catalog=dbutils.widgets.get("catalog").strip(),
    staging_schema=dbutils.widgets.get("staging_schema").strip(),
)
summary = {key: record.get(key) for key in ("status", "reason")}
summary["extracts"] = [
    {key: member.get(key) for key in ("datasource_name", "table", "loaded_now")} for member in record.get("members", [])
]
print("=== Load extracts ===")
print(format_notebook_result(summary))
dbutils.notebook.exit(format_notebook_result(summary))
