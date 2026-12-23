from __future__ import annotations

from datetime import datetime, timezone
from html import escape
import json
import re
from pathlib import Path
from typing import Any

from .column_reads import column_reads, column_tables
from .sql_format import format_sql
from .measure_details import GATE_BUCKETS, STAGE_BUCKETS, bucket_refs, measure_breakdown, render_measure_details

from .decisions import removed_by_decision
from .metric_repair import current_evaluation, number_coverage
from .action_items import (
    hidden_unused_fields,
    build_action_groups,
    entry_field_count,
    entry_names,
    approximation_kind,
    plain_language,
    reconcile_import_exclusions,
)
from .business_questions import (
    DIGEST_FILE,
    FROM_IMPORT_FILE,
    QUESTIONS_FILE,
    dropped_questions,
    questions_dir,
    report_part,
    restated,
)
from .gate import build_gate, missing_extracts
from .repair_history import history_for_report, load_history, requesters, saved_runs
from .source_systems import fill_source, source_label, source_system_of
from .source_formulas import source_formulas
from .table_facts import table_facts
from .report_html import render_workflow_html  # noqa: F401  (re-exported for notebooks)
from .proposal_handoff import build_handoff
from .table_matching import OUTCOME_LABELS

# The shape of the group reports (migration-review.json, repair-review.json). Raise it whenever a report gains or
# changes a part the App reads; the App (client/src/lib/report-version.ts) offers to rebuild a report written by an
# older version. Reports before versions existed count as version 1.
REPORT_VERSION = 8


def build_grouping_review(
    *,
    workflow_run_id: str,
    groups_index_path: str,
    grouping_proposal_path: str,
    groups: list[dict[str, Any]],
    excluded_helpers: list[dict[str, Any]],
    migration_job_id: str | None = None,
    migration_job_url: str | None = None,
    run_folder: str | None = None,
    table_mapping_skipped: list[dict[str, Any]] | None = None,
    table_matches: list[dict[str, Any]] | None = None,
    unplaced_datasources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    handoff = build_handoff(
        workflow_run_id=workflow_run_id,
        run_folder=run_folder or workflow_run_id,
        migration_job_id=migration_job_id,
        migration_job_url=migration_job_url,
    )
    return {
        "schema_version": "1.0",
        "workflow_run_id": workflow_run_id,
        "status": "AWAITING_APPROVAL",
        "headline": (
            f"Review {len(groups)} proposed semantic group(s) before starting Metric View migration."
        ),
        "groups_index_path": groups_index_path,
        "grouping_proposal_path": grouping_proposal_path,
        "groups": groups,
        "excluded_helpers": excluded_helpers,
        # Mapping files and rows the run could not use, each with its file, place, and reason.
        "table_mapping_skipped": list(table_mapping_skipped or []),
        # Each datasource's Databricks tables and how they were found (table matching).
        "table_matches": list(table_matches or []),
        # Datasources the proposal did not place well: step 2 asks which group each belongs to.
        "unplaced_datasources": list(unplaced_datasources or []),
        "migration_job_id": migration_job_id,
        "migration_job_url": migration_job_url,
        "handoff": handoff,
        "next_step": (
            "After confirming memberships, targets, and group names, start the migration Job with "
            f"proposal_run_id={workflow_run_id} so it migrates exactly this proposal."
        ),
    }



def _table_match_row(item: dict[str, Any]) -> str:
    """One datasource's tables in the grouping review: the tables, how they were found, and the columns found."""
    tables = "".join(f"<code>{escape(str(table['table']))}</code><br>" for table in item.get("tables") or []) or "—"
    if item.get("alternatives"):
        tables += f"<small>Also possible: {escape(', '.join(item['alternatives'][:3]))}</small>"
    outcome = OUTCOME_LABELS.get(str(item.get("outcome")), str(item.get("outcome")))
    return (
        f"<tr><td>{escape(str(item.get('datasource_name') or ''))}</td><td>{tables}</td>"
        f"<td>{escape(outcome)}<br><small>{escape(str(item.get('reason') or ''))}</small></td>"
        f"<td>{item.get('covered_count', 0)} of {item.get('column_count', 0)}</td></tr>"
    )


def render_grouping_review_html(review: dict[str, Any]) -> str:
    sections = []
    for group in review["groups"]:
        datasource_rows = "".join(
            f"<tr><td>{escape(item['name'])}</td><td>{escape(item['file'])}</td>"
            f"<td>{escape(item.get('data', '—'))}</td><td>{escape(item['role'])}</td></tr>"
            for item in group["datasources"]
        ) or "<tr><td colspan='4'>No datasources recorded.</td></tr>"
        target_rows = "".join(f"<li><code>{escape(table)}</code></li>" for table in group["target_tables"])
        sections.append(
            f"<section><div class='section-head'><div><p class='eyebrow'>Group {group['group_index'] + 1}</p>"
            f"<h2>{escape(group['group_name'])}</h2></div><span class='badge'>{escape(group['status'])}</span></div>"
            "<h3>Datasource membership</h3><table><thead><tr><th>Datasource</th><th>File</th><th>Data</th><th>Role</th>"
            f"</tr></thead><tbody>{datasource_rows}</tbody></table><h3>Approved target tables</h3>"
            f"<ul>{target_rows or '<li>No approved targets.</li>'}</ul>"
            f"<p><strong>Candidate:</strong> <code>{escape(group['candidate_metric_view'])}</code></p></section>"
        )
    helper_rows = "".join(
        f"<tr><td><code>{escape(str(item.get('datasource_id', '—')))}</code></td>"
        f"<td>{escape(str(item.get('reason', '—')))}</td></tr>"
        for item in review["excluded_helpers"]
    ) or "<tr><td colspan='2'>No ungrouped UI helpers.</td></tr>"
    skipped = review.get("table_mapping_skipped") or []
    skipped_html = (
        "<section><h2>Left out of the table mapping</h2><p class='muted'>These files or rows could not be used, so "
        "they were left out. Fix them in the mapping files and propose again if a datasource is missing its tables."
        "</p><table><thead><tr><th>File</th><th>Where</th><th>Reason</th></tr></thead><tbody>"
        + "".join(
            f"<tr><td>{escape(str(item.get('file') or '—'))}</td><td>{escape(str(item.get('where') or '—'))}</td>"
            f"<td>{escape(str(item.get('reason') or ''))}</td></tr>"
            for item in skipped
        )
        + "</tbody></table></section>"
        if skipped
        else ""
    )
    unplaced = review.get("unplaced_datasources") or []
    unplaced_html = (
        "<section><h2>Not in a group yet</h2><p class='muted'>Genie Code could not place these datasources. Step 2 "
        "asks which group each belongs to; the other groups do not wait for them.</p><table><thead><tr>"
        "<th>Datasource</th><th>File</th><th>Why</th></tr></thead><tbody>"
        + "".join(
            f"<tr><td>{escape(str(item.get('datasource_name') or item.get('datasource_id')))}</td>"
            f"<td>{escape(Path(str(item.get('source_path') or '')).name or '—')}</td>"
            f"<td>{escape(str(item.get('reason') or ''))}</td></tr>"
            for item in unplaced
        )
        + "</tbody></table></section>"
        if unplaced
        else ""
    )
    matches = review.get("table_matches") or []
    matches_html = (
        "<section><h2>Databricks tables for each datasource</h2><p class='muted'>Found from the table list by column "
        "names. Genie Code decides the columns, joins, and grain when it builds each Metric View.</p><table><thead><tr>"
        "<th>Datasource</th><th>Tables</th><th>How</th><th>Columns found</th></tr></thead><tbody>"
        + "".join(_table_match_row(item) for item in matches)
        + "</tbody></table></section>"
        if matches
        else ""
    )
    migration_job_id = review.get("migration_job_id")
    migration_job_url = review.get("migration_job_url") or (f"/jobs/{migration_job_id}" if migration_job_id else None)
    migration_link = (
        f"<a class='button' href='{escape(str(migration_job_url), quote=True)}' target='_blank' "
        "rel='noopener noreferrer'>Open migration Job</a>"
        if migration_job_url
        else ""
    )
    handoff = review.get("handoff") or build_handoff(
        workflow_run_id=review["workflow_run_id"],
        run_folder=review["workflow_run_id"],
        migration_job_id=migration_job_id,
        migration_job_url=migration_job_url,
    )
    ui_steps = "".join(f"<li>{escape(step)}</li>" for step in handoff["jobs_ui_steps"])
    handoff_html = (
        "<div class='next'><strong>Approve this proposal</strong>"
        "<p>Confirm the group membership and target tables below, then start the migration Job for this exact run.</p>"
        f"<p class='run-id'>proposal_run_id <code>{escape(handoff['proposal_run_id'])}</code>"
        f"<span>Run folder <code>{escape(handoff['run_folder'])}</code></span></p>"
        f"<h3>In the Jobs UI</h3><ol>{ui_steps}</ol>"
        f"<h3>From the Databricks CLI</h3><pre>{escape(handoff['cli_command'])}</pre>"
        f"<p class='muted'>{escape(handoff['automatic_resolution'])} "
        "Each proposal can be migrated once; use force_rerun=true only to migrate it again deliberately.</p>"
        f"{migration_link}</div>"
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>Semantic grouping review</title>"
        "<style>body{font:14px system-ui;margin:0;background:#f5f6f7;color:#0b2026}main{max-width:1100px;margin:auto;padding:32px}"
        "h1{font-size:30px;margin:4px 0}h2{font-size:20px;margin:4px 0}h3{margin-top:24px}.eyebrow{color:#5d6b70;text-transform:uppercase;font-weight:700;letter-spacing:.08em}"
        "section{background:white;border:1px solid #dce0e2;border-radius:8px;padding:20px;margin-top:18px}.section-head{display:flex;justify-content:space-between;gap:24px}"
        ".badge{font-weight:700;color:#b52815}table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #e7e9ea;padding:9px;text-align:left;vertical-align:top}"
        "th{background:#f7f8f9}code{overflow-wrap:anywhere}.next{border-left:4px solid #ff3621;padding:16px;background:white;margin:24px 0}"
        ".button{display:inline-block;margin-top:12px;padding:9px 14px;border-radius:4px;background:#ff3621;color:white;text-decoration:none;font-weight:700}"
        ".run-id{font-size:16px}.run-id code{font-size:18px;font-weight:700}.run-id span{margin-left:18px;color:#5d6b70;font-size:13px}"
        "pre{background:#0b2026;color:white;padding:12px;border-radius:4px;overflow-x:auto;white-space:pre-wrap;word-break:break-all}"
        ".muted{color:#5d6b70}</style>"
        "</head><body><main>"
        f"<p class='eyebrow'>Workflow {escape(review['workflow_run_id'])}</p><h1>Review semantic groups</h1>"
        f"<p>{escape(review['headline'])}</p>{handoff_html}{unplaced_html}{skipped_html}{matches_html}{''.join(sections)}"
        f"<section><h2>Excluded UI helpers</h2><table><thead><tr><th>Datasource ID</th><th>Reason</th></tr>"
        f"</thead><tbody>{helper_rows}</tbody></table></section></main></body></html>\n"
    )


def _is_technical_untranslated(item: dict[str, Any]) -> bool:
    reason = item.get("reason", "").casefold()
    return "hidden relationship key" in reason or "generated ui field" in reason


def _created_items(value: Any) -> tuple[int, list[str]]:
    """Count and names for a created-items field; the import may record a list of names or only a count."""
    if isinstance(value, bool):
        return 0, []
    if isinstance(value, int):
        return value, []
    names = [str(name) for name in value or []]
    return len(names), names


def _action(action_id: str, priority: str, title: str, description: str, items: list[str]) -> dict[str, Any]:
    return {
        "action_id": action_id,
        "priority": priority,
        "title": title,
        "description": description,
        "items": items,
    }


def _group_datasource_irs(group: dict[str, Any]) -> list[dict[str, Any]]:
    """The group's parsed datasources, through its manifest, when the files can be read here (in a Job)."""
    manifest_path = Path(str(group.get("internal_path") or "")) / "group-manifest.json"
    if not group.get("internal_path") or not manifest_path.is_file():
        return []
    irs = []
    for datasource in json.loads(manifest_path.read_text(encoding="utf-8")).get("datasources") or []:
        path = Path(str(datasource.get("datasource_ir_path") or ""))
        if datasource.get("datasource_ir_path") and path.is_file():
            irs.append(json.loads(path.read_text(encoding="utf-8")))
    return irs


def _read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None


def _group_metric_irs(group: dict[str, Any]) -> list[dict[str, Any]]:
    """The group's datasources' metric IR (each source measure with its formula), through its manifest, when the files
    can be read here (in a Job)."""
    manifest_path = Path(str(group.get("internal_path") or "")) / "group-manifest.json"
    if not group.get("internal_path") or not manifest_path.is_file():
        return []
    irs = []
    for datasource in json.loads(manifest_path.read_text(encoding="utf-8")).get("datasources") or []:
        path = Path(str(datasource.get("metric_ir_path") or ""))
        if datasource.get("metric_ir_path") and path.is_file():
            irs.append(json.loads(path.read_text(encoding="utf-8")))
    return irs


def _group_target_profile(group: dict[str, Any]) -> dict[str, Any] | None:
    """The group's target profile (each mapped table's columns), when it can be read here (in a Job)."""
    path = Path(str(group.get("internal_path") or "")) / "target-profile.json"
    return json.loads(path.read_text(encoding="utf-8")) if group.get("internal_path") and path.is_file() else None


def build_group_review(
    *,
    group: dict[str, Any],
    final_result: dict[str, Any],
    evaluation: dict[str, Any],
    metric_view: dict[str, Any] | None = None,
    scorecard_evaluation: dict[str, Any] | None = None,
    group_mapping: dict[str, Any] | None = None,
    parity: dict[str, Any] | None = None,
    decisions: dict[str, Any] | None = None,
    datasource_irs: list[dict[str, Any]] | None = None,
    target_profile: dict[str, Any] | None = None,
    repair_history: dict[str, Any] | None = None,
    business_questions: dict[str, Any] | None = None,
    dropped: dict[str, dict[str, Any]] | None = None,
    metric_irs: list[dict[str, Any]] | None = None,
    questions_import: dict[str, Any] | None = None,
    source_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """metric_irs are the group's datasources' metric IR, read from the group manifest when not given (Jobs): each
    measure's formula as people read it comes from them. repair_history is the group's _internal/repair/history.json, read from the group's internal folder when not
    given (Jobs); business_questions (the checked report questions, business-questions/questions.json) and dropped
    (the questions people dropped, by id) likewise. parity is the latest number check result for the group (parity-results.json), when one ran; decisions are
    people's decisions on its action items (groups/<group>/decisions.json). datasource_irs are the group's parsed
    datasources; read from the group manifest when not given (Jobs), so hidden unused fields are handled.
    target_profile (the mapped tables' columns) is read from the group's internal folder when not given; with the
    datasources and the Metric View it says which Databricks column each BI column reads."""
    if datasource_irs is None:
        datasource_irs = _group_datasource_irs(group)
    # The group's source summary says which datasources have an extract to compare with (read here in Jobs).
    if source_summary is None:
        summary_path = group.get("source_summary_path") or (
            Path(str(group["internal_path"])) / "source-summary.json" if group.get("internal_path") else None
        )
        source_summary = _read_json_file(Path(str(summary_path))) if summary_path else None
    if target_profile is None:
        target_profile = _group_target_profile(group)
    if metric_irs is None:
        metric_irs = _group_metric_irs(group)
    if repair_history is None and group.get("internal_path") and Path(str(group["internal_path"])).is_dir():
        # Before any run records history, the runs the group saved (the App adds their links).
        repair_history = load_history(str(group["internal_path"])) or {
            "runs": saved_runs(str(group["internal_path"]), lambda _run_id: None, requesters(decisions))
        }
    if business_questions is None and group.get("internal_path"):
        questions_path = questions_dir(str(group["internal_path"])) / QUESTIONS_FILE
        business_questions = json.loads(questions_path.read_text(encoding="utf-8")) if questions_path.is_file() else None
    # questions_import is the import's questions and the report digest ({"from_import", "digest"}), read from the
    # group's internal folder when not given (Jobs): questions that wait on a field are stated again from them.
    if questions_import is None and group.get("internal_path"):
        folder = questions_dir(str(group["internal_path"]))
        questions_import = {
            "from_import": _read_json_file(folder / FROM_IMPORT_FILE),
            "digest": _read_json_file(folder / DIGEST_FILE),
        }
    if business_questions and questions_import:
        business_questions = restated(
            business_questions, questions_import.get("from_import"), questions_import.get("digest"), metric_view
        )
    source = source_label(group)
    agent_result = evaluation.get("agent_result") or {}
    measure_expressions = {
        str(item.get("name")): str(item.get("expr", "")).strip()
        for item in (metric_view or {}).get("measures", [])
        if item.get("name")
    }
    dimension_count, dimensions = _created_items(agent_result.get("dimensions_created"))
    measure_count, measures = _created_items(agent_result.get("measures_created"))
    parameter_count, parameters = _created_items(agent_result.get("parameters_created"))
    # A result rebuilt from the catalog cannot know which source fields were left out.
    untranslated_known = agent_result.get("status") != "RECOVERED_FROM_CATALOG"
    untranslated = agent_result.get("items_not_translated", [])
    business_untranslated = [item for item in untranslated if not _is_technical_untranslated(item)]
    technical_exclusions = [item for item in untranslated if _is_technical_untranslated(item)]
    approximations = agent_result.get("approximations", [])
    findings = evaluation.get("findings", [])
    blocking_findings = [item for item in findings if item.get("severity") == "ERROR"]
    warning_findings = [item for item in findings if item.get("severity") == "WARNING"]
    repair = evaluation.get("repair") or {}
    translated_count = dimension_count + measure_count

    actions = []
    external_fields = sorted(
        {
            item.get("calculation_name", item.get("message", "External datasource reference"))
            for item in blocking_findings
            if item.get("code") == "EXTERNAL_DATASOURCE_REFERENCE"
        }
    )
    if external_fields:
        actions.append(
            _action(
                "map_external_datasource",
                "BLOCKING",
                "Map or explicitly exclude external datasource calculations",
                "Add the referenced datasource and its approved Databricks target to the input contract, or record an intentional exclusion before rerunning.",
                external_fields,
            )
        )
    other_blocking = [
        item.get("calculation_name") or item.get("code", "Blocking finding")
        for item in blocking_findings
        if item.get("code") != "EXTERNAL_DATASOURCE_REFERENCE"
    ]
    if other_blocking:
        actions.append(
            _action(
                "resolve_blocking_findings",
                "BLOCKING",
                "Resolve blocking semantic findings",
                "Correct the approved mapping or candidate definition, then rerun evaluation.",
                sorted(other_blocking),
            )
        )
    aggregation_items = sorted(
        {
            item.get("calculation_name", "Unnamed calculation")
            for item in warning_findings
            if item.get("code") == "AGGREGATION_REQUIRES_COMPILATION"
        }
    )
    # Measures built from other measures (MEASURE(...)) inherit their aggregation; only raw ones need a check.
    aggregation_items = [
        name for name in aggregation_items if "MEASURE(" not in measure_expressions.get(name, "").upper()
    ]
    # SUM is the BI tools' default for numeric fields, so only other aggregations need a person.
    aggregations_needing_review = [
        name for name in aggregation_items if not re.match(r"^\s*SUM\s*\(", measure_expressions.get(name, ""), re.IGNORECASE)
    ]
    if aggregations_needing_review:
        aggregation_action = _action(
            "confirm_aggregations",
            "REVIEW",
            "Check how these measures are totalled",
            f"In {source} these formulas are calculated per row, and each report decides how to total them. "
            "A Metric View must fix one way to total each measure, so the workflow chose one (shown below). "
            "If a choice matches how your reports total the field, no action is needed.",
            aggregations_needing_review,
        )
        aggregation_action["details"] = [
            {"name": name, "expression": measure_expressions.get(name) or "Expression not recorded"}
            for name in aggregations_needing_review
        ]
        aggregation_action["how_to_fix"] = (
            f"To change one, edit that measure's expr in {group['group_path']}/metric-view.yaml "
            "(for example SUM to AVG), then run the Datasource semantic repair Job with "
            f"group_path={group['group_path']}. Repair redeploys the Metric View and re-checks it."
        )
        actions.append(aggregation_action)
    value_approximations = [item for item in approximations if approximation_kind(item) in {"shown", "built"}]
    if value_approximations:
        actions.append(
            _action(
                "review_approximations",
                "REVIEW",
                "Review values that look different",
                "These fields' values look different from the source, for example a number shown as text or Yes/No for a "
                "boolean. Keep each one if reports can use it this way, or remove it and let the dashboard format the value.",
                [item.get("name", "Unnamed approximation") for item in value_approximations],
            )
        )
    # Which Databricks column each BI column reads, as Genie Code built the Metric View; the App's table mapping form
    # starts from it, and a left-out item about one of those columns goes to the table mapping.
    reads = column_reads(metric_view, datasource_irs, target_profile)
    # The Databricks table of each column the Metric View reads: a mapping item names the table to change.
    tables_of_columns = column_tables(metric_view, target_profile)
    # Measures the import left out on purpose (with a reason) are not missing-measure failures.
    scorecard_evaluation = reconcile_import_exclusions(scorecard_evaluation, business_untranslated)
    action_groups = build_action_groups(
        scorecard_evaluation=scorecard_evaluation,
        evaluation_findings=findings,
        business_untranslated=business_untranslated,
        approximations=approximations,
        aggregation_items=[
            {"name": name, "expression": measure_expressions.get(name, "")}
            for name in aggregation_items
        ],
        group_mapping=group_mapping,
        repair=repair,
        has_candidate=bool(final_result.get("metric_view_fqn")),
        source=source,
        parity=parity,
        metric_view=metric_view,
        decisions=decisions,
        hidden_fields=hidden_unused_fields(datasource_irs),
        column_reads=reads,
        column_tables=tables_of_columns,
    )
    # Dashboard-only items are not part of the model, so they do not lower semantic coverage.
    human_untranslated = action_groups.pop("_needs_people")
    # Count fields, not entries: one entry such as "Profit, Margin" leaves out two fields.
    untranslated_field_count = entry_field_count(human_untranslated)
    semantic_item_count = translated_count + untranslated_field_count
    coverage_percent = (
        round(100 * translated_count / semantic_item_count, 1) if semantic_item_count else 0.0
    ) if untranslated_known else None
    # The gate counts only findings that still have an open action item: a measure a person removed, a match in the
    # latest number check, or a settled decision closes it, as it does in the action items.
    open_names = {
        " ".join(str(name).split()).casefold()
        for group in action_groups["groups"] for item in group["items"] for name in item.get("names") or [item["title"]]
    }

    def still_open(finding: dict[str, Any]) -> bool:
        names = {" ".join(str(finding.get(key) or "").split()).casefold() for key in ("source_name", "target_name")} - {""}
        return bool(names & open_names)

    # Measures people removed after the evaluation ran are left out on purpose, and a measure the latest number check
    # matches is not a value mismatch, whatever the evaluation said then; coverage and gates follow today's rules.
    gate_evaluation = current_evaluation(scorecard_evaluation, parity, removed_by_decision(decisions))
    if gate_evaluation:
        gate_evaluation = {
            **gate_evaluation,
            "blocking_findings": [item for item in gate_evaluation.get("blocking_findings", []) if still_open(item)],
        }
        gate_evaluation["gates"] = {
            **(gate_evaluation.get("gates") or {}), "blocking_finding_count": not gate_evaluation["blocking_findings"],
        }
    # Items people accepted as not migrated are settled for the gate; they still count as not migrated in coverage.
    accepted = {" ".join(str(name).split()).casefold() for item in action_groups.get("decided") or [] for name in item.get("names") or []}
    gate_untranslated = [
        entry for entry in human_untranslated
        if not all(" ".join(name.split()).casefold() in accepted for name in (entry_names(entry) or ["unnamed"]))
    ]
    gate = build_gate(
        extract_gaps=missing_extracts(source_summary),
        has_candidate=bool(final_result.get("metric_view_fqn")),
        repair=repair,
        scorecard_evaluation=gate_evaluation,
        metric_view=metric_view,
        group_mapping=group_mapping,
        untranslated=gate_untranslated,
        review_actions=[
            {
                "priority": "BLOCKING" if any(item["blocking"] for item in design) else "REVIEW",
                "title": action_group["label"],
                # What blocks, by name: the Design stage says it.
                "blocking_names": [
                    name for item in design if item["blocking"] for name in (item.get("names") or [item["title"]])
                ],
            }
            for action_group in action_groups["groups"]
            # Business decisions are reported under Translation and numbers under Parity; Design covers
            # expressions, data, and access.
            if (design := [item for item in action_group["items"] if item.get("stage") == "design"])
        ],
        source=source,
        parity=parity,
    )
    readiness = {"BLOCKED": "BLOCKED", "NEEDS_REVIEW": "NEEDS_REVIEW", "CHECKS_PENDING": "NEEDS_REVIEW"}.get(
        gate["status"], "READY"
    )
    headline = gate["headline"]
    # The measures behind every count: each release-gate stage opens into the measures it counts and why.
    breakdown = measure_breakdown(
        ((gate_evaluation or scorecard_evaluation or evaluation) or {}).get("scorecards") or [],
        parity=parity,
        reasons={name: str(entry.get("reason") or "") for entry in untranslated for name in entry_names(entry)},
        source=source,
        parameters=(metric_view or {}).get("parameters"),
        formulas=source_formulas(metric_irs),
    )
    for stage in gate["stages"]:
        if stage["key"] in STAGE_BUCKETS and breakdown:
            stage["details"] = bucket_refs(STAGE_BUCKETS[stage["key"]], breakdown)
    group_path = group["group_path"]
    internal_path = group.get("internal_path") or f"{group_path}/_internal"
    report_path = group.get("report_path")
    return _display_sql({
        "report_version": REPORT_VERSION,
        # When the report was built: the App shows mapping changes saved since as waiting for a rebuild.
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "group_id": group["group_id"],
        "display_name": group.get("display_name"),
        "source_system": source_system_of(group),
        "parity": {"summary": (parity or {}).get("summary"), "outcomes": (parity or {}).get("outcomes", [])} if parity else None,
        "status": final_result["status"],
        "readiness": readiness,
        "headline": headline,
        "candidate": {
            "metric_view_fqn": final_result.get("metric_view_fqn"),
            "definition_path": f"{group_path}/metric-view.yaml",
            "sql_definition_path": f"{group_path}/metric-view.sql",
        },
        "coverage": {
            "semantic_coverage_percent": coverage_percent,
            "dimensions_created": dimension_count,
            "measures_created": measure_count,
            "parameters_created": parameter_count,
            "business_items_not_translated": untranslated_field_count,
            "technical_items_excluded": len(technical_exclusions),
            "dimension_names": dimensions,
            "measure_names": measures,
            "parameters": parameters,
        },
        "validation": agent_result.get("validation", {}),
        "blocking_findings": blocking_findings,
        "warning_findings": warning_findings,
        "items_not_translated": business_untranslated,
        "technical_exclusions": technical_exclusions,
        "approximations": approximations,
        "recommended_actions": actions,
        "gate": gate,
        "measure_breakdown": breakdown,
        "action_groups": action_groups,
        # Every run of the repair Job on this group, newest first.
        "repair_history": history_for_report(repair_history),
        # The questions the BI reports answer, each with its SQL and whether it runs on the Metric View.
        "business_questions": report_part(business_questions, dropped if dropped is not None else dropped_questions(group_path)),
        "column_reads": reads,
        # Each table the Metric View reads: rows, key, versions, and the BI fields each column gives.
        "tables": table_facts(target_profile, reads),
        "notes": agent_result.get("notes", []),
        "repair": repair,
        "report_path": report_path,
        "artifacts": {
            "source_summary": group.get("source_summary_path"),
            "mapping": f"{group_path}/mapping.yaml",
            "target_profile": f"{internal_path}/target-profile.json",
            "import_prompt": f"{internal_path}/importbi-prompt.md",
            "import_result": f"{internal_path}/importbi-result.json",
            "evaluation": final_result.get("evaluation_path"),
            "final_result": f"{internal_path}/final-result.json",
            "repair_latest": f"{internal_path}/repair/latest.json",
        },
    })


def build_workflow_review(*, workflow_run_id: str, groups: list[dict[str, Any]]) -> dict[str, Any]:
    blocking = sum(group["readiness"] == "BLOCKED" for group in groups)
    ready = sum(group["readiness"] == "READY" for group in groups)
    needs_review = sum(group["readiness"] == "NEEDS_REVIEW" for group in groups)
    status = "READY" if groups and ready == len(groups) else "ACTION_REQUIRED" if blocking else "REVIEW_REQUIRED"
    actions = [
        {**action, "group_id": group["group_id"]}
        for group in groups
        for action in group["recommended_actions"]
    ]
    return {
        "schema_version": "1.0",
        "workflow_run_id": workflow_run_id,
        "status": status,
        "headline": (
            f"{len(groups)} semantic group(s) evaluated: {ready} ready, {needs_review} need review, {blocking} blocked."
        ),
        "totals": {
            "semantic_groups": len(groups),
            "candidates_created": sum(bool(group["candidate"]["metric_view_fqn"]) for group in groups),
            "ready": ready,
            "needs_review": needs_review,
            "blocked": blocking,
            "dimensions_created": sum(group["coverage"]["dimensions_created"] for group in groups),
            "measures_created": sum(group["coverage"]["measures_created"] for group in groups),
            "business_items_not_translated": sum(
                group["coverage"]["business_items_not_translated"] for group in groups
            ),
            "approximations": sum(len(group["approximations"]) for group in groups),
            "actions": sum(
                group["action_groups"]["blocking_count"] + group["action_groups"]["review_count"]
                if group.get("action_groups")
                else len(group["recommended_actions"])
                for group in groups
            ),
        },
        "recommended_actions": actions,
        "groups": groups,
    }


METRIC_STATUS_GUIDE = {
    "PASS_SEMANTIC_ONLY": {
        "meaning": "The target measure exists and passed structural semantic checks.",
        "limitation": "This does not prove numeric parity with {source} source data.",
    },
    "FAILED_SEMANTICS": {
        "meaning": "The target measure is missing or its definition conflicts with known {source} semantics.",
        "limitation": "No claim about numeric values is made because the definition is not yet valid.",
    },
    "FAILED_SEMANTIC": {
        "meaning": "Alias of FAILED_SEMANTICS used by older artifacts.",
        "limitation": "The metric definition requires repair before value comparison.",
    },
    "FAILED_VALUE": {
        "meaning": "The target measure exists, but its generated Metric View query failed.",
        "limitation": "Inspect the recorded SQL and engine error; this is not necessarily a numeric mismatch.",
    },
    "BLOCKED_UNRESOLVED_MAPPING": {
        "meaning": "The {source} calculation depends on a datasource or field absent from the approved mapping.",
        "limitation": "Automatic repair cannot invent an approved target.",
    },
    "EXCLUDED_UNSUPPORTED": {
        "meaning": "The source item is intentionally excluded under a governed unsupported-item disposition.",
        "limitation": "It counts as governed, but not translated or evidenced.",
    },
    "EXCLUDED_BY_IMPORT": {
        "meaning": "The import left this measure out on purpose and gave a reason.",
        "limitation": "It counts as governed, not translated. A person decides whether leaving it out is acceptable.",
    },
    "EXCLUDED_BY_DECISION": {
        "meaning": "A person removed this measure from the Metric View (for example to rebuild it in the dashboard).",
        "limitation": "It counts as governed, not translated; the decision is listed under Decided.",
    },
}

FAILURE_CODE_GUIDE = {
    "QUERY_NOT_RUN": {
        "meaning": "The target measure exists, but its test query has no recorded result.",
        "action": "Run the Datasource semantic repair Job again. An unverified measure does not count as passing.",
    },
    "DUPLICATE_MEASURE_NAME": {
        "meaning": "Two datasources in the group define a measure with this name differently.",
        "action": "Decide which definition is authoritative or rename one in metric-view.yaml, then rerun repair.",
    },
    "EXCLUDED_WITH_REASON": {
        "meaning": "The import left this {source} measure out on purpose; its reason is listed with the items not migrated.",
        "action": "Accept it as not migrated, rebuild it in the dashboard, or build it as a SQL view. Repair does not retry it.",
    },
    "MISSING_TARGET_MEASURE": {
        "meaning": "This {source} measure has no matching measure in the Metric View.",
        "action": (
            "Automatic repair asks Genie to add it. If it is still missing, add the measure to "
            "groups/<group>/metric-view.yaml and run the Datasource semantic repair Job, or accept it as not migrated."
        ),
    },
    "NEEDS_SEMANTIC_TRANSLATION": {
        "meaning": "The formula could not be translated by rule, so it needs Genie or a person to translate it.",
        "action": (
            "Automatic repair tries Genie first. If that fails, write the equivalent SQL expression in "
            "groups/<group>/metric-view.yaml and run the Datasource semantic repair Job."
        ),
    },
    "AGGREGATION_MISMATCH": {
        "meaning": (
            "The Metric View totals this measure differently from {source}: either it has no aggregate at all, "
            "or it uses a different one (for example SUM where {source} uses AVG or COUNTD)."
        ),
        "action": (
            "Repair rewrites a single aggregate of one column automatically. Otherwise use the aggregate {source} "
            "uses in groups/<group>/metric-view.yaml, then run the Datasource semantic repair Job."
        ),
    },
    "MEASURE_QUERY_FAILED": {
        "meaning": "Running SELECT MEASURE(...) on the Metric View returned an error; the error text is shown with it.",
        "action": (
            "Common causes: a column renamed or missing in the mapped table, no SELECT permission on the table, "
            "or a type mismatch. Fix the table or mapping (then propose again), or fix the expression in "
            "groups/<group>/metric-view.yaml and run the Datasource semantic repair Job."
        ),
    },
    "EXTERNAL_DATASOURCE_UNMAPPED": {
        "meaning": "The calculation uses a field from another {source} datasource that table-mapping.yaml does not map.",
        "action": "Add that datasource's tables to table-mapping.yaml, then run Propose semantic groups again.",
    },
    "DEPENDS_ON_UNSUPPORTED": {
        "meaning": (
            "The calculation is built on one a Metric View cannot hold: a {source} table calculation (INDEX, "
            "WINDOW_MAX) or an item the import left out. Translating it on its own cannot work."
        ),
        "action": "Rebuild it in the dashboard together with what it depends on, or accept it as not migrated.",
    },
    "UNSUPPORTED_METRIC_SHAPE": {
        "meaning": (
            "The calculation uses a {source} feature with no Metric View equivalent, such as a table calculation "
            "(INDEX, RUNNING_SUM) that depends on the worksheet layout."
        ),
        "action": "No fix in the Metric View. Rebuild it in the dashboard or a SQL view, or accept it as not migrated.",
    },
}

COVERAGE_GATE_GUIDE = {
    "translation_coverage": {
        "label": "Translation Coverage",
        "numerator": "translated_metric_count",
        "denominator": "translatable_metric_count",
        "threshold": "overall_metric_translation_coverage",
        "definition": "{source} measures that are in the Metric View. Measures left out on purpose don't count.",
    },
    "governed_disposition_coverage": {
        "label": "Governed Disposition Coverage",
        "numerator": "governed_metric_count",
        "denominator": "source_business_metric_count",
        "threshold": "governed_disposition_coverage",
        "definition": "Every {source} measure is in the Metric View or left out with a reason.",
    },
    "evidence_coverage": {
        "label": "Evidence Coverage",
        "numerator": "evidenced_metric_count",
        "denominator": "evidence_candidate_count",
        "threshold": "retained_metric_evidence_coverage",
        "definition": "Measures in the Metric View that pass the checks.",
    },
    "measure_queryability": {
        "label": "Measure Queryability",
        "numerator": "query_pass_count",
        "denominator": "query_candidate_count",
        "threshold": "measure_queryability",
        "definition": "Measures whose query runs.",
    },
}
NUMBER_PARITY_GATE = {
    "label": "Number Parity",
    "definition": "Measures whose numbers match {source}.",
}


def _number_parity_gate(before: dict[str, Any], after: dict[str, Any], source: str) -> dict[str, Any] | None:
    """The Number Parity gate from the number check counts in coverage, or None for older runs without them."""
    if "number_compared_count" not in after:
        return None
    guide = fill_source(NUMBER_PARITY_GATE, source)

    def formula(coverage: dict[str, Any]) -> str:
        compared = int(coverage.get("number_compared_count", 0))
        not_compared = int(coverage.get("number_not_compared_count", 0))
        text = f"{int(coverage.get('number_matched_count', 0))}/{compared} matched" if compared else "none compared"
        return text + (f", {not_compared} not compared" if not_compared else "")

    run = bool(after.get("number_check_run")) and int(after.get("number_compared_count", 0)) > 0
    mismatches = int(after.get("number_mismatch_count", 0))
    return {
        "metric": "number_parity",
        "label": guide["label"],
        "definition": guide["definition"],
        "status": "PASS" if run and not mismatches else "FAIL" if run else "NOT_RUN",
        "before": float(before.get("number_parity", 0)),
        "after": float(after.get("number_parity", 0)),
        "threshold": 1.0,
        "passed": run and not mismatches,
        "before_formula": formula(before) if "number_compared_count" in before else "—",
        "after_formula": formula(after),
        "gap_count": mismatches,
    }


def _coverage_gate_details(
    before: dict[str, Any],
    after: dict[str, Any],
    policy: dict[str, Any],
    source: str,
) -> list[dict[str, Any]]:
    details = []
    for metric_name, guide in fill_source(COVERAGE_GATE_GUIDE, source).items():
        numerator_key = guide["numerator"]
        denominator_key = guide["denominator"]
        numerator = int(after.get(numerator_key, 0))
        denominator = int(after.get(denominator_key, 0))
        before_numerator = int(before.get(numerator_key, round(float(before.get(metric_name, 0)) * denominator)))
        before_denominator = int(before.get(denominator_key, denominator))
        threshold = float(policy.get(guide["threshold"], 1.0))
        value = float(after.get(metric_name, 0))
        required = int(threshold * denominator + 0.999999) if denominator else 0
        details.append(
            {
                "metric": metric_name,
                "label": guide["label"],
                "definition": guide["definition"],
                "before": float(before.get(metric_name, 0)),
                "after": value,
                "threshold": threshold,
                "passed": value >= threshold,
                "before_formula": f"{before_numerator}/{before_denominator}" if before_denominator else "0/0",
                "after_formula": f"{numerator}/{denominator}" if denominator else "0/0",
                "gap_count": max(required - numerator, 0),
                "status": "PASS" if value >= threshold else "FAIL",
            }
        )
    number_parity = _number_parity_gate(before, after, source)
    if number_parity:
        details.append(number_parity)
    return details


def _scorecard_explanation(scorecard: dict[str, Any], source: str) -> dict[str, Any]:
    status = str(scorecard.get("status", "UNKNOWN"))
    status_help = fill_source(METRIC_STATUS_GUIDE, source).get(
        status,
        {"meaning": "No plain-language definition is registered for this status.", "limitation": "Review the raw scorecard."},
    )
    failure_details = [
        {"code": code, **fill_source(FAILURE_CODE_GUIDE, source).get(code, {"meaning": "Unknown failure code.", "action": "Review manually."})}
        for code in scorecard.get("failure_codes", [])
    ]
    query = scorecard.get("query") or {"status": scorecard.get("queryability", "NOT_RUN")}
    query_status = str(query.get("status", "NOT_RUN"))
    if query_status == "PASS":
        query_reason = "The generated Metric View query executed successfully."
    elif query_status == "FAIL":
        query_reason = str(query.get("error") or "The generated Metric View query failed without a captured error.")
    else:
        query_reason = str(query.get("reason") or "No query result was recorded.")
    return {
        **scorecard,
        "status_meaning": status_help["meaning"],
        "status_limitation": status_help["limitation"],
        "failure_details": failure_details,
        "query_detail": {
            "status": query_status,
            "reason": query_reason,
            "sql": query.get("sql"),
        },
        "recommended_action": failure_details[0]["action"] if failure_details else "No repair action required.",
    }


def _format_field(holder: Any, key: str) -> None:
    if isinstance(holder, dict) and isinstance(holder.get(key), str) and holder[key].strip():
        holder[key] = format_sql(holder[key])


def _display_sql(review: dict[str, Any]) -> dict[str, Any]:
    """The report with the SQL it shows laid out to read (line breaks and indentation only). Only what is shown is
    laid out; the edits options make (operation before and after) keep the Metric View's text exactly."""
    action_groups = review.get("action_groups") or {}
    items = [item for group in action_groups.get("groups") or [] for item in group.get("items") or []]
    for item in [*items, *(action_groups.get("decided") or [])]:
        _format_field(item, "expression")
        _format_field(item.get("suggested_edit"), "current")
        _format_field(item.get("suggested_edit"), "suggested")
        for block in item.get("sql") or []:
            _format_field(block, "sql")
    for bucket in review.get("measure_breakdown") or []:
        for item in bucket.get("items") or []:
            _format_field(item, "expression")
    for card in [*(review.get("scorecards") or []), *(review.get("blocking_findings") or [])]:
        _format_field(card.get("query_detail"), "sql")
        _format_field(card.get("target"), "expr")
    for question in (review.get("business_questions") or {}).get("questions") or []:
        _format_field(question, "sql")
    return review


def current_repair_inputs(
    summary: dict[str, Any],
    scorecard_evaluation: dict[str, Any] | None,
    parity: dict[str, Any] | None,
    decisions: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A saved repair summary and evaluation as of now, for rebuilding the repair report, counted as the release gate
    counts them: a measure the latest number check matches passes, a measure a person removed is left out on purpose,
    and the coverage gates are recounted with them."""
    evaluation = current_evaluation(scorecard_evaluation, parity, removed_by_decision(decisions)) or {}
    after = dict(summary.get("coverage_after") or {})
    if evaluation is not scorecard_evaluation and evaluation.get("coverage"):
        after.update(evaluation["coverage"])
    if parity:
        after.update(number_coverage(parity))
    return {**summary, "coverage_after": after}, evaluation


def _with_translatable(coverage: dict[str, Any]) -> dict[str, Any]:
    """Coverage with translation counted over the measures a Metric View can hold, also for a summary written before
    measures left out on purpose stopped counting against translation."""
    if not coverage or "translatable_metric_count" in coverage or "source_business_metric_count" not in coverage:
        return coverage
    translatable = int(coverage["source_business_metric_count"]) - int(coverage.get("excluded_metric_count", 0))
    translated = int(coverage.get("translated_metric_count", 0))
    return {
        **coverage,
        "translatable_metric_count": translatable,
        "translation_coverage": translated / translatable if translatable else 1.0,
    }


def build_repair_review(
    *,
    summary: dict[str, Any],
    evaluation: dict[str, Any],
    source: str = "Tableau",
    breakdown: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """source is the display name of the BI tool the Metric View was migrated from. breakdown is the group review's
    measure_breakdown (with the number check and the import's reasons); without it, one is made from the scorecards."""
    before = _with_translatable(summary.get("coverage_before", {}))
    after = _with_translatable(summary.get("coverage_after", {}))
    policy = summary.get("policy") or evaluation.get("policy") or {}
    scorecards = [_scorecard_explanation(item, source) for item in evaluation.get("scorecards", [])]
    if breakdown is None:
        breakdown = measure_breakdown(evaluation.get("scorecards") or [], source=source)
    gates = _coverage_gate_details(before, after, policy, source)
    # Each gate opens into the measures it counts, is short by, and leaves out on purpose.
    for gate in gates:
        if gate["metric"] in GATE_BUCKETS and breakdown:
            gate["details"] = bucket_refs(GATE_BUCKETS[gate["metric"]], breakdown)
    failed_gates = [item for item in gates if item.get("status") == "FAIL"]
    blocking_findings = [_scorecard_explanation(item, source) for item in evaluation.get("blocking_findings", [])]
    not_run = [item for item in scorecards if item["query_detail"]["status"] == "NOT_RUN"]
    not_applicable = [item for item in scorecards if item["query_detail"]["status"] == "NOT_APPLICABLE"]
    query_failed = [item for item in scorecards if item["query_detail"]["status"] == "FAIL"]
    status = str(summary.get("status"))
    readiness = str(summary.get("readiness"))
    # Every gate passes now and nothing blocks: the Metric View is ready, whatever the repair run concluded when it
    # stopped (a later number check, a person's decision, or today's comparison rule settled what was left).
    settled = (
        bool(gates) and not failed_gates and not blocking_findings and not evaluation.get("relationship_blockers")
        and not summary.get("rolled_back")
    )
    if settled:
        status, readiness = "READY", "READY"
    decision_reasons = [
        f"{item['label']} is {item['after']:.1%}; target is {item['threshold']:.1%}. "
        f"Resolve {item['gap_count']} additional metric(s)."
        for item in failed_gates
    ]
    if evaluation.get("relationship_blockers"):
        decision_reasons.append(f"{len(evaluation['relationship_blockers'])} unsafe relationship check(s) remain blocked.")
    progress = summary.get("progress") or {}
    if status == "NO_PROGRESS" and not settled:
        decision_reasons.insert(
            0,
            str(
                progress.get("reason")
                or "The repair changed the candidate but did not improve coverage or remove a blocker, so retry stopped."
            ),
        )
    if summary.get("stop_reason") and not settled:
        decision_reasons.insert(0, f"Automatic repair stopped: {summary['stop_reason']}")
    if summary.get("mode") == "decisions":
        applied = len(summary.get("decisions_applied") or [])
        built = len(summary.get("genie_built") or [])
        decision_reasons.insert(0, (
            f"Applied {applied} edit(s) from people's decisions."
            + (f" Genie Code changed the fields of {built} request(s)." if built else "")
        ))
    if summary.get("rolled_back"):
        decision_reasons.insert(
            0,
            f"Candidate changes were rolled back ({summary.get('rollback_reason') or 'unspecified reason'}).",
        )
    if not decision_reasons:
        decision_reasons.append("All repair gates pass.")
    return _display_sql({
        "schema_version": "1.0",
        "report_version": REPORT_VERSION,
        "workflow_run_id": summary.get("workflow_run_id"),
        "group_id": summary.get("group_id"),
        "repair_series_id": summary.get("repair_series_id"),
        "attempt": summary.get("attempt"),
        "status": status,
        "readiness": readiness,
        "headline": (
            "All repair gates pass; no measure needs a fix." if settled else
            f"Repair finished as {status}: {len(failed_gates)} coverage gate(s) failed, "
            f"{len(blocking_findings)} metric(s) require action, and {len(query_failed)} query test(s) failed."
        ),
        "coverage_before": before,
        "coverage_after": after,
        "candidate_changed": summary.get("candidate_changed", False),
        "rolled_back": summary.get("rolled_back", False),
        "regressions": summary.get("regressions", []),
        "rollback_reason": summary.get("rollback_reason"),
        "progress": progress,
        "decision_reasons": decision_reasons,
        "coverage_gates": gates,
        "measure_breakdown": breakdown,
        "genie_decision": summary.get("genie_decision") or evaluation.get("genie_decision"),
        "blocking_findings": blocking_findings,
        "relationship_blockers": evaluation.get("relationship_blockers", []),
        "scorecards": scorecards,
        "query_execution": {
            "translated_measures": int(after.get("query_candidate_count", 0)),
            "passed": int(after.get("query_pass_count", 0)),
            "failed": int(after.get("query_fail_count", 0)),
            "not_run": int(after.get("query_not_run_count", 0)),
            "not_run_metrics": [item["source_name"] for item in not_run],
            "not_applicable_metrics": [item["source_name"] for item in not_applicable],
        },
        "status_guide": fill_source(METRIC_STATUS_GUIDE, source),
        "failure_code_guide": fill_source(FAILURE_CODE_GUIDE, source),
        "attempt_dir": summary.get("attempt_dir"),
        "artifacts": {
            "query_results_before": f"{summary.get('attempt_dir')}/query-results-before.json",
            "query_results_after": f"{summary.get('attempt_dir')}/query-results-after.json",
            "evaluation_before": f"{summary.get('attempt_dir')}/evaluation-summary.json",
            "evaluation_attempted": f"{summary.get('attempt_dir')}/evaluation-attempted.json",
            "evaluation_after": f"{summary.get('attempt_dir')}/evaluation-after.json",
            "metric_scorecards": f"{summary.get('attempt_dir')}/metric-scorecards.json",
        },
        "next_run_id": summary.get("next_run_id"),
    })


def render_repair_html(review: dict[str, Any]) -> str:
    coverage_parts = []
    for item in review["coverage_gates"]:
        status = item.get("status") or ("PASS" if item["passed"] else "FAIL")
        short = "different number(s)" if item.get("metric") == "number_parity" else "metric(s) short"
        result_label = {"PASS": "PASS", "NOT_RUN": "NOT RUN"}.get(status, f"FAIL — {item['gap_count']} {short}")
        result_class = {"PASS": "pass", "NOT_RUN": "warn"}.get(status, "fail")
        coverage_parts.append(
            f"<tr><td><strong>{escape(item['label'])}</strong><br><small>{escape(item['definition'])}</small></td>"
            f"<td>{escape(item['before_formula'])}<br>{item['before']:.1%}</td>"
            f"<td>{escape(item['after_formula'])}<br>{item['after']:.1%}</td>"
            f"<td>{item['threshold']:.1%}</td><td class='{result_class}'>{escape(result_label)}</td></tr>"
        )
        # The measures behind the numbers, under the row.
        details = render_measure_details(item.get("details"), review.get("measure_breakdown"))
        if details:
            coverage_parts.append(f"<tr class='measure-details-row'><td colspan='5'>{details}</td></tr>")
    coverage_rows = "".join(coverage_parts)
    decision_rows = "".join(f"<li>{escape(item)}</li>" for item in review["decision_reasons"])
    genie = review.get("genie_decision") or {}
    genie_rows = "".join(
        f"<tr><td>{escape(str(entry['measure']))}</td><td>{escape(label)}</td><td>{escape(entry['why'])}</td></tr>"
        for label, key in (("Sent to Genie", "genie_items"), ("Fixed by code", "deterministic_items"),
                           ("Waiting for a person", "waiting_for_people"))
        for entry in genie.get(key, [])
    )
    genie_section = (
        f"<section><h2>Genie repair decision</h2><p><strong>{escape(genie.get('summary', ''))}</strong></p>"
        + (f"<table><thead><tr><th>Measure</th><th>Handled as</th><th>Why</th></tr></thead><tbody>{genie_rows}</tbody></table>"
           if genie_rows else "")
        + "</section>"
        if genie
        else ""
    )
    blocking_parts = []
    for item in review["blocking_findings"]:
        failure_details = "<br>".join(
            f"<code>{escape(detail['code'])}</code>: {escape(detail['meaning'])}"
            for detail in item["failure_details"]
        )
        blocking_parts.append(
            f"<tr><td>{escape(item.get('source_name', '—'))}</td><td>{failure_details}</td>"
            f"<td>{escape(item['query_detail']['status'])}<br><small>{escape(item['query_detail']['reason'])}</small></td>"
            f"<td>{escape(item['recommended_action'])}</td></tr>"
        )
    blocking_rows = "".join(blocking_parts) or "<tr><td colspan='4'>No blocking findings.</td></tr>"
    scorecard_parts = []
    for item in review["scorecards"]:
        query_sql = item["query_detail"].get("sql")
        sql_details = (
            f"<details><summary>SQL</summary><pre class='sql'><code>{escape(query_sql)}</code></pre></details>"
            if query_sql else ""
        )
        scorecard_parts.append(
            f"<tr><td>{escape(item.get('source_name', '—'))}</td><td>{escape(item.get('target_name') or '—')}</td>"
            f"<td><code>{escape(item.get('status', '—'))}</code><br><small>{escape(item['status_meaning'])}</small></td>"
            f"<td>{escape(item['query_detail']['status'])}<br><small>{escape(item['query_detail']['reason'])}</small>"
            f"{sql_details}</td></tr>"
        )
    scorecard_rows = "".join(scorecard_parts)
    status_rows = "".join(
        f"<tr><td><code>{escape(code)}</code></td><td>{escape(detail['meaning'])}</td><td>{escape(detail['limitation'])}</td></tr>"
        for code, detail in review["status_guide"].items()
    )
    failure_rows = "".join(
        f"<tr><td><code>{escape(code)}</code></td><td>{escape(detail['meaning'])}</td><td>{escape(detail['action'])}</td></tr>"
        for code, detail in review["failure_code_guide"].items()
    )
    query = review["query_execution"]
    artifact_rows = "".join(
        f"<tr><td>{escape(name.replace('_', ' ').title())}</td><td><code>{escape(path)}</code></td></tr>"
        for name, path in review["artifacts"].items()
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>Metric View repair review</title>"
        "<style>body{font:14px system-ui;margin:0;background:#f5f6f7;color:#0b2026}main{max-width:1100px;margin:auto;padding:32px}"
        "section{background:white;border:1px solid #dce0e2;border-radius:8px;padding:20px;margin-top:18px}"
        "h1{font-size:30px}table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #e7e9ea;padding:9px;text-align:left;vertical-align:top}"
        "th{background:#f7f8f9}.badge{color:#b52815;font-weight:700}.pass{color:#237804;font-weight:700}.fail{color:#b52815;font-weight:700}.warn{color:#ad6800;font-weight:700}"
        "small{color:#5d6b70}code{overflow-wrap:anywhere}details{margin-top:6px}"
        "pre.sql{margin:4px 0;padding:8px 10px;background:#f7f8f9;border-radius:6px;overflow:auto;max-height:28rem}"
        "pre.sql code{white-space:pre;overflow-wrap:normal;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace}</style></head><body><main>"
        f"<p>Semantic group: {escape(str(review['group_id']))}</p><h1>Metric View repair review</h1>"
        f"<p class='badge'>{escape(str(review['status']))}</p><p>{escape(review['headline'])}</p>"
        f"<section><h2>Decision</h2><ul>{decision_rows}</ul></section>"
        f"{genie_section}"
        f"<section><h2>Coverage gates</h2><table><thead><tr><th>Gate and meaning</th><th>Before</th><th>After</th><th>Required</th><th>Result</th></tr></thead><tbody>{coverage_rows}</tbody></table></section>"
        f"<section><h2>Query execution</h2><p>{query['passed']} of {query['translated_measures']} translated measures executed successfully; "
        f"{query['failed']} failed and {query['not_run']} were not run.</p><p><strong>Not run:</strong> {escape(', '.join(query['not_run_metrics']) or 'None')}. "
        f"<strong>Not applicable because no target exists:</strong> {escape(', '.join(query['not_applicable_metrics']) or 'None')}.</p></section>"
        f"<section><h2>Actions required</h2><table><thead><tr><th>Metric</th><th>Problem and meaning</th><th>Query</th><th>Next action</th></tr></thead><tbody>{blocking_rows}</tbody></table></section>"
        f"<section><h2>Metric scorecards</h2><table><thead><tr><th>Source metric</th><th>Target measure</th><th>Semantic status</th><th>Query evidence</th></tr></thead><tbody>{scorecard_rows}</tbody></table></section>"
        f"<section><h2>Status glossary</h2><table><thead><tr><th>Status</th><th>Meaning</th><th>Limitation</th></tr></thead><tbody>{status_rows}</tbody></table></section>"
        f"<section><h2>Failure-code glossary</h2><table><thead><tr><th>Code</th><th>Meaning</th><th>Action</th></tr></thead><tbody>{failure_rows}</tbody></table></section>"
        f"<section><h2>Evidence artifacts</h2><table><thead><tr><th>Artifact</th><th>Volume path</th></tr></thead><tbody>{artifact_rows}</tbody></table></section>"
        "</main></body></html>\n"
    )
