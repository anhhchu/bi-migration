from __future__ import annotations

import json
from pathlib import Path

import yaml
import pytest

from datasource_semantic_migration.artifacts import sha256_file
from datasource_semantic_migration.sources.tableau.metric_compiler import compile_metric_ir
from datasource_semantic_migration.semantic_groups import (
    PROPOSED_GROUPING_FILE,
    _mapping_targets,
    check_grouping_proposal,
    _relation_name,
    build_grouping_request,
    build_semantic_groups,
    semantic_features,
    semantic_similarity,
)
from datasource_semantic_migration.sources.tableau.parser import parse_tableau_datasource
from sample_files import sample_file


def tableau_artifacts(tmp_path: Path):
    source = sample_file("Superstore.tds")
    sample_root = sample_file("table-mapping.yaml").parent
    datasource_ir = parse_tableau_datasource(
        tds_path=source,
        source_path="/Volumes/main/bi_migration/tableau_datasources/datasources/Superstore.tds",
        document_path="Superstore.tds",
        workflow_run_id="run-123",
        package_hash=sha256_file(source),
        datasource_id="datasource-123",
        created_at="2026-11-22T00:00:00Z",
        inventory_hash="0" * 64,
    )
    metric_ir = compile_metric_ir(datasource_ir)
    datasource_path = tmp_path / "datasource-ir.json"
    metric_path = tmp_path / "metric-ir.json"
    datasource_path.write_text(json.dumps(datasource_ir), encoding="utf-8")
    metric_path.write_text(json.dumps(metric_ir), encoding="utf-8")
    return sample_root, datasource_ir, metric_ir, datasource_path, metric_path


def test_identical_datasources_have_full_semantic_similarity(tmp_path):
    _, datasource_ir, metric_ir, _, _ = tableau_artifacts(tmp_path)
    features = semantic_features(datasource_ir, metric_ir)

    score, components = semantic_similarity(features, features)

    assert score == pytest.approx(1.0)
    assert set(components.values()) == {1.0}


def test_relation_names_preserve_file_names_and_normalize_tableau_extract_syntax():
    assert _relation_name("Finance Data.csv") == "finance data.csv"
    assert _relation_name("[Finance Data#csv]") == "finance data.csv"
    assert _relation_name("[catalog].[schema].[Orders$]") == "orders"


def test_mapping_targets_honor_optional_datasource_hint():
    mapping = {
        "table_mappings": [
            {
                "source": {"table": "Sheet1", "datasource": "Hospital ER"},
                "target": {"table": "main.hospital.point_scaffold"},
            }
        ]
    }
    hospital_targets = _mapping_targets(
        mapping,
        {"datasource_name": "Hospital ER", "relations": [{"name": "Sheet1", "table": "[Sheet1$]"}]},
    )[1]
    annotations_targets = _mapping_targets(
        mapping,
        {"datasource_name": "TOC & Annotations", "relations": [{"name": "Sheet1", "table": "[Sheet1$]"}]},
    )[1]

    assert hospital_targets == ["main.hospital.point_scaffold"]
    assert annotations_targets == []


def test_build_semantic_groups_writes_readable_group_contract(tmp_path):
    sample_root, datasource_ir, _, datasource_path, metric_path = tableau_artifacts(tmp_path)
    inventory = {
        "workflow_run_id": "run-123",
        "created_at": "2026-11-22T00:00:00Z",
    }
    datasource_index = {
        "datasources": [
            {
                "datasource_id": datasource_ir["datasource_id"],
                "output_path": datasource_path.as_posix(),
            }
        ]
    }
    metric_index = {
        "datasources": [
            {
                "datasource_id": datasource_ir["datasource_id"],
                "output_path": metric_path.as_posix(),
            }
        ]
    }
    proposal_path = tmp_path / "semantic-grouping-proposal.json"
    proposal_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "status": "COMPLETE",
                "groups": [
                    {
                        "display_name": "Superstore",
                        "domain": "Retail sales",
                        "member_datasource_ids": [datasource_ir["datasource_id"]],
                        "helper_datasource_ids": [],
                        "rationale": "Shared Superstore sales model",
                        "confidence": 0.99,
                    }
                ],
                "ungrouped_datasources": [],
            }
        ),
        encoding="utf-8",
    )

    request = build_grouping_request(
        inventory=inventory,
        datasource_ir_index=datasource_index,
        metric_ir_index=metric_index,
        mapping_path=sample_root / "table-mapping.yaml",
        grouping_result_path=proposal_path,
    )

    assert request["status"] == "READY_FOR_GENIE"
    # Grouping reads Tableau only: the Databricks tables are not in the request.
    assert "target_tables" not in request["datasources"][0]

    result = build_semantic_groups(
        inventory=inventory,
        datasource_ir_index=datasource_index,
        metric_ir_index=metric_index,
        mapping_path=sample_root / "table-mapping.yaml",
        grouping_proposal_path=proposal_path,
        run_root=tmp_path / "run",
        candidate_catalog="main",
        candidate_schema="bi_migration",
    )

    assert result["summary"] == {
        "datasource_count": 1,
        "semantic_group_count": 1,
        "ready_group_count": 1,
        "blocked_group_count": 0,
        "excluded_helper_count": 0,
        "unplaced_datasource_count": 0,
    }
    group = result["groups"][0]
    assert group["group_id"] == group["step2_key"] == "superstore"
    assert group["display_name"] == "Superstore"
    assert Path(group["internal_path"]).name == "_internal"
    assert group["report_path"].endswith("/reports/groups/superstore")
    assert Path(group["source_summary_path"]).is_file()
    manifest = json.loads(Path(group["group_manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["display_name"] == "Superstore"
    assert manifest["source_system"] == group["source_system"] == "tableau"
    assert manifest["candidate_metric_view_fqn"] == "main.bi_migration.superstore_candidate"
    immutable_mapping = yaml.safe_load(Path(manifest["mapping_path"]).read_text(encoding="utf-8"))
    assert immutable_mapping["table_mappings"]
    assert all(
        relationship["left"]["table"] in manifest["target_tables"]
        and relationship["right"]["table"] in manifest["target_tables"]
        for relationship in immutable_mapping["relationships"]
    )
    proposed = json.loads((tmp_path / "run" / PROPOSED_GROUPING_FILE).read_text(encoding="utf-8"))
    assert proposed["groups"] == [
        {
            "key": "superstore",
            "display_name": "Superstore",
            "domain": "Retail sales",
            "confidence": 0.99,
            "rationale": "Shared Superstore sales model",
            "members": [datasource_ir["datasource_id"]],
            "helpers": [],
        }
    ]
    assert proposed["datasources"][datasource_ir["datasource_id"]]["datasource_name"] == datasource_ir["datasource_name"]


def test_grouping_request_preserves_approved_business_context(tmp_path):
    sample_root, datasource_ir, _, datasource_path, metric_path = tableau_artifacts(tmp_path)
    mapping_path = tmp_path / "mapping.yaml"
    mapping = yaml.safe_load((sample_root / "table-mapping.yaml").read_text(encoding="utf-8"))
    mapping["table_mappings"][0]["source"].update(
        {"datasource": datasource_ir["datasource_name"], "business_domain": "Retail", "display_name": "Orders"}
    )
    mapping["table_mappings"][0]["source"]["table"] = "Orders"
    mapping_path.write_text(yaml.safe_dump(mapping, sort_keys=False), encoding="utf-8")
    request = build_grouping_request(
        inventory={"workflow_run_id": "run-123"},
        datasource_ir_index={
            "datasources": [{"datasource_id": datasource_ir["datasource_id"], "output_path": datasource_path.as_posix()}]
        },
        metric_ir_index={
            "datasources": [{"datasource_id": datasource_ir["datasource_id"], "output_path": metric_path.as_posix()}]
        },
        mapping_path=mapping_path,
        grouping_result_path=tmp_path / "proposal.json",
    )

    assert request["datasources"][0]["business_domains"] == ["Retail"]
    assert request["datasources"][0]["mapping_display_names"] == ["Orders"]
    tables = {item["table"]: item for item in request["datasources"][0]["tables_read"]}
    assert tables["Orders"]["databricks_tables"] and tables["Orders"]["how"] == "mapping"
    assert request["datasources"][0]["custom_sql"] == []


def test_the_grouping_prompt_explains_the_request_fields_it_relies_on():
    prompt = (Path(__file__).resolve().parents[1] / "prompts/tableau/group_semantic_datasources.md").read_text()

    for field in ("tables_read", "custom_sql", "query_id", "needs_choice", "named_in_sql", "temp_table", "readable"):
        assert f"`{field}`" in prompt
    assert "not grouping evidence" not in prompt
    assert "Begin the `rationale` with one plain sentence" in prompt
    # A custom SQL's rows keep it apart only from datasources reading one of its tables; the first wording ("only
    # when one source can return the rows each of them reads") split every datasource into a group of its own.
    for field in ("rows", "groups_by", "filters", "distinct", "limit"):
        assert f"`{field}`" in prompt
    assert "read different tables still belong together" in prompt
    assert "one of the same tables" in prompt
    assert "only when one source can return" not in prompt


def asset(datasource_id, *, tables=("main.sales.orders",), source_system="tableau", name=None):
    return {
        "datasource_id": datasource_id,
        "datasource_name": name or datasource_id.title(),
        "source_system": source_system,
        "target_tables": list(tables),
    }


def group(name, members, helpers=(), confidence=0.9):
    return {
        "display_name": name,
        "member_datasource_ids": list(members),
        "helper_datasource_ids": list(helpers),
        "confidence": confidence,
    }


def test_a_proposal_with_no_usable_group_stops_the_job():
    assets = [asset("sales-tableau"), asset("sales-powerbi", source_system="powerbi")]
    proposal = {"groups": [group("Sales", ["sales-tableau", "sales-powerbi"])], "ungrouped_datasources": []}

    with pytest.raises(ValueError, match="no group that can be built.*mixes BI tools"):
        check_grouping_proposal(proposal, assets)


def test_grouping_proposal_accepts_members_whose_tables_sit_in_different_schemas():
    assets = [asset("orders", tables=["main.sales.orders"]), asset("customers", tables=["main.crm.customers"])]
    proposal = {"groups": [group("Sales", ["orders", "customers"])], "ungrouped_datasources": []}

    checked = check_grouping_proposal(proposal, assets)

    assert [item["member_datasource_ids"] for item in checked["groups"]] == [["orders", "customers"]]
    assert checked["unplaced"] == [] and checked["problems"] == []


def test_a_datasource_without_tables_can_be_a_main_member():
    assets = [asset("orders"), asset("returns", tables=())]
    proposal = {"groups": [group("Sales", ["orders", "returns"])], "ungrouped_datasources": []}

    checked = check_grouping_proposal(proposal, assets)

    assert checked["groups"][0]["member_datasource_ids"] == ["orders", "returns"]


def test_a_broken_group_waits_for_a_person_and_the_valid_groups_are_kept():
    assets = [asset("orders"), asset("visits"), asset("menu", tables=()), asset("hr")]
    proposal = {
        "groups": [
            group("Sales", ["orders"]),
            group("Store visits", ["visits"], helpers=["menu"], confidence=0.4),
            group("Sales", ["hr"]),
        ],
        "ungrouped_datasources": [],
    }

    checked = check_grouping_proposal(proposal, assets)

    # A low confidence keeps the group (step 2 marks it to check); a name used twice does not.
    assert [(item["display_name"], item["confidence"]) for item in checked["groups"]] == [
        ("Sales", 0.9),
        ("Store visits", 0.4),
    ]
    assert {item["datasource_id"]: (item["reason"], item.get("suggested_group")) for item in checked["unplaced"]} == {
        "hr": ("Genie Code proposed two groups named Sales.", "Sales"),
    }
    assert len(checked["problems"]) == 1


def test_a_datasource_placed_twice_or_not_at_all_waits_for_a_person():
    assets = [asset("orders"), asset("returns"), asset("targets"), asset("notes", tables=())]
    proposal = {
        "groups": [group("Sales", ["orders", "returns"]), group("Finance", ["returns", "targets"])],
        "ungrouped_datasources": [{"datasource_id": "ghost", "classification": "UI_HELPER", "reason": "x"}],
    }

    checked = check_grouping_proposal(proposal, assets)

    assert [item["member_datasource_ids"] for item in checked["groups"]] == [["orders"], ["targets"]]
    reasons = {item["datasource_id"]: item["reason"] for item in checked["unplaced"]}
    assert reasons == {
        "returns": "Genie Code put it in more than one place: Sales, Finance.",
        "notes": "Genie Code did not place it in a group.",
    }
    assert any("not in this migration" in problem for problem in checked["problems"])


def _ir_with(relations):
    return {
        "datasource_id": "d",
        "datasource_name": "D",
        "relations": relations,
        "calculations": [],
        "fields": [],
        "connections": [],
        "metadata": {},
    }


def _custom_sql(name, tables, temp_tables=(), sql="SELECT 1"):
    from datasource_semantic_migration.custom_sql import normalized_sql_hash

    return {
        "relation_type": "text",
        "name": name,
        "custom_sql": sql,
        "custom_sql_read": {
            "dialect": "tsql",
            "tables": list(tables),
            "temp_tables": [{"name": "#t", "tables": list(temp_tables), "built": True}] if temp_tables else [],
            "parameters": [],
            "readable": True,
            "error": None,
            "sql_hash": normalized_sql_hash(sql),
        },
    }


def test_custom_sql_with_the_default_name_counts_by_the_tables_it_reads():
    sales = _ir_with([_custom_sql("Custom SQL Query", ["SalesDW.sales.OrderLine"], sql="SELECT a FROM sales.OrderLine")])
    staff = _ir_with([_custom_sql("Custom SQL Query", ["HRDW.hr.Employee"], sql="SELECT b FROM hr.Employee")])

    sales_relations = semantic_features(sales, {"measures": []})["relations"]
    staff_relations = semantic_features(staff, {"measures": []})["relations"]

    assert "custom sql query|text" not in sales_relations
    assert "orderline|table" in sales_relations
    assert not sales_relations & staff_relations


def test_a_table_read_through_a_temp_table_meets_the_same_table_read_directly():
    direct = _ir_with([{"relation_type": "table", "name": "OrderLine", "table": "[sales].[OrderLine]"}])
    through_temp = _ir_with(
        [_custom_sql("Net Orders", ["SalesDW.sales.OrderLine"], temp_tables=["SalesDW.sales.OrderLine"])]
    )

    shared = semantic_features(direct, {"measures": []})["relations"] & semantic_features(
        through_temp, {"measures": []}
    )["relations"]

    assert shared == {"orderline|table"}


def test_a_certain_databricks_table_stands_for_the_source_table_and_a_choice_does_not():
    snowflake = _ir_with([_custom_sql("Custom SQL Query", ["ANALYTICS.PUBLIC.ORDERS"], sql="SELECT 1 FROM ORDERS")])
    sql_server = _ir_with([{"relation_type": "table", "name": "Orders", "table": "[dbo].[Orders]"}])
    certain = [{"source": {"table": "ANALYTICS.PUBLIC.ORDERS"}, "target": {"table": "main.sales.orders"},
                "match": {"how": "given", "provisional": False}}]
    mapped = [{"source": {"table": "Orders"}, "target": {"table": "main.sales.orders"}}]
    choice = [{"source": {"table": "Orders"}, "target": {"table": "main.sales.orders"},
               "match": {"how": "found", "provisional": True}}]

    left = semantic_features(snowflake, {"measures": []}, certain)["relations"]
    right = semantic_features(sql_server, {"measures": []}, mapped)["relations"]
    undecided = semantic_features(sql_server, {"measures": []}, choice)["relations"]

    assert left & right == {"databricks:main.sales.orders"}
    assert undecided == {"orders|table"}


def test_the_grouping_request_names_custom_sql_and_its_tables():
    from datasource_semantic_migration.semantic_groups import (
        _custom_sql_evidence,
        _relation_labels,
        _tables_read_evidence,
    )

    ir = _ir_with(
        [
            _custom_sql("Net Orders", ["SalesDW.sales.OrderLine"], temp_tables=["SalesDW.sales.OrderLine"]),
            {"relation_type": "table", "name": "Stores", "table": "[ref].[Store]"},
        ]
    )
    rows = [{"source": {"table": "Stores"}, "target": {"table": "main.sales.stores"},
             "match": {"how": "found", "provisional": False}}]

    assert _relation_labels(ir) == ['custom SQL "Net Orders"', "stores"]
    assert _tables_read_evidence(ir, rows) == [
        {"table": "SalesDW.sales.OrderLine", "through": "temp_table", "databricks_tables": [], "how": None},
        {"table": "ref.Store", "through": "table", "databricks_tables": ["main.sales.stores"], "how": "found"},
    ]
    assert _custom_sql_evidence(ir) == [
        {"relation": "Net Orders", "dialect": "tsql", "query_id": ir["relations"][0]["custom_sql_read"]["sql_hash"][:12],
         "tables": ["SalesDW.sales.OrderLine"], "temp_tables": ["#t"], "parameters": [], "readable": True}
    ]


def test_mapping_rows_also_match_the_tables_named_in_custom_sql():
    ir = _ir_with([_custom_sql("Custom SQL Query", ["SalesDW.sales.OrderLine"])])
    mapping = {"table_mappings": [{"source": {"table": "OrderLine"}, "target": {"table": "main.sales.order_lines"}}]}

    selected, targets = _mapping_targets(mapping, ir)

    assert targets == ["main.sales.order_lines"]


def test_grouping_goes_on_when_no_datasources_tables_were_found(tmp_path):
    from datasource_semantic_migration.table_mapping import TableMappingError, load_table_mapping

    sample_root, datasource_ir, _, datasource_path, metric_path = tableau_artifacts(tmp_path)
    empty = tmp_path / "table-mapping.normalized.yaml"
    empty.write_text(yaml.safe_dump({"version": "1.0", "table_mappings": [], "relationships": []}), encoding="utf-8")

    request = build_grouping_request(
        inventory={"workflow_run_id": "run-123"},
        datasource_ir_index={
            "datasources": [{"datasource_id": datasource_ir["datasource_id"], "output_path": datasource_path.as_posix()}]
        },
        metric_ir_index={
            "datasources": [{"datasource_id": datasource_ir["datasource_id"], "output_path": metric_path.as_posix()}]
        },
        mapping_path=empty,
        grouping_result_path=tmp_path / "proposal.json",
    )

    # The datasource is still sent to Genie Code, without tables: step 2 asks for them.
    assert [item["datasource_id"] for item in request["datasources"]] == [datasource_ir["datasource_id"]]
    assert all(not item["databricks_tables"] for item in request["datasources"][0]["tables_read"])
    # Everywhere else an empty mapping is still an error, as before.
    with pytest.raises(TableMappingError):
        load_table_mapping(empty)
    assert load_table_mapping(empty, allow_empty=True)["table_mappings"] == []
