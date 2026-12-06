import dataclasses
import json
from pathlib import Path

import pytest

from datasource_semantic_migration.config import WorkflowConfig
from datasource_semantic_migration.manifest import (
    build_run_folder_name,
    build_workflow_manifest,
    migration_name_from_input,
    resolve_run_root,
)


def config():
    return WorkflowConfig.from_dict(
        {
            "output_volume_path": "/Volumes/main/bi_migration/semantic_workflows",
            "candidate_catalog": "main",
            "candidate_schema": "bi_migration",
            "staging_schema": "bi_migration_staging",
            "warehouse_id": "warehouse-123",
        }
    )


def test_manifest_is_deterministic_for_fixed_inputs():
    arguments = {
        "workflow_run_id": "123",
        "job_run_id": "123",
        "input_volume_path": "/Volumes/main/bi_migration/tableau_sources",
        "config": config(),
        "created_at": "2026-11-22T00:00:00Z",
    }

    first = build_workflow_manifest(**arguments)
    second = build_workflow_manifest(**arguments)

    assert first == second
    assert first["created_at"] == "2026-11-22T00:00:00Z"
    assert first["migration_name"] == "tableau_sources"
    assert first["runtime"]["run_folder_name"] == "tableau-sources--2026-11-22T00-00Z"
    assert first["runtime"]["run_root"].endswith("/runs/tableau-sources--2026-11-22T00-00Z")
    assert first["input"]["datasources_path"].endswith("/datasources")
    assert first["deployment"]["candidate_schema"] == "bi_migration"
    assert first["deployment"]["analysis_batch_size"] == 25
    assert first["deployment"]["analysis_batch_workers"] == 8


def test_run_folder_name_normalizes_start_time_to_utc():
    assert build_run_folder_name("Upload test", "2026-11-22T16:30:15-08:00") == "upload-test--2026-11-23T00-30Z"


def test_job_start_time_without_timezone_is_treated_as_utc():
    # {{job.start_time.iso_datetime}} has no offset; it must not fail the inventory task.
    assert build_run_folder_name("sales", "2026-11-24T01:20:15") == "sales--2026-11-24T01-20Z"
    manifest = build_workflow_manifest(
        workflow_run_id="789",
        job_run_id="789",
        input_volume_path="/Volumes/main/bi_migration/tableau_sources",
        config=config(),
        created_at="2026-11-24T01:20:15.123",
    )
    assert manifest["created_at"] == "2026-11-24T01:20:15Z"


def test_resolve_run_root_supports_new_and_legacy_names(tmp_path: Path):
    runs_root = tmp_path / "runs"
    timestamped = runs_root / "123--2026-11-22T00-00-00Z"
    legacy = runs_root / "456"
    timestamped.mkdir(parents=True)
    legacy.mkdir()

    assert resolve_run_root(tmp_path, "123") == timestamped
    assert resolve_run_root(tmp_path, timestamped.name) == timestamped
    assert resolve_run_root(tmp_path, "456") == legacy


def test_resolve_run_root_rejects_ambiguous_run_ids(tmp_path: Path):
    (tmp_path / "runs" / "123--2026-11-22T00-00-00Z").mkdir(parents=True)
    (tmp_path / "runs" / "123--2026-11-23T00-00-00Z").mkdir()

    with pytest.raises(ValueError, match="ambiguous"):
        resolve_run_root(tmp_path, "123")


def test_manifest_records_separate_datasource_and_mapping_paths():
    # The Job passes an empty input_volume_path when the two paths are given separately.
    manifest = build_workflow_manifest(
        workflow_run_id="790",
        job_run_id="790",
        input_volume_path="",
        datasources_path="/Volumes/main/raw/tableau/exports",
        mappings_path="/Volumes/main/ref/docs/table-mapping.yaml",
        config=config(),
        created_at="2026-11-24T01:20:15Z",
    )
    assert manifest["input"] == {
        "input_volume_path": "/Volumes/main/raw/tableau/exports",
        "datasources_path": "/Volumes/main/raw/tableau/exports",
        "mappings_path": "/Volumes/main/ref/docs/table-mapping.yaml",
    }


def test_migration_name_comes_from_the_input_folder():
    assert migration_name_from_input("/Volumes/main/bi/migration_inputs/upload-test") == "upload-test"
    assert migration_name_from_input("/Volumes/main/bi/migration_inputs/upload-test/datasources/") == "upload-test"
    assert migration_name_from_input("/Volumes/main/tableau/bi-migrations/upload-test/inputs") == "upload-test"
    assert migration_name_from_input("/Volumes/main/bi/tableau_datasources") == "tableau_datasources"


def test_run_folder_is_named_after_the_migration_and_keeps_the_run_id_inside():
    manifest = build_workflow_manifest(
        workflow_run_id="987654321098765",
        job_run_id="987654321098765",
        input_volume_path="/Volumes/main/bi/migration_inputs/q4-sales",
        migration_name="Q4 Sales",
        config=config(),
        created_at="2026-12-05T23:10:42Z",
    )

    assert manifest["migration_name"] == "Q4 Sales"
    assert manifest["workflow_run_id"] == "987654321098765"
    assert manifest["runtime"]["run_folder_name"] == "q4-sales--2026-12-05T23-10Z"


def test_a_second_run_in_the_same_minute_gets_its_own_folder(tmp_path: Path):
    settings = dataclasses.replace(config(), output_volume_path=str(tmp_path))
    taken = tmp_path / "runs" / "sales--2026-12-05T23-10Z"
    taken.mkdir(parents=True)
    (taken / "manifest.json").write_text(json.dumps({"workflow_run_id": "111"}), encoding="utf-8")
    arguments = {
        "job_run_id": "x",
        "input_volume_path": "/Volumes/main/bi/migration_inputs/sales",
        "config": settings,
        "created_at": "2026-12-05T23:10:59Z",
    }

    assert build_workflow_manifest(workflow_run_id="222", **arguments)["runtime"]["run_folder_name"] == (
        "sales--2026-12-05T23-10Z-2"
    )
    # A repaired Job run starts its first task again and keeps its own folder.
    assert build_workflow_manifest(workflow_run_id="111", **arguments)["runtime"]["run_folder_name"] == (
        "sales--2026-12-05T23-10Z"
    )


def test_resolve_run_root_finds_a_readable_folder_by_the_run_id_in_its_manifest(tmp_path: Path):
    readable = tmp_path / "runs" / "upload-test--2026-12-05T23-10Z"
    readable.mkdir(parents=True)
    (readable / "manifest.json").write_text(json.dumps({"workflow_run_id": "987654321098765"}), encoding="utf-8")
    (tmp_path / "runs" / "123456789012345--2026-11-30T21-24Z").mkdir()

    assert resolve_run_root(tmp_path, "987654321098765") == readable
    assert resolve_run_root(tmp_path, readable.name) == readable
    assert resolve_run_root(tmp_path, "123456789012345").name == "123456789012345--2026-11-30T21-24Z"
    with pytest.raises(FileNotFoundError):
        resolve_run_root(tmp_path, "999")
