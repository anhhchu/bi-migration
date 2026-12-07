# Databricks notebook source
import json
from datetime import datetime, timezone
from pathlib import Path

from datasource_semantic_migration.notebook_results import (
    format_notebook_result,
    render_volume_links_html,
    summarize_semantic_groups,
)
from datasource_semantic_migration.proposal_handoff import resolve_proposal
from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.group_decisions import (
    NOT_BUILT,
    NOT_BUILT_STATUSES,
    apply_group_decisions,
    group_key,
    load_proposed_grouping,
    locked_groups,
    semantic_assets_for_run,
    unplaced_without_answer,
)
from datasource_semantic_migration.table_decisions import (
    apply_table_decisions,
    datasources_without_tables,
    load_normalized_mapping,
    load_table_decisions,
)
from datasource_semantic_migration.unity_catalog import UnityCatalog


for widget_name in (
    "proposal_run_id",
    "output_volume_path",
    "migration_run_id",
    "migration_job_id",
    "approved_by",
    "force_rerun",
    "build_groups",
):
    dbutils.widgets.text(widget_name, "")

output_volume_path = Path(dbutils.widgets.get("output_volume_path").rstrip("/"))
if not output_volume_path.as_posix().startswith("/Volumes/"):
    raise ValueError("output_volume_path must be a Unity Catalog Volume path")
force_rerun = dbutils.widgets.get("force_rerun").strip().lower() in {"true", "1", "yes"}
# Groups to build after the first approval (step 2 keys, comma-separated): groups left out then, brought back,
# or made in step 2 since. Empty: the first approval, which builds every group ready.
later_keys = [key.strip() for key in dbutils.widgets.get("build_groups").split(",") if key.strip()]
resolved = resolve_proposal(
    output_volume_path,
    dbutils.widgets.get("proposal_run_id"),
    force_rerun=force_rerun or bool(later_keys),
    migration_job_id=dbutils.widgets.get("migration_job_id").strip() or None,
)
proposal = resolved.candidate
groups_index_path = proposal.groups_index_path
print(
    f"Migrating proposal {proposal.run_folder} "
    f"({'chosen by proposal_run_id' if resolved.resolution == 'explicit' else 'the only proposal awaiting approval'}"
    f"{'; force_rerun' if resolved.forced else ''})."
)
groups_index = json.loads(groups_index_path.read_text(encoding="utf-8"))
if groups_index.get("status") != "COMPLETE" or not groups_index.get("groups"):
    raise ValueError("Semantic groups index is incomplete or contains no groups")

run_root = groups_index_path.parent.parent
manifest_path = run_root / "manifest.json"
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
if manifest["workflow_run_id"] != groups_index["workflow_run_id"]:
    raise ValueError("Manifest and semantic groups index belong to different workflow runs")
approval_path = Path(manifest["runtime"]["reports_path"]) / "grouping-approval.json"
earlier_approval = json.loads(approval_path.read_text(encoding="utf-8")) if approval_path.is_file() else None
if later_keys and earlier_approval is None:
    raise ValueError("This proposal is not approved yet: approve it in step 2 first, which builds every group ready.")
# Groups approved and built already never change; the others follow the step 2 answers. force_rerun migrates
# the whole proposal again, deliberately.
locked = set() if force_rerun and not later_keys else locked_groups(groups_index, approved=earlier_approval is not None)

# The step 2 answers: groups changed (datasources moved, groups renamed or made), then each datasource's tables.
table_decisions = load_table_decisions(run_root)
group_changes = []
if table_decisions.get("placements") or table_decisions.get("groups"):
    semantic_assets, normalized = semantic_assets_for_run(run_root)
    group_changes = apply_group_decisions(
        groups_index,
        table_decisions,
        run_root=run_root,
        semantic_assets=semantic_assets,
        mapping=normalized,
        candidate_catalog=manifest["deployment"]["candidate_catalog"],
        candidate_schema=manifest["deployment"]["candidate_schema"],
        locked=locked,
    )
    for change in group_changes:
        print(f"Step 2 group change: {change}")
applied_tables = {"applied": [], "left_out_groups": []}
if table_decisions["datasources"]:
    from databricks.sdk import WorkspaceClient

    applied_tables = apply_table_decisions(
        groups_index,
        table_decisions,
        catalog=UnityCatalog(WorkspaceClient()),
        normalized_mapping=load_normalized_mapping(run_root),
        skip_groups=locked,
    )
    for change in applied_tables["applied"]:
        what = (
            "left out"
            if change.get("left_out")
            else "brought back"
            if change.get("brought_back")
            else ", ".join(change.get("tables") or [])
        )
        print(f"Step 2 answer for {change['datasource']} ({change['group_id']}): {what}")
# Saved now: the group folders follow the answers, so the index must too, even when a check below stops the run.
write_json_artifact(groups_index, groups_index_path)
unplaced = unplaced_without_answer(load_proposed_grouping(run_root, groups_index), table_decisions)
if unplaced:
    print(f"{len(unplaced)} datasource(s) were not placed in a group in step 2 and are not migrated: {unplaced}")

# Which groups this run builds: the first approval builds every group ready; a later one, the groups chosen.
for group in groups_index["groups"]:
    if group["group_id"] in locked or group["status"] == "LEFT_OUT":
        continue
    chosen = not later_keys or group_key(group) in later_keys
    group["status"] = "READY_FOR_PREFLIGHT" if chosen else NOT_BUILT
to_build = [
    group for group in groups_index["groups"] if group["group_id"] not in locked and group["status"] == "READY_FOR_PREFLIGHT"
]
if not to_build:
    raise ValueError("No group to build: every group is built already, left out, or was not chosen.")
blocked = [
    group["group_id"]
    for group in groups_index["groups"]
    if group["status"] not in {"READY_FOR_PREFLIGHT", *NOT_BUILT_STATUSES}
]
if blocked:
    raise ValueError(f"Semantic groups are not ready for migration: {blocked}")
# A main datasource needs its tables before its group is built (the App asks for them in step 2).
missing = datasources_without_tables(groups_index, table_decisions, {group["group_id"] for group in to_build})
if missing:
    raise ValueError(
        "These datasources have no Databricks tables yet: choose their tables in step 2, or leave them out: "
        + "; ".join(missing)
    )
# Each group records the run that builds it: a later run's groups are never reported by this one, nor this run's
# by a later one, while they are being built.
for group in to_build:
    group["migration_run_id"] = dbutils.widgets.get("migration_run_id")
write_json_artifact(groups_index, groups_index_path)


def triggering_user() -> str | None:
    """The user who started this migration run; current_user() is the Job's run-as identity."""
    try:
        from databricks.sdk import WorkspaceClient

        return WorkspaceClient().jobs.get_run(int(dbutils.widgets.get("migration_run_id"))).creator_user_name
    except Exception as error:  # attribution must never block approval
        print(f"Could not read the triggering user from the Jobs API: {error}")
        return None


approved_by = (
    dbutils.widgets.get("approved_by").strip()
    or triggering_user()
    or spark.sql("SELECT current_user()").first()[0]
)
to_build_ids = {group["group_id"] for group in to_build}
group_selectors = [
    f"{index}|{group['display_name']}" for index, group in enumerate(groups_index["groups"]) if group["group_id"] in to_build_ids
]
now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
if earlier_approval is not None and later_keys:
    # Built after the first approval: recorded beside it, with who, when, and this run.
    approval = {
        **earlier_approval,
        "approved_groups": list(
            dict.fromkeys([*(earlier_approval.get("approved_groups") or []), *(group["display_name"] for group in to_build)])
        ),
        "later_approvals": [
            *(earlier_approval.get("later_approvals") or []),
            {
                "approved_by": approved_by,
                "approved_at": now,
                "migration_run_id": dbutils.widgets.get("migration_run_id"),
                "groups": [group["display_name"] for group in to_build],
                "group_changes": group_changes,
                "table_decisions": applied_tables,
            },
        ],
    }
else:
    approval = {
        "schema_version": "1.0",
        "workflow_run_id": groups_index["workflow_run_id"],
        "migration_run_id": dbutils.widgets.get("migration_run_id"),
        "approved_at": now,
        "approved_by": approved_by,
        "groups_index_path": groups_index_path.as_posix(),
        "approved_groups": [group["display_name"] for group in to_build],
        "group_changes": group_changes,
        "table_decisions": applied_tables,
    }
    approval["proposal_run_folder"] = proposal.run_folder
    approval["resolution"] = resolved.resolution
    approval["force_rerun"] = resolved.forced
approval_path = write_json_artifact(approval, approval_path)
manifest["status"] = "MIGRATION_RUNNING"
manifest["grouping_approval_path"] = approval_path.as_posix()
manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

for key, value in {
    "manifest_path": manifest_path.as_posix(),
    "groups_index_path": groups_index_path.as_posix(),
    "group_selectors": group_selectors,
}.items():
    dbutils.jobs.taskValues.set(key=key, value=value)
result = {
    "status": "APPROVED_FOR_MIGRATION",
    "proposal_run_folder": proposal.run_folder,
    "resolution": resolved.resolution,
    "approved_by": approved_by,
    "approval_path": approval_path.as_posix(),
    "groups_index_path": groups_index_path.as_posix(),
    "migration_iterations": len(group_selectors),
    "semantic_groups": summarize_semantic_groups(groups_index),
}
print("\n=== Approve Semantic Groups ===")
print(format_notebook_result(result))
displayHTML(render_volume_links_html(result))
dbutils.notebook.exit(format_notebook_result(result))
