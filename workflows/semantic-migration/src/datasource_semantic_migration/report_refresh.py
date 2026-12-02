"""Rebuild one group's reports, and the run index, from the files its runs saved.

Used after a person saves a decision, so the reports count it at once. Reads the group manifest, Metric View,
mapping, evaluations, latest number check, repair summary, and decisions; writes only reports/. No SQL, no Genie.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from .artifacts import write_json_artifact
from .decisions import load_decisions
from .parity import load_parity
from .reporting import (
    build_group_review,
    build_repair_review,
    build_workflow_review,
    current_repair_inputs,
    render_repair_html,
    render_workflow_html,
)
from .source_systems import source_label, source_system_of


def _json(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _yaml(path: Path) -> dict[str, Any] | None:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else None


def current_group_review(group_path: str | Path) -> dict[str, Any]:
    """The group's migration review as the App shows it now, from the files its runs saved; writes nothing."""
    return _group_review(Path(group_path))[0]


def _group_review(group_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """The group review, and what rebuild_group_reports reuses: the manifest, report path, scorecards, and parity."""
    internal = group_path / "_internal"
    manifest = _json(internal / "group-manifest.json")
    if not manifest:
        raise FileNotFoundError(f"No group manifest in {internal}")
    run_root = group_path.parents[1]
    report_path = Path(manifest.get("report_path") or run_root / "reports" / "groups" / manifest["group_id"])
    evaluation = _json(internal / "evaluation.json") or {}
    attempt_dir = (evaluation.get("repair") or {}).get("attempt_dir")
    scorecard_evaluation = _json(Path(attempt_dir) / "evaluation-after.json") if attempt_dir else None
    parity = load_parity(internal)
    review = build_group_review(
        group={
            "group_id": manifest["group_id"],
            "display_name": manifest.get("display_name"),
            "source_system": source_system_of(manifest),
            "group_path": str(group_path),
            "internal_path": str(internal),
            "report_path": str(report_path),
            "source_summary_path": str(internal / "source-summary.json"),
        },
        final_result=_json(internal / "final-result.json") or {"status": "PARTIAL"},
        evaluation=evaluation,
        metric_view=_yaml(group_path / "metric-view.yaml") or {},
        scorecard_evaluation=scorecard_evaluation,
        group_mapping=_yaml(group_path / "mapping.yaml"),
        parity=parity,
        decisions=load_decisions(group_path),
    )
    return review, {
        "manifest": manifest, "internal": internal, "run_root": run_root, "report_path": report_path,
        "scorecard_evaluation": scorecard_evaluation, "parity": parity,
    }


def rebuild_group_reports(group_path: str | Path, workspace_url: str | None = None) -> dict[str, Any]:
    """Rewrite the group's migration review and repair report, then the run index; returns the group review."""
    group_path = Path(group_path)
    review, inputs = _group_review(group_path)
    manifest, internal, run_root = inputs["manifest"], inputs["internal"], inputs["run_root"]
    report_path, scorecard_evaluation, parity = inputs["report_path"], inputs["scorecard_evaluation"], inputs["parity"]
    write_json_artifact(review, report_path / "migration-review.json")
    (report_path / "migration-review.html").write_text(
        render_workflow_html(
            {"workspace_url": workspace_url, **build_workflow_review(workflow_run_id=manifest.get("workflow_run_id"), groups=[review])}
        ),
        encoding="utf-8",
    )
    summary = _json(internal / "repair" / "latest.json")
    if summary:
        summary, current_evaluation = current_repair_inputs(summary, scorecard_evaluation, parity, load_decisions(group_path))
        repair = build_repair_review(
            summary=summary, evaluation=current_evaluation, source=source_label(manifest),
            breakdown=review.get("measure_breakdown"),
        )
        write_json_artifact(repair, report_path / "repair-review.json")
        (report_path / "repair-review.html").write_text(render_repair_html(repair), encoding="utf-8")
    reports_root = run_root / "reports"
    reviews = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((reports_root / "groups").glob("*/migration-review.json"))]
    index = build_workflow_review(workflow_run_id=manifest.get("workflow_run_id"), groups=reviews or [review])
    write_json_artifact(index, reports_root / "index.json")
    (reports_root / "index.html").write_text(render_workflow_html({"workspace_url": workspace_url, **index}), encoding="utf-8")
    return review
