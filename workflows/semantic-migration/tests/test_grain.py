from datasource_semantic_migration.grain import (
    NO_UNIQUE_KEY,
    apply_to_mapping,
    grain_sentence,
    key_candidates,
    versioning,
    work_out_grain,
)

BITEMPORAL = ["sales_line_id", "sales_order_id", "customer_id", "business_valid_from", "business_valid_to",
              "system_recorded_from", "system_recorded_to", "units_sold"]


def checker(unique_sets):
    checked = []

    def is_unique(key):
        checked.append(tuple(key))
        return tuple(key) in unique_sets

    return is_unique, checked


def test_a_declared_key_is_used_without_reading_the_data():
    is_unique, checked = checker(set())

    result = work_out_grain(["order_id", "amount"], table_name="orders", row_count=10, distinct_counts={},
                            is_unique=is_unique, declared_key=["order_id"])

    assert result["business_key"] == ["order_id"]
    assert result["key_evidence"] == "declared primary key"
    assert result["grain"] == "one row per order_id"
    assert checked == []


def test_a_unique_identifier_column_is_found_and_checked_exactly():
    columns = ["sales_order_id", "sales_line_id", "amount"]
    is_unique, checked = checker({("sales_line_id",)})

    result = work_out_grain(columns, table_name="sales_order_lines", row_count=9994,
                            distinct_counts={("sales_order_id",): 5009, ("sales_line_id",): 9994}, is_unique=is_unique)

    assert result["business_key"] == ["sales_line_id"]
    assert result["key_evidence"] == "sales_line_id is unique across 9,994 rows"
    assert result["grain"] == "one row per sales_line_id"
    assert checked == [("sales_line_id",)]  # sales_order_id was ruled out by its approximate count


def test_a_versioned_tables_key_includes_its_version_columns():
    is_unique, _ = checker({("sales_line_id", "business_valid_from", "system_recorded_from")})
    candidates = key_candidates(BITEMPORAL, table_name="sales_order_line_bitemporal", versioned=versioning(BITEMPORAL))
    counts = {tuple(key): 12000 for key in candidates}

    result = work_out_grain(BITEMPORAL, table_name="sales_order_line_bitemporal", row_count=12000,
                            distinct_counts={**counts, ("sales_line_id",): 9994, ("sales_line_id", "business_valid_from"): 11000},
                            is_unique=is_unique)

    assert result["business_key"] == ["sales_line_id", "business_valid_from", "system_recorded_from"]
    assert result["versioned"]["current_rows"] == "business_valid_to is null and system_recorded_to is null"
    assert result["grain"] == (
        "one row per sales_line_id per version (current rows: business_valid_to is null and system_recorded_to is null)"
    )


def test_no_unique_key_says_so_and_asks_nothing():
    is_unique, _ = checker(set())

    result = work_out_grain(["region", "amount"], table_name="daily_totals", row_count=50, distinct_counts={},
                            is_unique=is_unique)

    assert result["business_key"] == []
    assert result["key_evidence"] == NO_UNIQUE_KEY
    assert result["grain"] is None


def test_candidates_put_the_identifier_named_after_the_table_first():
    assert key_candidates(["order_id", "customer_id", "name"], table_name="customers")[0] == ["customer_id"]
    assert versioning(["id", "is_current"]) == {"flag": "is_current", "current_rows": "is_current is true"}
    assert grain_sentence(["customer_id"], {"flag": "is_current", "current_rows": "is_current is true"}) == (
        "one row per customer_id per version (current rows: is_current is true)"
    )


def test_a_mapping_that_states_the_grain_wins_and_worked_out_values_are_refreshed():
    mapping = {
        "table_mappings": [
            {"source": {"table": "Orders"}, "target": {"table": "main.s.orders", "grain": "one row per order line"}},
            {"source": {"table": "Orders"}, "target": {"table": "main.s.customers"}},
        ]
    }
    worked_out = {"grain": "one row per customer_id", "business_key": ["customer_id"], "versioned": None}

    assert apply_to_mapping(mapping, "main.s.orders", {"grain": "one row per x", "business_key": ["x"]}) is False
    assert apply_to_mapping(mapping, "main.s.customers", worked_out) is True
    assert mapping["table_mappings"][1]["target"] == {
        "table": "main.s.customers", "grain": "one row per customer_id", "grain_source": "data",
        "business_keys": ["customer_id"],
    }
    assert apply_to_mapping(mapping, "main.s.customers", worked_out) is False
    assert apply_to_mapping(mapping, "main.s.customers", {"grain": None, "business_key": []}) is True
    assert mapping["table_mappings"][1]["target"]["grain_note"] == NO_UNIQUE_KEY
    assert "grain" not in mapping["table_mappings"][1]["target"]
