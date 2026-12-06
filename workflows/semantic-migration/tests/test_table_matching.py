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
