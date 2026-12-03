# Databricks notebook source
# Create or update the development Genie Agent of one semantic group: its candidate Metric View, with the business
# questions its reports answer as benchmark questions. Started from the App ("Create Genie Agent"); it changes no
# Metric View and no report. A separate release process moves the Metric View and the Agent to production.
import json
from datetime import datetime, timezone
from pathlib import Path

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import DatabricksError

from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.business_questions import ANSWERED, current_questions, dropped_questions
from datasource_semantic_migration.genie_agent import (
    AGENT_FILE,
    AGENT_FOLDER,
    agent_description,
    agent_record,
    agent_title,
    benchmark_questions,
    load_agent,
    serialized_space,
)
from datasource_semantic_migration.notebook_results import format_notebook_result
from datasource_semantic_migration.source_systems import source_label

WORKSPACE_URL = "https://" + spark.conf.get("spark.databricks.workspaceUrl").removeprefix("https://").rstrip("/")

for widget_name in ("group_path", "requested_by", "warehouse_id", "job_run_id"):
    dbutils.widgets.text(widget_name, "")
group_path = Path(dbutils.widgets.get("group_path").rstrip("/"))
requested_by = dbutils.widgets.get("requested_by").strip()
warehouse_id = dbutils.widgets.get("warehouse_id").strip()
job_run_id = dbutils.widgets.get("job_run_id").strip()
internal = group_path / "_internal"
manifest = json.loads((internal / "group-manifest.json").read_text(encoding="utf-8"))
metric_view_fqn = manifest["candidate_metric_view_fqn"]
if not spark.catalog.tableExists(metric_view_fqn):
    raise RuntimeError(f"The Metric View {metric_view_fqn} does not exist yet: build the group first.")
if not warehouse_id:
    raise RuntimeError("No SQL warehouse: set the Job's warehouse_id parameter.")

# The questions as the last check left them (questions.json): only those whose SQL ran and returned rows.
questions = current_questions(internal) or {}
benchmarks = benchmark_questions(questions, dropped_questions(group_path))
question_count = len({item["id"] for item in questions.get("questions") or [] if item.get("status") == ANSWERED})
title = agent_title(manifest)
description = agent_description(manifest, source_label(manifest))
definition = serialized_space(metric_view_fqn, description, benchmarks)

client = WorkspaceClient()
owner = client.current_user.me().user_name
parent_path = f"/Users/{owner}/{AGENT_FOLDER}"
client.workspace.mkdirs(parent_path)

# Creating it again updates the same Agent, unless it was deleted since.
previous = load_agent(group_path)
space_id = None
if previous and previous.get("space_id"):
    try:
        client.api_client.do("GET", f"/api/2.0/genie/spaces/{previous['space_id']}")
        space_id = str(previous["space_id"])
    except DatabricksError as error:
        print(f"The earlier Agent {previous['space_id']} is not available ({error}); creating a new one.")
fields = {"title": title, "description": description, "warehouse_id": warehouse_id, "serialized_space": definition}
if space_id:
    client.api_client.do("PATCH", f"/api/2.0/genie/spaces/{space_id}", body=fields)
    action = "updated"
else:
    space_id = str(client.api_client.do("POST", "/api/2.0/genie/spaces", body={**fields, "parent_path": parent_path})["space_id"])
    action = "created"

# The person who asked for it manages it, also when the Job runs as someone else.
permission_note = None
if requested_by and requested_by != owner and "@" in requested_by:
    try:
        client.api_client.do(
            "PATCH",
            f"/api/2.0/permissions/genie/{space_id}",
            body={"access_control_list": [{"user_name": requested_by, "permission_level": "CAN_MANAGE"}]},
        )
    except DatabricksError as error:
        permission_note = f"{requested_by} could not be given Can manage: {error}"
        print(permission_note)

url = f"{WORKSPACE_URL}/genie/rooms/{space_id}"
record = agent_record(
    previous=previous,
    space_id=space_id,
    url=url,
    title=title,
    metric_view_fqn=metric_view_fqn,
    benchmark_count=len(benchmarks),
    question_count=question_count,
    requested_by=requested_by,
    owner=owner,
    now=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    job_run_id=job_run_id,
)
if permission_note:
    record["note"] = permission_note
write_json_artifact(record, group_path / AGENT_FILE)
result = {
    "action": action,
    "space_id": space_id,
    "url": url,
    "metric_view_fqn": metric_view_fqn,
    "benchmark_questions": len(benchmarks),
    "business_questions": question_count,
    "record_path": str(group_path / AGENT_FILE),
}
print("\n=== Genie Agent ===")
print(format_notebook_result(result))
dbutils.notebook.exit(format_notebook_result(result))
