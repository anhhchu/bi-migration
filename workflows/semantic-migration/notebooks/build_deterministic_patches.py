# Databricks notebook source
import json
from pathlib import Path

import yaml

from datasource_semantic_migration.action_items import entry_names, left_out_for_genie
from datasource_semantic_migration.decisions import (
    decision_patch,
    decisions_for_genie,
    field_formulas,
    genie_requests,
    kept_fields,
    load_decisions,
    respect_decisions,
    set_aside_unlisted,
)
from datasource_semantic_migration.report_refresh import current_group_review
from datasource_semantic_migration.metric_repair import (
    apply_metric_patch,
    automatic_genie_findings,
    build_deterministic_patch,
    document_hash,
    normalized_name,
)
from datasource_semantic_migration.notebook_results import format_notebook_result, render_volume_links_html
from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.business_questions import current_questions, waiting_questions


for widget_name in ("attempt_dir", "group_path", "mode"):
    dbutils.widgets.text(widget_name, "")
attempt_dir = Path(dbutils.widgets.get("attempt_dir"))
# decisions: apply exactly what people decided (groups/<group>/decisions.json), and ask Genie Code only about the
# fields they asked it to build or fix; otherwise automatic repair.
from_decisions = dbutils.widgets.get("mode").strip() == "decisions"
evaluation = json.loads((attempt_dir / "evaluation-summary.json").read_text(encoding="utf-8"))
candidate = yaml.safe_load((attempt_dir / "candidate-before.yaml").read_text(encoding="utf-8")) or {}
group_path = Path(dbutils.widgets.get("group_path").rstrip("/"))
group_internal_path = group_path / "_internal"
if not (group_internal_path / "group-manifest.json").is_file():
    group_internal_path = group_path
manifest = json.loads((group_internal_path / "group-manifest.json").read_text(encoding="utf-8"))
datasource_ir_paths = [str(item["datasource_ir_path"]) for item in manifest.get("datasources") or [] if item.get("datasource_ir_path")]
# People's decisions, in both modes: decisions carry into a rebuilt group, and repair follows them.
decisions = load_decisions(group_path)
formulas = field_formulas([json.loads(Path(path).read_text(encoding="utf-8")) for path in datasource_ir_paths if Path(path).is_file()])
import_result_path = group_internal_path / "importbi-result.json"
import_result = json.loads(import_result_path.read_text(encoding="utf-8")) if import_result_path.is_file() else {}
# The import's reason for each field it left out, by name.
import_reasons = {
    normalized_name(name): str(entry.get("reason") or "")
    for entry in import_result.get("items_not_translated") or [] for name in entry_names(entry)
}

stale = {}
set_aside = []
if from_decisions:
    # Only what the App shows runs: a waiting decision whose item the review no longer lists (a rebuild replaced
    # the item) is set aside. The review is built now, so it counts decisions saved since the report was written.
    decisions, set_aside = set_aside_unlisted(decisions, current_group_review(group_path)["action_groups"])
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
                # What the answer asked for (Build State Alias for …), and the person's own note.
                "person_note": " ".join(filter(None, [(decision.get("operation") or {}).get("request"), decision.get("note")]))
                or decision.get("label"),
            })
    needs_genie = bool(genie_findings)
    genie_summary = (
        f"Genie Code works on {len(genie_findings)} field(s) people asked about; its changes stay only if every "
        "number that matched still matches." if needs_genie else "Genie Code not used: nobody asked it to build or fix a field."
    )
else:
    # The one automatic attempt: the code's safe rewrites, then Genie Code on every open issue a Metric View change
    # could settle, so people review only what is left, with Genie Code's note. A field a person decided to keep or
    # leave out is not repaired, by the code or by Genie Code.
    evaluation = respect_decisions(evaluation, decisions)
    patch = build_deterministic_patch(evaluation, candidate)
    genie_findings = automatic_genie_findings(evaluation.get("scorecards") or [], evaluation.get("blocking_findings") or [])
    known = {normalized_name(card.get(key)) for card in evaluation.get("scorecards") or [] for key in ("source_name", "target_name")}
    kept = kept_fields(decisions)
    # Fields the import left out that are not measures (a dimension such as State Alias): Genie Code may build them.
    for entry in import_result.get("items_not_translated") or []:
        if not left_out_for_genie(entry):
            continue
        for name in entry_names(entry):
            if normalized_name(name) in known or " ".join(name.split()).casefold() in kept:
                continue
            known.add(normalized_name(name))
            genie_findings.append({
                "source_name": name, "target_name": None, "failure_codes": ["LEFT_OUT_BY_IMPORT"],
                "repair_route": "GENIE_PATCH",
                "ask": ("The import left it out with a reason. Build it only if a Metric View can hold it without "
                        "changing any number; otherwise say why in your note."),
            })
    needs_genie = bool(genie_findings)
    names = ", ".join(str(item.get("source_name")) for item in genie_findings[:3]) + (", …" if len(genie_findings) > 3 else "")
    genie_summary = (
        f"Genie Code asked about {len(genie_findings)} field(s): {names}." if needs_genie
        else (evaluation.get("genie_decision") or {}).get("summary", "Genie Code not needed.")
    )
patched_candidate = apply_metric_patch(candidate, patch)
# Report questions waiting on a field Genie Code is asked about, or one the Metric View has now: the session that
# builds the field also writes their SQL. They never decide whether Genie Code runs.
questions_now = current_questions(group_internal_path)
waiting = waiting_questions(
    (questions_now or {}).get("questions") or [],
    [str(item.get(key)) for item in genie_findings for key in ("source_name", "target_name") if item.get(key)]
    + [str(item.get("name")) for key in ("dimensions", "measures") for item in patched_candidate.get(key) or [] if isinstance(item, dict)],
) if needs_genie else []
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
    # Each finding with its Tableau formula, when the datasource defines one.
    "findings": [
        {
            **item,
            **({"source_formula": formula} if (formula := formulas.get(
                " ".join(str(item.get("source_name") or item.get("target_name") or "").split()).casefold()
            )) else {}),
            **({"import_reason": reason} if (reason := import_reasons.get(normalized_name(item.get("source_name")))) else {}),
        }
        for item in genie_findings
    ],
    # What Genie Code reads besides the candidate: people's decisions on this group, which it follows, the Tableau
    # definitions, the Metric View's own measure definitions, the approved mapping, and the Databricks tables.
    "decisions": decisions_for_genie(decisions),
    "source_metric_ir_path": str(attempt_dir / "source-metric-ir.json"),
    "target_metric_ir_path": str(attempt_dir / "target-metric-ir.json"),
    "datasource_ir_paths": datasource_ir_paths,
    "mapping_path": str(group_path / "mapping.yaml"),
    "importbi_result_path": str(import_result_path),
    "target_profile_path": str(group_internal_path / "target-profile.json"),
    # Questions the reports answer that wait on a field: Genie Code writes SQL for those its candidate answers.
    "business_questions": waiting,
    "business_question_answers_path": str(attempt_dir / "business-question-answers.json"),
    # Why each finding was sent to Genie instead of the deterministic patch.
    "decision": (
        {"use_genie": needs_genie, "summary": genie_summary} if from_decisions
        else {**(evaluation.get("genie_decision") or {}), "use_genie": needs_genie, "summary": genie_summary}
    ),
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
    "business_questions_for_genie": len(waiting),
    "set_aside_decisions": [f"{', '.join(item.get('names') or [])}: {item.get('label')}" for item in set_aside],
    "patch_path": str(attempt_dir / "deterministic-patch.json"),
}
print("\n=== Build Deterministic Patches ===")
print(format_notebook_result(result))
displayHTML(render_volume_links_html(result))
dbutils.notebook.exit(format_notebook_result(result))
