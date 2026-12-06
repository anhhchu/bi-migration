import json

from datasource_semantic_migration.table_list import (
    check_table_list,
    databricks_names,
    pair_table_list,
    read_table_list,
    table_list_notes,
    tableau_names,
)

EXISTING_TABLES = {"main.sales.orders", "main.sales.customers", "main.sales.order_returns", "main.sales.people"}
EXISTING_SCHEMAS = {"main.sales", "main.finance", "main.bi_migration", "main.bi_migration_staging"}
DATASOURCES = [
    {"datasource_id": "ds-superstore", "datasource_name": "Sample - Superstore", "file_name": "Superstore.tds",
     "tables": ["Orders", "Returns", "People"]},
    {"datasource_id": "ds-returns", "datasource_name": "Returns Tracker", "file_name": "Returns.tdsx",
     "tables": ["Returns"]},
]


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def checked(tmp_path, *files, checks=None):
    checks = checks if checks is not None else []

    def table_exists(name):
        checks.append(name)
        return name in EXISTING_TABLES

    def schema_exists(name):
        checks.append(name)
        return name in EXISTING_SCHEMAS

    return check_table_list(
        read_table_list(files),
        table_exists=table_exists,
        schema_exists=schema_exists,
        excluded_schemas=["main.bi_migration", "main.bi_migration_staging"],
    )


def test_databricks_names_have_a_fixed_shape_and_look_alikes_are_not_names():
    assert databricks_names("main.sales") == [("schema", "main.sales")]
    assert databricks_names("search main.finance.* too") == [("schema", "main.finance")]
    assert databricks_names("`main`.`sales`.`orders`, main.`sales-eu`.orders.") == [
        ("table", "main.sales.orders"),
        ("table", "main.`sales-eu`.orders"),
    ]
    assert databricks_names("Superstore uses main.sales.orders and main.sales.customers") == [
        ("table", "main.sales.orders"),
        ("table", "main.sales.customers"),
    ]
    for text in ("version 1.0.0", "e.g. this", "a.b.c.d", "see https://host/x", "Orders -> sales"):
        assert databricks_names(text) == [], text


def test_the_plan_example_is_read_in_any_wording(tmp_path):
    path = write(
        tmp_path,
        "databricks-tables.txt",
        "main.sales\nSuperstore uses main.sales.orders and main.sales.customers\nReturns: main.sales.order_returns\n"
        "People -> main.sales.people\nuse only current rows\n",
    )

    result = checked(tmp_path, path)
    pairs = pair_table_list(result, tableau_names(DATASOURCES))

    assert result["schemas"] == ["main.sales"]
    assert result["tables"] == ["main.sales.orders", "main.sales.customers", "main.sales.order_returns", "main.sales.people"]
    assert result["ignored"] == []
    assert [(pair["datasource_id"], pair["table"], pair["tables"]) for pair in pairs] == [
        ("ds-superstore", None, ["main.sales.orders", "main.sales.customers"]),
        ("ds-returns", "Returns", ["main.sales.order_returns"]),
        ("ds-superstore", "Returns", ["main.sales.order_returns"]),
        ("ds-superstore", "People", ["main.sales.people"]),
    ]
    assert pairs[0]["where"] == "line 2"
    assert "use only current rows" in table_list_notes(result)


def test_a_datasource_and_one_of_its_tables_on_a_line_pair_that_table(tmp_path):
    path = write(tmp_path, "tables.txt", "Superstore Returns is in main.sales.order_returns\n")

    pairs = pair_table_list(checked(tmp_path, path), tableau_names(DATASOURCES))

    assert [(pair["datasource_id"], pair["table"]) for pair in pairs] == [("ds-superstore", "Returns")]


def test_names_that_do_not_exist_and_the_workflows_own_schemas_are_ignored_and_listed(tmp_path):
    checks = []
    path = write(
        tmp_path,
        "tables.txt",
        "main.sales.ordrs\nsee orders.csv\nmain.bi_migration_staging.orders_extract\nmain.sales.orders\nmain.sales.orders\n",
    )

    result = checked(tmp_path, path, checks=checks)

    assert result["tables"] == ["main.sales.orders"]
    assert [(item["where"], item["name"], item["reason"]) for item in result["ignored"]] == [
        ("line 1", "main.sales.ordrs", "is not a table in Unity Catalog, or the Job cannot read it."),
        ("line 2", "orders.csv", "is not a schema in Unity Catalog, or the Job cannot read it."),
        ("line 3", "main.bi_migration_staging.orders_extract", "is the workflow's own schema, never searched."),
    ]
    assert checks == ["main.sales.ordrs", "orders.csv", "main.sales.orders"]


def test_yaml_and_one_line_json_are_read_item_by_item(tmp_path):
    yaml_file = write(
        tmp_path,
        "tables.yaml",
        "search: [main.sales, main.finance]\nSuperstore:\n  - main.sales.orders\n  - main.sales.customers\n",
    )
    json_file = write(
        tmp_path,
        "tables.json",
        json.dumps({"Returns Tracker": "main.sales.order_returns", "Superstore": ["main.sales.people"]}),
    )

    result = checked(tmp_path, yaml_file, json_file)
    pairs = pair_table_list(result, tableau_names(DATASOURCES))

    assert result["schemas"] == ["main.sales", "main.finance"]
    assert [(pair["datasource_id"], pair["table"], pair["tables"]) for pair in pairs] == [
        ("ds-superstore", None, ["main.sales.orders", "main.sales.customers"]),
        ("ds-returns", None, ["main.sales.order_returns"]),
        ("ds-superstore", None, ["main.sales.people"]),
    ]
    assert pairs[0]["where"] == "line 2"


def test_a_csv_table_list_is_read_row_by_row(tmp_path):
    path = write(tmp_path, "tables.csv", "tableau,databricks\nOrders,main.sales.orders\n,main.finance\n")

    result = checked(tmp_path, path)
    pairs = pair_table_list(result, tableau_names(DATASOURCES))

    assert result["schemas"] == ["main.finance"]
    assert [(pair["datasource_id"], pair["table"], pair["where"]) for pair in pairs] == [("ds-superstore", "Orders", "row 2")]


def test_a_line_pairing_a_datasource_with_a_schema_says_where_to_search(tmp_path):
    path = write(tmp_path, "tables.txt", "Returns Tracker: main.finance\n")

    pairs = pair_table_list(checked(tmp_path, path), tableau_names(DATASOURCES))

    assert [(pair["datasource_id"], pair["tables"], pair["schemas"]) for pair in pairs] == [
        ("ds-returns", [], ["main.finance"])
    ]
