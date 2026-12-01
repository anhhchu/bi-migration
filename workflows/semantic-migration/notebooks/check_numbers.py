# Databricks notebook source
# Compare one migrated group's candidate Metric View with reference values computed on the Tableau extract.
# The candidate itself is not changed. Writes groups/<group>/_internal/parity/parity-results.json, a cached
# extract table and a temporary shadow Metric View in the staging schema, and refreshes the group's report.
import json
from html import escape
from pathlib import Path

import yaml

from datasource_semantic_migration.decisions import load_decisions
from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.notebook_results import format_notebook_result, render_volume_links_html
from datasource_semantic_migration.number_check import prepare_extract, run_number_check
from datasource_semantic_migration.reporting import build_group_review, build_workflow_review, render_workflow_html
from datasource_semantic_migration.source_systems import source_system_of

WORKSPACE_URL = "https://" + spark.conf.get("spark.databricks.workspaceUrl").removeprefix("https://").rstrip("/")

for widget_name in ("group_path", "catalog", "staging_schema"):
    dbutils.widgets.text(widget_name, "")
group_path = Path(dbutils.widgets.get("group_path").rstrip("/"))
catalog = dbutils.widgets.get("catalog").strip()
staging_schema = dbutils.widgets.get("staging_schema").strip()
internal_path = group_path / "_internal"
manifest = json.loads((internal_path / "group-manifest.json").read_text(encoding="utf-8"))
run_root = group_path.parents[1]
metric_view = yaml.safe_load((group_path / "metric-view.yaml").read_text(encoding="utf-8")) or {}
group_mapping = yaml.safe_load((group_path / "mapping.yaml").read_text(encoding="utf-8")) or {}
parity_path = internal_path / "parity"
print("=== Datasource number check ===")
print(f"Group:        {manifest.get('display_name') or manifest['group_id']} ({manifest['group_id']})")
print(f"Metric View:  {manifest['candidate_metric_view_fqn']}")
print(f"Definition:   {group_path / 'metric-view.yaml'}")

# 1. The group's extract, loaded once into the staging schema (reused while it exists).
extract_record = prepare_extract(spark, group_path=group_path, catalog=catalog, staging_schema=staging_schema)
if extract_record["status"] == "LOADED":
    for member in extract_record.get("members") or [extract_record]:
        print(f"Datasource:   {member['datasource_name']}")
        print(f"  Extract:       {member['extract']['member_path']} in {Path(member['extract']['package_path']).name}")
        print(f"  Extract table: {member['table']} ({'loaded now' if member['loaded_now'] else 'cached'})")
# 2. The shadow Metric View and the comparisons.
result = run_number_check(
    spark,
    manifest=manifest,
    metric_view=metric_view,
    group_mapping=group_mapping,
    extract_record=extract_record,
    catalog=catalog,
    staging_schema=staging_schema,
    # A measure whose numbers differ gets an alternative expression the numbers verify, when one exists.
    search_rewrites=True,
)
if result.get("shadow_metric_view"):
    print(f"Shadow view:  {result['shadow_metric_view']} (temporary; dropped at the end)")
write_json_artifact(result, parity_path / "parity-results.json")

# 5. Refresh this group's report and the run index with the number check.
group_report_path = Path(manifest.get("report_path") or run_root / "reports" / "groups" / manifest["group_id"])
evaluation_path = internal_path / "evaluation.json"
evaluation = json.loads(evaluation_path.read_text(encoding="utf-8")) if evaluation_path.is_file() else {}
final_result_path = internal_path / "final-result.json"
final_result = json.loads(final_result_path.read_text(encoding="utf-8")) if final_result_path.is_file() else {"status": "PARTIAL"}
scorecard_evaluation = None
attempt_dir = (evaluation.get("repair") or {}).get("attempt_dir")
if attempt_dir and (Path(attempt_dir) / "evaluation-after.json").is_file():
    scorecard_evaluation = json.loads((Path(attempt_dir) / "evaluation-after.json").read_text(encoding="utf-8"))
review = build_group_review(
    group={
        "group_id": manifest["group_id"],
        "display_name": manifest.get("display_name"),
        "source_system": source_system_of(manifest),
        "group_path": str(group_path),
        "internal_path": str(internal_path),
        "report_path": str(group_report_path),
        "source_summary_path": str(internal_path / "source-summary.json"),
    },
    final_result=final_result,
    evaluation=evaluation,
    metric_view=metric_view,
    scorecard_evaluation=scorecard_evaluation,
    group_mapping=group_mapping,
    decisions=load_decisions(group_path),
    parity=result,
)
write_json_artifact(review, group_report_path / "migration-review.json")
(group_report_path / "migration-review.html").write_text(
    render_workflow_html({"workspace_url": WORKSPACE_URL, **build_workflow_review(workflow_run_id=manifest["workflow_run_id"], groups=[review])}),
    encoding="utf-8",
)
group_reviews = [
    review if path.parent.name == manifest["group_id"] else json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((run_root / "reports" / "groups").glob("*/migration-review.json"))
]
summary = build_workflow_review(workflow_run_id=manifest["workflow_run_id"], groups=group_reviews)
write_json_artifact(summary, run_root / "reports" / "index.json")
(run_root / "reports" / "index.html").write_text(render_workflow_html({"workspace_url": WORKSPACE_URL, **summary}), encoding="utf-8")

def _value(value):
    """A readable number: thousands separators, at most four decimals; anything else as text."""
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:,.0f}" if number.is_integer() else f"{number:,.4f}".rstrip("0").rstrip(".")


rows = []
for outcome in result["outcomes"]:
    total = next((check for check in outcome.get("checks", []) if not check.get("grouped_by")), None)
    pair = (total or {}).get("values", [{}])[0] if total else {}
    checked = ", ".join(f"{check.get('grouped_by') or 'total'}: {check['status'].lower()}" for check in outcome.get("checks", []))
    rows.append((outcome["status"], outcome["measure"], _value(pair.get("candidate")), _value(pair.get("reference")),
                 checked or outcome.get("reason") or ""))
print(f"\nMetric View {result['metric_view_fqn']}: {result['summary']['status']} — "
      f"{result['summary']['compared_count']} of {result['summary']['measure_count']} measure(s) compared, "
      f"{result['summary']['FAILED_VALUE']} differ, {result['summary']['NOT_COMPARABLE']} not compared"
      + (f" ({result['summary']['reason']})" if result["summary"].get("reason") else ""))
print(f"{'Result':<20} {'Measure':<32} {'Metric View total':>20} {'Extract total':>20}  Checks / reason")
for status, measure, candidate, reference, detail in rows:
    print(f"{status:<20} {measure[:32]:<32} {candidate:>20} {reference:>20}  {detail[:140]}")
displayHTML(
    f"<h3>Number check: <code>{escape(result['metric_view_fqn'])}</code></h3>"
    f"<p>{escape(result['summary']['status'])}: {result['summary']['compared_count']} of {result['summary']['measure_count']} "
    "measure(s) compared with the Tableau extract.</p><table><tr><th>Result</th><th>Measure</th>"
    "<th>Metric View total</th><th>Extract total</th><th>Checks / reason</th></tr>"
    + "".join(f"<tr><td>{escape(a)}</td><td>{escape(b)}</td><td>{escape(c)}</td><td>{escape(d)}</td><td>{escape(e)}</td></tr>" for a, b, c, d, e in rows)
    + "</table>"
)

output = {
    "group_id": manifest["group_id"],
    "metric_view_fqn": result["metric_view_fqn"],
    "parity": result["summary"],
    "parity_results_path": str(parity_path / "parity-results.json"),
    "report_path": str(group_report_path / "migration-review.html"),
}
print(format_notebook_result(output))
displayHTML(render_volume_links_html(output))
dbutils.notebook.exit(format_notebook_result(output))
