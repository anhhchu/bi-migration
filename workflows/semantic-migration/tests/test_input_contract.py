import pytest

from datasource_semantic_migration.input_contract import InputContract


def test_input_contract_derives_standard_paths():
    contract = InputContract.create("/Volumes/main/bi_migration/tableau_sources/")

    assert contract.input_volume_path == "/Volumes/main/bi_migration/tableau_sources"
    assert contract.datasources_path.endswith("/datasources")
    assert contract.mappings_path.endswith("/mappings")


def test_input_contract_accepts_separate_datasource_folder_and_mapping_file():
    contract = InputContract.create(
        datasources_path="/Volumes/main/raw/tableau/exports/",
        mappings_path="/Volumes/main/ref/docs/table-mapping.yaml",
    )

    assert contract.datasources_path == "/Volumes/main/raw/tableau/exports"
    assert contract.mappings_path == "/Volumes/main/ref/docs/table-mapping.yaml"
    assert contract.input_volume_path == contract.datasources_path


def test_input_contract_requires_both_separate_paths():
    with pytest.raises(ValueError, match="given together"):
        InputContract.create(datasources_path="/Volumes/main/raw/tableau/exports")


def test_input_contract_rejects_an_input_folder_with_separate_paths():
    with pytest.raises(ValueError, match="not both"):
        InputContract.create(
            "/Volumes/main/raw/tableau",
            datasources_path="/Volumes/main/raw/tableau/exports",
            mappings_path="/Volumes/main/raw/tableau/table-mapping.yaml",
        )


def test_input_contract_rejects_local_paths():
    with pytest.raises(ValueError, match="Unity Catalog Volume"):
        InputContract.create("samples/tableau")
    with pytest.raises(ValueError, match="mappings_path must be a Unity Catalog Volume"):
        InputContract.create(datasources_path="/Volumes/main/raw/tableau", mappings_path="mapping.yaml")
