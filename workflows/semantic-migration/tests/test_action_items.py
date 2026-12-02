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


# With no number check, comparing numbers is a decision (upload the extract, or accept structure-checked only).
NO_NUMBERS = "Compare numbers with Tableau"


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
    assert set(by_category(result)) == {"metric_view", "sign_off"}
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
    assert categories["metric_view"] == ["Margin", NO_NUMBERS]
    assert result["blocking_count"] == 3


def test_every_lever_explains_who_acts_and_why_a_person_is_needed():
    result = actions(
        business_untranslated=[{"kind": "filter", "name": "Region filter", "reason": "No member selection"}],
        group_mapping={"table_mappings": [{"target": {"table": "main.gold.orders"}}]},
    )

    for group in result["groups"]:
        assert group["owner"] and group["why_human"], group
    # A datasource filter is an issue with the datasource; the missing grain is one with the mapping.
    assert by_category(result)["table_mapping"] == ["Grain for main.gold.orders", "Region filter"]
    assert len(item_named(result, "Region filter")[1]["options"]) == 2
    assert by_category(result)["metric_view"] == [NO_NUMBERS]


def test_non_sum_aggregation_is_a_choice_with_the_sum_written_out():
    result = actions(aggregation_items=[
        {"name": "Days to Ship", "expression": "AVG(days_to_ship)"},
        {"name": "Median Days", "expression": "PERCENTILE(days_to_ship, 0.5)"},
    ])

    assert by_category(result)["metric_view"] == ["Days to Ship", "Median Days", NO_NUMBERS]
    days = item_named(result, "Days to Ship")[1]
    assert days["suggested_edit"] == {"current": "AVG(days_to_ship)", "suggested": "SUM(days_to_ship)"}
    # Fix it uses the sum; keeping the average changes nothing.
    assert labels(days) == ["Fix it", "Keep it as it is", "Remove it"]
    assert days["options"][0]["operation"] == {
        "op": "set_measure_expression", "measure": "Days to Ship", "before": "AVG(days_to_ship)", "after": "SUM(days_to_ship)",
    }
    assert "operation" not in days["options"][1]
    # Without a sum to suggest, Genie Code drafts the fix.
    assert item_named(result, "Median Days")[1]["options"][0]["operation"]["op"] == "genie_draft"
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

    assert set(by_category(result)) == {"metric_view", "sign_off"}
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
    assert by_category(result)["metric_view"] == [NO_NUMBERS]
    assert item_named(result, "Sales above Target?")[1]["options"][0]["action"] == "map"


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
    # Without a trusted reference either side may be wrong: the detail says so. No expression is known here, so
    # Genie Code drafts the fix and there is nothing to remove.
    assert lever == "metric_view" and profit["stage"] == "parity" and labels(profit) == ["Fix it", "Keep it as it is"]
    assert profit["blocking"] and "Metric View 9 vs extract 10 for Region = East (and 1 more)" in profit["detail"]
    assert "Either side may be wrong" in profit["detail"]
    lever, forecast = item_named(result, "Forecast")
    assert lever == "metric_view" and forecast["detail"] == "Not compared with Tableau: The check can't run X yet."
    assert labels(forecast) == ["Accept it unchecked"]
    assert any(entry["detail"].startswith("Numbers match") for entry in result["automatic"])
    assert "table_mapping" not in by_category(result)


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
    assert by_category(result)["table_mapping"] == ["patients", "Menu, TOC", "Data source filter on Country/Region"]
    assert by_category(result)["metric_view"] == ["State Alias", NO_NUMBERS]
    assert labels(item_named(result, "patients")[1]) == ["Pick it in Table mapping", "Nothing holds it: leave it out"]
    # A datasource filter is a filter choice even when the import did not label it kind: filter.
    restriction = item_named(result, "Data source filter on Country/Region")[1]["options"][0]
    assert restriction["label"] == "Yes: write the filter" and restriction["needs"] == "filter"


def test_a_number_mismatch_is_one_item_with_both_expressions():
    number_check = {"status": "FAILED_VALUE", "trusted_reference": False, "candidate_expression": "SUM(sales)",
                    "reference_sql": "SUM(`sales`) * 2",
                    "checks": [{"status": "MISMATCH", "grouped_by": None, "differences": [{"group": "total", "candidate": 1, "reference": 2}], "difference_count": 1}]}
    scorecard = {"source_name": "Sales", "target_name": "Sales", "failure_codes": ["VALUE_MISMATCH"], "number_check": number_check}
    parity = {"summary": {"status": "MISMATCH"}, "outcomes": [{"measure": "Sales", **number_check, "reason": "x"}]}

    result = actions(scorecard_evaluation={"blocking_findings": [scorecard], "relationship_blockers": []}, parity=parity)

    items = [item for group in result["groups"] for item in group["items"] if "Sales" in item.get("names", [item["title"]])]
    assert len(items) == 1
    # The SQL of both sides is shown as code under the item, not inside its sentence.
    assert [block["sql"] for block in items[0]["sql"]] == ["SUM(sales)", "SUM(`sales`) * 2"]
    assert "SUM(" not in items[0]["detail"]
    assert "Either side may be wrong" in items[0]["detail"] and items[0]["question"] == "Fix it, keep it, or remove it?"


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
    assert by_category(result).get("metric_view") == ["Current Value Formatted", "Legacy flag", NO_NUMBERS]
    display = next(item for item in result["automatic"] if "only the display format" in item["detail"])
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
    # A match within rounding proves the values too: nothing for a person to decide, and worded as any match.
    assert by_category(result).get("metric_view") is None
    shown = next(item for item in result["automatic"] if "Same values as Tableau, shown differently" in item["detail"])
    assert shown["names"] == ["Current Value Formatted", "Prior Value Formatted"]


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
        "Volume Growth(-)": "metric_view", "Margin": "table_mapping", "Rank": "metric_view",
        "Doctors": "metric_view", "Visits.csv": "metric_view", "Count of Customers": "metric_view",
    }
    # One answer, whatever the reason: accept it unchecked. The reason says why it was not compared.
    for title in ["Volume Growth(-)", "Rank", "Doctors", "Visits.csv", "Count of Customers"]:
        assert labels(item_named(result, title)[1]) == ["Accept it unchecked"], title
    assert "Empty in both Tableau and the Metric View" in item_named(result, "Volume Growth(-)")[1]["detail"]
    # A column the extract misses is named in Table mapping.
    margin = item_named(result, "Margin")[1]
    assert labels(margin) == ["Pick it in Table mapping", "Accept it unchecked"] and margin["options"][0]["action"] == "map"
    assert "The extract has no field 'doctors'" in item_named(result, "Doctors")[1]["detail"]
    # Tableau's automatic per-table count is named after its table; the item says so.
    assert '("Visits.csv (Count)" in Tableau)' in item_named(result, "Visits.csv")[1]["detail"]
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
    assert "Profit Cy" in by_category(actions(scorecard_evaluation=duplicate, parity=one)).get("metric_view", [])
    # Keep this one; the other one or both are Genie Code drafts.
    item = item_named(actions(scorecard_evaluation=duplicate, parity=one), "Profit Cy")[1]
    assert labels(item) == ["This one", "The other one", "Both"]
    assert [option.get("operation", {}).get("op") for option in item["options"]] == [None, "genie_draft", "genie_draft"]
    assert "Profit Cy" not in by_category(actions(scorecard_evaluation=duplicate, parity=both)).get("metric_view", [])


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
    assert by_category(result)["metric_view"] == ["Order Diff", NO_NUMBERS]
    assert labels(item_named(result, "Order Diff")[1]) == ["Yes, build it", "No, leave it out"]



def test_a_verified_rewrite_for_a_complex_reference_is_offered_to_a_person():
    parity = {"outcomes": [
        {"measure": "Max Volume by Hour", "status": "FAILED_VALUE", "trusted_reference": False,
         "candidate_expression": "SUM(source.max_volume_by_hour)", "suggested_expression": "MAX(source.max_volume_by_hour)",
         "reference_sql": "MAX(`__lod_1`)",
         "checks": [{"status": "MISMATCH", "grouped_by": None, "differences": [{"group": "total", "candidate": 4018176, "reference": 436}]}]},
    ]}
    lever, item = item_named(actions(parity=parity), "Max Volume by Hour")
    assert lever == "metric_view" and item["suggested_edit"]["suggested"] == "MAX(source.max_volume_by_hour)"
    use = item["options"][0]
    assert use["label"] == "Fix it" and use["action"] == "edit"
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
    assert any("Hidden in Tableau and not used anywhere" in entry["detail"] and entry["names"] == ["patients"] for entry in result["automatic"])


def test_an_item_left_out_because_of_the_column_a_field_reads_is_a_table_mapping_change():
    reads = [
        {"datasource": "Superstore", "table": "Orders", "column": "State", "field": "State",
         "reads": [{"table": "main.s.customers", "column": "state_code"}], "expression": None},
        {"datasource": "Superstore", "table": "Orders", "column": "date",
         "reads": [{"table": "main.s.orders", "column": "date"}], "expression": None},
    ]
    result = actions(
        business_untranslated=[
            {"kind": "calculation", "name": "State Alias",
             "reason": "maps full state names but the target state_code already holds codes, result would be Unknown"},
            {"kind": "calculation", "name": "Week Start", "reason": "needs the date column at day grain"},
        ],
        column_reads=reads,
        metric_view={"measures": [{"name": "Sales", "expr": "SUM(sales)"}],
                     "dimensions": [{"name": "State", "expr": "customer.state_code"}]},
    )
    lever, item = item_named(result, "State Alias")
    assert lever == "table_mapping"
    assert item["mapping_fix"] == {
        "datasource": "Superstore", "table": "Orders", "column": "State",
        "target_table": "main.s.customers", "target_column": "state_code",
    }
    assert "The Metric View reads State from customers.state_code." in item["detail"]
    # Another column holds the values (Table mapping), this one does and the field is adapted to it (a Genie Code
    # draft), or nothing holds them. Nothing here is particular to states: cents and dollars read the same way.
    assert item["question"] == "Which column holds the values State Alias needs?"
    assert labels(item) == ["Pick it in Table mapping", "state_code is right: adapt State Alias to it", "Nothing holds it: leave it out"]
    assert [option["action"] for option in item["options"]] == ["map", "draft", "accept"]
    assert item["options"][1]["operation"]["measures"] == ["State Alias"]
    # A column read under its own name says nothing about the pairing: the item is one the import couldn't build.
    assert item_named(result, "Week Start")[0] == "metric_view"


def test_values_that_may_differ_say_why_a_rename_is_automatic():
    from datasource_semantic_migration.action_items import approximation_kind

    renamed_parameter = {"name": "Region", "detail": (
        "Tableau parameter [Parameter 3] 'Region' became metric view parameter region_parameter (default 'EMEA'). "
        "Renamed because parameter names cannot collide with the Region dimension. The default and how it is used "
        "are unchanged.")}
    # Labelled value by the import, but its description says only the name changed.
    renamed_calc = {"name": "Manager_Name (Calculated)", "kind": "value", "detail": (
        "Tableau calculation 'Manager_Name' (IF ISNULL([Manager_Name]) THEN 'Isaiah Terry' ELSE [Manager_Name] END) "
        "is named 'Manager_Name (Calculated)' because its caption collides with the physical Manager_Name column. "
        "Logic is unchanged.")}
    text = {"name": "Watch Text", "kind": "value", "detail": "STR(ROUND(x*100,0)) rendered as CAST(... AS STRING), so the text shows an integer."}
    yes = {"name": "Returned", "detail": "returned_flag true mapped to Yes, NULL when the order has no return."}
    built = {"name": "Header", "kind": "value", "detail": "ATTR([Warehouse]) translated as MIN=MAX then MIN, else '*' when values exist."}
    labelled = {"name": "Year Total", "kind": "value", "detail": "FIXED LOD as window totals.",
                "difference": "the yearly total ignores the dashboard's filters", "when_different": "a dashboard filters rows"}
    assert [approximation_kind(item) for item in [renamed_parameter, renamed_calc, text, yes, built, labelled]] == [
        "name", "name", "shown", "shown", "built", "built",
    ]
    assert approximation_kind({**labelled, "when_different": "Never: only how it is shown."}) == "shown"
    # A parameter's STRING type is not text built from a value; a false cycle rebuilt inline is logic built another way.
    assert approximation_kind({"name": "Parameters", "kind": "display", "detail": (
        "The Tableau parameters are STRING metric-view parameters with snake_case names (a, b). The defaults and "
        "member values are unchanged.")}) == "name"
    assert approximation_kind({"name": "Super Sample CP/PP Sales", "detail": (
        "'Order Date' calc ([Order Date]+1460) is a name-collision false cycle, translated inline as DATE_ADD(order_date, "
        "1460), STRING params min_date/max_date (CAST to DATE) keep source defaults")}) == "built"

    result = actions(approximations=[renamed_parameter, renamed_calc, yes, built, labelled])
    automatic = {name: entry["detail"] for entry in result["automatic"] for name in entry["names"]}
    assert automatic["Region"] == "Renamed in the Metric View (now region_parameter). Nothing else changed."
    assert automatic["Manager_Name (Calculated)"] == "Renamed in the Metric View (now Manager_Name (Calculated)). Nothing else changed."
    assert by_category(result)["metric_view"][:3] == ["Returned", "Header", "Year Total"]
    assert item_named(result, "Returned")[1]["detail"] == (
        "Shown differently in the Metric View: returned_flag true mapped to Yes, NULL when the order has no return."
    )
    assert item_named(result, "Year Total")[1]["detail"] == (
        "Genie Code built this differently from Tableau: the yearly total ignores the dashboard's filters. The number "
        "check did not confirm the results are the same. They may differ when a dashboard filters rows."
    )
    assert item_named(result, "Header")[1]["question"] == "Fix it, keep it, or remove it?"
    # Not a field of the Metric View given here: fixing it is a Genie Code draft, and there is nothing to remove.
    assert labels(item_named(result, "Returned")[1]) == ["Fix it", "Keep it as it is"]


def test_every_answer_says_what_it_does_and_every_item_with_answers_asks_one_question():
    from datasource_semantic_migration.action_items import EFFECTS

    result = actions(
        business_untranslated=[
            {"name": "patients", "reason": "column that does not exist in the approved target table"},
            {"name": "Order Diff", "reason": "aggregation ambiguous"},
            {"kind": "filter", "name": "Region filter", "reason": "No member selection"},
        ],
        aggregation_items=[{"name": "Days to Ship", "expression": "AVG(days_to_ship)"}],
        approximations=[{"name": "Returned", "kind": "value", "detail": "true became Yes."}],
        group_mapping={"table_mappings": [{"source": {"table": "Orders"}, "target": {"table": "main.gold.orders"}}]},
        scorecard_evaluation={"blocking_findings": [failed_query("Margin", "[DIVIDE_BY_ZERO] Division by zero")],
                              "relationship_blockers": [{"name": "Orders to Returns"}]},
    )
    items = [item for group in result["groups"] for item in group["items"] if group["category"] != "sign_off"]
    assert items
    for item in items:
        assert item.get("question", "").endswith("?"), item["title"]
        assert item["options"], item["title"]
        for option in item["options"]:
            assert option["effect"] == EFFECTS[option["action"]], (item["title"], option["label"])
    # Grain is added in Table mapping, on that table.
    grain = item_named(result, "Grain for main.gold.orders")[1]
    assert grain["options"][0]["action"] == "map" and grain["mapping_fix"]["target_table"] == "main.gold.orders"
    # Databricks setup asks nothing: it says what to fix.
    setup = actions(scorecard_evaluation={"blocking_findings": [failed_query("Sales", "PERMISSION_DENIED: no SELECT")],
                                          "relationship_blockers": []})
    lever, sales = item_named(setup, "Sales")
    assert lever == "databricks" and "options" not in sales and "question" not in sales


def test_merged_items_keep_one_draft_for_all_their_fields_and_edits_apart():
    result = actions(business_untranslated=[
        {"name": "0", "reason": "constant 1 row-level measure with no table grain"},
        {"name": "1", "reason": "constant 1 row-level measure with no table grain"},
    ])
    lever, item = item_named(result, "2 items")
    assert lever == "metric_view" and item["names"] == ["0", "1"]
    assert item["options"][0]["operation"]["measures"] == ["0", "1"]



def test_mapping_items_say_which_table_table_mapping_opens_on():
    mapping = {"table_mappings": [
        {"source": {"datasource": "Ops", "table": "Deliveries"}, "target": {"table": "main.ops.deliveries", "grain": "one row per delivery"}},
        {"source": {"datasource": "Ops", "table": "Daily"}, "target": {"table": "main.ops.daily_utilization", "grain": "one row per day"}},
    ]}
    parity = {"outcomes": [{"measure": "On-Time %", "status": "NOT_COMPARABLE", "reason_code": "MISSING_COLUMN",
                            "reason": "Column(s) on_time_pct not found in the extract; add a column mapping.", "checks": []}]}
    result = actions(
        parity=parity, group_mapping=mapping, column_tables={"on_time_pct": "main.ops.deliveries"},
        business_untranslated=[
            {"name": "patients", "reason": "Physical column that does not exist in the approved target table daily_utilization"},
            {"name": "Menu", "reason": "no target tables in the approved mapping"},
        ],
    )
    # The column the extract misses is read from deliveries: the form opens on that entry, naming the column.
    assert item_named(result, "On-Time %")[1]["mapping_fix"] == {
        "datasource": "Ops", "table": "Deliveries", "column": "", "target_table": "main.ops.deliveries", "target_column": "on_time_pct",
    }
    # A reason naming a mapped table opens on it; one naming none opens the list of tables.
    assert item_named(result, "patients")[1]["mapping_fix"]["target_table"] == "main.ops.daily_utilization"
    assert "mapping_fix" not in item_named(result, "Menu")[1]


def test_the_table_each_metric_view_column_comes_from():
    from datasource_semantic_migration.column_reads import column_tables

    view = {"source": "SELECT d.on_time_pct, d.region, u.hours FROM main.ops.deliveries d JOIN main.ops.daily u ON d.day = u.day"}
    profile = {"targets": [{"table": "main.ops.deliveries", "columns": ["on_time_pct", "region", "day"]},
                           {"table": "main.ops.daily", "columns": ["hours", "day"]}]}
    assert column_tables(view, profile) == {"on_time_pct": "main.ops.deliveries", "region": "main.ops.deliveries", "hours": "main.ops.daily"}


def test_a_column_the_mapping_already_pairs_is_not_a_mapping_question():
    from datasource_semantic_migration.number_check import column_mappings

    mapping = {"table_mappings": [{
        "source": {"table": "Operations"}, "target": {"table": "main.ops.daily", "grain": "one row per day"},
        "unit_conversions": [{"source_field": "On-Time %", "target_expression": "on_time_pct"},
                             {"source_field": "Revenue", "target_expression": "revenue_cents / 100"}],
    }]}
    # A conversion that is just a column pairs the two for the number check; a real conversion does not.
    assert column_mappings(mapping) == {"On-Time %": "on_time_pct"}
    parity = {"outcomes": [{"measure": "On-Time %", "status": "NOT_COMPARABLE", "reason_code": "MISSING_COLUMN",
                            "reason": "Column(s) on_time_pct not found in the extract; add a column mapping.", "checks": []}]}
    lever, item = item_named(actions(parity=parity, group_mapping=mapping, column_tables={"on_time_pct": "main.ops.daily"}), "On-Time %")
    assert lever == "metric_view" and labels(item) == ["Accept it unchecked"]
    assert "The mapping already pairs it with On-Time %" in item["detail"]


def test_an_item_genie_code_could_not_settle_shows_its_note():
    result = actions(
        business_untranslated=[{"name": "Order Diff", "reason": "aggregation ambiguous"}],
        repair={"status": "UNRESOLVABLE_AUTOMATICALLY", "genie_notes": [
            {"field": "Order Diff", "result": "could_not", "note": "The formula mixes row-level and yearly totals."},
        ]},
    )
    assert item_named(result, "Order Diff")[1]["detail"] == (
        "Couldn't be built: aggregation ambiguous. Genie Code: The formula mixes row-level and yearly totals."
    )


def test_what_the_automatic_repair_asks_genie_code_about():
    from datasource_semantic_migration.action_items import left_out_for_genie
    from datasource_semantic_migration.metric_repair import automatic_genie_findings

    cards = [
        {"metric_id": "1", "source_name": "Sales", "repair_route": "GENIE_PATCH", "failure_codes": ["MEASURE_QUERY_FAILED"],
         "query": {"error": "DIVIDE_BY_ZERO"}},
        {"metric_id": "2", "source_name": "Margin", "repair_route": "HUMAN_DECISION", "failure_codes": ["VALUE_MISMATCH"],
         "number_check": {"checks": [{"differences": [{"candidate": 1, "reference": 2}]}]}},
        {"metric_id": "3", "source_name": "Rank", "status": "EXCLUDED_BY_IMPORT", "repair_route": "HUMAN_DECISION"},
        {"metric_id": "4", "source_name": "Kept", "status": "EXCLUDED_BY_IMPORT", "repair_route": "NONE", "kept_by_person": True},
        {"metric_id": "5", "source_name": "Index", "status": "EXCLUDED_UNSUPPORTED", "repair_route": "GOVERNED_FUNCTION_OR_EXCLUSION"},
        {"metric_id": "6", "source_name": "Target", "status": "BLOCKED_UNRESOLVED_MAPPING", "repair_route": "MAPPING_REVISION"},
    ]
    found = {card["source_name"]: card["ask"] for card in automatic_genie_findings(cards, cards[:1])}
    assert set(found) == {"Sales", "Margin", "Rank"}
    assert found["Sales"].startswith("Fix it.") and "which side is right" in found["Margin"]
    # Fields the import left out: chart-only logic, filters, and fields needing a mapping are not Genie Code's.
    assert left_out_for_genie({"name": "State Alias", "reason": "the target state_code already holds codes"})
    assert not left_out_for_genie({"name": "Rank", "reason": "RANK() table calculation over the worksheet"})
    assert not left_out_for_genie({"kind": "filter", "name": "Region filter", "reason": "No member selection"})
    assert not left_out_for_genie({"name": "patients", "reason": "column not in the approved mapping"})
