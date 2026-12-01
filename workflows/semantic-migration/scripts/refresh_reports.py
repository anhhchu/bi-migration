#!/usr/bin/env python3
"""Rebuild a run's reports with the current report code, without rerunning any Job.

For each group: the semantic migration review and the Metric View repair report, from the files the runs saved
(group manifest, Metric View, mapping, evaluations, and the latest number check), then the run index. Only
reports/ is rewritten. Files are read and written in the Volume through the Databricks CLI; no Job, SQL, or
Genie is used.

    uv run python scripts/refresh_reports.py --profile DEFAULT --run-folder /Volumes/<c>/<s>/<v>/runs/<run>
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from datasource_semantic_migration.metric_repair import number_coverage  # noqa: E402
from datasource_semantic_migration.reporting import (  # noqa: E402
    build_group_review,
    build_repair_review,
    build_workflow_review,
    render_repair_html,
    render_workflow_html,
)
from datasource_semantic_migration.source_systems import source_label, source_system_of  # noqa: E402


def cli(profile: str, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(["databricks", *arguments, "--profile", profile], capture_output=True, text=True)


def read_json(profile: str, path: str) -> dict | None:
    result = cli(profile, "fs", "cat", f"dbfs:{path}")
    return json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else None


def read_yaml(profile: str, path: str) -> dict | None:
    result = cli(profile, "fs", "cat", f"dbfs:{path}")
    return (yaml.safe_load(result.stdout) or {}) if result.returncode == 0 else None


def write_text(profile: str, path: str, text: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=Path(path).suffix, delete=False, encoding="utf-8") as handle:
        handle.write(text)
    result = cli(profile, "fs", "cp", handle.name, f"dbfs:{path}", "--overwrite")
    Path(handle.name).unlink(missing_ok=True)
    if result.returncode:
        raise RuntimeError(f"Could not write {path}: {result.stderr.strip()}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--run-folder", required=True, help="/Volumes/.../runs/<run folder>")
    args = parser.parse_args()
    run = args.run_folder.rstrip("/")
    listing = cli(args.profile, "fs", "ls", f"dbfs:{run}/groups")
    if listing.returncode:
        raise SystemExit(f"Run folder not found: {listing.stderr.strip()}")
    host = json.loads(cli(args.profile, "auth", "describe", "-o", "json").stdout or "{}").get("details", {}).get("host", "")
    workspace_url = "https://" + str(host).removeprefix("https://").rstrip("/") if host else None
    reviews, workflow_run_id = [], None
    for group in listing.stdout.split():
        group_path = f"{run}/groups/{group}"
        internal = f"{group_path}/_internal"
        manifest = read_json(args.profile, f"{internal}/group-manifest.json")
        if not manifest:
            print(f"{group}: no group manifest, skipped")
            continue
        workflow_run_id = manifest.get("workflow_run_id") or workflow_run_id
        report = manifest.get("report_path") or f"{run}/reports/groups/{manifest['group_id']}"
        parity = read_json(args.profile, f"{internal}/parity/parity-results.json")
        evaluation = read_json(args.profile, f"{internal}/evaluation.json") or {}
        attempt_dir = (evaluation.get("repair") or {}).get("attempt_dir")
        scorecard_evaluation = read_json(args.profile, f"{attempt_dir}/evaluation-after.json") if attempt_dir else None
        # 1. The semantic migration review (as the number check writes it).
        review = build_group_review(
            group={
                "group_id": manifest["group_id"],
                "display_name": manifest.get("display_name"),
                "source_system": source_system_of(manifest),
                "group_path": group_path,
                "internal_path": internal,
                "report_path": report,
                "source_summary_path": f"{internal}/source-summary.json",
            },
            final_result=read_json(args.profile, f"{internal}/final-result.json") or {"status": "PARTIAL"},
            evaluation=evaluation,
            metric_view=read_yaml(args.profile, f"{group_path}/metric-view.yaml") or {},
            scorecard_evaluation=scorecard_evaluation,
            group_mapping=read_yaml(args.profile, f"{group_path}/mapping.yaml"),
            parity=parity,
            decisions=read_json(args.profile, f"{group_path}/decisions.json"),
            datasource_irs=[
                found for item in manifest.get("datasources") or []
                if (found := read_json(args.profile, str(item.get("datasource_ir_path") or "")))
            ],
        )
        write_text(args.profile, f"{report}/migration-review.json", json.dumps(review, indent=2, sort_keys=True, default=str) + "\n")
        write_text(args.profile, f"{report}/migration-review.html", render_workflow_html(
            {"workspace_url": workspace_url, **build_workflow_review(workflow_run_id=manifest.get("workflow_run_id"), groups=[review])}
        ))
        reviews.append(review)
        actions = review.get("action_groups") or {}
        line = f"{group}: review {actions.get('review_count')}, blocking {actions.get('blocking_count')}"
        # 2. The repair report, when a repair ran.
        summary = read_json(args.profile, f"{internal}/repair/latest.json")
        if summary:
            if parity:
                summary["coverage_after"] = {**summary.get("coverage_after", {}), **number_coverage(parity)}
            repair = build_repair_review(summary=summary, evaluation=scorecard_evaluation or {}, source=source_label(manifest))
            write_text(args.profile, f"{report}/repair-review.json", json.dumps(repair, indent=2, sort_keys=True, default=str) + "\n")
            write_text(args.profile, f"{report}/repair-review.html", render_repair_html(repair))
            gate = next((item for item in repair["coverage_gates"] if item.get("metric") == "number_parity"), None)
            line += f"; Number Parity {gate['after_formula'] + ' · ' + gate['status'] if gate else 'not available'}"
        print(line)
    # 3. The run index.
    if reviews:
        index = build_workflow_review(workflow_run_id=workflow_run_id, groups=sorted(reviews, key=lambda item: str(item.get("group_id"))))
        write_text(args.profile, f"{run}/reports/index.json", json.dumps(index, indent=2, sort_keys=True, default=str) + "\n")
        write_text(args.profile, f"{run}/reports/index.html", render_workflow_html({"workspace_url": workspace_url, **index}))
        print(f"run index: {len(reviews)} group(s)")


if __name__ == "__main__":
    main()
