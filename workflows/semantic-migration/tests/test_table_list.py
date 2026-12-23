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


COLUMNS = {"main.sales.orders": {"net_amount_usd", "order_dt", "order_id"}}
COLUMN_DATASOURCES = [
    {"datasource_id": "ds-superstore", "datasource_name": "Sample - Superstore", "file_name": "Superstore.tds",
     "tables": {"orders": {"name": "Orders", "columns": ["Order ID", "Order Date", "Sales"], "schemas": []},
                "returns": {"name": "Returns", "columns": ["Order ID", "Returned"], "schemas": []}}},
    {"datasource_id": "ds-finance", "datasource_name": "Finance", "file_name": "Finance.tds",
     "tables": {"ledger": {"name": "Ledger", "columns": ["Sales", "Date"], "schemas": []}}},
]


def checked_with_columns(tmp_path, text, name="tables.txt"):
    return check_table_list(
        read_table_list([write(tmp_path, name, text)]),
        table_exists=lambda table: table in EXISTING_TABLES,
        schema_exists=lambda schema: schema in EXISTING_SCHEMAS,
        column_exists=lambda table, column: column.casefold() in COLUMNS.get(table, set()),
    )


def test_a_four_part_name_is_a_databricks_column_and_its_table_is_searched(tmp_path):
    from datasource_semantic_migration.table_list import pair_columns

    assert databricks_names("Sales: main.sales.orders.net_amount_usd") == [("column", "main.sales.orders.net_amount_usd")]
    assert databricks_names("Order Date -> `main`.`sales`.`orders`.`order dt`") == [
        ("column", "main.sales.orders.`order dt`")
    ]
    result = checked_with_columns(
        tmp_path,
        "main.sales\nSales: main.sales.orders.net_amount_usd\nProfit: main.sales.orders.margin\n"
        "Cost: main.sales.missing.cost\n",
    )

    assert result["tables"] == ["main.sales.orders"]
    assert [(item["name"], item["reason"]) for item in result["ignored"]] == [
        ("main.sales.orders.margin", "is not a column of main.sales.orders."),
        ("main.sales.missing.cost", "is a column of main.sales.missing, which is not a table in Unity Catalog, "
                                    "or the Job cannot read it."),
    ]
    # A line with only a column pairs no datasource with tables.
    assert pair_table_list(result, tableau_names(DATASOURCES)) == []
    assert pair_columns(result, COLUMN_DATASOURCES) == [
        {"file": "tables.txt", "where": "line 2", "datasource_id": "ds-superstore", "table": None, "column": "Sales",
         "target_table": "main.sales.orders", "target_column": "net_amount_usd"},
        {"file": "tables.txt", "where": "line 2", "datasource_id": "ds-finance", "table": None, "column": "Sales",
         "target_table": "main.sales.orders", "target_column": "net_amount_usd"},
    ]


def test_a_datasource_or_tableau_table_on_the_line_narrows_a_renamed_column(tmp_path):
    from datasource_semantic_migration.table_list import pair_columns

    lines = "Sample - Superstore / Sales: main.sales.orders.net_amount_usd\nOrders.Order Date = main.sales.orders.order_dt\n"
    pairs = pair_columns(checked_with_columns(tmp_path, lines), COLUMN_DATASOURCES)

    assert [(pair["datasource_id"], pair["table"], pair["column"], pair["target_column"]) for pair in pairs] == [
        ("ds-superstore", None, "Sales", "net_amount_usd"),
        ("ds-superstore", "Orders", "Order Date", "order_dt"),
    ]


def test_a_word_of_the_column_never_names_another_datasources_table(tmp_path):
    from datasource_semantic_migration.table_list import pair_columns

    calendar = {"datasource_id": "ds-calendar", "datasource_name": "Calendar", "file_name": "Calendar.tds",
                "tables": {"date": {"name": "Date", "columns": ["Date", "Holiday"], "schemas": []}}}
    lines = "Sample - Superstore / Order Date: main.sales.orders.order_dt\n"
    pairs = pair_columns(checked_with_columns(tmp_path, lines), [*COLUMN_DATASOURCES, calendar])

    # "Date" inside "Order Date" is not the Calendar's table Date, which would narrow the pair to it.
    assert [(pair["datasource_id"], pair["table"], pair["column"]) for pair in pairs] == [
        ("ds-superstore", None, "Order Date"),
    ]


def test_the_guides_example_with_headings_is_read_part_by_part(tmp_path):
    from datasource_semantic_migration.table_list import pair_columns

    text = (
        "# 1. Where to search: Databricks schemas or tables\n"
        "main.sales\n"
        "# no longer used: main.finance\n"
        "\n"
        "# 2. Optional: the tables a Tableau datasource or table reads\n"
        "Sample - Superstore: main.sales.orders, main.sales.customers\n"
        "\n"
        "# 3. Optional: renamed columns, the Tableau column, then its Databricks column\n"
        "Sales: main.sales.orders.net_amount_usd\n"
        "Orders.Order Date: main.sales.orders.order_dt\n"
    )
    result = checked_with_columns(tmp_path, text)

    # A line starting with # is a heading or a comment: its names are never read, but it stays in the notes.
    assert result["schemas"] == ["main.sales"]
    assert "# 3. Optional: renamed columns" in table_list_notes(result)
    assert [(pair["datasource_id"], pair["tables"]) for pair in pair_table_list(result, tableau_names(DATASOURCES))] == [
        ("ds-superstore", ["main.sales.orders", "main.sales.customers"]),
    ]
    assert [(pair["datasource_id"], pair["table"], pair["column"]) for pair in pair_columns(result, COLUMN_DATASOURCES)] == [
        ("ds-superstore", None, "Sales"),
        ("ds-finance", None, "Sales"),
        ("ds-superstore", "Orders", "Order Date"),
    ]


def test_yaml_sections_are_read_entry_by_entry(tmp_path):
    from datasource_semantic_migration.table_list import pair_columns

    text = (
        "search:\n"
        "  - main.sales\n"
        "datasources:\n"
        "  Sample - Superstore: [main.sales.orders, main.sales.customers]\n"
        "  Returns: main.sales.order_returns\n"
        "renamed_columns:\n"
        "  Sales: main.sales.orders.net_amount_usd\n"
        "  Orders.Order Date: main.sales.orders.order_dt\n"
    )
    result = checked_with_columns(tmp_path, text, name="databricks-tables.yaml")
    pairs = pair_table_list(result, tableau_names(DATASOURCES))
    columns = pair_columns(result, COLUMN_DATASOURCES)

    # Each datasource gets only its own tables, and each renamed column is its own pair.
    assert [(pair["datasource_id"], pair["table"], pair["tables"], pair["where"]) for pair in pairs] == [
        ("ds-superstore", None, ["main.sales.orders", "main.sales.customers"], "line 4"),
        ("ds-returns", "Returns", ["main.sales.order_returns"], "line 5"),
        ("ds-superstore", "Returns", ["main.sales.order_returns"], "line 5"),
    ]
    assert [(pair["column"], pair["target_column"], pair["where"]) for pair in columns] == [
        ("Sales", "net_amount_usd", "line 7"),
        ("Sales", "net_amount_usd", "line 7"),
        ("Order Date", "order_dt", "line 8"),
    ]


def test_renamed_columns_are_read_from_csv_and_yaml_too(tmp_path):
    from datasource_semantic_migration.table_list import pair_columns

    csv_pairs = pair_columns(
        checked_with_columns(tmp_path, "tableau_column,databricks_column\nOrder Date,main.sales.orders.order_dt\n",
                             name="renames.csv"),
        COLUMN_DATASOURCES,
    )
    yaml_pairs = pair_columns(
        checked_with_columns(tmp_path, "renamed:\n  - Order Date: main.sales.orders.order_dt\n", name="renames.yaml"),
        COLUMN_DATASOURCES,
    )

    assert [(pair["column"], pair["target_column"]) for pair in csv_pairs] == [("Order Date", "order_dt")]
    assert [(pair["column"], pair["target_column"]) for pair in yaml_pairs] == [("Order Date", "order_dt")]


def test_a_csv_of_renamed_columns_is_a_table_list_and_no_row_is_reported_broken(tmp_path):
    import json as json_module

    from datasource_semantic_migration.table_mapping import TABLE_LIST_FILE, check_table_mappings

    for text in ("tableau_column,databricks_column\nSales,main.sales.orders.net_amount_usd\n",
                 "Sales,main.sales.orders.net_amount_usd\nOrder Date,main.sales.orders.order_dt\n"):
        path = write(tmp_path, "renames.csv", text)
        check = check_table_mappings(
            [str(path)], mappings_path=str(tmp_path), internal_root=tmp_path / "internal",
            table_exists=lambda table: table in EXISTING_TABLES, schema_exists=lambda schema: False,
            column_exists=lambda table, column: column.casefold() in COLUMNS.get(table, set()),
        )
        table_list = json_module.loads((tmp_path / "internal" / TABLE_LIST_FILE).read_text())

        assert check["skipped"] == [], text
        assert check["row_count"] == 0
        assert table_list["tables"] == ["main.sales.orders"]


def test_a_two_part_tableau_name_before_a_databricks_name_is_not_reported_but_a_mistyped_schema_is(tmp_path):
    result = checked(tmp_path, write(tmp_path, "tables.txt", "sales.OrderLine: main.sales.orders\nmain.sales, main.salez\n"))

    assert [item["name"] for item in result["ignored"]] == ["main.salez"]
    assert "sales.OrderLine" in result["lines"][0]["rest"]


def test_a_renamed_column_line_names_the_source_column_and_may_name_its_table_by_a_short_name(tmp_path):
    from datasource_semantic_migration.table_list import pair_columns

    datasources = [{
        "datasource_id": "ds-sql", "datasource_name": "Store Sales", "file_name": "Store Sales.tds",
        "tables": {"orderline": {"name": "SalesDW.sales.OrderLine", "columns": ["NetAmountUSD", "StoreID"], "schemas": [],
                                 "names": ["SalesDW.sales.OrderLine", "sales.OrderLine", "OrderLine"]}},
    }]
    lines = (
        "OrderLine / NetAmountUSD: main.sales.orders.net_amount_usd\n"
        "net: main.sales.orders.order_dt\n"  # the custom SQL's name after AS: not a source column, pairs nothing
    )
    pairs = pair_columns(checked_with_columns(tmp_path, lines), datasources)

    assert [(pair["table"], pair["column"], pair["target_column"]) for pair in pairs] == [
        ("SalesDW.sales.OrderLine", "NetAmountUSD", "net_amount_usd"),
    ]


def test_a_pair_narrowed_to_one_datasource_holds_for_others_on_the_same_physical_table(tmp_path):
    from datasource_semantic_migration.table_list import pair_columns

    def usage(datasource_id, name, identity):
        return {"datasource_id": datasource_id, "datasource_name": name, "file_name": f"{name}.tds",
                "tables": {"usage_export": {"name": "usage_export", "columns": ["Usage Day", "Units"],
                                            "schemas": [], "identity": identity}}}

    datasources = [
        usage("ds-billing", "Billing Export", "srv|finance|finance.usage_export"),
        usage("ds-regional", "Regional Usage", "srv|finance|finance.usage_export"),
        usage("ds-other", "Other Usage", "srv|archive|finance.usage_export"),
    ]
    lines = "Billing Export / Usage Day: main.sales.orders.order_dt\n"
    pairs = pair_columns(checked_with_columns(tmp_path, lines), datasources)

    # One source column of one physical table: Regional Usage reads it too; Other Usage reads another database's table.
    assert sorted((pair["datasource_id"], pair["column"], pair["target_column"]) for pair in pairs) == [
        ("ds-billing", "Usage Day", "order_dt"),
        ("ds-regional", "Usage Day", "order_dt"),
    ]

    # A line for that datasource itself wins.
    lines += "Regional Usage / Usage Day: main.sales.orders.net_amount_usd\n"
    pairs = pair_columns(checked_with_columns(tmp_path, lines), datasources)
    assert sorted((pair["datasource_id"], pair["target_column"]) for pair in pairs) == [
        ("ds-billing", "order_dt"),
        ("ds-regional", "net_amount_usd"),
    ]
