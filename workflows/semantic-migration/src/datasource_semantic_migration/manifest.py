from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from . import __version__
from .config import WorkflowConfig
from .input_contract import InputContract


RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# Input folders named for what they hold, not for the migration: the migration is the folder above them.
GENERIC_INPUT_FOLDERS = {"datasources", "mappings", "inputs"}


def parse_utc_timestamp(value: str) -> datetime:
    """Parse an ISO timestamp; values without a timezone are UTC, as Databricks job dynamic values are."""
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_utc_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def migration_name_from_input(input_volume_path: str) -> str:
    """The migration a run is for, from its input folder: the folder's name, or the folder above
    ``datasources/`` or ``inputs/`` (``/Volumes/main/bi/uploads/upload-test/datasources`` is ``upload-test``)."""
    parts = [part for part in str(input_volume_path).strip().rstrip("/").split("/") if part]
    while len(parts) > 1 and parts[-1].casefold() in GENERIC_INPUT_FOLDERS:
        parts.pop()
    return parts[-1] if parts else ""


def migration_slug(name: str) -> str:
    """A readable kebab-case folder name for a migration."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    return slug[:60].rstrip("-") or "migration"


def build_run_folder_name(migration_name: str, started_at: str) -> str:
    """``<migration>--<start time>``: readable in the Volume; the run ID is kept in the run's manifest."""
    # Minute precision keeps folder names short.
    return f"{migration_slug(migration_name)}--{parse_utc_timestamp(started_at).strftime('%Y-%m-%dT%H-%MZ')}"


def _manifest_run_id(run_root: Path) -> str | None:
    try:
        return str(json.loads((run_root / "manifest.json").read_text(encoding="utf-8")).get("workflow_run_id") or "")
    except (OSError, ValueError):
        return None


def unique_run_folder_name(runs_root: str | Path, folder_name: str, workflow_run_id: str) -> str:
    """``folder_name``, or with ``-2``, ``-3``… when another run of the same migration started in the same minute.

    A run that already has the folder (a repaired Job run starting its first task again) keeps it.
    """
    root = Path(runs_root)
    candidate, number = folder_name, 1
    while (root / candidate).exists() and _manifest_run_id(root / candidate) not in {workflow_run_id, ""}:
        number += 1
        candidate = f"{folder_name}-{number}"
    return candidate


def resolve_run_root(output_volume_path: str | Path, run_reference: str) -> Path:
    """The run folder for a run ID or a folder name. Folders are ``<migration>--<time>``; older ones begin with
    the run ID, and newer ones keep it in their manifest."""
    reference = run_reference.strip()
    if not RUN_ID_PATTERN.fullmatch(reference):
        raise ValueError("proposal_run_id must be a run ID or run folder name")
    runs_root = Path(output_volume_path) / "runs"
    exact_path = runs_root / reference
    if exact_path.is_dir():
        return exact_path
    matches = sorted(path for path in runs_root.glob(f"{reference}--*") if path.is_dir())
    if not matches and runs_root.is_dir():
        matches = sorted(
            path for path in runs_root.iterdir() if path.is_dir() and _manifest_run_id(path) == reference
        )
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise FileNotFoundError(f"Proposal run not found: {reference}")
    raise ValueError(f"Proposal run ID is ambiguous: {reference}")


def build_workflow_manifest(
    *,
    workflow_run_id: str,
    job_run_id: str,
    input_volume_path: str,
    config: WorkflowConfig,
    created_at: str | None = None,
    datasources_path: str = "",
    mappings_path: str = "",
    migration_name: str = "",
) -> dict[str, Any]:
    if not workflow_run_id.strip():
        raise ValueError("workflow_run_id is required")
    if not job_run_id.strip():
        raise ValueError("job_run_id is required")
    input_contract = InputContract.create(
        input_volume_path, datasources_path=datasources_path, mappings_path=mappings_path
    )
    timestamp = format_utc_timestamp(parse_utc_timestamp(created_at) if created_at else datetime.now(timezone.utc))
    # The name people gave the migration on the Upload page, or its input folder's name.
    name = migration_name.strip() or migration_name_from_input(input_contract.input_volume_path)
    runs_root = f"{config.output_volume_path}/runs"
    run_folder_name = unique_run_folder_name(runs_root, build_run_folder_name(name, timestamp), workflow_run_id)
    run_root = f"{runs_root}/{run_folder_name}"
    return {
        "schema_version": "1.0",
        "workflow_run_id": workflow_run_id,
        "job_run_id": job_run_id,
        "migration_name": name,
        "created_at": timestamp,
        "generator": {"name": "datasource-semantic-migration", "version": __version__},
        "status": "SCAFFOLDED",
        "input": input_contract.as_dict(),
        "runtime": {
            "run_folder_name": run_folder_name,
            "run_root": run_root,
            "groups_path": f"{run_root}/groups",
            "reports_path": f"{run_root}/reports",
            "internal_path": f"{run_root}/_internal",
        },
        "deployment": {
            "candidate_catalog": config.candidate_catalog,
            "candidate_schema": config.candidate_schema,
            "staging_schema": config.staging_schema,
            "warehouse_id": config.warehouse_id,
            "max_concurrency": config.max_concurrency,
            "analysis_batch_size": config.analysis_batch_size,
            "analysis_batch_workers": config.analysis_batch_workers,
            "max_repair_attempts": config.max_repair_attempts,
            "retention_days": config.retention_days,
            "policy_path": config.policy_path,
        },
    }
