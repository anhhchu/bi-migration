#!/usr/bin/env python3
"""Rebuild each group's Metric View repair report with the current report code, without rerunning repair.

The report is made from files the repair run saved (its summary and final evaluation); the Number Parity gate
uses the group's latest number check. Only reports/groups/<group>/repair-review.{json,html} are rewritten.
Files are read and written in the Volume through the Databricks CLI; no Job, SQL, or Genie is used.

    uv run python scripts/refresh_repair_reports.py --profile DEFAULT --run-folder /Volumes/<c>/<s>/<v>/runs/<run>
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from datasource_semantic_migration.metric_repair import number_coverage  # noqa: E402
from datasource_semantic_migration.reporting import build_repair_review, render_repair_html  # noqa: E402
from datasource_semantic_migration.source_systems import source_label  # noqa: E402


def cli(profile: str, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(["databricks", *arguments, "--profile", profile], capture_output=True, text=True)


def read_json(profile: str, path: str) -> dict | None:
    result = cli(profile, "fs", "cat", f"dbfs:{path}")
    return json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else None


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
    for group in listing.stdout.split():
        internal = f"{run}/groups/{group}/_internal"
        summary = read_json(args.profile, f"{internal}/repair/latest.json")
        if not summary:
            print(f"{group}: no repair run, skipped")
            continue
        evaluation = read_json(args.profile, f"{summary['attempt_dir']}/evaluation-after.json") or {}
        parity = read_json(args.profile, f"{internal}/parity/parity-results.json")
        manifest = read_json(args.profile, f"{internal}/group-manifest.json") or {}
        if parity:
            summary["coverage_after"] = {**summary.get("coverage_after", {}), **number_coverage(parity)}
        review = build_repair_review(summary=summary, evaluation=evaluation, source=source_label(manifest))
        report = manifest.get("report_path") or f"{run}/reports/groups/{manifest.get('group_id', group)}"
        write_text(args.profile, f"{report}/repair-review.json", json.dumps(review, indent=2, sort_keys=True, default=str) + "\n")
        write_text(args.profile, f"{report}/repair-review.html", render_repair_html(review))
        gate = next((item for item in review["coverage_gates"] if item.get("metric") == "number_parity"), None)
        print(f"{group}: refreshed; Number Parity {gate['after_formula'] + ' · ' + gate['status'] if gate else 'not available'}")


if __name__ == "__main__":
    main()
