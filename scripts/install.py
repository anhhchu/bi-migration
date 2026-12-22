#!/usr/bin/env python3
"""One-step install of the semantic migration workflow and the review App.

Prerequisites: Databricks CLI with an OAuth profile, Python 3.11+, and uv.

    databricks auth login --host https://<workspace> --profile my-ws
    python3 scripts/install.py --profile my-ws --catalog main

The script checks access, picks a SQL warehouse, creates the schemas and Volumes it
needs (after confirmation), deploys the workflow Jobs, then deploys the App wired to them.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from install_settings import APP_NAME, ROOT, WORKFLOW_DIR, apply_settings, load_settings, save_settings  # noqa: E402

WORKFLOW = WORKFLOW_DIR


def step(message: str) -> None:
    print(f"\n▸ {message}", flush=True)


def fail(message: str) -> None:
    print(f"\n✖ {message}", file=sys.stderr)
    sys.exit(1)


def cli(profile: str, *arguments: str, check: bool = True) -> Any:
    command = ["databricks", *arguments, "--profile", profile, "-o", "json"]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        if not check:
            return None
        fail(f"{' '.join(command[1:4])} failed: {(result.stderr or result.stdout).strip()}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


def run_script(command: list[str], *, cwd: Path, env: dict[str, str]) -> dict[str, Any]:
    """Run a deploy script, showing its progress (stderr) live, and return the JSON summary it prints last."""
    result = subprocess.run(command, cwd=cwd, env={**os.environ, **env}, stdout=subprocess.PIPE, text=True)
    if result.returncode:
        fail(f"{' '.join(command[:2])} failed; see the messages above.\n{result.stdout.strip()[-2000:]}")
    output = result.stdout.strip()
    return json.loads(output[output.rfind("\n{") + 1 :] if "\n{" in output else output)


def pick_warehouse(profile: str, requested: str | None) -> dict[str, Any]:
    warehouses = cli(profile, "warehouses", "list") or []
    if requested:
        match = next((item for item in warehouses if item["id"] == requested), None)
        if not match:
            fail(f"SQL warehouse {requested} was not found or is not visible to this profile.")
        return match
    if not warehouses:
        fail("No SQL warehouse is available. Create one (serverless recommended) or pass --warehouse-id.")
    # Prefer a running warehouse, then serverless, then the starter warehouse every workspace has.
    def rank(item: dict[str, Any]) -> tuple[bool, bool, bool]:
        return (
            item.get("state") != "RUNNING",
            not item.get("enable_serverless_compute"),
            "starter" not in str(item.get("name", "")).casefold(),
        )

    return sorted(warehouses, key=rank)[0]


def main() -> None:
    parser = argparse.ArgumentParser(description="Install the BI semantic migration workflow and App.")
    parser.add_argument("--profile", required=True, help="Databricks CLI profile (OAuth)")
    parser.add_argument("--catalog", required=True, help="Existing Unity Catalog catalog to install into")
    parser.add_argument("--schema", default="bi_migration", help="Schema for candidate Metric Views (existing or new)")
    parser.add_argument(
        "--staging-schema",
        help="Schema for number-check extract tables (default: <schema>_staging; may equal --schema)",
    )
    parser.add_argument("--output-volume", help="Existing Volume for run artifacts, as catalog.schema.volume")
    parser.add_argument("--warehouse-id", help="SQL warehouse ID (default: running, serverless, or starter warehouse)")
    parser.add_argument("--upload-volume", help="Existing Volume for App uploads, as catalog.schema.volume")
    parser.add_argument("--target", default="dev", help="Bundle target name")
    parser.add_argument(
        "--package-index",
        help="This workspace's PyPI mirror, when serverless Jobs cannot reach public PyPI; saved for later deploys "
        "('' removes it). Never printed, and kept out of the repository",
    )
    parser.add_argument("--yes", action="store_true", help="Create missing schemas and Volumes without asking")
    parser.add_argument("--dry-run", action="store_true", help="Show the plan without changing the workspace")
    parser.add_argument(
        "--configure-only",
        action="store_true",
        help="Save these settings for an existing installation without creating or deploying anything",
    )
    args = parser.parse_args()

    # The workspace's PyPI mirror: as given, or kept from the last install ('' removes it). Never printed.
    saved_index = (load_settings(args.profile) or {}).get("package_index")
    package_index = args.package_index if args.package_index is not None else saved_index
    # Number checks keep copies of Tableau extracts here, apart from the candidate Metric Views people browse.
    staging_schema = args.staging_schema or f"{args.schema}_staging"
    output_volume = args.output_volume or f"{args.catalog}.{args.schema}.semantic_workflows"
    upload_volume = args.upload_volume or f"{args.catalog}.{args.schema}.migration_inputs"
    for option, value in (("--output-volume", output_volume), ("--upload-volume", upload_volume)):
        if len(value.split(".")) != 3:
            fail(f"{option} must be catalog.schema.volume")

    step("Checking prerequisites")
    for tool in ("databricks", "uv"):
        if not shutil.which(tool):
            fail(f"'{tool}' is not installed. See the Installation guide.")
    user = cli(args.profile, "current-user", "me", check=False)
    if not user:
        fail(f"Profile '{args.profile}' is not signed in. Run: databricks auth login --profile {args.profile}")
    print(f"  Signed in as {user.get('userName')}")
    if not cli(args.profile, "catalogs", "get", args.catalog, check=False):
        fail(f"Catalog '{args.catalog}' was not found, or you lack USE CATALOG on it.")
    warehouse = pick_warehouse(args.profile, args.warehouse_id)
    print(f"  SQL warehouse: {warehouse['name']} ({warehouse['id']}); choose another with --warehouse-id")

    existing_app = cli(args.profile, "apps", "get", APP_NAME, check=False)
    app_owner = (existing_app or {}).get("creator")
    if existing_app and app_owner and app_owner != user.get("userName"):
        fail(
            f"App '{APP_NAME}' is already installed in this workspace by {app_owner}. "
            "There is one installation per workspace: ask them for access to it."
        )
    app_state = "exists, will be updated" if existing_app else "will be created"

    missing = []
    for schema in dict.fromkeys((args.schema, staging_schema)):
        if not cli(args.profile, "schemas", "get", f"{args.catalog}.{schema}", check=False):
            missing.append(("schema", schema))
    for volume in (output_volume, upload_volume):
        if not cli(args.profile, "volumes", "read", volume, check=False):
            missing.append(("volume", volume))

    print("\nPlan:")
    print(f"  Candidate Metric Views  {args.catalog}.{args.schema}")
    print(f"  Staging schema          {args.catalog}.{staging_schema}")
    print(f"  Run artifacts Volume    {output_volume}")
    print(f"  Upload Volume           {upload_volume}")
    print(f"  App                     {APP_NAME} ({app_state})")
    if package_index:
        print("  Python packages         from this workspace's package index")
    print(f"  Create first            {', '.join(name for _, name in missing) or 'nothing'}")
    print("  Then deploy             semantic workflow Jobs and the App")
    print("  Then delete             your dashboard migration Jobs from earlier versions, if any")
    settings = {
        "catalog": args.catalog,
        "schema": args.schema,
        "staging_schema": staging_schema,
        "output_volume": output_volume,
        "upload_volume": upload_volume,
        "warehouse_id": warehouse["id"],
        "target": args.target,
    }
    if package_index:
        settings["package_index"] = package_index
    if args.dry_run:
        return
    if args.configure_only:
        if missing:
            fail(f"These do not exist yet: {', '.join(name for _, name in missing)}. Run without --configure-only.")
        saved = save_settings(args.profile, settings)
        apply_settings(settings, args.target)
        print(f"\n✔ Saved settings to {saved.relative_to(ROOT)}; deploy scripts will use them.")
        return
    if missing and not args.yes:
        if input("\nCreate the missing objects and deploy? [y/N] ").strip().lower() not in {"y", "yes"}:
            fail("Cancelled; nothing was changed.")

    for kind, name in missing:
        step(f"Creating {kind} {name}")
        if kind == "schema":
            created = cli(args.profile, "schemas", "create", name, args.catalog, check=False)
            hint = f"Ask an admin to create schema {args.catalog}.{name}, or pass an existing one with --schema."
        else:
            catalog, schema, volume = name.split(".")
            created = cli(args.profile, "volumes", "create", catalog, schema, volume, "MANAGED", check=False)
            hint = (
                f"Ask an admin to create Volume {name} (or grant CREATE VOLUME on {catalog}.{schema}), "
                "or pass an existing one with --output-volume / --upload-volume."
            )
        if created is None:
            fail(f"Could not create {kind} {name}; you may lack permission. {hint}")

    saved = save_settings(args.profile, settings)
    apply_settings(settings, args.target)
    print(f"  Saved settings to {saved.relative_to(ROOT)}")

    step("Deploying the semantic workflow: Jobs and Genie Code tasks (about 2-3 minutes)")
    workflow = run_script(
        ["uv", "run", "python", "deploy.py", "--profile", args.profile, "--target", args.target],
        cwd=WORKFLOW,
        env={},
    )
    print(f"  Propose Job {workflow['proposal_job_id']} · Migrate Job {workflow['migration_job_id']}")

    step("Deploying the App (usually 5-10 minutes)")
    run_script(
        [
            sys.executable, "scripts/deploy.py",
            "--profile", args.profile,
            "--target", args.target,
            "--component", "all",
            "--datasource-semantic-proposal-job-id", str(workflow["proposal_job_id"]),
            "--datasource-semantic-migration-job-id", str(workflow["migration_job_id"]),
            "--datasource-semantic-repair-job-id", str(workflow["repair_job_id"]),
            "--datasource-report-refresh-job-id", str(workflow["report_refresh_job_id"]),
            "--datasource-semantic-group-job-id", str(workflow["child_job_id"]),
            "--datasource-genie-agent-job-id", str(workflow["genie_agent_job_id"]),
        ],
        cwd=ROOT,
        env={},
    )
    app = cli(args.profile, "apps", "get", APP_NAME, check=False) or {}

    print("\n✔ Installed.")
    print(f"  App: {app.get('url', 'see Compute → Apps in your workspace')}")
    print("  Upload Tableau files and a table mapping in the App, or point it to files already in any Volume.")
    print(f"  Give App users READ VOLUME on {output_volume}.")


if __name__ == "__main__":
    main()
