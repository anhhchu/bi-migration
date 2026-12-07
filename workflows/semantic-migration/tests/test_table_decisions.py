import json

import yaml

from datasource_semantic_migration.artifacts import sha256_file
from datasource_semantic_migration.sources.tableau.parser import parse_tableau_datasource
from datasource_semantic_migration.table_decisions import LEFT_OUT, apply_table_decisions, load_table_decisions
from sample_files import sample_file


class Catalog:
    tables = {
        "main.sales.order_lines": ["order_id", "row_id", "order_date", "sales", "quantity", "customer_id"],
        "main.crm.customers": ["customer_id", "customer_name", "segment", "city", "region"],
        "main.sales.returns": ["order_id", "returned"],
    }

    def get_table(self, name):
        columns = self.tables.get(name)
        return {"table": name, "columns": [{"name": column} for column in columns]} if columns else None


def group_folder(tmp_path, datasources):
    """A proposed group as build_semantic_groups writes it: manifest, mapping, source summary."""
    folder = tmp_path / "groups" / "sales"
    (folder / "_internal").mkdir(parents=True)
    members = []
    for datasource_id, name in datasources:
        source = sample_file("Superstore.tds")
        ir = parse_tableau_datasource(
            tds_path=source, source_path="/Volumes/main/x/Superstore.tds", document_path="Superstore.tds",
            workflow_run_id="run", package_hash=sha256_file(source), datasource_id=datasource_id,
            created_at="2026-12-06T00:00:00Z", inventory_hash="0" * 64,
        )
        ir["datasource_name"] = name
        ir_path = tmp_path / f"{datasource_id}.json"
        ir_path.write_text(json.dumps(ir), encoding="utf-8")
        members.append({"datasource_id": datasource_id, "datasource_name": name, "datasource_ir_path": str(ir_path)})
    mapping = {
        "version": "1.0",
        "table_mappings": [
            {"source": {"table": "Orders", "datasource": "Superstore"}, "target": {"table": "main.archive.order_lines"},
             "match": {"outcome": "needs_choice", "provisional": True}},
            {"source": {"table": "Orders", "datasource": "Targets"}, "target": {"table": "main.sales.targets"},
             "match": {"outcome": "found"}},
            {"source": {"table": "Orders"}, "target": {"table": "main.gold.calendar"}},
        ],
        "relationships": [],
    }
    (folder / "mapping.yaml").write_text(yaml.safe_dump(mapping), encoding="utf-8")
    manifest = {"group_id": "sales", "datasources": members, "supporting_datasources": [],
                "mapping_path": str(folder / "mapping.yaml"), "status": "READY_FOR_PREFLIGHT",
                "target_tables": ["main.archive.order_lines", "main.gold.calendar", "main.sales.targets"]}
    (folder / "_internal" / "group-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    summary = {"datasources": [{"datasource_id": item[0], "datasource_name": item[1]} for item in datasources],
               "supporting_datasources": [], "target_tables": manifest["target_tables"]}
    (folder / "_internal" / "source-summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return {
        "groups": [{
            "group_id": "sales", "display_name": "Sales", "status": "READY_FOR_PREFLIGHT",
            "group_manifest_path": str(folder / "_internal" / "group-manifest.json"),
            "source_summary_path": str(folder / "_internal" / "source-summary.json"),
        }]
    }


def read(path):
    return json.loads(open(path, encoding="utf-8").read())


def test_chosen_tables_replace_the_matched_rows_and_a_detailed_row_stays(tmp_path):
    groups_index = group_folder(tmp_path, [("ds-superstore", "Superstore"), ("ds-targets", "Targets")])
    decisions = {"datasources": {"ds-superstore": {"tables": ["main.sales.order_lines", "main.crm.customers"],
                                                   "decided_by": "analyst@example.com"}}}

    result = apply_table_decisions(groups_index, decisions, catalog=Catalog())
    again = apply_table_decisions(groups_index, decisions, catalog=Catalog())

    mapping = yaml.safe_load((tmp_path / "groups/sales/mapping.yaml").read_text(encoding="utf-8"))
    rows = [(row["source"].get("datasource"), row["source"]["table"], row["target"]["table"]) for row in mapping["table_mappings"]]
    assert rows == [
        ("Targets", "Orders", "main.sales.targets"),
        (None, "Orders", "main.gold.calendar"),
        ("Superstore", "Orders", "main.sales.order_lines"),
        ("Superstore", "Orders", "main.crm.customers"),
    ]
    assert mapping["table_mappings"][2]["match"]["chosen_by"] == "analyst@example.com"
    manifest = read(groups_index["groups"][0]["group_manifest_path"])
    assert manifest["target_tables"] == ["main.crm.customers", "main.gold.calendar", "main.sales.order_lines", "main.sales.targets"]
    assert read(groups_index["groups"][0]["source_summary_path"])["target_tables"] == manifest["target_tables"]
    assert result["applied"] == [{"group_id": "sales", "datasource": "Superstore",
                                  "tables": ["main.sales.order_lines", "main.crm.customers"]}]
    assert again == result  # applying twice gives the same mapping


def test_a_datasource_left_out_leaves_its_group_and_an_empty_group_is_not_migrated(tmp_path):
    groups_index = group_folder(tmp_path, [("ds-superstore", "Superstore")])

    result = apply_table_decisions(groups_index, {"datasources": {"ds-superstore": {"left_out": True}}}, catalog=Catalog())

    manifest = read(groups_index["groups"][0]["group_manifest_path"])
    assert manifest["datasources"] == []
    assert groups_index["groups"][0]["status"] == LEFT_OUT
    assert result["left_out_groups"] == ["Sales"]
    assert read(groups_index["groups"][0]["source_summary_path"])["datasource_count"] == 0


def test_no_answers_change_nothing(tmp_path):
    groups_index = group_folder(tmp_path, [("ds-superstore", "Superstore")])
    before = (tmp_path / "groups/sales/mapping.yaml").read_text(encoding="utf-8")

    assert apply_table_decisions(groups_index, load_table_decisions(tmp_path), catalog=Catalog()) == {
        "applied": [], "left_out_groups": []
    }
    assert (tmp_path / "groups/sales/mapping.yaml").read_text(encoding="utf-8") == before


def test_a_group_left_out_at_approval_comes_back_with_its_rows_when_the_answer_is_undone(tmp_path):
    from datasource_semantic_migration.table_decisions import READY

    groups_index = group_folder(tmp_path, [("ds-superstore", "Superstore")])
    normalized = yaml.safe_load((tmp_path / "groups/sales/mapping.yaml").read_text(encoding="utf-8"))
    apply_table_decisions(groups_index, {"datasources": {"ds-superstore": {"left_out": True}}}, catalog=Catalog())
    manifest_path = groups_index["groups"][0]["group_manifest_path"]
    assert read(manifest_path)["left_out_datasources"][0]["datasource_id"] == "ds-superstore"

    result = apply_table_decisions(groups_index, {"datasources": {}}, catalog=Catalog(),
                                   normalized_mapping=normalized, only_group="sales")

    manifest = read(manifest_path)
    mapping = yaml.safe_load((tmp_path / "groups/sales/mapping.yaml").read_text(encoding="utf-8"))
    assert [member["datasource_id"] for member in manifest["datasources"]] == ["ds-superstore"]
    assert manifest["left_out_datasources"] == []
    assert groups_index["groups"][0]["status"] == READY
    assert ("Superstore", "main.archive.order_lines") in [
        (row["source"].get("datasource"), row["target"]["table"]) for row in mapping["table_mappings"]
    ]
    assert read(groups_index["groups"][0]["source_summary_path"])["datasource_count"] == 1
    assert result["applied"] == [{"group_id": "sales", "datasource": "Superstore", "brought_back": True}]


def test_a_run_that_stopped_after_bringing_a_group_back_is_built_by_the_next_run(tmp_path):
    from datasource_semantic_migration.table_decisions import READY

    groups_index = group_folder(tmp_path, [("ds-superstore", "Superstore")])
    apply_table_decisions(groups_index, {"datasources": {"ds-superstore": {"left_out": True}}}, catalog=Catalog())
    assert groups_index["groups"][0]["status"] == LEFT_OUT
    # The answer is undone and applied, then the run stops before it saves the index.
    apply_table_decisions(groups_index, {"datasources": {}}, catalog=Catalog())
    groups_index["groups"][0]["status"] = LEFT_OUT

    result = apply_table_decisions(groups_index, {"datasources": {}}, catalog=Catalog())

    assert groups_index["groups"][0]["status"] == READY
    assert result["applied"] == []
