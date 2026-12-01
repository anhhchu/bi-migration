# Databricks notebook source
import json
from pathlib import Path

import yaml

from datasource_semantic_migration.decisions import load_decisions, removed_by_decision
from datasource_semantic_migration.metric_repair import (
    evaluate_candidate,
    import_exclusions,
    import_renames,
    query_measures,
    query_results_record,
)
from datasource_semantic_migration.notebook_results import format_notebook_result, render_volume_links_html
from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.number_check import read_extract_record, run_number_check


for widget_name in ("group_path", "repair_series_id", "attempt", "max_attempts", "job_run_id", "catalog", "staging_schema"):
    dbutils.widgets.text(widget_name, "")

group_path = Path(dbutils.widgets.get("group_path").rstrip("/"))
group_internal_path = group_path / "_internal"
if not (group_internal_path / "group-manifest.json").is_file():
    group_internal_path = group_path
attempt = int(dbutils.widgets.get("attempt") or "1")
max_attempts = int(dbutils.widgets.get("max_attempts") or "3")
repair_series_id = dbutils.widgets.get("repair_series_id").strip() or dbutils.widgets.get("job_run_id").strip()
attempt_dir = group_internal_path / "repair" / "runs" / repair_series_id / f"attempt-{attempt:02d}"
attempt_dir.mkdir(parents=True, exist_ok=True)

manifest = json.loads((group_internal_path / "group-manifest.json").read_text(encoding="utf-8"))
target_profile = json.loads((group_internal_path / "target-profile.json").read_text(encoding="utf-8"))
metric_view_path = group_path / "metric-view.yaml"
if not metric_view_path.is_file():
    raise FileNotFoundError(f"Candidate Metric View YAML is missing: {metric_view_path}")
metric_view = yaml.safe_load(metric_view_path.read_text(encoding="utf-8")) or {}
source_metric_irs = [
    json.loads(Path(datasource["metric_ir_path"]).read_text(encoding="utf-8"))
    for datasource in manifest["datasources"]
]

# Within one repair series, the previous attempt already queried the Metric View it left deployed.
# A new series always queries again, because the tables may have changed since.
deployed_queries_path = attempt_dir.parent / "query-results-deployed.json"
query_results, queries_reused = query_measures(
    lambda sql: spark.sql(sql).limit(1).collect(),
    manifest["candidate_metric_view_fqn"],
    metric_view,
    reuse=json.loads(deployed_queries_path.read_text(encoding="utf-8")) if deployed_queries_path.is_file() else None,
)
print(f"Measure queries: {'reused from the previous attempt (Metric View unchanged)' if queries_reused else 'ran'} — "
      f"{len(query_results)} measure(s)")

# Numbers first: compare the candidate with the extract loaded by the group Job (none: not compared).
group_mapping_path = group_path / "mapping.yaml"
number_check = run_number_check(
    spark,
    manifest=manifest,
    metric_view=metric_view,
    group_mapping=(yaml.safe_load(group_mapping_path.read_text(encoding="utf-8")) or {}) if group_mapping_path.is_file() else {},
    extract_record=read_extract_record(group_internal_path),
    catalog=dbutils.widgets.get("catalog").strip(),
    staging_schema=dbutils.widgets.get("staging_schema").strip(),
    label="before",
    search_rewrites=True,
)
write_json_artifact(number_check, attempt_dir / "parity-before.json")
write_json_artifact(number_check, group_internal_path / "parity" / "parity-results.json")
print(f"Number check: {number_check['summary']['status']} — {number_check['summary']['compared_count']} of "
      f"{number_check['summary']['measure_count']} measure(s) compared" + (f" ({number_check['summary']['reason']})" if number_check["summary"].get("reason") else ""))
evaluation = evaluate_candidate(
    source_metric_irs=source_metric_irs,
    metric_view=metric_view,
    target_profile=target_profile,
    query_results=query_results,
    excluded_measures=import_exclusions(group_internal_path / "importbi-result.json"),
    allowed_tables=manifest["target_tables"],
    parity=number_check,
    renames=import_renames(group_internal_path / "importbi-result.json"),
    removed_by_decision=removed_by_decision(load_decisions(group_path)),
)
evaluation.update(
    {
        "workflow_run_id": manifest["workflow_run_id"],
        "group_id": manifest["group_id"],
        "repair_series_id": repair_series_id,
        "attempt": attempt,
        "max_attempts": max_attempts,
        "metric_view_fqn": manifest["candidate_metric_view_fqn"],
    }
)
(attempt_dir / "candidate-before.yaml").write_text(
    yaml.safe_dump(metric_view, sort_keys=False, width=120), encoding="utf-8"
)
write_json_artifact(
    {"schema_version": "1.0", "datasources": source_metric_irs},
    attempt_dir / "source-metric-ir.json",
)
write_json_artifact(
    {
        "schema_version": "1.0",
        "metric_view_fqn": manifest["candidate_metric_view_fqn"],
        "dimensions": metric_view.get("dimensions", []),
        "measures": metric_view.get("measures", []),
        "parameters": metric_view.get("parameters", []),
        "source": metric_view.get("source"),
    },
    attempt_dir / "target-metric-ir.json",
)
write_json_artifact(query_results, attempt_dir / "query-results-before.json")
write_json_artifact(
    query_results_record(manifest["candidate_metric_view_fqn"], metric_view, query_results), deployed_queries_path
)
write_json_artifact(evaluation["scorecards"], attempt_dir / "metric-scorecards.json")
write_json_artifact(evaluation, attempt_dir / "evaluation-summary.json")
write_json_artifact(
    {
        "readiness": evaluation["readiness"],
        "blocking_findings": evaluation["blocking_findings"],
        "relationship_blockers": evaluation["relationship_blockers"],
        "needs_genie": evaluation["needs_genie"],
        "genie_decision": evaluation["genie_decision"],
        "failure_signature": evaluation["failure_signature"],
    },
    attempt_dir / "failure-classification.json",
)
for key, value in {
    "attempt_dir": str(attempt_dir),
    "repair_series_id": repair_series_id,
    "needs_genie": "true" if evaluation["needs_genie"] else "false",
    "genie_reason": evaluation["genie_decision"]["summary"],
    "readiness": evaluation["readiness"],
}.items():
    dbutils.jobs.taskValues.set(key=key, value=value)
result = {
    "repair_series_id": repair_series_id,
    "attempt": attempt,
    "readiness": evaluation["readiness"],
    "coverage": evaluation["coverage"],
    "blocking_findings": len(evaluation["blocking_findings"]),
    "needs_genie": evaluation["needs_genie"],
    "genie_decision": evaluation["genie_decision"]["summary"],
    "attempt_dir": str(attempt_dir),
}
print("\n=== Snapshot, Evaluate, Classify ===")
print(format_notebook_result(result))
displayHTML(render_volume_links_html(result))
dbutils.notebook.exit(format_notebook_result(result))
