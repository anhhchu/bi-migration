from datasource_semantic_migration.action_items import build_action_groups


def actions(**overrides):
    arguments = {
        "scorecard_evaluation": {"scorecards": [], "blocking_findings": [], "relationship_blockers": []},
        "evaluation_findings": [],
        "business_untranslated": [],
        "approximations": [],
        "aggregation_items": [],
        "group_mapping": {"table_mappings": [{"target": {"table": "main.gold.orders", "grain": "one row per order"}}]},
        "repair": {"status": "READY"},
        "has_candidate": True,
    }
    return build_action_groups(**{**arguments, **overrides})


def labels(item):
    return [option["label"] for option in item.get("options", [])]


def by_category(result):
    return {group["category"]: [item["title"] for item in group["items"]] for group in result["groups"]}


def item_named(result, title):
    """The lever and the item with this title."""
    return next((group["category"], item) for group in result["groups"] for item in group["items"] if item["title"] == title)


def failed_query(name, error):
    return {"source_name": name, "failure_codes": ["MEASURE_QUERY_FAILED"], "query": {"status": "FAIL", "error": error}}


def test_card_payment_items_are_handled_automatically_not_sent_for_review():
    result = actions(
        business_untranslated=[
            {"kind": "calculation", "name": "No.", "reason": "INDEX() table calculation depends on worksheet partitioning"},
            {"kind": "group", "name": "Action groups (Action (Card Brand))", "reason": "Dashboard action sets have no semantic-layer equivalent"},
        ],
        aggregation_items=[{"name": "Current Value", "expression": "SUM(trxn_amount_major) FILTER (WHERE `Current Period T/F`)"}],
    )

    automatic_names = {name for item in result["automatic"] for name in item["names"]}
    dashboard_names = {name for item in result["dashboard_only"] for name in item["names"]}
    assert automatic_names == {"Current Value"}
    assert dashboard_names == {"No.", "Action groups (Action (Card Brand))"}
    assert set(by_category(result)) == {"source_datasource", "sign_off"}
    assert result["blocking_count"] == 0


def test_query_errors_are_routed_by_cause():
    result = actions(
        scorecard_evaluation={
            "blocking_findings": [
                failed_query("Sales", "PERMISSION_DENIED: User does not have SELECT on table main.gold.orders"),
                failed_query("Profit", "[UNRESOLVED_COLUMN] A column `profit_amt` cannot be resolved"),
                failed_query("Margin", "[DIVIDE_BY_ZERO] Division by zero"),
            ],
            "relationship_blockers": [],
        }
    )

    categories = by_category(result)
    assert categories["databricks"] == ["Sales"]
    assert categories["table_mapping"] == ["Profit"]
    assert categories["metric_view"] == ["Margin"]
    assert result["blocking_count"] == 3


def test_every_lever_explains_who_acts_and_why_a_person_is_needed():
    result = actions(
        business_untranslated=[{"kind": "filter", "name": "Region filter", "reason": "No member selection"}],
        group_mapping={"table_mappings": [{"target": {"table": "main.gold.orders"}}]},
    )

    for group in result["groups"]:
        assert group["owner"] and group["why_human"], group
    assert by_category(result)["decide"] == ["Region filter"]
    assert len(item_named(result, "Region filter")[1]["options"]) == 2
    assert by_category(result)["table_mapping"] == ["Grain for main.gold.orders"]


def test_non_sum_aggregation_is_a_choice_with_the_sum_written_out():
    result = actions(aggregation_items=[
        {"name": "Days to Ship", "expression": "AVG(days_to_ship)"},
        {"name": "Median Days", "expression": "PERCENTILE(days_to_ship, 0.5)"},
    ])

    assert by_category(result)["decide"] == ["Days to Ship", "Median Days"]
    days = item_named(result, "Days to Ship")[1]
    assert days["suggested_edit"] == {"current": "AVG(days_to_ship)", "suggested": "SUM(days_to_ship)"}
    assert days["options"][1]["operation"] == {
        "op": "set_measure_expression", "measure": "Days to Ship", "before": "AVG(days_to_ship)", "after": "SUM(days_to_ship)",
    }
    assert "operation" not in days["options"][0]  # Keeping the average changes nothing.
    # A percentile does not become a sum by renaming the function, so no edit is suggested.
    assert "suggested_edit" not in item_named(result, "Median Days")[1]


def test_internal_terms_are_replaced_in_user_text():
    from datasource_semantic_migration.action_items import plain_language

    assert plain_language("Datasource IR has no member selection") == "the parsed Tableau datasource has no member selection"


def test_nested_aggregates_and_labels_do_not_need_review():
    result = actions(
        aggregation_items=[
            {"name": "Profit Color", "expression": "try_divide(SUM(profit), SUM(sales))"},
            {"name": "Sales arrow", "expression": "CASE WHEN SUM(sales) > 0 THEN '▲' ELSE '▼' END"},
            {"name": "Number of Records", "expression": "COUNT(*)"},
            {"name": "Left out by import", "expression": ""},
        ]
    )

    assert set(by_category(result)) == {"source_datasource", "sign_off"}
    merged = next(item for item in result["automatic"] if item["title"] == "3 items")
    assert merged["names"] == ["Profit Color", "Sales arrow", "Number of Records"]


def test_measures_left_out_with_a_reason_are_not_missing_measure_failures():
    from datasource_semantic_migration.action_items import reconcile_import_exclusions

    evaluation = {
        "blocking_findings": [
            {"source_name": "Makepoint", "failure_codes": ["MISSING_TARGET_MEASURE"]},
            {"source_name": "Order Diff", "failure_codes": ["MISSING_TARGET_MEASURE"]},
        ]
    }
    untranslated = [{"items": "center, Makepoint, Makepoint PH", "reason": "map point helpers"}]

    kept = reconcile_import_exclusions(evaluation, untranslated)["blocking_findings"]
    assert [item["source_name"] for item in kept] == ["Order Diff"]


def test_unmapped_datasource_is_reported_once():
    result = actions(
        scorecard_evaluation={
            "blocking_findings": [{"source_name": "Sales above Target?", "failure_codes": ["EXTERNAL_DATASOURCE_UNMAPPED"]}],
            "relationship_blockers": [],
        },
        business_untranslated=[{"items": "Sales above Target?", "reason": "references Sales Target in another data source"}],
    )

    assert by_category(result)["table_mapping"] == ["Sales above Target?"]
    assert "decide" not in by_category(result)


def test_lineage_error_stays_blocking_after_per_measure_checks():
    result = actions(
        scorecard_evaluation={"blocking_findings": [], "relationship_blockers": []},
        evaluation_findings=[
            {"code": "DISALLOWED_LINEAGE", "severity": "ERROR", "tables": ["main.gold.customers_pii"]},
            {"code": "CANDIDATE_NOT_QUERYABLE", "severity": "ERROR", "message": "fixed by repair since"},
        ],
    )

    table_mapping = next(group for group in result["groups"] if group["category"] == "table_mapping")
    assert table_mapping["blocking"] is True
    assert any("main.gold.customers_pii" in item["detail"] for item in table_mapping["items"])
    assert not any("fixed by repair" in item["detail"] for group in result["groups"] for item in group["items"])


def test_number_check_mismatches_block_and_matches_are_automatic():
    parity = {
        "summary": {"status": "MISMATCH"},
        "outcomes": [
            {"measure": "Sales", "status": "PASS_EXACT", "checks": []},
            {"measure": "Profit", "status": "FAILED_VALUE", "checks": [
                {"status": "MISMATCH", "grouped_by": "Region", "differences": [{"group": "East", "candidate": 9, "reference": 10}], "difference_count": 2}
            ]},
            {"measure": "Forecast", "status": "NOT_COMPARABLE", "reason": "No reference value: function X is not supported yet.", "checks": []},
        ],
    }
    result = actions(parity=parity)

    lever, profit = item_named(result, "Profit")
    # Without a trusted reference either side may be wrong, so it is a choice.
    assert lever == "decide" and profit["stage"] == "parity" and len(profit["options"]) == 2
    assert profit["blocking"] and "Metric View 9 vs extract 10 for Region = East (and 1 more)" in profit["detail"]
    lever, forecast = item_named(result, "Forecast")
    assert lever == "decide" and "function X" in forecast["detail"]
    assert any("structure-checked only" in label for label in labels(forecast))
    assert any(entry["detail"].startswith("Numbers match") for entry in result["automatic"])
    assert "metric_view" not in by_category(result)


def test_a_mismatch_with_a_trusted_reference_is_a_metric_view_edit_with_the_matching_expression():
    parity = {"outcomes": [
        {"measure": "Margin", "status": "FAILED_VALUE", "trusted_reference": True, "candidate_expression": "SUM(profit) / SUM(sales)",
         "suggested_expression": "SUM(CAST(profit AS DOUBLE)) / SUM(sales)", "reference_sql": "SUM(profit) / SUM(sales)",
         "checks": [{"status": "MISMATCH", "grouped_by": None, "differences": [{"group": "total", "candidate": 0, "reference": 0.12}]}]},
    ]}
    lever, margin = item_named(actions(parity=parity), "Margin")
    assert lever == "metric_view" and margin["blocking"]
    assert margin["suggested_edit"] == {"current": "SUM(profit) / SUM(sales)", "suggested": "SUM(CAST(profit AS DOUBLE)) / SUM(sales)"}


def test_a_formula_mismatch_with_a_safe_rewrite_shows_the_edit():
    scorecard = {"source_name": "Price", "target_name": "Price", "failure_codes": ["AGGREGATION_MISMATCH"],
                 "target": {"expr": "SUM(price)"},
                 "translation": {"differences": [{"field": "aggregation", "target": "SUM(price)", "suggested": "AVG(price)"}]}}
    result = actions(scorecard_evaluation={"blocking_findings": [scorecard], "relationship_blockers": []})
    lever, price = item_named(result, "Price")
    assert lever == "metric_view" and price["stage"] == "design"
    assert price["suggested_edit"] == {"current": "SUM(price)", "suggested": "AVG(price)"}


def test_items_left_out_for_an_unmapped_table_are_a_mapping_change():
    result = actions(business_untranslated=[
        {"name": "patients", "reason": "Physical column that does not exist in the approved target table daily_utilization"},
        {"items": "Menu, TOC", "reason": "no target tables in the approved mapping"},
        {"name": "State Alias", "reason": "maps full state names but the target holds codes"},
        {"name": "Data source filter on Country/Region", "reason": "member selection missing from the parsed definition"},
    ])
    assert by_category(result)["table_mapping"] == ["patients", "Menu, TOC"]
    assert by_category(result)["decide"] == ["State Alias", "Data source filter on Country/Region"]
    # A datasource filter is a filter choice even when the import did not label it kind: filter.
    restriction = item_named(result, "Data source filter on Country/Region")[1]["options"][0]
    assert "Metric View filter" in restriction["label"] and restriction["needs"] == "filter"


def test_a_number_mismatch_is_one_item_with_both_expressions():
    number_check = {"status": "FAILED_VALUE", "trusted_reference": False, "candidate_expression": "SUM(sales)",
                    "reference_sql": "SUM(`sales`) * 2",
                    "checks": [{"status": "MISMATCH", "grouped_by": None, "differences": [{"group": "total", "candidate": 1, "reference": 2}], "difference_count": 1}]}
    scorecard = {"source_name": "Sales", "target_name": "Sales", "failure_codes": ["VALUE_MISMATCH"], "number_check": number_check}
    parity = {"summary": {"status": "MISMATCH"}, "outcomes": [{"measure": "Sales", **number_check, "reason": "x"}]}

    result = actions(scorecard_evaluation={"blocking_findings": [scorecard], "relationship_blockers": []}, parity=parity)

    items = [item for group in result["groups"] for item in group["items"] if "Sales" in item.get("names", [item["title"]])]
    assert len(items) == 1
    assert "Metric View: SUM(sales)" in items[0]["detail"] and "SUM(`sales`) * 2" in items[0]["detail"]
    assert "either side may be wrong" in items[0]["what_to_do"]


def test_display_only_formats_need_no_review_but_value_changes_do():
    result = actions(
        approximations=[
            {"name": "% MOM Value", "kind": "display", "detail": "Tableau format '▲ 0.0%;▼ 0.0%' became 0.0%."},
            {"name": "Maximum Date", "kind": "display", "detail": "Date style '*d mmmm yyyy' was not carried over."},
            {"name": "Current Value Formatted", "kind": "value", "detail": "STR() became CAST AS STRING; the text can differ."},
            # Unlabelled (older runs, or the import left kind out): a person checks it, to be safe.
            {"name": "Legacy flag", "detail": "Yes/No instead of true/false."},
        ]
    )
    assert by_category(result).get("decide") == ["Current Value Formatted", "Legacy flag"]
    display = next(item for item in result["automatic"] if "Display format not carried over" in item["detail"])
    assert display["names"] == ["% MOM Value", "Maximum Date"]
    assert result["review_count"] == actions()["review_count"] + 2


def test_a_value_difference_proven_by_an_exact_number_match_needs_no_review():
    parity = {"outcomes": [
        {"measure": "Current Value Formatted", "status": "PASS_EXACT", "checks": []},
        {"measure": "Prior Value Formatted", "status": "PASS_WITH_TOLERANCE", "checks": []},
    ]}
    result = actions(
        parity=parity,
        approximations=[
            {"name": "Current Value Formatted", "kind": "value", "detail": "STR() became CAST AS STRING."},
            {"name": "Prior Value Formatted", "kind": "value", "detail": "STR() became CAST AS STRING."},
        ],
    )
    # Text must be equal, so only the exact match clears the item.
    assert by_category(result).get("decide") == ["Prior Value Formatted"]
    assert any("match Tableau exactly" in item["detail"] for item in result["automatic"])


def test_a_measure_not_compared_says_what_would_allow_a_comparison():
    def not_compared(measure, code, reason):
        return {"measure": measure, "status": "NOT_COMPARABLE", "reason_code": code, "reason": reason, "checks": []}
    parity = {"outcomes": [
        not_compared("Volume Growth(-)", "EMPTY_EVERYWHERE", "No row..."),
        not_compared("Margin", "MISSING_COLUMN", "Column(s) margin not found"),
        not_compared("Rank", "NO_REFERENCE", "No reference value: function MAKEPOINT is not supported yet"),
        not_compared("Doctors", "NO_REFERENCE", "No reference value: field 'doctors' is not in the extract."),
        {**not_compared("Visits.csv", "TABLE_NOT_IN_EXTRACT", "Its table visits.csv is not in the extract."), "table_row_count": True},
        not_compared("Count of Customers", "NO_SOURCE_MEASURE", "No matching measure in the source definition."),
    ]}
    result = actions(parity=parity)
    levers = {title: item_named(result, title)[0] for title in ["Volume Growth(-)", "Margin", "Rank", "Doctors", "Visits.csv", "Count of Customers"]}
    assert levers == {
        "Volume Growth(-)": "source_datasource", "Margin": "table_mapping", "Rank": "decide",
        "Doctors": "source_datasource", "Visits.csv": "source_datasource", "Count of Customers": "decide",
    }
    assert "Empty in Tableau too" in item_named(result, "Volume Growth(-)")[1]["what_to_do"]
    assert "table-mapping.yaml" in item_named(result, "Margin")[1]["what_to_do"]
    assert "extract" in item_named(result, "Doctors")[1]["what_to_do"]
    # Tableau's automatic per-table count is named after its table; the item says so.
    assert 'shown in Tableau as "Visits.csv (Count)"' in item_named(result, "Visits.csv")[1]["detail"]
    rank = item_named(result, "Rank")[1]
    assert any("trusted Tableau report" in label for label in labels(rank))
    assert any("structure-checked only" in label for label in labels(rank))
    rename = item_named(result, "Count of Customers")[1]["options"][0]
    assert "renamed Tableau measure" in rename["label"] and rename["operation"]["op"] == "rename_measure" and rename["needs"] == "name"
    assert all(item["stage"] == "parity" for group in result["groups"] if group["category"] != "sign_off" for item in group["items"])


def test_unlabelled_differences_are_display_only_only_when_their_description_says_so():
    from datasource_semantic_migration.action_items import is_display_only

    assert is_display_only({"detail": "Glyph format '🡯 0.0%' became a 1-decimal percentage. Values are unchanged."})
    assert is_display_only({"detail": "Tableau date display format '*mmmm dd, yyyy' was not carried over. TODAY() became CURRENT_DATE()."})
    assert not is_display_only({"detail": "STR() became CAST AS STRING. The text of the numbers can differ. The underlying values are unchanged."})
    assert not is_display_only({"detail": "Shown as Yes/No instead of true/false; display only."})
    assert not is_display_only({"detail": "Rounded to two decimals."})
    assert not is_display_only({"kind": "value", "detail": "Tableau format '0.0%' became 0.0%."})


def test_a_measure_matching_in_the_latest_number_check_drops_older_repair_findings():
    stale = {"scorecards": [], "relationship_blockers": [], "blocking_findings": [
        {"source_name": "Selected Year", "target_name": "Selected Year", "failure_codes": ["VALUE_MISMATCH"],
         "number_check": {"checks": [{"grouped_by": None, "differences": [{"group": "total", "candidate": 2023, "reference": 20217862}]}]}},
        {"source_name": "Margin", "target_name": "Margin", "failure_codes": ["AGGREGATION_MISMATCH"]},
    ]}
    parity = {"outcomes": [{"measure": "Selected Year", "status": "PASS_EXACT", "checks": []}]}
    titles = [title for group in by_category(actions(scorecard_evaluation=stale, parity=parity)).values() for title in group]
    assert "Selected Year" not in titles
    assert "Margin" in titles


def test_a_duplicate_name_is_resolved_only_when_both_definitions_match():
    duplicate = {"scorecards": [], "relationship_blockers": [], "blocking_findings": [
        {"source_name": "Profit Cy", "target_name": "Profit Cy", "failure_codes": ["DUPLICATE_MEASURE_NAME"]},
    ]}
    one = {"outcomes": [{"measure": "Profit Cy", "status": "PASS_EXACT", "checks": []}]}
    both = {"renamed": {"Profit Cy (Financial Insights)": "Profit Cy"}, "outcomes": [
        {"measure": "Profit Cy", "status": "PASS_EXACT", "checks": []},
        {"measure": "Profit Cy (Financial Insights)", "status": "PASS_EXACT", "checks": []},
    ]}
    assert "Profit Cy" in by_category(actions(scorecard_evaluation=duplicate, parity=one)).get("decide", [])
    # No expression is known for it here, so replacing it is not offered; keeping both goes to a Genie Code draft.
    assert [option.get("operation", {}).get("op") for option in item_named(actions(scorecard_evaluation=duplicate, parity=one), "Profit Cy")[1]["options"]] == [None, "genie_draft"]
    assert "Profit Cy" not in by_category(actions(scorecard_evaluation=duplicate, parity=both)).get("decide", [])


def test_what_a_metric_view_cannot_express_is_listed_for_the_dashboard_not_for_review():
    result = actions(
        business_untranslated=[
            {"kind": "calculation", "name": "CSAT - Min/Max", "reason": "Table calculation (WINDOW_MAX/WINDOW_MIN) evaluated over the worksheet's marks"},
            {"kind": "calculation", "name": "Heatmap", "reason": "Spatial MAKEPOINT drawing calc at row level over the point scaffold cross join"},
            {"kind": "calculation", "name": "Order Diff", "reason": "row-level FIXED with source-default aggregation, aggregation ambiguous"},
        ],
        scorecard_evaluation={"blocking_findings": [], "relationship_blockers": [], "scorecards": [
            {"source_name": "page number", "status": "EXCLUDED_UNSUPPORTED", "failure_codes": ["DEPENDS_ON_UNSUPPORTED"],
             "translation": {"differences": [{"field": "dependency", "dependency": "Customer Name Index",
                                              "reason": "a table calculation (INDEX)", "via": "Page Customer Name Index"}]}},
        ]},
    )
    dashboard = {name: item["detail"] for item in result["dashboard_only"] for name in item["names"]}
    assert set(dashboard) == {"CSAT - Min/Max", "Heatmap", "page number"}
    assert dashboard["page number"] == "Built on Customer Name Index (a table calculation (INDEX), through Page Customer Name Index)."
    # A real decision stays a review item.
    assert by_category(result)["decide"] == ["Order Diff"]



def test_a_verified_rewrite_for_a_complex_reference_is_offered_to_a_person():
    parity = {"outcomes": [
        {"measure": "Max Volume by Hour", "status": "FAILED_VALUE", "trusted_reference": False,
         "candidate_expression": "SUM(source.max_volume_by_hour)", "suggested_expression": "MAX(source.max_volume_by_hour)",
         "reference_sql": "MAX(`__lod_1`)",
         "checks": [{"status": "MISMATCH", "grouped_by": None, "differences": [{"group": "total", "candidate": 4018176, "reference": 436}]}]},
    ]}
    lever, item = item_named(actions(parity=parity), "Max Volume by Hour")
    assert lever == "decide" and item["suggested_edit"]["suggested"] == "MAX(source.max_volume_by_hour)"
    use = item["options"][0]
    assert use["label"].startswith("The Metric View is wrong: use the suggested expression")
    assert use["operation"] == {"op": "set_measure_expression", "measure": "Max Volume by Hour",
                                "before": "SUM(source.max_volume_by_hour)", "after": "MAX(source.max_volume_by_hour)"}


def test_a_hidden_field_no_calculation_reads_is_handled_automatically():
    from datasource_semantic_migration.action_items import hidden_unused_fields

    irs = [{"fields": [
        {"name": "patients", "field_id": "[patients]", "hidden": True},
        {"name": "region_code", "field_id": "[region_code]", "hidden": True},
        {"name": "date", "field_id": "[date]", "hidden": False},
    ], "calculations": [{"formula": "IF [region_code] = 'E' THEN 'East' END"}]}]
    assert hidden_unused_fields(irs) == {"patients"}  # region_code is hidden but a calculation reads it.
    result = actions(
        business_untranslated=[
            {"name": "patients", "reason": "column that does not exist in the approved target table"},
            {"name": "region_code", "reason": "column that does not exist in the approved target table"},
        ],
        hidden_fields=hidden_unused_fields(irs),
    )
    assert [item["title"] for group in result["groups"] for item in group["items"] if item["kind"] == "not_migrated"] == ["region_code"]
    assert any("Hidden in the Tableau datasource" in entry["detail"] and entry["names"] == ["patients"] for entry in result["automatic"])
