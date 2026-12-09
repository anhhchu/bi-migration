from __future__ import annotations

from datasource_semantic_migration.gate import build_gate
from datasource_semantic_migration.measure_details import measure_breakdown
from datasource_semantic_migration.source_formulas import readable, reference_names, source_formulas
from datasource_semantic_migration.table_facts import table_facts

# The shapes of a Tableau datasource's metric IR, with the internal names Tableau writes.
METRIC_IR = {
    "datasource_name": "Orders (Sample - Superstore)",
    "measures": [
        {"measure_id": "measure_sales", "source_id": "[Sales]", "display_name": "Sales", "aggregation": "SUM",
         "expression": {"kind": "field_aggregate", "field_id": "[Sales]"}},
        {"measure_id": "measure_sales_cy", "source_id": "[Calculation_7087]", "display_name": "Sales CY",
         "aggregation": "SOURCE_DEFAULT",
         "expression": {"kind": "source_calculation", "formula": "IF [Calculation_1656] THEN [Sales] END"}},
        {"measure_id": "measure_metric", "source_id": "[Metric CY (copy)_4168]", "display_name": "Metric CY",
         "aggregation": "FORMULA",
         "expression": {"kind": "source_calculation",
                        "formula": "CASE [Parameters].[Parameter 3]\r\nWHEN \"SALES\" THEN SUM([Calculation_7087])\r\nEND"}},
    ],
    "dimensions": [{"source_id": "[Calculation_1656]", "display_name": "CY"}],
    "parameters": [{"parameter_id": "[Parameter 3]", "name": "Metric"}],
}


def test_formulas_use_the_names_people_see_and_a_field_shows_its_aggregation():
    formulas = source_formulas([METRIC_IR])

    assert formulas["measure_sales"] == {"formula": "SUM([Sales])", "kind": "field", "datasource": "Orders (Sample - Superstore)"}
    assert formulas["measure_sales_cy"]["formula"] == "IF [CY] THEN [Sales] END"
    assert formulas["measure_metric"]["formula"] == 'CASE [Metric]\nWHEN "SALES" THEN SUM([Sales CY])\nEND'


def test_an_unknown_reference_stays_as_written():
    assert readable("SUM([Other DS].[Profit]) / [Calculation_9]", reference_names(METRIC_IR)) == "SUM([Other DS].[Profit]) / [Calculation_9]"


def test_each_measure_in_the_report_carries_its_formula_and_datasource():
    cards = [
        {"metric_id": "measure_sales_cy", "source_name": "Sales CY", "target_name": "Sales CY", "status": "PASS_EXACT",
         "target": {"name": "Sales CY", "expr": "SUM(sales) FILTER (WHERE YEAR(order_date) = year_p)"},
         "source": METRIC_IR["measures"][1]},
        # Without the datasource's metric IR, the scorecards' own names still make the formula readable.
        {"metric_id": "measure_metric", "source_name": "Metric CY", "target_name": None, "status": "EXCLUDED_BY_IMPORT",
         "source": METRIC_IR["measures"][2]},
    ]
    parity = {"outcomes": [{"measure": "Sales CY", "status": "PASS_EXACT"}]}

    with_irs = measure_breakdown(cards, parity=parity, formulas=source_formulas([METRIC_IR]))
    matched = next(bucket for bucket in with_irs if bucket["key"] == "numbers_match")["items"][0]
    assert matched["source_formula"] == "IF [CY] THEN [Sales] END"
    assert matched["source_datasource"] == "Orders (Sample - Superstore)"

    without = measure_breakdown(cards, parity=parity)
    left_out = next(bucket for bucket in without if bucket["key"] == "left_out")["items"][0]
    assert left_out["source_formula"] == 'CASE [Parameters].[Parameter 3]\nWHEN "SALES" THEN SUM([Sales CY])\nEND'
    assert "source_datasource" not in left_out


def test_tables_list_rows_key_versions_and_the_fields_each_column_gives():
    profile = {"targets": [
        {"table": "main.shop.customer_versions", "row_count": 5200, "worked_out_key": ["customer_id", "valid_from"],
         "columns": {"customer_id": "string", "display_name": "string", "customer_tier": "string", "valid_from": "date"},
         "versioned": {"periods": [["valid_from", "valid_to"]], "current_rows": "valid_to is null"}},
        {"table": "main.shop.manager_assignments", "row_count": 5, "worked_out_key": [], "versioned": {"periods": [["valid_from", "valid_to"]]},
         "key_evidence": "No column is unique"},
        {"table": "main.shop.customer_versions", "row_count": 5200},
    ]}
    reads = [
        {"field": "Customer Name", "reads": [{"table": "main.shop.customer_versions", "column": "display_name"}]},
        {"field": "Segment", "reads": [{"table": "main.shop.customer_versions", "column": "customer_tier"}]},
        {"field": "Customer", "reads": [{"table": "main.shop.customer_versions", "column": "display_name"}]},
    ]

    facts = table_facts(profile, reads)

    assert [fact["table"] for fact in facts] == ["main.shop.customer_versions", "main.shop.manager_assignments"]
    assert facts[0]["key"] == ["customer_id"] and facts[0]["versioned"] and facts[0]["row_count"] == 5200
    assert facts[0]["columns"] == [
        {"column": "customer_tier", "fields": ["Segment"]},
        {"column": "display_name", "fields": ["Customer Name", "Customer"]},
    ]
    assert facts[0]["all_columns"] == ["customer_id", "customer_tier", "display_name", "valid_from"]
    assert facts[1]["key"] == [] and facts[1]["key_evidence"] == "No column is unique" and facts[1]["columns"] == []


def _gate(untranslated, mapping=None):
    scorecards = [{"source_name": name, "target_name": None, "status": "EXCLUDED_BY_IMPORT"} for name in ("Order Diff", "Max")]
    return build_gate(
        has_candidate=True,
        repair={"coverage_after": {"translated_metric_count": 158, "source_business_metric_count": 207}},
        scorecard_evaluation={"scorecards": scorecards},
        metric_view={"measures": [{"name": "Sales", "expr": "SUM(sales)"}]},
        group_mapping=mapping,
        untranslated=untranslated,
        review_actions=[],
    )


def test_translation_counts_measures_and_says_how_many_other_items_wait():
    gate = _gate([{"name": "Order Diff"}, {"name": "Max"}, {"name": "Date Equalizer"}, {"name": "Manufacturer"}])
    translation = next(stage for stage in gate["stages"] if stage["key"] == "translation")

    assert translation["summary"] == (
        "158 of 207 Tableau measures are in the Metric View; 2 left out need a decision (Order Diff, Max); "
        "so do 2 other items."
    )

    only_others = _gate([{"name": "Date Equalizer"}])
    assert next(stage for stage in only_others["stages"] if stage["key"] == "translation")["summary"] == (
        "158 of 207 Tableau measures are in the Metric View; 1 other item left out needs a decision (Date Equalizer)."
    )


def test_contract_counts_a_table_several_datasources_map_once():
    mapping = {"table_mappings": [
        {"target": {"table": "main.shop.orders", "grain": "one row per order line"}},
        {"target": {"table": "main.shop.orders"}},
        {"target": {"table": "main.shop.customers"}},
    ]}
    contract = next(stage for stage in _gate([], mapping)["stages"] if stage["key"] == "contract")

    assert contract["summary"] == "Grain known for 1 of 2 tables."
    assert [table["table"] for table in contract["tables"]] == ["main.shop.orders", "main.shop.customers"]


def test_a_blocked_design_stage_names_what_blocks_it():
    gate = build_gate(
        has_candidate=True,
        repair={},
        scorecard_evaluation={"scorecards": []},
        metric_view=None,
        group_mapping=None,
        untranslated=[],
        review_actions=[{"priority": "BLOCKING", "title": "Review the Metric View", "blocking_names": ["Page -"]}],
    )
    design = next(stage for stage in gate["stages"] if stage["key"] == "design")
    assert design["status"] == "FAIL" and design["summary"] == "Blocked by 1 item: Page -."
