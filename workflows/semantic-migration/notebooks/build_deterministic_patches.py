# Databricks notebook source
import json
from pathlib import Path

import yaml

from datasource_semantic_migration.decisions import decision_patch, genie_requests, load_decisions
from datasource_semantic_migration.metric_repair import (
    apply_metric_patch,
    build_deterministic_patch,
    document_hash,
    normalized_name,
)
from datasource_semantic_migration.notebook_results import format_notebook_result, render_volume_links_html
from datasource_semantic_migration.artifacts import write_json_artifact


for widget_name in ("attempt_dir", "group_path", "mode"):
    dbutils.widgets.text(widget_name, "")
attempt_dir = Path(dbutils.widgets.get("attempt_dir"))
# decisions: apply exactly what people decided (groups/<group>/decisions.json), and ask Genie Code only for the
# drafts they requested; otherwise automatic repair.
from_decisions = dbutils.widgets.get("mode").strip() == "decisions"
evaluation = json.loads((attempt_dir / "evaluation-summary.json").read_text(encoding="utf-8"))
candidate = yaml.safe_load((attempt_dir / "candidate-before.yaml").read_text(encoding="utf-8")) or {}

stale = {}
if from_decisions:
    decisions = load_decisions(Path(dbutils.widgets.get("group_path").rstrip("/")))
    patch, stale = decision_patch(decisions, candidate)
    # The decisions as they were applied, so the last step records the outcome on exactly these.
    write_json_artifact(decisions, attempt_dir / "decisions-applied.json")
    requested = genie_requests(decisions)
    scorecards = {
        normalized_name(name): card
        for card in evaluation.get("scorecards", [])
        for name in (card.get("target_name"), card.get("source_name"))
        if name
    }
    genie_findings = []
    for decision in requested:
        for measure in (decision.get("operation") or {}).get("measures") or decision.get("names") or []:
            card = scorecards.get(normalized_name(measure)) or {"source_name": measure, "target_name": measure, "failure_codes": []}
            genie_findings.append({
                **card, "repair_route": "GENIE_PATCH", "decision_id": decision.get("id"),
                "person_note": decision.get("note") or decision.get("label"),
            })
    needs_genie = bool(genie_findings)
    genie_summary = (
        f"Genie Code drafts a fix for {len(genie_findings)} measure(s) a person asked about; the draft is saved for "
        "review, not deployed." if needs_genie else "Genie not used: no person asked for a draft."
    )
else:
    patch = build_deterministic_patch(evaluation, candidate)
    genie_findings = [item for item in evaluation["blocking_findings"] if item.get("repair_route") == "GENIE_PATCH"]
    needs_genie = evaluation["needs_genie"]
    genie_summary = (evaluation.get("genie_decision") or {}).get("summary", "")
patched_candidate = apply_metric_patch(candidate, patch)
write_json_artifact({**patch, "stale_decisions": stale}, attempt_dir / "deterministic-patch.json")
(attempt_dir / "candidate-deterministic.yaml").write_text(
    yaml.safe_dump(patched_candidate, sort_keys=False, width=120), encoding="utf-8"
)
genie_request = {
    "schema_version": "1.0",
    "metric_view_fqn": evaluation["metric_view_fqn"],
    "candidate_before_path": str(attempt_dir / "candidate-before.yaml"),
    "deterministic_candidate_path": str(attempt_dir / "candidate-deterministic.yaml"),
    "scorecards_path": str(attempt_dir / "metric-scorecards.json"),
    "evaluation_path": str(attempt_dir / "evaluation-summary.json"),
    "genie_patch_path": str(attempt_dir / "genie-patch.json"),
    "genie_candidate_path": str(attempt_dir / "candidate-genie.yaml"),
    "findings": genie_findings,
    # Why each finding was sent to Genie instead of the deterministic patch.
    "decision": {"use_genie": needs_genie, "summary": genie_summary} if from_decisions else evaluation.get("genie_decision"),
}
write_json_artifact(genie_request, attempt_dir / "genie-request.json")
changed = document_hash(candidate) != document_hash(patched_candidate)
for key, value in {
    "repair_series_id": evaluation["repair_series_id"],
    "needs_genie": "true" if needs_genie else "false",
    "genie_reason": genie_summary,
    "genie_request_path": str(attempt_dir / "genie-request.json"),
    "genie_patch_path": str(attempt_dir / "genie-patch.json"),
    "genie_candidate_path": str(attempt_dir / "candidate-genie.yaml"),
}.items():
    dbutils.jobs.taskValues.set(key=key, value=value)
decision = evaluation.get("genie_decision") or {}
result = {
    "mode": "people's decisions" if from_decisions else "automatic repair",
    "readiness": evaluation["readiness"],
    "operation_count": len(patch["operations"]),
    "candidate_changed": changed,
    "needs_genie": needs_genie,
    "genie_decision": genie_summary,
    "sent_to_genie": [f"{item.get('source_name')}: {item.get('person_note') or ''}" for item in genie_findings]
    if from_decisions else [f"{item['measure']}: {item['why']}" for item in decision.get("genie_items", [])],
    "fixed_by_code": [f"{op.get('op')} {op.get('measure') or op.get('name') or ''}".strip() for op in patch["operations"]]
    if from_decisions else [f"{item['measure']}: {item['why']}" for item in decision.get("deterministic_items", [])],
    "stale_decisions": stale,
    "patch_path": str(attempt_dir / "deterministic-patch.json"),
}
print("\n=== Build Deterministic Patches ===")
print(format_notebook_result(result))
displayHTML(render_volume_links_html(result))
dbutils.notebook.exit(format_notebook_result(result))
