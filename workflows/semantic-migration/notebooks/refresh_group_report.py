# Databricks notebook source
# Rebuild one group's reports and the run index from saved files, for example after a person saved a decision in
# the App. No SQL, no Genie: only reports/ is rewritten.
from pathlib import Path

from datasource_semantic_migration.notebook_results import format_notebook_result
from datasource_semantic_migration.report_refresh import rebuild_group_reports

WORKSPACE_URL = "https://" + spark.conf.get("spark.databricks.workspaceUrl").removeprefix("https://").rstrip("/")

dbutils.widgets.text("group_path", "")
group_path = Path(dbutils.widgets.get("group_path").rstrip("/"))
review = rebuild_group_reports(group_path, WORKSPACE_URL)
actions = review.get("action_groups") or {}
result = {
    "group_id": review.get("group_id"),
    "blocking": actions.get("blocking_count"),
    "to_review": actions.get("review_count"),
    "decided": sum(len(item.get("names") or [1]) for item in actions.get("decided") or []),
}
print(format_notebook_result(result))
dbutils.notebook.exit(format_notebook_result(result))
