import hashlib

import pytest

from datasource_semantic_migration.artifacts import sha256_file
from datasource_semantic_migration.sources.tableau.parser import parse_tableau_datasource
from datasource_semantic_migration.table_matching import (
    candidate_hints,
    column_words,
    datasource_columns,
    mapping_rows,
    match_datasource,
    same_column,
    table_metadata,
)
from sample_files import sample_file

TEMPORAL = ("business_valid_from", "business_valid_to", "system_recorded_from", "system_recorded_to")


def table(schema, name, *columns, **extra):
    return {"table": f"{schema}.{name}", "name": name, "schema": schema, "columns": [{"name": c} for c in columns], **extra}


def by_name(*tables):
    return {item["table"]: item for item in tables}


def renamed_superstore(schema="main.superstore"):
    """Superstore migrated with renamed columns and versioned tables, as in the dashboard-style sample mapping."""
    return [
        table(schema, "sales_order_line_bitemporal", "sales_line_id", "sales_order_id", *TEMPORAL, "fulfilled_date",
              "fulfillment_service_level", "customer_id", "product_id", "units_sold", "net_amount_cents",
              "discount_amount_cents", "gross_amount_cents", "cost_amount_cents"),
        table(schema, "customer_bitemporal", "customer_id", "display_name", "customer_tier", "country_name", "city_name",
              "state_code", "postal_code", "sales_region", *TEMPORAL),
        table(schema, "product_bitemporal", "product_id", "product_category", "product_subcategory", "product_label",
              *TEMPORAL),
        table(schema, "return_event_bitemporal", "return_id", "sales_order_id", "returned_flag", *TEMPORAL),
        table(schema, "regional_manager_assignment_bitemporal", "sales_region", "manager_name", *TEMPORAL),
    ]


@pytest.fixture(scope="module")
def superstore():
    source = sample_file("Superstore.tds")
    ir = parse_tableau_datasource(
        tds_path=source,
        source_path="/Volumes/main/bi/uploads/demo/datasources/Superstore.tds",
        document_path="Superstore.tds",
        workflow_run_id="run-1",
        package_hash=sha256_file(source),
        datasource_id="ds-superstore",
        created_at="2026-12-05T00:00:00Z",
        inventory_hash="0" * 64,
    )
    return datasource_columns(ir)


def tables_of(match):
    return [(item["table"].split(".", 1)[1], item["tableau_table"]) for item in match["tables"]]


@pytest.mark.parametrize(
    ("tableau", "databricks", "same"),
    [
        ("Order ID", "sales_order_id", True),
        ("OrderDate", "order_date", True),
        ("Region", "sales_region", True),
        ("City", "city_name", True),
        ("Returned", "returned_flag", True),
        ("Discount", "discount_amount_cents", True),
        ("Sub-Category", "product_subcategory", True),
        ("Sales", "sales_order_id", False),
        ("Order Date", "order_count", False),
        ("Row ID", "id", False),
        ("ID", "id", True),
        ("Quantity", "units_sold", False),
    ],
)
def test_column_names_match_by_words(tableau, databricks, same):
    assert same_column(column_words(tableau), column_words(databricks)) is same


def test_renamed_and_split_tables_are_found_as_a_set(superstore):
    candidates = by_name(
        *renamed_superstore(),
        table("main.superstore", "web_sessions", "session_id", "page_url", "visited_at"),
        table("main.superstore", "status_lookup", "id", "status_name"),
    )

    match = match_datasource(superstore, candidates)

    assert match["outcome"] == "found"
    assert tables_of(match) == [
        ("superstore.sales_order_line_bitemporal", "Orders"),
        ("superstore.customer_bitemporal", "Orders"),
        ("superstore.product_bitemporal", "Orders"),
        ("superstore.return_event_bitemporal", "Returns"),
        ("superstore.regional_manager_assignment_bitemporal", "People"),
    ]
    assert match["alternatives"] == []
    assert 0.3 <= match["coverage"] < 0.8  # renamed columns: clearly ahead, not a high share
    assert match["tables"][3]["columns"] == ["Order ID", "Returned"]


def test_a_copy_in_another_schema_needs_a_choice(superstore):
    candidates = by_name(*renamed_superstore(), *renamed_superstore("main.superstore_archive"))

    match = match_datasource(superstore, candidates)

    assert match["outcome"] == "needs_choice"
    assert {item["table"] for item in match["alternatives"]} >= {"main.superstore_archive.sales_order_line_bitemporal"}
    assert all(row["match"]["provisional"] for row in mapping_rows(match))


def test_tables_with_the_tableau_names_cover_most_columns(superstore):
    candidates = by_name(
        table("main.sales", "orders", "row_id", "order_id", "order_date", "ship_date", "ship_mode", "customer_id",
              "product_id", "sales", "quantity", "discount", "profit"),
        table("main.sales", "customers", "customer_id", "customer_name", "segment", "country_region", "city",
              "state_province", "postal_code", "region"),
        table("main.sales", "products", "product_id", "category", "sub_category", "product_name"),
        table("main.sales", "returns", "order_id", "returned"),
        table("main.sales", "people", "regional_manager", "region"),
    )

    match = match_datasource(superstore, candidates)

    assert match["outcome"] == "found"
    assert match["coverage"] >= 0.8
    assert {name for name, _ in tables_of(match)} == {
        "sales.orders", "sales.customers", "sales.products", "sales.returns", "sales.people"
    }


def test_a_lookup_that_only_shares_an_id_is_not_added(superstore):
    candidates = by_name(*renamed_superstore(), table("main.superstore", "status_lookup", "id", "status_name", "order_id"))

    match = match_datasource(superstore, candidates)

    assert "main.superstore.status_lookup" not in {item["table"] for item in match["tables"]}


def test_no_listed_table_with_its_columns_is_not_found(superstore):
    candidates = by_name(table("main.web", "web_sessions", "session_id", "page_url", "visited_at"))

    match = match_datasource(superstore, candidates)

    assert match["outcome"] == "not_found"
    assert match["tables"] == []
    assert mapping_rows(match) == []


def test_tables_the_table_list_names_are_given(superstore):
    candidates = by_name(*renamed_superstore(), *renamed_superstore("main.superstore_archive"))
    given = [{"table": None, "tables": [item["table"] for item in renamed_superstore()]}]

    match = match_datasource(superstore, candidates, given=given)

    assert match["outcome"] == "given"
    assert {item["how"] for item in match["tables"]} == {"given"}
    assert len(match["tables"]) == 5


def test_a_named_tableau_table_keeps_its_pair_and_the_rest_is_searched(superstore):
    candidates = by_name(*renamed_superstore())
    given = [{"table": "Returns", "tables": ["main.superstore.return_event_bitemporal"]}]

    match = match_datasource(superstore, candidates, given=given)

    assert match["tables"][0] == {**match["tables"][0], "table": "main.superstore.return_event_bitemporal",
                                  "how": "given", "tableau_table": "Returns"}
    assert {item["how"] for item in match["tables"][1:]} == {"found"}
    assert match["outcome"] == "given"


def test_tables_a_detailed_mapping_maps_are_not_searched_again(superstore):
    match = match_datasource(superstore, by_name(*renamed_superstore()), mapped_tables={"orders", "returns", "people"})

    assert match["outcome"] == "given"
    assert match["tables"] == []


def test_an_extract_built_outside_tableau_is_matched_on_columns_only():
    columns = {
        "datasource_id": "ds-sales-output",
        "datasource_name": "Sales Output",
        "file_name": "Sales Output.tdsx",
        "tables": {"extract": {"name": "Extract", "columns": ["Order Id", "Store", "Net Sales", "Units"], "schemas": []}},
    }
    candidates = by_name(
        table("main.retail", "store_sales", "order_id", "store", "net_sales", "units"),
        table("main.retail", "extract", "load_id", "loaded_at"),
    )

    match = match_datasource(columns, candidates)

    assert match["outcome"] == "found"
    assert tables_of(match) == [("retail.store_sales", "Extract")]


def test_a_published_datasource_has_no_columns_to_match():
    columns = {"datasource_id": "ds-pub", "datasource_name": "Published", "file_name": "Sales.twbx", "tables": {}}

    match = match_datasource(columns, by_name(*renamed_superstore()))

    assert match["outcome"] == "not_found"
    assert "upload its .tdsx" in match["reason"]


def test_rows_pair_each_table_with_its_tableau_table_and_no_columns(superstore):
    rows = mapping_rows(match_datasource(superstore, by_name(*renamed_superstore())))

    assert rows[3] == {
        "source": {"table": "Returns", "datasource": "Sample - Superstore"},
        "target": {"table": "main.superstore.return_event_bitemporal"},
        "match": {"outcome": "found", "how": "found", "coverage": rows[3]["match"]["coverage"], "provisional": False},
    }
    assert all("columns" not in row for row in rows)


def test_table_metadata_says_what_it_can_at_no_cost():
    versioned = table("main.s", "customers", "customer_id", "valid_from", "valid_to", primary_key=["customer_id"])
    flagged = table("main.s", "products", "product_id", "is_current")

    assert table_metadata(versioned) == {
        "key": ["customer_id"],
        "versioned": {"from": "valid_from", "to": "valid_to", "current_rows": "valid_to is null"},
    }
    assert table_metadata(flagged) == {"versioned": {"flag": "is_current", "current_rows": "is_current is true"}}
    assert table_metadata(table("main.s", "plain", "a")) == {}


def test_hints_for_genie_code_name_the_evidence(superstore):
    hints = candidate_hints(match_datasource(superstore, by_name(*renamed_superstore())))

    assert "Tableau columns Order ID, Returned were found by name in main.superstore.return_event_bitemporal." in hints
    assert "main.superstore.customer_bitemporal looks versioned (current rows: business_valid_to is null)." in hints


class FakeCatalog:
    def __init__(self, *tables):
        self.tables = {item["table"]: item for item in tables}
        self.calls = []

    def list_tables(self, schema):
        self.calls.append(("list", schema))
        return [item for item in self.tables.values() if item["schema"] == schema]

    def get_table(self, name):
        self.calls.append(("get", name))
        return self.tables.get(name)


def superstore_ir():
    source = sample_file("Superstore.tds")
    return parse_tableau_datasource(
        tds_path=source,
        source_path="/Volumes/main/bi/uploads/demo/datasources/Superstore.tds",
        document_path="Superstore.tds",
        workflow_run_id="run-1",
        package_hash=sha256_file(source),
        datasource_id="ds-superstore",
        created_at="2026-12-05T00:00:00Z",
        inventory_hash="0" * 64,
    )


def test_a_run_with_only_a_schema_listed_finds_every_table_and_adds_rows():
    from datasource_semantic_migration.table_list import check_table_list, read_table_list
    from datasource_semantic_migration.table_matching import run_table_matching

    catalog = FakeCatalog(*renamed_superstore(), table("main.other", "unrelated", "a", "b"))
    table_list = {"lines": [], "schemas": ["main.superstore"], "tables": [], "ignored": [],
                  "notes": [{"file": "tables.txt", "text": "main.superstore\nuse only current rows"}]}
    mapping = {"version": "1.0", "table_mappings": [], "relationships": []}

    mapping, evidence = run_table_matching(
        datasource_irs=[superstore_ir()], table_list=table_list, mapping=mapping, catalog=catalog
    )

    assert evidence["summary"] == {"found": 1}
    assert evidence["candidate_count"] == 5
    assert [row["target"]["table"].split(".")[-1] for row in mapping["table_mappings"]] == [
        "sales_order_line_bitemporal", "customer_bitemporal", "product_bitemporal", "return_event_bitemporal",
        "regional_manager_assignment_bitemporal",
    ]
    assert {row["source"]["datasource"] for row in mapping["table_mappings"]} == {"Sample - Superstore"}
    assert "use only current rows" in evidence["user_notes"]
    assert ("list", "main.superstore") in catalog.calls


def test_a_detailed_mapping_keeps_its_rows_and_is_not_matched_again():
    from datasource_semantic_migration.table_matching import run_table_matching

    detailed = {
        "version": "1.0",
        "table_mappings": [
            {"source": {"table": name}, "target": {"table": f"main.gold.{name.lower()}"}, "columns": {"Order ID": "id"}}
            for name in ("Orders", "Returns", "People")
        ],
        "relationships": [],
    }
    catalog = FakeCatalog(*renamed_superstore())
    table_list = {"lines": [], "schemas": ["main.superstore"], "tables": [], "ignored": [], "notes": []}

    mapping, evidence = run_table_matching(
        datasource_irs=[superstore_ir()], table_list=table_list, mapping=detailed, catalog=catalog
    )

    assert mapping["table_mappings"] == detailed["table_mappings"]
    assert evidence["datasources"][0]["outcome"] == "given"
    assert evidence["datasources"][0]["detailed_mapping_tables"] == ["orders", "people", "returns"]


def test_a_table_list_line_naming_the_datasource_gives_its_tables():
    from datasource_semantic_migration.table_list import check_table_list, read_table_list
    from datasource_semantic_migration.table_matching import run_table_matching
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "tables.txt"
        path.write_text(
            "Superstore uses main.superstore.sales_order_line_bitemporal and main.superstore.customer_bitemporal\n",
            encoding="utf-8",
        )
        table_list = check_table_list(
            read_table_list([path]), table_exists=lambda name: True, schema_exists=lambda name: True
        )
    catalog = FakeCatalog(*renamed_superstore())

    mapping, evidence = run_table_matching(
        datasource_irs=[superstore_ir()],
        table_list=table_list,
        mapping={"version": "1.0", "table_mappings": [], "relationships": []},
        catalog=catalog,
    )

    match = evidence["datasources"][0]
    assert match["outcome"] == "given"
    assert [item["table"].split(".")[-1] for item in match["tables"]] == [
        "sales_order_line_bitemporal", "customer_bitemporal"
    ]
    assert match["table_list_lines"] == [{"file": "tables.txt", "where": "line 1"}]
    assert [row["match"]["how"] for row in mapping["table_mappings"]] == ["given", "given"]


def test_genie_code_gets_the_groups_hints_and_the_users_notes(tmp_path):
    import json

    from datasource_semantic_migration.table_matching import genie_context, run_table_matching

    table_list = {"lines": [], "schemas": ["main.superstore"], "tables": [], "ignored": [],
                  "notes": [{"file": "tables.txt", "text": "main.superstore\namounts are in cents"}]}
    _, evidence = run_table_matching(
        datasource_irs=[superstore_ir()], table_list=table_list,
        mapping={"version": "1.0", "table_mappings": [], "relationships": []},
        catalog=FakeCatalog(*renamed_superstore()),
    )
    (tmp_path / "table-matching").mkdir()
    (tmp_path / "table-matching" / "matches.json").write_text(json.dumps(evidence), encoding="utf-8")

    context = genie_context(tmp_path, ["ds-superstore"])

    assert "amounts are in cents" in context["user_notes"]
    assert any("return_event_bitemporal" in hint for hint in context["matching_hints"])
    assert genie_context(tmp_path, ["another"])["matching_hints"] == []
    assert genie_context(tmp_path / "older-run", ["ds-superstore"]) == {"matching_hints": [], "user_notes": ""}


def test_a_schema_search_never_proposes_metric_views_or_views_but_a_named_view_is_used():
    from datasource_semantic_migration.table_matching import run_table_matching

    extract_view = table("main.superstore", "v_superstore_order_lines", "Row ID", "Order ID", "Order Date", "Customer ID",
                         "Product ID", "Sales", "Quantity", "Discount", "Profit", "Region", "City", table_type="VIEW")
    metric_view = table("main.superstore", "superstore_metrics", "Sales", "Profit", "Order Date", "Region",
                        table_type="METRIC_VIEW")
    real = [dict(item, table_type="MANAGED") for item in renamed_superstore()]
    catalog = FakeCatalog(*real, extract_view, metric_view)
    empty = {"version": "1.0", "table_mappings": [], "relationships": []}

    _, searched = run_table_matching(
        datasource_irs=[superstore_ir()], catalog=catalog, mapping=empty,
        table_list={"lines": [], "schemas": ["main.superstore"], "tables": [], "ignored": [], "notes": []},
    )
    _, named = run_table_matching(
        datasource_irs=[superstore_ir()], catalog=catalog, mapping=empty,
        table_list={"lines": [], "schemas": [], "tables": [extract_view["table"], metric_view["table"]], "ignored": [],
                    "notes": []},
    )

    assert searched["candidate_count"] == 5
    assert searched["datasources"][0]["outcome"] == "found"
    assert named["candidate_count"] == 1
    assert [item["table"] for item in named["datasources"][0]["tables"]] == [extract_view["table"]]


def test_tables_of_other_subjects_are_not_pulled_in_by_generic_columns(superstore):
    """A table elsewhere that shares only generic names (date, category, segment) with the datasource is not added."""
    candidates = by_name(
        *renamed_superstore(),
        table("main.rentals", "transactions_log", "transaction_id", "date", "resort", "category", "customer_segment"),
        table("main.finance", "finance_data", "date", "year", "region", "account_category", "amount"),
    )

    match = match_datasource(superstore, candidates)

    assert {item["table"].split(".")[1] for item in match["tables"]} == {"superstore"}
    assert match["outcome"] == "found"


def test_same_columns_with_names_that_tell_them_apart_is_not_a_close_call():
    columns = {
        "datasource_id": "ds-pos", "datasource_name": "international_pos_transactions_10k", "file_name": "Sales.twbx",
        "tables": {"international_pos_transactions_10k.csv": {
            "name": "international_pos_transactions_10k.csv",
            "columns": ["Transaction ID", "Store", "Amount", "Payment Method"], "schemas": []}},
    }
    shared = ("transaction_id", "store", "amount", "payment_method")
    candidates = by_name(table("main.tx", "pos_transactions", *shared), table("main.tx", "web_transactions", *shared))

    match = match_datasource(columns, candidates)

    assert match["outcome"] == "found"
    assert tables_of(match) == [("tx.pos_transactions", "international_pos_transactions_10k.csv")]


def test_a_table_holding_a_whole_tableau_table_is_found_without_sharing_a_key():
    columns = {
        "datasource_id": "ds-ops", "datasource_name": "Daily Ops", "file_name": "Ops.twbx",
        "tables": {
            "daily": {"name": "Daily", "columns": ["Date", "Resort", "Snowfall", "Rented Units", "Daily Revenue"], "schemas": []},
            "poly": {"name": "Poly", "columns": ["shapeId", "pointX", "pointY", "source"], "schemas": []},
        },
    }
    candidates = by_name(
        table("main.ski", "daily_ops", "date", "resort", "snowfall", "rented_units", "daily_revenue"),
        table("main.ski", "poly_shapes", "shapeid", "pointx", "pointy", "source"),
    )

    match = match_datasource(columns, candidates)

    assert [name for name, _ in tables_of(match)] == ["ski.daily_ops", "ski.poly_shapes"]


def test_step_2_gets_every_column_and_the_columns_each_table_has(superstore, tmp_path):
    import json

    from datasource_semantic_migration.table_matching import run_table_matching, table_match_summary

    match = match_datasource(superstore, by_name(*renamed_superstore()))
    _, evidence = run_table_matching(
        datasource_irs=[superstore_ir()], catalog=FakeCatalog(*renamed_superstore()),
        mapping={"version": "1.0", "table_mappings": [], "relationships": []},
        table_list={"lines": [], "schemas": ["main.superstore"], "tables": [], "ignored": [], "notes": []},
    )
    (tmp_path / "table-matching").mkdir()
    (tmp_path / "table-matching" / "matches.json").write_text(json.dumps(evidence), encoding="utf-8")
    summary = table_match_summary(tmp_path)[0]

    assert len(match["column_names"]) == match["column_count"]
    assert "Sales" in match["column_names"]
    returns = next(item for item in match["candidates"] if item["table"].endswith("return_event_bitemporal"))
    assert returns["found_columns"] == ["Order ID", "Returned"]
    assert summary["column_names"] == match["column_names"]
    assert next(item for item in summary["tables"] if item["table"].endswith("return_event_bitemporal"))[
        "found_columns"
    ] == ["Order ID", "Returned"]


def _ledger_columns():
    return {
        "datasource_id": "ds-ledger",
        "datasource_name": "Ledger",
        "file_name": "Ledger.tds",
        "tables": {"ledger": {"name": "Ledger", "columns": ["Account", "Sales", "Profit", "Posted"], "schemas": []}},
    }


def test_renamed_columns_from_the_table_list_count_as_found_and_go_on_the_mapping_row():
    gold = table("main.gold", "general_ledger", "account", "net_amount_usd", "margin_usd", "posting_date")
    pairs = [
        {"datasource_id": "ds-ledger", "table": None, "column": "Sales", "target_table": "main.gold.general_ledger",
         "target_column": "net_amount_usd"},
        {"datasource_id": "ds-ledger", "table": None, "column": "Profit", "target_table": "main.gold.general_ledger",
         "target_column": "MARGIN_USD"},
    ]

    unpaired = match_datasource(_ledger_columns(), by_name(gold))
    paired = match_datasource(_ledger_columns(), by_name(gold), column_pairs=pairs)

    assert unpaired["outcome"] == "not_found"  # Only Account is found by name.
    assert paired["outcome"] == "found"
    assert paired["tables"][0]["columns"] == ["Account", "Profit", "Sales"]
    assert paired["tables"][0]["paired_columns"] == {"Profit": "margin_usd", "Sales": "net_amount_usd"}
    assert mapping_rows(paired)[0]["columns"] == {"Profit": "margin_usd", "Sales": "net_amount_usd"}


def test_a_renamed_column_in_a_table_list_line_reaches_the_number_checks_column_pairs(tmp_path):
    from datasource_semantic_migration.number_check import column_mappings
    from datasource_semantic_migration.table_list import check_table_list, read_table_list
    from datasource_semantic_migration.table_matching import run_table_matching

    gold = table("main.gold", "general_ledger", "account", "net_amount_usd", "margin_usd", "posting_date")
    catalog = FakeCatalog(gold)
    path = tmp_path / "tables.txt"
    path.write_text(
        "Sales: main.gold.general_ledger.net_amount_usd\nProfit -> main.gold.general_ledger.margin_usd\n", encoding="utf-8"
    )
    table_list = check_table_list(
        read_table_list([path]),
        table_exists=lambda name: name in catalog.tables,
        schema_exists=lambda name: False,
        column_exists=lambda name, column: column in {item["name"] for item in catalog.tables[name]["columns"]},
    )
    ledger_ir = {
        "datasource_id": "ds-ledger", "datasource_name": "Ledger", "source_path": "/x/Ledger.tds",
        "relations": [{"relation_type": "table", "name": "Ledger", "table": "[dbo].[Ledger]", "columns": [
            {"name": name} for name in ("Account", "Sales", "Profit", "Posted")]}],
        "fields": [],
    }

    mapping, evidence = run_table_matching(
        datasource_irs=[ledger_ir], table_list=table_list,
        mapping={"version": "1.0", "table_mappings": [], "relationships": []}, catalog=catalog,
    )

    assert table_list["tables"] == ["main.gold.general_ledger"]
    assert evidence["summary"] == {"found": 1}
    assert column_mappings(mapping) == {"Profit": "margin_usd", "Sales": "net_amount_usd"}


def custom_sql_ir(tmp_path, *, connection_class, sql, dbname="SalesDW", server="dw.example.net", initial_sql="",
                  name="Store Sales", datasource_id="ds-sql", extract_fields=()):
    """A datasource built on one custom SQL relation, parsed by the workflow's parser (escaping as Tableau stores it).
    ``extract_fields`` adds Tableau's extract, whose metadata records name the fields as real files do."""
    from xml.sax.saxutils import quoteattr, escape

    escaped = escape(sql.replace("<", "<<").replace(">", ">>"))
    one_time = f" one-time-sql={quoteattr(initial_sql)}" if initial_sql else ""
    records = "".join(
        f"<metadata-record class='column'><remote-name>{field}</remote-name><local-name>[{field}]</local-name>"
        f"<parent-name>[Extract]</parent-name><family>Custom SQL Query</family><local-type>string</local-type>"
        "</metadata-record>"
        for field in extract_fields
    )
    extract = (
        "<extract enabled='true'><connection class='hyper' dbname='Data/Extracts/x.hyper' schema='Extract' "
        f"tablename='Extract'><relation name='Extract' table='[Extract].[Extract]' type='table' />"
        f"<metadata-records>{records}</metadata-records></connection></extract>"
        if extract_fields
        else ""
    )
    path = tmp_path / f"{datasource_id}.tds"
    path.write_text(
        f"""<?xml version="1.0" encoding="utf-8"?>
<datasource caption="{name}">
  <connection class="federated">
    <named-connections>
      <named-connection caption="db" name="conn.1">
        <connection class="{connection_class}" dbname="{dbname}" server="{server}"{one_time} />
      </named-connection>
    </named-connections>
    <relation connection="conn.1" name="Custom SQL Query" type="text">{escaped}</relation>
  </connection>
  {extract}
</datasource>
""",
        encoding="utf-8",
    )
    return parse_tableau_datasource(
        tds_path=path, source_path=f"/Volumes/a/b/c/{name}.tds", document_path=path.name, workflow_run_id="run-1",
        package_hash="h", datasource_id=datasource_id, created_at="2026-12-15T00:00:00Z", inventory_hash="0" * 64,
    )


T_SQL = (
    "SELECT o.StoreID AS store, o.NetAmountUSD AS net, s.Region AS region "
    "FROM sales.OrderLine o JOIN ref.Store s ON o.StoreID = s.StoreID WHERE o.OrderStatus <> 'Void'"
)


def test_custom_sql_is_matched_by_the_columns_its_sql_reads_not_its_output_names(tmp_path):
    ir = custom_sql_ir(tmp_path, connection_class="sqlserver", sql=T_SQL)

    columns = datasource_columns(ir)

    assert set(columns["tables"]) == {"orderline", "store"}
    order_line = columns["tables"]["orderline"]
    assert order_line["name"] == "SalesDW.sales.OrderLine"
    assert order_line["names"] == ["SalesDW.sales.OrderLine", "sales.OrderLine", "OrderLine"]
    assert set(order_line["columns"]) == {"StoreID", "NetAmountUSD", "OrderStatus"}
    assert order_line["custom_sql"]["case"] == "B"

    lines = by_name(
        table("main.sales", "order_lines", "store_id", "net_amount_usd", "order_status", "order_date"),
        table("main.sales", "stores", "store_id", "region", "store_name"),
    )
    match = match_datasource(columns, lines)
    assert match["outcome"] == "found"
    assert {item["table"]: sorted(item["columns"]) for item in match["tables"]} == {
        "main.sales.order_lines": ["NetAmountUSD", "OrderStatus", "StoreID"],
        "main.sales.stores": ["Region", "StoreID"],
    }
    rows = mapping_rows(match)
    assert {row["source"]["table"] for row in rows} == {"SalesDW.sales.OrderLine", "SalesDW.ref.Store"}
    assert all(row["match"]["custom_sql"] is True for row in rows)


def test_the_extracts_copy_of_custom_sql_output_names_is_not_matched(tmp_path):
    ir = custom_sql_ir(tmp_path, connection_class="sqlserver", sql=T_SQL, extract_fields=("store", "net", "region"))

    columns = datasource_columns(ir)

    assert any(field["relation_name"] == "Extract" for field in ir["fields"])
    assert set(columns["tables"]) == {"orderline", "store"}
    assert set(columns["tables"]["store"]["columns"]) == {"StoreID", "Region"}


def test_a_table_list_line_pairs_a_custom_sql_table_by_schema_and_table(tmp_path):
    from datasource_semantic_migration.table_list import check_table_list, read_table_list
    from datasource_semantic_migration.table_matching import run_table_matching

    ir = custom_sql_ir(tmp_path, connection_class="sqlserver", sql=T_SQL)
    gold = table("main.gold", "fact_sales", "store_key", "amount", "status_code")
    stores = table("main.gold", "dim_store", "store_key", "region_name")
    catalog = FakeCatalog(gold, stores)
    path = tmp_path / "tables.txt"
    path.write_text(
        "sales.OrderLine: main.gold.fact_sales\nref.Store: main.gold.dim_store\n"
        "NetAmountUSD: main.gold.fact_sales.amount\nnet: main.gold.fact_sales.status_code\n", encoding="utf-8"
    )
    table_list = check_table_list(read_table_list([path]), table_exists=lambda name: name in catalog.tables,
                                  schema_exists=lambda name: False)

    mapping, evidence = run_table_matching(datasource_irs=[ir], table_list=table_list,
                                           mapping={"version": "1.0", "table_mappings": [], "relationships": []},
                                           catalog=catalog)

    match = evidence["datasources"][0]
    assert match["outcome"] == "given"
    rows = {row["target"]["table"]: row for row in mapping["table_mappings"]}
    assert rows["main.gold.fact_sales"]["source"]["table"] == "SalesDW.sales.OrderLine"
    # A line names the source column (NetAmountUSD in sales.OrderLine); the SQL's output name (net) pairs nothing.
    assert rows["main.gold.fact_sales"]["columns"] == {"NetAmountUSD": "amount"}


def test_databricks_sql_tables_are_used_without_a_question_and_another_workspace_is_flagged(tmp_path):
    from datasource_semantic_migration.table_matching import run_table_matching

    sql = "SELECT u.usage_date AS day, SUM(u.usage_quantity) AS qty FROM billing.usage u GROUP BY u.usage_date"
    ir = custom_sql_ir(tmp_path, connection_class="databricks", sql=sql, dbname="system",
                       server="other-workspace.cloud.databricks.com")
    usage = table("system.billing", "usage", "usage_date", "usage_quantity", "sku_name")
    catalog = FakeCatalog(usage)
    empty_list = {"lines": [], "schemas": [], "tables": [], "ignored": [], "notes": []}

    mapping, evidence = run_table_matching(
        datasource_irs=[ir], table_list=empty_list, mapping={"version": "1.0", "table_mappings": [], "relationships": []},
        catalog=catalog, workspace_host="https://this-workspace.cloud.databricks.com/",
    )

    match = evidence["datasources"][0]
    assert match["outcome"] == "given"
    assert match["reason"] == "Its custom SQL names its tables."
    assert match["tables"][0]["how"] == "named_in_sql"
    assert match["other_workspace"] == ["other-workspace.cloud.databricks.com"]
    assert match["table_list_lines"] == []
    assert mapping["table_mappings"][0]["target"]["table"] == "system.billing.usage"


ORDERS_SETUP = (
    "IF OBJECT_ID('tempdb..#orders') IS NOT NULL DROP TABLE #orders\n"
    "SELECT o.StoreID AS store_id, o.NetAmountUSD AS net INTO #orders FROM sales.OrderLine o"
)


def test_step_2_and_genie_code_get_the_custom_sql_and_the_tables_chosen_for_it(tmp_path):
    import json

    from datasource_semantic_migration.table_list import check_table_list, read_table_list
    from datasource_semantic_migration.table_matching import genie_context, run_table_matching, table_match_summary

    ir = custom_sql_ir(tmp_path, connection_class="sqlserver", sql="SELECT t.store_id, t.net FROM #orders t",
                       initial_sql=ORDERS_SETUP)
    catalog = FakeCatalog(table("main.gold", "fact_sales", "store_key", "amount"))
    path = tmp_path / "tables.txt"
    path.write_text("sales.OrderLine: main.gold.fact_sales\n", encoding="utf-8")
    table_list = check_table_list(read_table_list([path]), table_exists=lambda name: name in catalog.tables,
                                  schema_exists=lambda name: False)
    mapping, evidence = run_table_matching(datasource_irs=[ir], table_list=table_list,
                                           mapping={"version": "1.0", "table_mappings": [], "relationships": []},
                                           catalog=catalog)
    (tmp_path / "table-matching").mkdir()
    (tmp_path / "table-matching" / "matches.json").write_text(json.dumps(evidence), encoding="utf-8")

    summary = table_match_summary(tmp_path)[0]
    [shown] = summary["custom_sql"]
    assert {key: shown[key] for key in ("relation", "dialect", "sql")} == {
        "relation": "Custom SQL Query", "dialect": "tsql", "sql": "SELECT t.store_id, t.net FROM #orders t"
    }
    assert len(shown["query_id"]) == 12
    assert "rows" not in shown  # It returns its tables' rows as they are.
    # The source tables it reads, also through the temp table, for step 2's check before any Databricks table.
    assert summary["source_tables"] == ["SalesDW.sales.OrderLine"]
    # The Initial SQL is shown because the custom SQL reads a temp table it builds.
    assert summary["initial_sql"] == [ORDERS_SETUP]
    assert summary["tables"][0]["tableau_table"] == "SalesDW.sales.OrderLine"
    assert summary["tables"][0]["custom_sql"] == {"relation": "Custom SQL Query", "case": "B", "through_temp_table": True}

    context = genie_context(tmp_path, ["ds-sql"], datasource_irs=[ir], mapping=mapping)
    [entry] = context["custom_sql"]
    assert (entry["datasource"], entry["dialect"], entry["readable"]) == ("Store Sales", "tsql", True)
    assert entry["initial_sql"] == ORDERS_SETUP
    assert entry["tables"] == [
        {"table": "SalesDW.sales.OrderLine", "databricks_tables": ["main.gold.fact_sales"], "through_temp_table": True}
    ]
    assert entry["temp_tables"][0]["tables"] == ["SalesDW.sales.OrderLine"]
    assert {column["name"] for column in entry["columns"]} == {"store_id", "net"}
    assert "other_workspace" not in entry
    # Without the Datasource IRs (or for a datasource without custom SQL) the profile has no custom_sql.
    assert "custom_sql" not in genie_context(tmp_path, ["ds-sql"])


def test_genie_code_is_told_when_databricks_sql_read_another_workspace(tmp_path):
    import json

    from datasource_semantic_migration.table_matching import genie_context, run_table_matching, table_match_summary

    sql = "SELECT u.usage_date AS day, SUM(u.usage_quantity) AS qty FROM billing.usage u GROUP BY u.usage_date"
    ir = custom_sql_ir(tmp_path, connection_class="databricks", sql=sql, dbname="system",
                       server="other-workspace.cloud.databricks.com")
    mapping, evidence = run_table_matching(
        datasource_irs=[ir], table_list={"lines": [], "schemas": [], "tables": [], "ignored": [], "notes": []},
        mapping={"version": "1.0", "table_mappings": [], "relationships": []},
        catalog=FakeCatalog(table("system.billing", "usage", "usage_date", "usage_quantity")),
        workspace_host="this-workspace.cloud.databricks.com",
    )
    (tmp_path / "table-matching").mkdir()
    (tmp_path / "table-matching" / "matches.json").write_text(json.dumps(evidence), encoding="utf-8")

    [entry] = genie_context(tmp_path, ["ds-sql"], datasource_irs=[ir], mapping=mapping)["custom_sql"]
    summary = table_match_summary(tmp_path)[0]

    assert entry["case"] == "A"
    assert entry["tables"][0]["databricks_tables"] == ["system.billing.usage"]
    assert entry["other_workspace"] == summary["other_workspace"] == ["other-workspace.cloud.databricks.com"]
    assert "initial_sql" not in summary


def test_a_mapping_row_with_a_schema_pairs_only_with_that_schemas_table(tmp_path):
    from datasource_semantic_migration.semantic_groups import _mapping_targets

    sales = custom_sql_ir(tmp_path, connection_class="sqlserver", sql="SELECT o.Amount FROM sales.Orders o",
                          datasource_id="ds-sales", name="Sales")
    purchasing = custom_sql_ir(tmp_path, connection_class="sqlserver", sql="SELECT o.Cost FROM purchasing.Orders o",
                               datasource_id="ds-purchasing", name="Purchasing")
    full = {"table_mappings": [{"source": {"table": "SalesDW.sales.Orders"}, "target": {"table": "main.sales.orders"}}]}
    by_schema = {"table_mappings": [{"source": {"table": "Orders", "schema": "purchasing"},
                                     "target": {"table": "main.purchasing.orders"}}]}
    bare = {"table_mappings": [{"source": {"table": "Orders"}, "target": {"table": "main.any.orders"}}]}

    assert _mapping_targets(full, sales)[1] == ["main.sales.orders"]
    assert _mapping_targets(full, purchasing)[1] == []
    assert _mapping_targets(by_schema, sales)[1] == []
    assert _mapping_targets(by_schema, purchasing)[1] == ["main.purchasing.orders"]
    assert _mapping_targets(bare, sales)[1] == _mapping_targets(bare, purchasing)[1] == ["main.any.orders"]


def test_each_column_keeps_the_caption_people_gave_it_in_tableau():
    ir = {
        "datasource_id": "d1",
        "datasource_name": "Sales",
        "connections": [],
        "relations": [{"relation_id": "r1", "relation_type": "table", "name": "Orders", "table": "[dbo].[Orders]"}],
        "fields": [
            {"kind": "physical", "remote_name": "sales_amt", "caption": "Sales Amount", "relation_name": "Orders"},
            {"kind": "physical", "remote_name": "region", "caption": None, "relation_name": "Orders"},
        ],
    }
    columns = datasource_columns(ir)
    match = match_datasource(columns, by_name(table("main.sales", "orders", "sales_amt", "region")))

    assert columns["captions"] == {"sales_amt": "Sales Amount"}
    assert match["column_captions"] == {"sales_amt": "Sales Amount"}
