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


def by_category(result):
    return {group["category"]: [item["title"] for item in group["items"]] for group in result["groups"]}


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
    assert set(by_category(result)) == {"number_checks", "sign_off"}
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
    assert categories["access_platform"] == ["Sales"]
    assert categories["data_mapping"] == ["Profit"]
    assert categories["calculation"] == ["Margin"]
    assert result["blocking_count"] == 3


def test_every_category_explains_who_acts_and_why_a_person_is_needed():
    result = actions(
        business_untranslated=[{"kind": "filter", "name": "Region filter", "reason": "No member selection"}],
        group_mapping={"table_mappings": [{"target": {"table": "main.gold.orders"}}]},
    )

    for group in result["groups"]:
        assert group["owner"] and group["why_human"], group
    assert by_category(result)["business_definition"] == ["Region filter"]
    assert by_category(result)["data_mapping"] == ["Grain for main.gold.orders"]


def test_non_sum_aggregation_needs_a_business_decision():
    result = actions(aggregation_items=[{"name": "Days to Ship", "expression": "AVG(days_to_ship)"}])

    assert by_category(result)["business_definition"] == ["Days to Ship"]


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

    assert set(by_category(result)) == {"number_checks", "sign_off"}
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

    assert by_category(result)["data_mapping"] == ["Sales above Target?"]
    assert "business_definition" not in by_category(result)


def test_lineage_error_stays_blocking_after_per_measure_checks():
    result = actions(
        scorecard_evaluation={"blocking_findings": [], "relationship_blockers": []},
        evaluation_findings=[
            {"code": "DISALLOWED_LINEAGE", "severity": "ERROR", "tables": ["main.gold.customers_pii"]},
            {"code": "CANDIDATE_NOT_QUERYABLE", "severity": "ERROR", "message": "fixed by repair since"},
        ],
    )

    data_mapping = next(group for group in result["groups"] if group["category"] == "data_mapping")
    assert data_mapping["blocking"] is True
    assert any("main.gold.customers_pii" in item["detail"] for item in data_mapping["items"])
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

    number_checks = next(group for group in result["groups"] if group["category"] == "number_checks")
    profit = next(item for item in number_checks["items"] if item["title"] == "Profit")
    assert profit["blocking"] and "Metric View 9 vs extract 10 for Region = East (and 1 more)" in profit["detail"]
    assert any("function X" in item["detail"] for item in number_checks["items"])
    assert any(entry["detail"].startswith("Numbers match") for entry in result["automatic"])
    assert not any(group["category"] == "calculation" for group in result["groups"])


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
    assert by_category(result).get("business_definition") == ["Current Value Formatted", "Legacy flag"]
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
    assert by_category(result).get("business_definition") == ["Prior Value Formatted"]
    assert any("match Tableau exactly" in item["detail"] for item in result["automatic"])


def test_advice_for_a_measure_not_compared_follows_the_reason():
    parity = {"outcomes": [
        {"measure": "Volume Growth(-)", "status": "NOT_COMPARABLE", "reason_code": "EMPTY_EVERYWHERE", "reason": "No row...", "checks": []},
        {"measure": "Margin", "status": "NOT_COMPARABLE", "reason_code": "MISSING_COLUMN", "reason": "Column(s) margin not found", "checks": []},
        {"measure": "Rank", "status": "NOT_COMPARABLE", "reason_code": "NO_REFERENCE", "reason": "No reference value: LOD", "checks": []},
    ]}
    items = {
        item["title"]: item["what_to_do"]
        for group in actions(parity=parity)["groups"] if group["category"] == "number_checks" for item in group["items"]
    }
    assert items["Volume Growth(-)"].startswith("Nothing to fix if the measure is expected to be empty")
    assert "table-mapping.yaml" in items["Margin"]
    assert "trusted Tableau report" in items["Rank"] and "table-mapping.yaml" not in items["Rank"]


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
    assert "Profit Cy" in by_category(actions(scorecard_evaluation=duplicate, parity=one)).get("business_definition", [])
    assert "Profit Cy" not in by_category(actions(scorecard_evaluation=duplicate, parity=both)).get("business_definition", [])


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
    assert by_category(result)["business_definition"] == ["Order Diff"]
