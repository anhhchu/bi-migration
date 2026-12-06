import json

import pytest
import yaml

from datasource_semantic_migration.table_mapping import (
    TableMappingError,
    check_table_mappings,
    databricks_table_name,
    load_table_mapping,
    normalized_mapping_path,
    problem_text,
    read_table_mappings,
    skipped_mapping_rows,
)


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def pairs(document):
    return [(entry["source"]["table"], entry["target"]["table"]) for entry in document["table_mappings"]]


def reasons(skipped):
    return [problem_text(problem) for problem in skipped]


DASHBOARD_LAYOUT = """mapping_version: 1.0.0
domain: superstore
status: draft
source_system:
  platform: fabric

dataset_mappings:
  - source:
      table: Orders
      grain: one row per order line
      keys: [Row ID]
    target:
      table: main.superstore.sales_order_line_bitemporal
      keys: [sales_line_id, business_valid_from]
      temporal_mode: bitemporal
    columns:
      - {source_column: Row ID, target_column: sales_line_id, conversion: renamed}
      - {source_column: Order Date, target_column: business_valid_from, conversion: temporal}
      - {source_column: Sales, target_expression: net_amount_cents / 100.0, conversion: calculated}
  - source: {table: Orders, keys: [Customer ID]}
    target: {table: main.superstore.customer_bitemporal}
    relationship: {source_key: Customer ID, target_key: customer_id, as_of: Order Date}
    columns:
      - {source_column: Customer Name, target_column: display_name}

validation:
  approval_status: pending
"""


def test_full_format_works_with_or_without_version(tmp_path):
    for version_line in ("version: '1.0'\n", "version: 1.0\n", "version: 1\n", ""):
        path = write(
            tmp_path,
            "full.yaml",
            version_line + "table_mappings:\n  - source: {table: Orders}\n    target: {table: main.sales.orders, grain: order line}\n",
        )
        document = load_table_mapping(path)
        assert pairs(document) == [("Orders", "main.sales.orders")]
        assert document["table_mappings"][0]["target"]["grain"] == "order line"


def test_simple_yaml_map_and_flat_list(tmp_path):
    simple = write(tmp_path, "simple.yaml", "Orders: main.sales.orders\nReturns: main.sales.returns\n")
    flat = write(tmp_path, "flat.yml", "- tableau_table: Orders\n  databricks_table: main.sales.orders\n")

    assert pairs(load_table_mapping(simple)) == [("Orders", "main.sales.orders"), ("Returns", "main.sales.returns")]
    assert pairs(load_table_mapping(flat)) == [("Orders", "main.sales.orders")]


def test_csv_with_flexible_headers_and_extra_columns(tmp_path):
    path = write(
        tmp_path,
        "my tables.csv",
        "Source Table,Target Table,Datasource,Grain,Business Keys,Notes\n"
        "Orders,main.sales.orders,Superstore,one row per order line,Order ID;Product ID,ignored\n"
        ",,,,,\n",
    )
    entry = load_table_mapping(path)["table_mappings"][0]

    assert entry["source"] == {"table": "Orders", "datasource": "Superstore"}
    assert entry["target"]["table"] == "main.sales.orders"
    assert entry["target"]["business_keys"] == ["Order ID", "Product ID"]


def test_json_and_several_files_are_merged(tmp_path):
    first = write(tmp_path, "a.json", '{"mappings": [{"from": "Orders", "to": "main.sales.orders"}]}')
    second = write(tmp_path, "b.csv", "source,target\nPeople,main.sales.people\n")

    assert pairs(load_table_mapping([first, second])) == [("Orders", "main.sales.orders"), ("People", "main.sales.people")]


def test_clear_errors_name_what_to_fix_when_nothing_is_usable(tmp_path):
    missing_target = write(tmp_path, "m.csv", "source_table,target_table\nOrders,\n")
    short_target = write(tmp_path, "s.yaml", "Orders: orders\n")
    empty = write(tmp_path, "e.yaml", "")

    with pytest.raises(TableMappingError, match="m.csv, row 2: missing the Databricks"):
        load_table_mapping(missing_target)
    with pytest.raises(TableMappingError, match=r"s.yaml, line 1: 'orders' is not a full Databricks table name"):
        load_table_mapping(short_target)
    with pytest.raises(TableMappingError, match="No table mappings found"):
        load_table_mapping(empty)


def test_dashboard_dataset_mappings_layout_is_read_with_columns_keys_and_relationship(tmp_path):
    path = write(tmp_path, "superstore.yaml", DASHBOARD_LAYOUT)

    mapping, skipped = read_table_mappings(path)
    lines, customers = mapping["table_mappings"]

    assert skipped == []
    assert pairs(mapping) == [
        ("Orders", "main.superstore.sales_order_line_bitemporal"),
        ("Orders", "main.superstore.customer_bitemporal"),
    ]
    assert lines["source"]["business_keys"] == ["Row ID"]
    assert lines["target"]["business_keys"] == ["sales_line_id", "business_valid_from"]
    assert lines["target"]["temporal_model"] == "bitemporal"
    assert lines["columns"] == {"Row ID": "sales_line_id", "Order Date": "business_valid_from"}
    assert lines["unit_conversions"] == [
        {"source_field": "Sales", "target_expression": "net_amount_cents / 100.0", "conversion": "calculated"}
    ]
    assert customers["relationship"] == {"source_key": "Customer ID", "target_key": "customer_id", "as_of": "Order Date"}
    assert customers["columns"] == {"Customer Name": "display_name"}


def test_rows_are_read_from_a_list_under_any_name(tmp_path):
    path = write(
        tmp_path,
        "tables.yaml",
        "owner: data team\nsales_tables:\n  - {source: Orders, target: main.sales.orders}\n"
        "notes:\n  - keep current rows only\n",
    )

    mapping, skipped = read_table_mappings(path)

    assert pairs(mapping) == [("Orders", "main.sales.orders")]
    assert skipped == []


def test_metadata_is_never_read_as_a_table_pair(tmp_path):
    path = write(
        tmp_path,
        "simple.yaml",
        "mapping_version: 1.0.0\ndomain: superstore\nowner: {team: finance}\nOrders: main.sales.orders\n",
    )

    mapping, skipped = read_table_mappings(path)

    assert pairs(mapping) == [("Orders", "main.sales.orders")]
    assert reasons(skipped) == [
        "simple.yaml, line 1: '1.0.0' is not a full Databricks table name (catalog.schema.table).",
        "simple.yaml, line 2: 'superstore' is not a full Databricks table name (catalog.schema.table).",
    ]


def test_a_bad_row_is_left_out_with_its_line_and_the_rest_is_used(tmp_path):
    path = write(
        tmp_path,
        "mapping.yaml",
        "table_mappings:\n"
        "  - source: {table: Orders}\n"
        "    target: {table: main.sales.orders}\n"
        "  - source: {table: Returns}\n"
        "    target: {grain: one row per return}\n",
    )

    mapping, skipped = read_table_mappings(path)

    assert pairs(mapping) == [("Orders", "main.sales.orders")]
    assert reasons(skipped) == [
        "mapping.yaml, line 4: missing the Databricks (target) table. Each row needs both a source and a target table."
    ]


def test_a_bad_file_is_left_out_and_the_other_files_are_used(tmp_path):
    broken = write(tmp_path, "broken.yaml", "table_mappings: [\n")
    newer = write(tmp_path, "newer.yaml", "version: 2\ntable_mappings: []\n")
    other_type = write(tmp_path, "notes.md", "Orders: main.sales.orders\n")
    good = write(tmp_path, "good.csv", "source,target\nOrders,main.sales.orders\n")

    mapping, skipped = read_table_mappings([broken, newer, other_type, good])

    assert pairs(mapping) == [("Orders", "main.sales.orders")]
    assert [problem["file"] for problem in skipped] == ["broken.yaml", "newer.yaml", "notes.md"]
    assert "not valid YAML" in skipped[0]["reason"]
    assert "unsupported mapping version '2'" in skipped[1]["reason"]
    assert "use a .yaml, .yml, .json, or .csv file" in skipped[2]["reason"]


def test_one_row_per_column_csv_becomes_one_entry_per_table_pair(tmp_path):
    path = write(
        tmp_path,
        "columns.csv",
        "Datasource,Source Field,Source Table,Target Table,Target Field,Conversion,Notes\n"
        "Superstore,Row ID,Orders$,main.sales.order_lines,sales_line_id,renamed,\n"
        "Superstore,Sales,Orders$,main.sales.order_lines,net_amount_cents / 100.0,calculated,cents to dollars\n"
        "Superstore,Customer Name,Orders$,main.sales.customers,display_name,temporal,\n"
        "Superstore,Returned,Returns$,main.sales.returns,CASE WHEN returned_flag THEN 'Yes' ELSE 'No' END,calculated,\n",
    )

    mapping, skipped = read_table_mappings(path)
    lines = mapping["table_mappings"][0]

    assert skipped == []
    assert pairs(mapping) == [
        ("Orders$", "main.sales.order_lines"),
        ("Orders$", "main.sales.customers"),
        ("Returns$", "main.sales.returns"),
    ]
    assert lines["source"] == {"table": "Orders$", "datasource": "Superstore"}
    assert lines["columns"] == {"Row ID": "sales_line_id"}
    assert lines["unit_conversions"] == [
        {
            "source_field": "Sales",
            "target_expression": "net_amount_cents / 100.0",
            "conversion": "calculated",
            "notes": "cents to dollars",
        }
    ]
    assert mapping["table_mappings"][2]["unit_conversions"][0]["source_field"] == "Returned"


def test_tables_the_job_cannot_find_are_left_out_and_each_is_checked_once(tmp_path):
    path = write(
        tmp_path,
        "mapping.csv",
        "source,target,datasource\nOrders,main.sales.orders,A\nOrders,main.sales.orders,B\nPeople,main.sales.peple,\n",
    )
    checked = []

    def table_exists(name):
        checked.append(name)
        return name == "main.sales.orders"

    mapping, skipped = read_table_mappings(path, table_exists=table_exists)

    assert pairs(mapping) == [("Orders", "main.sales.orders"), ("Orders", "main.sales.orders")]
    assert checked == ["main.sales.orders", "main.sales.peple"]
    assert reasons(skipped) == [
        "mapping.csv, row 4: main.sales.peple was not found in Unity Catalog, or the Job cannot read it."
    ]


def test_databricks_table_names_accept_backticks_and_reject_look_alikes():
    assert databricks_table_name("`main`.`sales`.`orders`") == "main.sales.orders"
    assert databricks_table_name(" main.`sales-eu`.orders ") == "main.`sales-eu`.orders"
    for look_alike in ("1.0.0", "orders.csv", "superstore", "main.sales", "main.sales.orders.extra", None, 3):
        assert databricks_table_name(look_alike) is None


def test_relationships_the_build_cannot_profile_are_left_out(tmp_path):
    path = write(
        tmp_path,
        "mapping.yaml",
        "table_mappings:\n  - {source: Orders, target: main.sales.orders}\n"
        "relationships:\n"
        "  - left: {table: main.sales.orders, columns: [customer_id]}\n"
        "    right: {table: main.sales.customers, columns: [customer_id]}\n"
        "  - left: {table: Orders}\n"
        "    right: {table: main.sales.customers, columns: [customer_id]}\n",
    )

    mapping, skipped = read_table_mappings(path)

    assert mapping["relationships"] == [
        {
            "name": "orders_to_customers",
            "left": {"table": "main.sales.orders", "columns": ["customer_id"]},
            "right": {"table": "main.sales.customers", "columns": ["customer_id"]},
            "cardinality": "many_to_one",
        }
    ]
    assert reasons(skipped) == ["mapping.yaml, line 6: the relationship's left side needs a full Databricks table name."]


def test_run_check_writes_the_normalized_mapping_and_what_was_left_out(tmp_path):
    mapping_file = write(tmp_path, "superstore.yaml", DASHBOARD_LAYOUT)
    internal = tmp_path / "_internal"

    check = check_table_mappings(
        [str(mapping_file)],
        mappings_path=str(tmp_path),
        internal_root=internal,
        table_exists=lambda name: name.endswith("sales_order_line_bitemporal"),
    )

    normalized = yaml.safe_load(normalized_mapping_path(internal, [str(mapping_file)]).read_text(encoding="utf-8"))
    assert pairs(normalized) == [("Orders", "main.superstore.sales_order_line_bitemporal")]
    assert check["row_count"] == 1
    assert check["files"] == ["superstore.yaml"]
    assert reasons(skipped_mapping_rows(internal)) == [
        "superstore.yaml, line 20: main.superstore.customer_bitemporal was not found in Unity Catalog, or the Job "
        "cannot read it."
    ]


def test_run_check_fails_early_when_nothing_is_usable(tmp_path):
    mapping_file = write(tmp_path, "tables.yaml", "domain: superstore\n")
    internal = tmp_path / "_internal"

    with pytest.raises(TableMappingError, match="No table list found at /Volumes/x/mappings"):
        check_table_mappings([], mappings_path="/Volumes/x/mappings", internal_root=internal)
    with pytest.raises(TableMappingError, match="Left out: tables.yaml, line 1: 'superstore' is not a full"):
        check_table_mappings([str(mapping_file)], mappings_path=str(tmp_path), internal_root=internal)
    assert json.loads((internal / "table-mapping-check.json").read_text(encoding="utf-8"))["row_count"] == 0
    assert not (internal / "table-mapping.normalized.yaml").exists()


def test_runs_started_before_the_check_read_the_mapping_files_when_needed(tmp_path):
    mapping_file = write(tmp_path, "m.csv", "source,target\nOrders,main.sales.orders\n")
    internal = tmp_path / "_internal"
    internal.mkdir()
    path = normalized_mapping_path(internal, [str(mapping_file)])

    assert pairs(yaml.safe_load(path.read_text(encoding="utf-8"))) == [("Orders", "main.sales.orders")]
    assert skipped_mapping_rows(internal) == []


def test_a_table_list_alone_is_enough_and_its_unknown_names_are_listed(tmp_path):
    table_list = write(tmp_path, "databricks-tables.txt", "main.sales\nReturns: main.sales.order_returns\nmain.sales.ordrs\n")
    csv_list = write(tmp_path, "schemas.csv", "schema\nmain.finance\n")
    internal = tmp_path / "_internal"

    check = check_table_mappings(
        [str(table_list), str(csv_list)],
        mappings_path=str(tmp_path),
        internal_root=internal,
        table_exists=lambda name: name != "main.sales.ordrs",
        schema_exists=lambda name: name in {"main.sales", "main.finance"},
        excluded_schemas=["main.bi_migration"],
    )

    assert check["row_count"] == 0
    assert check["listed_schemas"] == ["main.sales", "main.finance"]
    assert check["listed_tables"] == ["main.sales.order_returns"]
    # The CSV is a table list, not a broken mapping: its rows are not reported.
    assert reasons(check["skipped"]) == [
        "databricks-tables.txt, line 3: main.sales.ordrs is not a table in Unity Catalog, or the Job cannot read it."
    ]
    assert yaml.safe_load((internal / "table-mapping.normalized.yaml").read_text(encoding="utf-8"))["table_mappings"] == []
    saved = json.loads((internal / "table-matching" / "table-list.json").read_text(encoding="utf-8"))
    assert saved["schemas"] == ["main.sales", "main.finance"]
    assert [note["file"] for note in saved["notes"]] == ["databricks-tables.txt", "schemas.csv"]


def test_a_detailed_mappings_text_is_not_passed_as_notes(tmp_path):
    mapping_file = write(tmp_path, "superstore.yaml", DASHBOARD_LAYOUT)
    notes_file = write(tmp_path, "notes.txt", "main.superstore\namounts are in cents\n")
    internal = tmp_path / "_internal"

    check_table_mappings([str(mapping_file), str(notes_file)], mappings_path=str(tmp_path), internal_root=internal)

    saved = json.loads((internal / "table-matching" / "table-list.json").read_text(encoding="utf-8"))
    assert [note["file"] for note in saved["notes"]] == ["notes.txt"]
