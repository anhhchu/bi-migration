#!/usr/bin/env python3
"""Rebuild a run's reports with the current report code, without rerunning any Job.

For each group: the semantic migration review and the Metric View repair report, from the files the runs saved
(group manifest, Metric View, mapping, evaluations, and the latest number check), then the run index. Only
reports/ is rewritten. Files are read and written in the Volume through the Databricks CLI; no Job, SQL, or
Genie is used.

    uv run python scripts/refresh_reports.py --profile DEFAULT --run-folder /Volumes/<c>/<s>/<v>/runs/<run>

With --preview-dir, nothing is written to the Volume: the reports go to that local folder under their Volume paths
(<dir>/Volumes/...), for the local App to show (REPORT_PREVIEW_DIR) before the code is deployed. A file already in
that folder is read instead of the Volume's, as the local App does, so a report can be previewed from changed
inputs (a decisions.json or metric-view.yaml put there).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from datasource_semantic_migration.business_questions import (  # noqa: E402
    DIGEST_FILE,
    DROPPED_FILE,
    FROM_IMPORT_FILE,
    QUESTIONS_DIR,
    QUESTIONS_FILE,
    dropped_by_id,
)
from datasource_semantic_migration.parity import with_number_formats  # noqa: E402
from datasource_semantic_migration.reporting import (  # noqa: E402
    build_group_review,
    current_repair_inputs,
    build_repair_review,
    build_workflow_review,
    render_repair_html,
    render_workflow_html,
)
from datasource_semantic_migration.repair_history import requesters, saved_runs  # noqa: E402
from datasource_semantic_migration.source_systems import source_label, source_system_of  # noqa: E402


# With --preview-dir: files there are read before the Volume's.
PREVIEW: Path | None = None


def cli(profile: str, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(["databricks", *arguments, "--profile", profile], capture_output=True, text=True)


def read_text(profile: str, path: str) -> str | None:
    local = PREVIEW / path.lstrip("/") if PREVIEW else None
    if local and local.is_file():
        return local.read_text(encoding="utf-8")
    result = cli(profile, "fs", "cat", f"dbfs:{path}")
    return result.stdout if result.returncode == 0 else None


def read_json(profile: str, path: str) -> dict | None:
    text = read_text(profile, path)
    return json.loads(text) if text and text.strip() else None


def read_yaml(profile: str, path: str) -> dict | None:
    text = read_text(profile, path)
    return (yaml.safe_load(text) or {}) if text is not None else None


def list_dir(profile: str, path: str) -> list[tuple[str, str, str]]:
    """(kind, modified, name) of each entry; the CLI prints local time with a trailing Z."""
    rows = [line.split() for line in cli(profile, "fs", "ls", "-l", f"dbfs:{path}").stdout.splitlines() if line.strip()]
    return [(row[0], row[2], row[-1]) for row in rows if len(row) >= 4]


def saved_runs_from_volume(profile: str, internal: str, decisions: dict | None) -> list[dict]:
    """The group's saved repair runs, for a group whose history.json does not exist yet: their summaries and number
    checks are copied, with their times, to a temporary folder and read as a Job reads them."""
    with tempfile.TemporaryDirectory() as temporary:
        mirror = Path(temporary) / internal.lstrip("/")
        for _kind, _when, run in list_dir(profile, f"{internal}/repair/runs"):
            for _kind, _when, attempt in list_dir(profile, f"{internal}/repair/runs/{run}"):
                folder = f"{internal}/repair/runs/{run}/{attempt}"
                for kind, when, name in list_dir(profile, folder):
                    if kind != "FILE" or name not in {"summary.json", "parity-before.json", "parity-after.json"}:
                        continue
                    local = mirror / "repair" / "runs" / run / attempt / name
                    local.parent.mkdir(parents=True, exist_ok=True)
                    cli(profile, "fs", "cp", f"dbfs:{folder}/{name}", str(local), "--overwrite")
                    stamp = datetime.fromisoformat(when.rstrip("Z")).timestamp()
                    os.utime(local, (stamp, stamp))
        local_root = str(Path(temporary))
        asked = {local_root + path: who for path, who in requesters(decisions).items()}
        runs = saved_runs(mirror, lambda _run_id: None, asked)
    for run in runs:
        run["attempt_dir"] = run["attempt_dir"].removeprefix(local_root)
    return runs


def write_text(profile: str, path: str, text: str, preview_dir: Path | None = None) -> None:
    if preview_dir:
        local = preview_dir / path.lstrip("/")
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text(text, encoding="utf-8")
        return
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
    parser.add_argument("--preview-dir", type=Path, help="Write the reports to this local folder, not the Volume.")
    args = parser.parse_args()
    global PREVIEW
    preview = PREVIEW = args.preview_dir.resolve() if args.preview_dir else None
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
        final_result = read_json(args.profile, f"{internal}/final-result.json")
        # A group never built (left out in step 2, or waiting for Approve and build) has no report to rewrite.
        if not final_result:
            print(f"{group}: not built, skipped")
            continue
        parity = with_number_formats(read_json(args.profile, f"{internal}/parity/parity-results.json"))
        decisions = read_json(args.profile, f"{group_path}/decisions.json")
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
            final_result=final_result,
            evaluation=evaluation,
            metric_view=read_yaml(args.profile, f"{group_path}/metric-view.yaml") or {},
            scorecard_evaluation=scorecard_evaluation,
            group_mapping=read_yaml(args.profile, f"{group_path}/mapping.yaml"),
            parity=parity,
            decisions=decisions,
            datasource_irs=[
                found for item in manifest.get("datasources") or []
                if (found := read_json(args.profile, str(item.get("datasource_ir_path") or "")))
            ],
            target_profile=read_json(args.profile, f"{internal}/target-profile.json"),
            metric_irs=[
                found for item in manifest.get("datasources") or []
                if (found := read_json(args.profile, str(item.get("metric_ir_path") or "")))
            ],
            repair_history=read_json(args.profile, f"{internal}/repair/history.json")
            or {"runs": saved_runs_from_volume(args.profile, internal, decisions)},
            business_questions=read_json(args.profile, f"{internal}/{QUESTIONS_DIR}/{QUESTIONS_FILE}"),
            questions_import={
                "from_import": read_json(args.profile, f"{internal}/{QUESTIONS_DIR}/{FROM_IMPORT_FILE}"),
                "digest": read_json(args.profile, f"{internal}/{QUESTIONS_DIR}/{DIGEST_FILE}"),
            },
            dropped=dropped_by_id(read_json(args.profile, f"{group_path}/{DROPPED_FILE}")),
        )
        write_text(args.profile, f"{report}/migration-review.json", json.dumps(review, indent=2, sort_keys=True, default=str) + "\n", preview)
        write_text(args.profile, f"{report}/migration-review.html", render_workflow_html(
            {"workspace_url": workspace_url, **build_workflow_review(workflow_run_id=manifest.get("workflow_run_id"), groups=[review])}
        ), preview)
        reviews.append(review)
        actions = review.get("action_groups") or {}
        line = f"{group}: review {actions.get('review_count')}, blocking {actions.get('blocking_count')}"
        # 2. The repair report, when a repair ran.
        summary = read_json(args.profile, f"{internal}/repair/latest.json")
        if summary:
            summary, current_evaluation = current_repair_inputs(
                summary, scorecard_evaluation, parity, decisions
            )
            repair = build_repair_review(
                summary=summary, evaluation=current_evaluation, source=source_label(manifest),
                breakdown=review.get("measure_breakdown"),
            )
            write_text(args.profile, f"{report}/repair-review.json", json.dumps(repair, indent=2, sort_keys=True, default=str) + "\n", preview)
            write_text(args.profile, f"{report}/repair-review.html", render_repair_html(repair), preview)
            gate = next((item for item in repair["coverage_gates"] if item.get("metric") == "number_parity"), None)
            line += f"; Number Parity {gate['after_formula'] + ' · ' + gate['status'] if gate else 'not available'}"
        print(line)
    # 3. The run index.
    if reviews:
        index = build_workflow_review(workflow_run_id=workflow_run_id, groups=sorted(reviews, key=lambda item: str(item.get("group_id"))))
        write_text(args.profile, f"{run}/reports/index.json", json.dumps(index, indent=2, sort_keys=True, default=str) + "\n", preview)
        write_text(args.profile, f"{run}/reports/index.html", render_workflow_html({"workspace_url": workspace_url, **index}), preview)
        print(f"run index: {len(reviews)} group(s)" + (f"; written to {preview}, not the Volume" if preview else ""))


if __name__ == "__main__":
    main()
