#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1] / "scripts"))
from install_settings import load_settings, progress, workflow_variables, write_overrides  # noqa: E402
AUTOMATION_ENDPOINT = "/api/2.0/alerts-internal/scheduled-insights"
# Prompt files beneath prompts/: tableau/ holds Tableau-specific prompts; shared/ works for every source system.
AUTOMATIONS = {
    "semantic_grouping": "tableau/group_semantic_datasources.md",
    "import_metric_view": "tableau/import_metric_view.md",
    "repair_metric_view": "shared/repair_metric_view.md",
}


def run_cli(arguments: list[str], *, profile: str, target: str | None = None, stream: bool = False) -> Any:
    """Run the CLI and parse its JSON output; `stream` shows the CLI's own progress (stderr) live."""
    command = ["databricks", *arguments, "--profile", profile]
    if target:
        command.extend(["--target", target])
    completed = subprocess.run(
        command, cwd=ROOT, check=True, stdout=subprocess.PIPE, stderr=None if stream else subprocess.PIPE, text=True
    )
    output = completed.stdout.strip()
    return json.loads(output) if output else None


def resource_id(summary: dict[str, Any], resource_key: str) -> int:
    resources = summary.get("resources", {}).get("jobs", {})
    entry = resources.get(resource_key, {})
    for key in ("id", "job_id"):
        if entry.get(key):
            return int(entry[key])
    state_path = ROOT / ".databricks" / "bundle" / summary.get("target", "dev") / "resources.json"
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))["state"]
        key = f"resources.jobs.{resource_key}"
        if key in state:
            return int(state[key]["__id__"])
    raise RuntimeError(f"Could not resolve deployed Job ID for {resource_key}")


def create_automation(*, profile: str, prompt: str, user_id: str) -> str:
    body = {
        "parent_asset_name": f"users/{user_id}",
        "scheduled_insight": {"insight_type": "GENIE_CODE", "user_prompt": prompt},
    }
    response = run_cli(
        ["api", "post", AUTOMATION_ENDPOINT, "--json", json.dumps(body), "--output", "json"],
        profile=profile,
    )
    return str(response["name"])


def stored_automation_prompt(*, profile: str, name: str) -> str | None:
    """Prompt of an existing automation, or None if it no longer exists."""
    try:
        response = run_cli(
            ["api", "get", f"{AUTOMATION_ENDPOINT}/get?name={quote(name, safe='')}", "--output", "json"],
            profile=profile,
        )
    except subprocess.CalledProcessError as error:
        message = f"{error.stderr or ''}{error.stdout or ''}".casefold()
        if any(text in message for text in ("not found", "does not exist", "not_found", "does_not_exist")):
            return None
        raise
    return str((response or {}).get("user_prompt", ""))


# Automations replaced by a new one in this deploy; deleted once the Jobs point to the new ones.
SUPERSEDED_AUTOMATIONS: list[str] = []


def delete_automation(*, profile: str, name: str) -> bool:
    """Delete an automation no Job uses any more. A failure only leaves it behind, so it never stops a deploy."""
    try:
        run_cli(
            ["api", "delete", f"{AUTOMATION_ENDPOINT}/delete?name={quote(name, safe='')}", "--output", "json"],
            profile=profile,
        )
        return True
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip().splitlines()[-1:] or ["unknown error"]
        progress(f"Could not delete the replaced Genie Code automation {name}: {detail[0]}")
        return False


def automation_id(*, profile: str, target: str, automation_name: str) -> str:
    """Automation whose prompt matches prompts/<file>; a new one is created when the file changed.

    The one it replaces is added to SUPERSEDED_AUTOMATIONS, for deletion after the Jobs are updated.
    """
    state_path = ROOT / ".databricks" / f"genie-code-{target}.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    if state.get("configuration_id") and "import_metric_view" not in state:
        state["import_metric_view"] = state.pop("configuration_id")
    prompt = (ROOT / "prompts" / AUTOMATIONS[automation_name]).read_text(encoding="utf-8")
    stored = state.get(automation_name)
    stored_prompt = stored_automation_prompt(profile=profile, name=str(stored)) if stored else None
    if stored and stored_prompt == prompt:
        return str(stored)
    current_user = run_cli(["current-user", "me", "--output", "json"], profile=profile)
    configuration_id = create_automation(profile=profile, prompt=prompt, user_id=str(current_user["id"]))
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state[automation_name] = configuration_id
    if stored and stored_prompt is not None and str(stored) != configuration_id:
        SUPERSEDED_AUTOMATIONS.append(str(stored))
    state_path.write_text(
        json.dumps(state, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return configuration_id


def configure_genie_task(
    *,
    profile: str,
    job_id: int,
    task_key: str,
    configuration_id: str,
    parameters: dict[str, str],
) -> None:
    job = run_cli(["jobs", "get", str(job_id), "--output", "json"], profile=profile)
    settings = job["settings"]
    tasks = settings.get("tasks", [])
    matching_tasks = [task for task in tasks if task.get("task_key") == task_key]
    if len(matching_tasks) != 1:
        raise RuntimeError(f"Expected exactly one {task_key} task, found {len(matching_tasks)}")
    task = matching_tasks[0]
    task.pop("notebook_task", None)
    task.pop("environment_key", None)
    task["genie_task"] = {
        "configuration_id": configuration_id,
        "parameters": parameters,
    }
    for read_only_key in ("deployment", "edit_mode", "format"):
        settings.pop(read_only_key, None)
    payload = {"job_id": job_id, "new_settings": settings}
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", encoding="utf-8") as handle:
        json.dump(payload, handle)
        handle.flush()
        run_cli(
            ["api", "post", "/api/2.1/jobs/reset", "--json", f"@{handle.name}", "--output", "json"],
            profile=profile,
        )


INDEX_URL_PREFIX = "--index-url"


def with_package_index(dependencies: list[str], package_index: str) -> list[str]:
    """A Job environment's packages installed from ``package_index`` (the workspace's own PyPI mirror): its index line
    first, replacing one an earlier deploy added. Without a package index, the packages are left as they are."""
    if not package_index:
        return list(dependencies)
    return [f"{INDEX_URL_PREFIX}={package_index}", *(item for item in dependencies if not item.startswith(INDEX_URL_PREFIX))]


def use_package_index(*, profile: str, job_id: int, package_index: str) -> None:
    """Install every environment of a deployed Job from the workspace's PyPI mirror (serverless tasks install from
    public PyPI otherwise, which some workspaces cannot reach)."""
    job = run_cli(["jobs", "get", str(job_id), "--output", "json"], profile=profile)
    settings = job["settings"]
    for environment in settings.get("environments") or []:
        spec = environment.setdefault("spec", {})
        spec["dependencies"] = with_package_index(spec.get("dependencies") or [], package_index)
    for read_only_key in ("deployment", "edit_mode", "format"):
        settings.pop(read_only_key, None)
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", encoding="utf-8") as handle:
        json.dump({"job_id": job_id, "new_settings": settings}, handle)
        handle.flush()
        run_cli(["api", "post", "/api/2.1/jobs/reset", "--json", f"@{handle.name}", "--output", "json"], profile=profile)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deploy the datasource semantic migration workflow")
    parser.add_argument("--profile", default="DEFAULT")
    parser.add_argument("--target", default="dev")
    parser.add_argument(
        "--package-index",
        help="This workspace's PyPI mirror, when it cannot reach public PyPI (default: the one install.py saved)",
    )
    return parser.parse_args()


def main() -> None:
    arguments = parse_args()
    # Catalog, schemas, Volume, and warehouse are per workspace; install.py saves them per profile.
    settings = load_settings(arguments.profile)
    if settings:
        write_overrides(ROOT, arguments.target, workflow_variables(settings))
    # Without saved settings, values may still come from a target in databricks.yml or BUNDLE_VAR_* variables.
    progress("Validating the workflow bundle")
    try:
        run_cli(["bundle", "validate", "--strict", "--output", "json"], profile=arguments.profile, target=arguments.target)
    except subprocess.CalledProcessError as error:
        raise SystemExit(
            f"Bundle validation failed:\n{(error.stderr or error.stdout or '').strip()}\n\n"
            "If catalog, schema, Volume, or warehouse values are missing, run from the repository root: "
            f"python3 scripts/install.py --profile {arguments.profile} --catalog <catalog>"
        ) from error
    progress("Deploying the workflow bundle: uploads code and updates the Jobs (about 1-2 minutes)")
    run_cli(["bundle", "deploy", "--output", "json"], profile=arguments.profile, target=arguments.target, stream=True)
    summary = run_cli(["bundle", "summary", "--output", "json"], profile=arguments.profile, target=arguments.target)
    summary["target"] = arguments.target
    proposal_job_id = resource_id(summary, "datasource_semantic_orchestrator")
    migration_job_id = resource_id(summary, "datasource_semantic_migration")
    child_job_id = resource_id(summary, "datasource_semantic_group")
    repair_job_id = resource_id(summary, "datasource_semantic_repair")
    report_refresh_job_id = resource_id(summary, "datasource_report_refresh")
    genie_agent_job_id = resource_id(summary, "datasource_genie_agent")
    progress("Connecting the Genie Code tasks (propose groups, import Metric Views, repair)")
    grouping_configuration_id = automation_id(
        profile=arguments.profile,
        target=arguments.target,
        automation_name="semantic_grouping",
    )
    configure_genie_task(
        profile=arguments.profile,
        job_id=proposal_job_id,
        task_key="propose_semantic_groups",
        configuration_id=grouping_configuration_id,
        parameters={
            "grouping_request_path": "{{tasks.prepare_semantic_grouping.values.grouping_request_path}}",
            "grouping_result_path": "{{tasks.prepare_semantic_grouping.values.grouping_result_path}}",
        },
    )
    import_configuration_id = automation_id(
        profile=arguments.profile,
        target=arguments.target,
        automation_name="import_metric_view",
    )
    configure_genie_task(
        profile=arguments.profile,
        job_id=child_job_id,
        task_key="create_candidate_metric_view",
        configuration_id=import_configuration_id,
        parameters={
            "group_manifest_path": "{{tasks.prepare_candidate_context.values.group_manifest_path}}",
            "mapping_path": "{{tasks.prepare_candidate_context.values.mapping_path}}",
            "target_profile_path": "{{tasks.prepare_candidate_context.values.target_profile_path}}",
            "metric_view_fqn": "{{tasks.prepare_candidate_context.values.metric_view_fqn}}",
            "importbi_result_path": "{{tasks.prepare_candidate_context.values.importbi_result_path}}",
            "warehouse_id": "{{job.parameters.warehouse_id}}",
            "report_digest_path": "{{tasks.prepare_candidate_context.values.report_digest_path}}",
            "business_questions_path": "{{tasks.prepare_candidate_context.values.business_questions_path}}",
        },
    )
    repair_configuration_id = automation_id(
        profile=arguments.profile,
        target=arguments.target,
        automation_name="repair_metric_view",
    )
    configure_genie_task(
        profile=arguments.profile,
        job_id=repair_job_id,
        task_key="genie_semantic_patch",
        configuration_id=repair_configuration_id,
        parameters={
            "genie_request_path": "{{tasks.build_deterministic_patches.values.genie_request_path}}",
            "genie_patch_path": "{{tasks.build_deterministic_patches.values.genie_patch_path}}",
            "genie_candidate_path": "{{tasks.build_deterministic_patches.values.genie_candidate_path}}",
        },
    )
    # The workspace's own PyPI mirror, when it has one: never printed, since a mirror URL can carry a token.
    package_index = arguments.package_index if arguments.package_index is not None else (settings or {}).get("package_index")
    if package_index:
        progress("Installing the Jobs' Python packages from this workspace's package index")
        for resource_key in summary.get("resources", {}).get("jobs", {}):  # every Job of the bundle
            use_package_index(
                profile=arguments.profile, job_id=resource_id(summary, resource_key), package_index=package_index
            )
    # Every Job now uses the current automations, so the ones replaced by an edited prompt can go.
    for name in SUPERSEDED_AUTOMATIONS:
        progress(f"Deleting the replaced Genie Code automation {name.rsplit('/', 1)[-1]}")
        delete_automation(profile=arguments.profile, name=name)
    print(
        json.dumps(
            {
                "status": "DEPLOYED",
                "proposal_job_id": proposal_job_id,
                "migration_job_id": migration_job_id,
                "child_job_id": child_job_id,
                "repair_job_id": repair_job_id,
                "report_refresh_job_id": report_refresh_job_id,
                "genie_agent_job_id": genie_agent_job_id,
                "grouping_genie_configuration_id": grouping_configuration_id,
                "import_genie_configuration_id": import_configuration_id,
                "repair_genie_configuration_id": repair_configuration_id,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
