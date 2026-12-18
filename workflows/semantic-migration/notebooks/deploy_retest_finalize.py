# Databricks notebook source
import json
from datetime import datetime, timezone
from pathlib import Path

import yaml
from databricks.sdk import WorkspaceClient

from datasource_semantic_migration.metric_repair import (
    create_metric_view_sql,
    document_hash,
    evaluate_candidate,
    evaluate_progress,
    import_exclusions,
    import_renames,
    next_attempt_decision,
    normalized_name,
    query_measures,
    query_results_record,
    renamed_in,
    target_lineage,
)
from datasource_semantic_migration.decisions import (
    approve_tables,
    genie_result,
    intended_changes,
    load_decisions,
    pending_table_approvals,
    record_outcome,
    removed_by_decision,
    save_decisions,
)
from datasource_semantic_migration.notebook_results import format_notebook_result, render_volume_links_html
from datasource_semantic_migration.number_check import read_extract_record, run_number_check
from datasource_semantic_migration.parity import load_parity
from datasource_semantic_migration.reporting import (
    build_group_review,
    build_repair_review,
    build_workflow_review,
    render_repair_html,
    render_workflow_html,
)
from datasource_semantic_migration.repair_history import history_entry, matched_count, record_run, requesters
from datasource_semantic_migration.source_systems import source_label, source_system_of
from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.business_questions import (
    ROW_LIMIT,
    apply_answers,
    check_questions,
    current_questions,
    save_questions,
)

# Used for Catalog Explorer links in the HTML reports.
WORKSPACE_URL = "https://" + spark.conf.get("spark.databricks.workspaceUrl").removeprefix("https://").rstrip("/")


for widget_name in (
    "group_path",
    "attempt_dir",
    "repair_series_id",
    "attempt",
    "max_attempts",
    "repair_job_id",
    "job_run_id",
    "requested_by",
    "mode",
    "catalog",
    "staging_schema",
):
    dbutils.widgets.text(widget_name, "")

group_path = Path(dbutils.widgets.get("group_path").rstrip("/"))
group_internal_path = group_path / "_internal"
if not (group_internal_path / "group-manifest.json").is_file():
    group_internal_path = group_path
attempt_dir = Path(dbutils.widgets.get("attempt_dir"))
repair_series_id = dbutils.widgets.get("repair_series_id").strip()
attempt = int(dbutils.widgets.get("attempt") or "1")
max_attempts = int(dbutils.widgets.get("max_attempts") or "1")
repair_job_id = int(dbutils.widgets.get("repair_job_id") or "0")
requested_by = dbutils.widgets.get("requested_by").strip()
job_run_id = dbutils.widgets.get("job_run_id").strip() or attempt_dir.parent.name
# decisions: people's edits as written, then Genie Code's changes to the fields people asked it about; the candidate
# stays only if every number that matched before still matches.
from_decisions = dbutils.widgets.get("mode").strip() == "decisions"
manifest = json.loads((group_internal_path / "group-manifest.json").read_text(encoding="utf-8"))
target_profile = json.loads((group_internal_path / "target-profile.json").read_text(encoding="utf-8"))
source_metric_irs = [
    json.loads(Path(datasource["metric_ir_path"]).read_text(encoding="utf-8"))
    for datasource in manifest["datasources"]
]
before = yaml.safe_load((attempt_dir / "candidate-before.yaml").read_text(encoding="utf-8")) or {}
deterministic = yaml.safe_load((attempt_dir / "candidate-deterministic.yaml").read_text(encoding="utf-8")) or {}
genie_path = attempt_dir / "candidate-genie.yaml"
genie_patch_path = attempt_dir / "genie-patch.json"
genie_patch = json.loads(genie_patch_path.read_text(encoding="utf-8")) if genie_patch_path.is_file() else None
if genie_patch is not None:
    missing_patch_fields = {
        "schema_version", "patch_id", "status", "failure_ids", "operations", "notes", "confidence"
    } - set(genie_patch)
    if missing_patch_fields:
        raise ValueError(f"Genie patch is missing required fields: {sorted(missing_patch_fields)}")
    if genie_patch["status"] not in {"APPLIED", "NOOP", "UNRESOLVABLE"}:
        raise ValueError(f"Unsupported Genie patch status: {genie_patch['status']}")
    if genie_patch["status"] == "APPLIED" and not genie_path.is_file():
        raise FileNotFoundError(f"Applied Genie patch did not write candidate YAML: {genie_path}")
# Tables people approved in step 3 ("Yes, use this table") join the group's tables first, as a step 2 choice would,
# so every check below allows them. They stay approved even if this run's edits are rolled back.
approved_ids: list[str] = []
if from_decisions:
    approvals = pending_table_approvals(json.loads((attempt_dir / "decisions-applied.json").read_text(encoding="utf-8")))
    if approvals:
        approval_mapping_path = Path(manifest.get("mapping_path") or group_path / "mapping.yaml")
        approval_mapping = (
            yaml.safe_load(approval_mapping_path.read_text(encoding="utf-8")) or {} if approval_mapping_path.is_file() else {}
        )
        approved_ids = approve_tables(manifest, approval_mapping, approvals)
        approval_mapping_path.write_text(yaml.safe_dump(approval_mapping, sort_keys=False), encoding="utf-8")
        write_json_artifact(manifest, group_internal_path / "group-manifest.json")
        print(f"Approved in step 3: {', '.join(str(item['operation']['table']) for item in approvals)}")
allowed_tables = set(manifest["target_tables"])
# Genie Code's outcome per request in Repair and recheck (decision id -> its edits, the names it left as they were),
# and its note, shown once in the App.
genie_results = {}
genie_note = None
genie_candidate = None
if from_decisions:
    applied_decisions = json.loads((attempt_dir / "decisions-applied.json").read_text(encoding="utf-8"))
    by_id = {str(item.get("id")): item for item in applied_decisions.get("decisions") or []}
    request = json.loads((attempt_dir / "genie-request.json").read_text(encoding="utf-8"))
    requested = {
        str(finding["decision_id"]): list(by_id[str(finding["decision_id"])].get("names") or [])
        for finding in request.get("findings", []) if str(finding.get("decision_id")) in by_id
    }
    if genie_patch is not None and genie_patch["status"] == "APPLIED" and genie_path.is_file():
        genie_candidate = yaml.safe_load(genie_path.read_text(encoding="utf-8")) or None
    problem = None
    if genie_candidate is not None:
        unexpected = sorted(set(target_lineage(genie_candidate)) - allowed_tables)
        problem = (f"it reads tables the mapping does not allow ({', '.join(unexpected)})" if unexpected
                   else None if genie_candidate.get("measures") else "it defines no measures")
    if problem:
        genie_candidate = None
    genie_note = " ".join(filter(None, [
        (genie_patch or {}).get("notes"), f"Its fix was not applied: {problem}." if problem else None,
    ])) or None
    genie_results = {key: genie_result(names, deterministic, genie_candidate) for key, names in requested.items()}
    candidate = genie_candidate or deterministic
else:
    candidate = yaml.safe_load(genie_path.read_text(encoding="utf-8")) if genie_path.is_file() else deterministic
candidate = candidate or {}
# A table nobody approved that the Metric View already read before this run is a question for a person in step 3
# ("Should this Metric View read …?"), not a failure. Only a table this run's edits would add stops it.
unexpected_tables = sorted(set(target_lineage(candidate)) - allowed_tables - set(target_lineage(before)))
if unexpected_tables:
    raise RuntimeError(f"Candidate patch references disallowed tables: {unexpected_tables}")
if not candidate.get("measures"):
    raise RuntimeError("Candidate patch defines no measures")

before_hash = document_hash(before)
candidate_hash = document_hash(candidate)
changed = before_hash != candidate_hash
metric_view_fqn = manifest["candidate_metric_view_fqn"]
if changed:
    try:
        spark.sql(create_metric_view_sql(metric_view_fqn, candidate))
    except Exception as error:
        if genie_candidate is None or candidate is not genie_candidate:
            raise
        # Genie Code's fix does not deploy: people's edits are applied alone, and its requests changed nothing.
        print(f"Genie Code's fix did not deploy: {error}")
        genie_note = " ".join(filter(None, [genie_note, f"Its fix did not deploy, so it was not applied: {str(error).splitlines()[0][:300]}"]))
        genie_results = {key: ([], names) for key, names in requested.items()}
        candidate = deterministic
        candidate_hash = document_hash(candidate)
        changed = before_hash != candidate_hash
        if changed:
            spark.sql(create_metric_view_sql(metric_view_fqn, candidate))

# An unchanged candidate is the definition the snapshot step just queried, so its results are reused.
before_query_results = json.loads((attempt_dir / "query-results-before.json").read_text(encoding="utf-8"))
deployed_queries_path = attempt_dir.parent / "query-results-deployed.json"
query_results, queries_reused = query_measures(
    lambda sql: spark.sql(sql).limit(1).collect(),
    metric_view_fqn,
    candidate,
    reuse=query_results_record(metric_view_fqn, before, before_query_results),
)
print(f"Measure queries: {'reused from the snapshot (candidate unchanged)' if queries_reused else 'ran'} — "
      f"{len(query_results)} measure(s)")

# Use the same exclusions as the snapshot so before and after are comparable.
initial_exclusions = json.loads((attempt_dir / "evaluation-summary.json").read_text(encoding="utf-8")).get(
    "excluded_measures"
) or import_exclusions(group_internal_path / "importbi-result.json")
group_mapping_path = group_path / "mapping.yaml"
group_mapping_document = (yaml.safe_load(group_mapping_path.read_text(encoding="utf-8")) or {}) if group_mapping_path.is_file() else {}
number_check_before_path = attempt_dir / "parity-before.json"
number_check_before = json.loads(number_check_before_path.read_text(encoding="utf-8")) if number_check_before_path.is_file() else None
number_check = (
    run_number_check(
        spark,
        manifest=manifest,
        metric_view=candidate,
        group_mapping=group_mapping_document,
        extract_record=read_extract_record(group_internal_path),
        catalog=dbutils.widgets.get("catalog").strip(),
        staging_schema=dbutils.widgets.get("staging_schema").strip(),
        label="after",
    )
    if changed
    else number_check_before
)
evaluation = evaluate_candidate(
    source_metric_irs=source_metric_irs,
    metric_view=candidate,
    target_profile=target_profile,
    query_results=query_results,
    excluded_measures=initial_exclusions,
    allowed_tables=manifest["target_tables"],
    parity=number_check,
    renames=import_renames(group_internal_path / "importbi-result.json"),
    # Measures people removed, also by the edits this run applies, are left out on purpose.
    removed_by_decision=removed_by_decision(
        load_decisions(group_path),
        json.loads((attempt_dir / "deterministic-patch.json").read_text(encoding="utf-8")) if from_decisions else None,
    ),
)
initial_evaluation = json.loads((attempt_dir / "evaluation-summary.json").read_text(encoding="utf-8"))
# A measure a person removed is not a regression, and a renamed one is checked under its new name.
applied_patch = json.loads((attempt_dir / "deterministic-patch.json").read_text(encoding="utf-8")) if from_decisions else {}
removed, renamed = intended_changes(applied_patch)
removed_keys = {normalized_name(name) for name in removed}
renamed_keys = {normalized_name(old): new for old, new in renamed.items()}
# A measure the candidate renamed with the same expression (Genie Code naming Usage USD as usage_usd so it pairs
# with Tableau) is the same measure under its new name, not a measure that went missing.
renamed_keys.update(
    {normalized_name(old): new for old, new in renamed_in(before, candidate).items() if normalized_name(old) not in renamed_keys}
)


def after_name(name):
    """The measure's name after this patch: its new name when a person or the candidate renamed it."""
    return renamed_keys.get(normalized_name(name), name)


regressions = [
    {"measure": name, "before": "PASS", "after": query_results.get(normalized_name(after_name(name)), {}).get("status", "MISSING")}
    for name, result in before_query_results.items()
    if normalized_name(name) not in removed_keys
    and result.get("status") == "PASS" and query_results.get(normalized_name(after_name(name)), {}).get("status") != "PASS"
]
# A measure whose numbers matched before the patch must still match after it.
matched = {"PASS_EXACT", "PASS_WITH_TOLERANCE"}
after_status = {item["measure"]: item["status"] for item in (number_check or {}).get("outcomes", [])}
regressions += [
    {"measure": item["measure"], "before": item["status"], "after": after_status.get(item["measure"], "MISSING"), "kind": "numbers"}
    for item in (number_check_before or {}).get("outcomes", [])
    if normalized_name(item["measure"]) not in removed_keys
    and item["status"] in matched and after_status.get(after_name(item["measure"])) not in matched
]
rolled_back = False
rollback_reason = None
if regressions and changed:
    spark.sql(create_metric_view_sql(metric_view_fqn, before))
    candidate = before
    candidate_hash = before_hash
    changed = False
    rolled_back = True
    rollback_reason = "NUMBER_REGRESSION" if any(item.get("kind") == "numbers" for item in regressions) else "QUERY_REGRESSION"
    evaluation["readiness"] = "REGRESSION_REJECTED"

attempted_evaluation = evaluation
progress = evaluate_progress(initial_evaluation, attempted_evaluation)
# A person's edit is kept unless it broke something; automatic repair must also improve something.
if changed and not rolled_back and not progress["measurable_improvement"] and not from_decisions:
    spark.sql(create_metric_view_sql(metric_view_fqn, before))
    candidate = before
    candidate_hash = before_hash
    changed = False
    rolled_back = True
    rollback_reason = "NO_MEASURABLE_PROGRESS"
    query_results = before_query_results
    evaluation = initial_evaluation

(attempt_dir / "candidate-after.yaml").write_text(
    yaml.safe_dump(candidate, sort_keys=False, width=120), encoding="utf-8"
)
write_json_artifact(query_results, attempt_dir / "query-results-after.json")
# What the next attempt's snapshot may reuse: the definition left deployed and its query results.
write_json_artifact(
    query_results_record(metric_view_fqn, candidate, before_query_results if rolled_back else query_results),
    deployed_queries_path,
)
write_json_artifact(attempted_evaluation, attempt_dir / "evaluation-attempted.json")
write_json_artifact(
    {"regressions": regressions, "rolled_back": rolled_back, "rollback_reason": rollback_reason},
    attempt_dir / "regression-results.json",
)
write_json_artifact(evaluation, attempt_dir / "evaluation-after.json")
# The group's latest number check describes the candidate that stays deployed.
final_number_check = number_check_before if rolled_back else number_check
if number_check is not None:
    write_json_artifact(number_check, attempt_dir / "parity-after.json")
if final_number_check is not None:
    write_json_artifact(final_number_check, group_internal_path / "parity" / "parity-results.json")

# The report questions on this group: the SQL Genie Code wrote for questions that waited on a field, when its fix
# stayed deployed, then every question's SQL run read-only against the deployed Metric View. Never fails the repair.
try:
    questions_now = current_questions(group_internal_path)
    if questions_now is not None:
        answers_path = attempt_dir / "business-question-answers.json"
        genie_fix_deployed = genie_path.is_file() and document_hash(
            yaml.safe_load(genie_path.read_text(encoding="utf-8")) or {}
        ) == document_hash(candidate)
        answers = json.loads(answers_path.read_text(encoding="utf-8")) if genie_fix_deployed and answers_path.is_file() else None
        checked_questions = check_questions(
            apply_answers(questions_now["questions"], answers),
            metric_view_fqn=metric_view_fqn,
            metric_view=candidate,
            run_query=lambda sql: spark.sql(sql).limit(ROW_LIMIT).collect(),
            definition_hash=document_hash(candidate),
            previous=questions_now,
        )
        save_questions(group_internal_path, {
            **questions_now, "questions": checked_questions, "definition_hash": document_hash(candidate),
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        print(f"Business questions: {sum(item.get('status') == 'ANSWERED' for item in checked_questions)} of "
              f"{len(checked_questions)} answerable")
except Exception as error:  # noqa: BLE001 - questions are reported, never a reason to fail the repair
    print(f"Business questions were not checked: {error}")

next_run_id = None
# Whether Genie Code was asked: the request says, after people's decisions held back the measures they kept.
genie_request_path = attempt_dir / "genie-request.json"
genie_was_needed = (
    (json.loads(genie_request_path.read_text(encoding="utf-8")).get("decision") or {}).get("use_genie", initial_evaluation["needs_genie"])
    if genie_request_path.is_file() else initial_evaluation["needs_genie"]
)
decision = next_attempt_decision(initial_evaluation, evaluation, genie_ran=genie_patch is not None)
stop_reason = None
if from_decisions:
    # People's decisions are applied once; nothing is retried automatically.
    status = "REGRESSION_REJECTED" if rolled_back else "DECISIONS_APPLIED"
elif evaluation["readiness"] == "READY":
    status = "READY"
elif genie_patch and genie_patch["status"] == "UNRESOLVABLE":
    status = "UNRESOLVABLE_AUTOMATICALLY"
elif genie_was_needed and genie_patch is None:
    status = "GENIE_OUTPUT_MISSING"
elif evaluation["readiness"] in {"BLOCKED_EVIDENCE", "REGRESSION_REJECTED"}:
    status = evaluation["readiness"]
elif not progress["measurable_improvement"]:
    status = "NO_PROGRESS"
elif attempt >= max_attempts:
    status = "EXHAUSTED"
elif not decision["retry"]:
    status = "UNRESOLVABLE_AUTOMATICALLY"
    stop_reason = decision["reason"]
else:
    status = "RETRYING"
    response = WorkspaceClient().jobs.run_now(
        job_id=repair_job_id,
        job_parameters={
            "group_path": str(group_path),
            "repair_series_id": repair_series_id,
            "attempt": str(attempt + 1),
            "max_attempts": str(max_attempts),
            "requested_by": requested_by,
        },
    )
    next_run_id = response.response.run_id if response.response else None

summary = {
    "schema_version": "1.0",
    "workflow_run_id": manifest["workflow_run_id"],
    "group_id": manifest["group_id"],
    "repair_series_id": repair_series_id,
    "attempt": attempt,
    "max_attempts": max_attempts,
    "status": status,
    "readiness": evaluation["readiness"],
    "coverage_before": initial_evaluation["coverage"],
    "coverage_after": evaluation["coverage"],
    "gates_before": initial_evaluation["gates"],
    "gates_after": evaluation["gates"],
    "policy": evaluation["policy"],
    "candidate_changed": changed,
    "candidate_hash_before": before_hash,
    "candidate_hash_after": candidate_hash,
    "failure_signature": evaluation["failure_signature"],
    "regressions": regressions,
    "rolled_back": rolled_back,
    "rollback_reason": rollback_reason,
    "progress": progress,
    "retry_decision": decision,
    "genie_decision": initial_evaluation.get("genie_decision"),
    "stop_reason": stop_reason,
    "next_run_id": next_run_id,
    "attempt_dir": str(attempt_dir),
}
if from_decisions:
    applied_ids = list(dict.fromkeys(str(operation.get("decision_id")) for operation in applied_patch.get("operations", [])))
    # Applied edits a changed or undone decision replaced, which this run put back.
    reverted_ids = [str(operation["reverts"]) for operation in applied_patch.get("operations", []) if operation.get("reverts")]
    # Requests Genie Code changed fields for: applied with the run, or rolled back with it.
    genie_built = [key for key, (edits, _left) in genie_results.items() if edits]
    current_decisions = load_decisions(group_path)  # Re-read: people may have decided more while this ran.
    save_decisions(group_path, record_outcome(
        current_decisions,
        applied=[*(applied_ids if not rolled_back else []), *approved_ids],
        rolled_back=[*applied_ids, *genie_built] if rolled_back else [],
        reverted=reverted_ids if not rolled_back else [],
        stale=applied_patch.get("stale_decisions") or {},
        genie=genie_results,
        run={"repair_series_id": repair_series_id, "attempt_dir": str(attempt_dir), "requested_by": requested_by,
             "rollback_reason": rollback_reason, "regressions": regressions[:20]},
    ))
    summary["mode"] = "decisions"
    summary["decisions_applied"] = [*(applied_ids if not rolled_back else []), *approved_ids]
    summary["genie_built"] = [] if rolled_back else genie_built
    summary["genie_asked"] = len(genie_results)
    # Genie Code's note on this Repair and recheck, shown once in the App.
    summary["genie_note"] = genie_note
# What Genie Code said about each field it was asked about in the automatic run: shown on the review items still
# open, as evidence. A Repair and recheck keeps the automatic run's notes (its own note is shown once).
previous_evaluation_path = group_internal_path / "evaluation.json"
previous_repair = (
    json.loads(previous_evaluation_path.read_text(encoding="utf-8")).get("repair") or {}
    if previous_evaluation_path.is_file() else {}
)
summary["genie_notes"] = (
    list(previous_repair.get("genie_notes") or []) if from_decisions
    else [note for note in (genie_patch or {}).get("field_notes") or [] if isinstance(note, dict) and note.get("field")]
)
summary["requested_by"] = requested_by or None
summary["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
write_json_artifact(summary, attempt_dir / "summary.json")
write_json_artifact(summary, group_internal_path / "repair" / "latest.json")
# The group's repair history, shown in the App under Repair and recheck (written the first time from earlier runs).


def job_url_for(run_id):
    return f"{WORKSPACE_URL}/jobs/{repair_job_id}/runs/{run_id}" if repair_job_id and run_id else None


record_run(group_internal_path, history_entry(
    summary, attempt_dir=str(attempt_dir), job_run_id=job_run_id, job_url=job_url_for(job_run_id),
    finished_at=summary["finished_at"], matched_before=matched_count(number_check_before),
    matched_after=matched_count(final_number_check),
), job_url_for, requesters(load_decisions(group_path)))
if changed and not rolled_back:
    (group_path / "metric-view.yaml").write_text(
        yaml.safe_dump(candidate, sort_keys=False, width=120), encoding="utf-8"
    )

evaluation_path = group_internal_path / "evaluation.json"
group_evaluation = json.loads(evaluation_path.read_text(encoding="utf-8")) if evaluation_path.is_file() else {}
group_evaluation["repair"] = summary
group_evaluation["status"] = "PASS_SEMANTIC_ONLY" if status == "READY" else "PARTIAL"
write_json_artifact(group_evaluation, evaluation_path)
final_result_path = group_internal_path / "final-result.json"
final_result = json.loads(final_result_path.read_text(encoding="utf-8")) if final_result_path.is_file() else {}
final_result.update(
    {
        "status": "PASS_SEMANTIC_ONLY" if status == "READY" else "PARTIAL",
        "repair_status": status,
        "repair_summary_path": str(attempt_dir / "summary.json"),
    }
)
write_json_artifact(final_result, final_result_path)

run_root = group_path.parents[1]
report_path = Path(manifest.get("report_path") or run_root / "reports" / "groups" / manifest["group_id"])
group_info = {
    "group_id": manifest["group_id"],
    "display_name": manifest.get("display_name") or manifest.get("group_name"),
    "source_system": source_system_of(manifest),
    "group_path": str(group_path),
    "internal_path": str(group_internal_path),
    "report_path": str(report_path),
    "source_summary_path": str(group_internal_path / "source-summary.json"),
}
group_mapping_path = group_path / "mapping.yaml"
group_review = build_group_review(
    group=group_info,
    final_result=final_result,
    evaluation=group_evaluation,
    # metric-view.yaml was rewritten above when the candidate changed, so it is the deployed definition.
    metric_view=yaml.safe_load((group_path / "metric-view.yaml").read_text(encoding="utf-8")),
    scorecard_evaluation=evaluation,
    group_mapping=yaml.safe_load(group_mapping_path.read_text(encoding="utf-8")) if group_mapping_path.is_file() else None,
    parity=load_parity(group_internal_path),
    decisions=load_decisions(group_path),
)
write_json_artifact(group_review, report_path / "migration-review.json")
(report_path / "migration-review.html").write_text(
    render_workflow_html({"workspace_url": WORKSPACE_URL, **build_workflow_review(workflow_run_id=manifest["workflow_run_id"], groups=[group_review])}),
    encoding="utf-8",
)
repair_review = build_repair_review(
    summary=summary, evaluation=evaluation, source=source_label(manifest), breakdown=group_review.get("measure_breakdown")
)
write_json_artifact(repair_review, report_path / "repair-review.json")
(report_path / "repair-review.html").write_text(render_repair_html(repair_review), encoding="utf-8")

reports_root = run_root / "reports"
available_group_reviews = []
for review_path in sorted((reports_root / "groups").glob("*/migration-review.json")):
    available_group_reviews.append(json.loads(review_path.read_text(encoding="utf-8")))
workflow_review = build_workflow_review(
    workflow_run_id=manifest["workflow_run_id"],
    groups=available_group_reviews or [group_review],
)
write_json_artifact(workflow_review, reports_root / "index.json")
(reports_root / "index.html").write_text(render_workflow_html({"workspace_url": WORKSPACE_URL, **workflow_review}), encoding="utf-8")
print("\n=== Deploy, Retest, Finalize ===")
print(format_notebook_result(summary))
displayHTML(render_volume_links_html(summary))
dbutils.notebook.exit(format_notebook_result(summary))
