# Databricks notebook source
import json
from pathlib import Path

from datasource_semantic_migration.notebook_results import (
    format_notebook_result,
    render_volume_links_html,
    summarize_semantic_groups,
)
from datasource_semantic_migration.reporting import build_grouping_review, render_grouping_review_html
from datasource_semantic_migration.artifacts import write_json_artifact


for widget_name in ("manifest_path", "groups_index_path", "migration_job_id"):
    dbutils.widgets.text(widget_name, "")

manifest_path = Path(dbutils.widgets.get("manifest_path"))
groups_index_path = Path(dbutils.widgets.get("groups_index_path"))
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
groups_index = json.loads(groups_index_path.read_text(encoding="utf-8"))
group_summaries = summarize_semantic_groups(groups_index)
migration_job_id = dbutils.widgets.get("migration_job_id")
workspace_host = spark.conf.get("spark.databricks.workspaceUrl").removeprefix("https://").rstrip("/")
migration_job_url = f"https://{workspace_host}/jobs/{migration_job_id}"
review = build_grouping_review(
    workflow_run_id=manifest["workflow_run_id"],
    groups_index_path=groups_index_path.as_posix(),
    grouping_proposal_path=groups_index["grouping_proposal_path"],
    groups=group_summaries,
    excluded_helpers=groups_index.get("ungrouped_datasources", []),
    migration_job_id=migration_job_id,
    migration_job_url=migration_job_url,
    run_folder=Path(manifest["runtime"]["run_root"]).name,
    table_mapping_skipped=groups_index.get("table_mapping_skipped"),
    table_matches=groups_index.get("table_matches"),
    unplaced_datasources=groups_index.get("unplaced_datasources"),
)
reports_path = Path(manifest["runtime"]["reports_path"])
review_path = write_json_artifact(review, reports_path / "semantic-grouping-review.json")
review_html_path = reports_path / "semantic-grouping-review.html"
review_html_path.write_text(render_grouping_review_html(review), encoding="utf-8")
manifest["status"] = "GROUPING_REVIEW_REQUIRED"
manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

result = {
    "status": review["status"],
    "semantic_group_count": len(group_summaries),
    "semantic_groups": group_summaries,
    "groups_index_path": groups_index_path.as_posix(),
    "grouping_review_path": review_path.as_posix(),
    "grouping_review_html_path": review_html_path.as_posix(),
    "next_step": review["next_step"],
    "migration_job_id": review["migration_job_id"],
    "migration_job_url": migration_job_url,
    "proposal_run_id": review["handoff"]["proposal_run_id"],
    "proposal_run_folder": review["handoff"]["run_folder"],
    "migration_command": review["handoff"]["cli_command"],
}
print("\n=== Finalize Semantic Grouping ===")
print(f"Approve this proposal: start {migration_job_url} with proposal_run_id={review['handoff']['proposal_run_id']}")
print(f"CLI: {review['handoff']['cli_command']}")
print(format_notebook_result(result))
displayHTML(render_grouping_review_html(review))
displayHTML(render_volume_links_html(result))
dbutils.notebook.exit(format_notebook_result(result))
