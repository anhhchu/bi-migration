import json
from pathlib import Path

import yaml

from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.group_decisions import (
    apply_group_decisions,
    effective_groups,
    load_proposed_grouping,
    locked_groups,
    unplaced_without_answer,
)
from datasource_semantic_migration.semantic_groups import PROPOSED_GROUPING_FILE, unique_slug, write_group
from datasource_semantic_migration.table_decisions import datasources_without_tables

TABLES = {
    "orders": ["main.sales.order_lines"],
    "returns": ["main.sales.returns"],
    "targets": ["main.finance.targets"],
    "visits": [],
    "menu": [],
}


def asset(datasource_id):
    return {
        "datasource_id": datasource_id,
        "datasource_name": datasource_id.title(),
        "source_system": "tableau",
        "source_path": f"/Volumes/main/inputs/{datasource_id}.tdsx",
        "document_path": f"{datasource_id}.tds",
        "datasource_ir_path": f"/ir/{datasource_id}.json",
        "metric_ir_path": f"/metric-ir/{datasource_id}.json",
        "extract_origin": None,
        "features": {"relations": set(), "calculations": set(), "fields": set()},
        "target_tables": TABLES[datasource_id],
    }


ASSETS = [asset(datasource_id) for datasource_id in TABLES]
MAPPING = {
    "table_mappings": [
        {"source": {"table": "Orders", "datasource": "Orders"}, "target": {"table": "main.sales.order_lines"}, "match": {"outcome": "found"}},
        {"source": {"table": "Returns", "datasource": "Returns"}, "target": {"table": "main.sales.returns"}, "match": {"outcome": "found"}},
        {"source": {"table": "Targets", "datasource": "Targets"}, "target": {"table": "main.finance.targets"}, "match": {"outcome": "found"}},
    ],
    "relationships": [],
}


def propose(run_root, groups, unplaced=()):
    """A run as Propose writes it: group folders, the groups index, and Propose's grouping."""
    assets_by_id = {item["datasource_id"]: item for item in ASSETS}
    used: set[str] = set()
    entries = []
    for name, members, helpers in groups:
        slug = unique_slug(name, "0" * 64, used)
        entries.append(
            write_group(
                group={"display_name": name, "domain": name, "confidence": 0.9, "rationale": "", "step2_key": slug,
                       "member_datasource_ids": members, "helper_datasource_ids": helpers},
                assets_by_id=assets_by_id, mapping=MAPPING, run_root=run_root, slug=slug, workflow_run_id="run",
                candidate_catalog="main", candidate_schema="bi_migration",
            )
        )
    write_json_artifact(
        {
            "groups": [
                {"key": entry["group_id"], "display_name": name, "domain": name, "confidence": 0.9, "rationale": "",
                 "members": members, "helpers": helpers}
                for entry, (name, members, helpers) in zip(entries, groups)
            ],
            "unplaced": [{"datasource_id": item, "reason": "Genie Code did not place it in a group."} for item in unplaced],
            "ungrouped": [],
            "datasources": {},
        },
        Path(run_root) / PROPOSED_GROUPING_FILE,
    )
    return {"workflow_run_id": "run", "groups": entries, "unplaced_datasources": [], "summary": {}}


def manifest(entry):
    return json.loads(Path(entry["group_manifest_path"]).read_text(encoding="utf-8"))


def apply(index, decisions, run_root, locked=frozenset()):
    return apply_group_decisions(
        index, decisions, run_root=run_root, semantic_assets=ASSETS, mapping=MAPPING,
        candidate_catalog="main", candidate_schema="bi_migration", locked=set(locked),
    )


def test_effective_groups_follow_moves_new_groups_and_names():
    proposed = {
        "groups": [
            {"key": "sales", "display_name": "Sales", "members": ["orders", "returns"], "helpers": ["menu"]},
            {"key": "finance", "display_name": "Finance", "members": ["targets"], "helpers": []},
        ],
        "unplaced": [{"datasource_id": "visits", "reason": "x"}],
        "ungrouped": [],
    }
    decisions = {
        "placements": {"returns": {"group": "new-1"}, "visits": {"group": "sales"}, "targets": {"group": "gone"}},
        "groups": {"new-1": {"display_name": "Returns", "new": True}, "finance": {"display_name": "Plan and budget"}},
    }

    result = effective_groups(proposed, decisions)

    assert [(group["key"], group["display_name"], group["members"], group["helpers"]) for group in result["groups"]] == [
        ("sales", "Sales", ["orders", "visits"], ["menu"]),
        ("finance", "Plan and budget", ["targets"], []),  # a placement into an unknown group is ignored
        ("new-1", "Returns", ["returns"], []),
    ]
    assert result["unplaced"] == []


def test_a_group_whose_datasources_all_moved_away_is_dropped():
    proposed = {
        "groups": [
            {"key": "sales", "display_name": "Sales", "members": ["orders"], "helpers": ["menu"]},
            {"key": "finance", "display_name": "Finance", "members": ["targets"], "helpers": []},
        ],
        "unplaced": [],
    }

    result = effective_groups(proposed, {"placements": {"orders": {"group": "finance"}}})

    assert [(group["key"], group["members"]) for group in result["groups"]] == [("finance", ["targets", "orders"])]


def test_moves_renames_and_new_groups_are_written_before_the_build(tmp_path):
    index = propose(tmp_path, [("Finance", ["targets"], []), ("Sales", ["orders", "returns"], ["menu"])], unplaced=["visits"])
    decisions = {
        "placements": {"returns": {"group": "new-1"}, "visits": {"group": "sales"}},
        "groups": {"new-1": {"display_name": "Product returns", "new": True}, "sales": {"display_name": "Retail sales"}},
    }

    changes = apply(index, decisions, tmp_path)
    again = apply(index, decisions, tmp_path)

    assert [(entry["group_id"], entry["step2_key"], entry["display_name"]) for entry in index["groups"]] == [
        ("finance", "finance", "Finance"),
        ("retail-sales", "sales", "Retail sales"),
        ("product-returns", "new-1", "Product returns"),
    ]
    sales = manifest(index["groups"][1])
    assert [item["datasource_id"] for item in sales["datasources"]] == ["orders", "visits"]
    assert [item["datasource_id"] for item in sales["supporting_datasources"]] == ["menu"]
    assert sales["candidate_metric_view_fqn"] == "main.bi_migration.retail_sales_candidate"
    assert sales["target_tables"] == ["main.sales.order_lines"]
    mapping = yaml.safe_load(Path(sales["mapping_path"]).read_text(encoding="utf-8"))
    assert [row["target"]["table"] for row in mapping["table_mappings"]] == ["main.sales.order_lines"]
    assert manifest(index["groups"][2])["target_tables"] == ["main.sales.returns"]
    # The renamed group's Propose folder is gone; the unchanged group was not written again.
    assert not (tmp_path / "groups" / "sales").exists()
    assert {change["group"] for change in changes} == {"Retail sales", "Product returns"}
    assert again == []
    assert index["summary"]["unplaced_datasource_count"] == 0


def test_built_groups_never_change(tmp_path):
    index = propose(tmp_path, [("Finance", ["targets"], []), ("Sales", ["orders", "returns"], [])])
    index["groups"][1]["status"] = "LEFT_OUT"  # left out at the first approval, not built
    before = Path(index["groups"][0]["group_manifest_path"]).read_text(encoding="utf-8")
    decisions = {
        "placements": {"returns": {"group": "new-1"}},
        "groups": {"finance": {"display_name": "Plan and budget"}, "new-1": {"display_name": "Returns", "new": True}},
    }

    locked = locked_groups(index, approved=True)
    apply(index, decisions, tmp_path, locked=locked)

    assert locked == {"finance"}
    # The built group keeps its name and files; the groups not built follow the answers.
    assert Path(index["groups"][0]["group_manifest_path"]).read_text(encoding="utf-8") == before
    assert [entry["display_name"] for entry in index["groups"]] == ["Finance", "Sales", "Returns"]
    assert [item["datasource_id"] for item in manifest(index["groups"][1])["datasources"]] == ["orders"]


def test_a_folder_with_build_output_is_kept_when_its_group_changes(tmp_path):
    index = propose(tmp_path, [("Sales", ["orders", "returns"], [])])
    (tmp_path / "groups" / "sales" / "metric-view.yaml").write_text("version: 1\n", encoding="utf-8")

    apply(index, {"groups": {"sales": {"display_name": "Retail sales"}}}, tmp_path)

    assert index["groups"][0]["group_id"] == "retail-sales"
    assert (tmp_path / "groups" / "sales" / "metric-view.yaml").is_file()


def test_unplaced_datasources_wait_until_placed_or_left_out(tmp_path):
    index = propose(tmp_path, [("Sales", ["orders"], [])], unplaced=["visits", "menu"])
    proposed = load_proposed_grouping(tmp_path, index)

    assert unplaced_without_answer(proposed, {}) == ["visits", "menu"]
    assert unplaced_without_answer(
        proposed, {"placements": {"visits": {"group": "sales"}}, "datasources": {"menu": {"left_out": True}}}
    ) == []


def test_a_main_datasource_without_tables_stops_the_build_until_it_has_an_answer(tmp_path):
    index = propose(tmp_path, [("Sales", ["orders", "visits"], [])])
    index["table_matches"] = [
        {"datasource_id": "orders", "outcome": "found", "tables": [{"table": "main.sales.order_lines"}]},
        {"datasource_id": "visits", "outcome": "not_found", "tables": []},
    ]

    assert datasources_without_tables(index, {}) == ["Visits (Sales)"]
    assert datasources_without_tables(index, {"datasources": {"visits": {"tables": ["main.ops.visits"]}}}) == []


def test_a_group_another_active_run_builds_is_not_reported_by_this_run(tmp_path):
    from datasource_semantic_migration.group_decisions import built_by_another_run

    index = propose(tmp_path, [("Finance", ["targets"], []), ("Sales", ["orders"], [])])
    finance, sales = index["groups"]
    finance["migration_run_id"], sales["migration_run_id"] = "100", "200"
    active = {"200"}

    assert not built_by_another_run(finance, "100", active.__contains__)  # this run's own group
    assert built_by_another_run(sales, "100", active.__contains__)  # approved later, still building
    assert not built_by_another_run(sales, "100", set().__contains__)  # that run ended: reported (failed) here
    (Path(sales["internal_path"]) / "final-result.json").write_text("{}", encoding="utf-8")
    assert not built_by_another_run(sales, "100", active.__contains__)  # built: reported with its result
    assert not built_by_another_run({**sales, "migration_run_id": None}, "100", active.__contains__)
