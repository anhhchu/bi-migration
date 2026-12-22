#!/usr/bin/env python3
"""Deploy the App bundle and the App, and remove the Jobs of the dashboard migration this App no longer has."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from install_settings import (  # noqa: E402
    APP_NAME,
    REMOVED_APP_VARIABLES,
    apply_settings,
    progress,
    require_settings,
    write_overrides,
)

# The dashboard migration Jobs that earlier versions deployed for each user, by name after the user's prefix.
# The first came from the App bundle; scripts/deploy.py created the others through the Jobs API.
REMOVED_DASHBOARD_JOBS = (
    "BI migration inventory",
    "BI migration dashboard import",
    "BI migration semantic build",
    "BI migration metric view repair",
)


def run_cli(profile: str, *arguments: str, stream: bool = False) -> str:
    """Run the CLI; `stream` shows its own progress (stderr) live instead of capturing it."""
    command = ["databricks", *arguments, "--profile", profile]
    result = subprocess.run(
        command, cwd=ROOT, stdout=subprocess.PIPE, stderr=None if stream else subprocess.PIPE, text=True
    )
    if result.returncode:
        detail = (result.stderr or "").strip() or result.stdout.strip() or "see the output above"
        raise RuntimeError(f"Databricks command failed: {' '.join(command[:3])}: {detail}")
    return result.stdout


def run_json(profile: str, *arguments: str) -> dict:
    output = run_cli(profile, *arguments, "-o", "json")
    return json.loads(output or "{}")


def name_prefix(current_user: str, target: str) -> str:
    """The prefix the bundle's development mode puts before a Job name: `[dev <user>]`."""
    short_name = re.sub(r"[^A-Za-z0-9]+", "_", current_user.split("@")[0]).strip("_")
    return f"[dev {short_name}]" if target == "dev" else f"[{target}]"


def removed_dashboard_jobs(profile: str, current_user: str, target: str) -> list[dict]:
    """This user's dashboard migration Jobs still in the workspace: exact name, created by this user."""
    prefix = name_prefix(current_user, target)
    found = []
    for name in REMOVED_DASHBOARD_JOBS:
        response = run_json(profile, "jobs", "list", "--name", f"{prefix} {name}")
        jobs = response if isinstance(response, list) else response.get("jobs", [])
        found += [
            {"job_id": int(job["job_id"]), "name": job["settings"]["name"]}
            for job in jobs
            if job.get("settings", {}).get("name", "").casefold() == f"{prefix} {name}".casefold()
            and job.get("creator_user_name", "").casefold() == current_user.casefold()
        ]
    return found


def workflow_bundle_outputs(profile: str, target: str) -> dict[str, str]:
    """Job IDs and output Volume of the deployed datasource semantic workflow bundle."""
    command = ["databricks", "bundle", "summary", "-t", target, "--profile", profile, "-o", "json"]
    result = subprocess.run(command, cwd=ROOT / "workflows" / "semantic-migration", capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(
            "Deploy the semantic workflow first (or run scripts/install.py): "
            + (result.stderr.strip() or result.stdout.strip())
        )
    summary = json.loads(result.stdout)
    jobs = summary.get("resources", {}).get("jobs", {})
    try:
        proposal = jobs["datasource_semantic_orchestrator"]["id"]
        migration = jobs["datasource_semantic_migration"]["id"]
        repair = jobs["datasource_semantic_repair"]["id"]
        report_refresh = jobs["datasource_report_refresh"]["id"]
        group = jobs["datasource_semantic_group"]["id"]
        genie_agent = jobs["datasource_genie_agent"]["id"]
    except KeyError as error:
        raise RuntimeError("The semantic workflow Jobs are not deployed yet; run scripts/install.py.") from error
    volume_path = summary["variables"]["output_volume_path"]["value"]
    return {
        "proposal_job_id": str(proposal),
        "migration_job_id": str(migration),
        "repair_job_id": str(repair),
        "report_refresh_job_id": str(report_refresh),
        "group_job_id": str(group),
        "genie_agent_job_id": str(genie_agent),
        "volume": ".".join(volume_path.removeprefix("/Volumes/").strip("/").split("/")[:3]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Deploy the BI Migration Workbench App bundle and App.")
    parser.add_argument("--profile", default="DEFAULT")
    parser.add_argument("--target", default="dev")
    # Kept so earlier commands still work; both deploy the App bundle and the App.
    parser.add_argument("--component", choices=("all", "app"), default="all")
    # Defaults come from the deployed semantic workflow bundle; pass them only to override.
    parser.add_argument("--datasource-semantic-proposal-job-id")
    parser.add_argument("--datasource-semantic-migration-job-id")
    parser.add_argument("--datasource-semantic-repair-job-id")
    parser.add_argument("--datasource-report-refresh-job-id")
    parser.add_argument("--datasource-semantic-group-job-id")
    parser.add_argument("--datasource-genie-agent-job-id")
    parser.add_argument("--datasource-semantic-volume-full-name")
    parser.add_argument("--upload-volume-full-name", help="Volume for App uploads (default: saved settings)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be deployed and which dashboard migration Jobs would be deleted; change nothing.",
    )
    args = parser.parse_args()
    # Workspace-specific catalog, schemas, Volumes, and warehouse come from this profile's install settings.
    settings = require_settings(args.profile)
    if not args.dry_run:
        apply_settings(settings, args.target)
    args.upload_volume_full_name = args.upload_volume_full_name or settings["upload_volume"]
    args.datasource_semantic_volume_full_name = args.datasource_semantic_volume_full_name or settings["output_volume"]
    if not (
        args.datasource_semantic_proposal_job_id
        and args.datasource_semantic_migration_job_id
        and args.datasource_semantic_repair_job_id
        and args.datasource_report_refresh_job_id
        and args.datasource_semantic_group_job_id
        and args.datasource_genie_agent_job_id
        and args.datasource_semantic_volume_full_name
    ):
        workflow = workflow_bundle_outputs(args.profile, args.target)
        args.datasource_semantic_proposal_job_id = args.datasource_semantic_proposal_job_id or workflow["proposal_job_id"]
        args.datasource_semantic_migration_job_id = (
            args.datasource_semantic_migration_job_id or workflow["migration_job_id"]
        )
        args.datasource_semantic_repair_job_id = args.datasource_semantic_repair_job_id or workflow["repair_job_id"]
        args.datasource_report_refresh_job_id = (
            args.datasource_report_refresh_job_id or workflow["report_refresh_job_id"]
        )
        args.datasource_semantic_group_job_id = args.datasource_semantic_group_job_id or workflow["group_job_id"]
        args.datasource_genie_agent_job_id = args.datasource_genie_agent_job_id or workflow["genie_agent_job_id"]
        args.datasource_semantic_volume_full_name = args.datasource_semantic_volume_full_name or workflow["volume"]

    current_user = run_json(args.profile, "current-user", "me")["userName"]
    bundle_root = f"/Workspace/Users/{current_user}/.bundle/bi-migration-review/{args.target}/files"
    variables = {
        "datasource_semantic_proposal_job_id": str(args.datasource_semantic_proposal_job_id),
        "datasource_semantic_migration_job_id": str(args.datasource_semantic_migration_job_id),
        "datasource_semantic_repair_job_id": str(args.datasource_semantic_repair_job_id),
        "datasource_report_refresh_job_id": str(args.datasource_report_refresh_job_id),
        "datasource_semantic_group_job_id": str(args.datasource_semantic_group_job_id),
        "datasource_genie_agent_job_id": str(args.datasource_genie_agent_job_id),
        "datasource_semantic_volume_full_name": args.datasource_semantic_volume_full_name,
    }
    if args.dry_run:
        print(
            json.dumps(
                {
                    "operation": "DEPLOY_APP",
                    "app_name": APP_NAME,
                    "variables": variables,
                    "dashboard_jobs_to_delete": removed_dashboard_jobs(args.profile, current_user, args.target),
                },
                indent=2,
            )
        )
        return

    # Remember the Job IDs too, so plain `databricks bundle` commands resolve every variable.
    write_overrides(ROOT, args.target, variables, drop=REMOVED_APP_VARIABLES)
    progress("Deploying the App bundle: uploads code and updates the App's settings (about 2-3 minutes)")
    run_cli(
        args.profile,
        "bundle",
        "deploy",
        "-t",
        args.target,
        *[part for key, value in variables.items() for part in ("--var", f"{key}={value}")],
        *(["--var", f"volume_full_name={args.upload_volume_full_name}"] if args.upload_volume_full_name else []),
        stream=True,
    )
    progress(
        f"Building and starting the App: Databricks installs its packages and builds it (usually 3-8 minutes). "
        f"Follow it in the workspace under Compute > Apps > {APP_NAME} > Deployments."
    )
    run_cli(
        args.profile,
        "apps",
        "deploy",
        APP_NAME,
        "--source-code-path",
        f"{bundle_root}/app/bi-migration-review",
    )
    # After the App no longer uses them. The bundle deploy removes its own Job; this also catches it when the
    # bundle's state was lost, and removes the Jobs earlier versions created through the Jobs API.
    deleted = []
    for job in removed_dashboard_jobs(args.profile, current_user, args.target):
        progress(f"Deleting the dashboard migration Job {job['name']} ({job['job_id']}), no longer used")
        run_cli(args.profile, "jobs", "delete", str(job["job_id"]))
        deleted.append(job)
    print(json.dumps({**variables, "deleted_dashboard_jobs": deleted}, indent=2))


if __name__ == "__main__":
    main()
