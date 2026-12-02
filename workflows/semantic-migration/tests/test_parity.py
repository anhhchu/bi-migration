from datetime import date

import pytest

from datasource_semantic_migration.parity import (
    bind_columns,
    branch_literals,
    branch_members,
    branch_table,
    choose_dimensions,
    combines_members,
    compare_results,
    comparison_queries,
    derived_columns,
    measure_outcomes,
    member_labels,
    member_relation_sql,
    pair_parameters,
    parity_summary,
    plan_measures,
    relation_name,
    renamed_measures,
    rewrite_join_references,
    same_relation,
    shadow_metric_view,
    shadow_source_sql,
    shift_parameter_value,
    source_lineage,
    union_branches,
    with_parameter_defaults,
)

METRIC_VIEW = {
    "source": "SELECT s.net / 100.0 AS sales, c.state_code AS state_province, s.region AS region, s.days AS days FROM t s",
    "joins": [{"name": "c", "source": "main.x.c"}],
    "dimensions": [{"name": "Region", "expr": "region"}, {"name": "State", "expr": "source.state_province"}],
    "measures": [
        {"name": "Sales", "expr": "SUM(sales)"},
        {"name": "Days", "expr": "SUM(days)"},
        {"name": "Forecast", "expr": "SUM(sales) * 2"},
    ],
}
OUTPUTS = [("sales", "double"), ("state_province", "string"), ("region", "string"), ("days", "int")]
EXTRACT = ["Sales", "State", "Region"]


def test_lineage_reads_plain_select_items():
    assert source_lineage(METRIC_VIEW["source"]) == {"state_province": "state_code", "region": "region", "days": "days"}


def test_columns_bind_by_name_named_item_and_column_mapping():
    binding = bind_columns(OUTPUTS, EXTRACT, metric_view=METRIC_VIEW)
    assert binding["bound"] == {"sales": "Sales", "state_province": "State", "region": "Region"}
    assert binding["how"]["state_province"] == "named item"
    assert binding["unbound"] == ["days"]

    without_dimension = {**METRIC_VIEW, "dimensions": [{"name": "Region", "expr": "region"}]}
    mapped = bind_columns(OUTPUTS, EXTRACT, metric_view=without_dimension, column_mappings={"State": "state_code"})
    assert mapped["bound"]["state_province"] == "State" and mapped["how"]["state_province"] == "column mapping"


def test_shadow_view_keeps_the_candidate_but_reads_the_extract():
    binding = bind_columns(OUTPUTS, EXTRACT, metric_view=METRIC_VIEW)
    sql = shadow_source_sql("cat.stage.extract_1", OUTPUTS, binding)
    assert sql == (
        "SELECT `Sales` AS `sales`, `State` AS `state_province`, `Region` AS `region`, CAST(NULL AS int) AS `days` "
        "FROM cat.stage.extract_1"
    )
    shadow = shadow_metric_view(METRIC_VIEW, sql)
    assert "joins" not in shadow and shadow["measures"] == METRIC_VIEW["measures"]
    assert METRIC_VIEW["joins"]


def _reference(source):
    if source["display_name"] == "Forecast":
        raise ValueError("function FORECAST is not supported yet")
    return "SUM(`Sales`)", "SUM"


def test_plans_say_why_a_measure_cannot_be_compared():
    binding = bind_columns(OUTPUTS, EXTRACT, metric_view=METRIC_VIEW)
    sources = [{"display_name": "Sales"}, {"display_name": "Days"}, {"display_name": "Forecast"}]
    plans = {
        plan["measure"]: plan
        for plan in plan_measures(
            metric_view=METRIC_VIEW, source_measures=sources, output_columns=OUTPUTS, binding=binding, reference_for=_reference
        )
    }
    assert plans["Sales"]["comparable"] and plans["Sales"]["reference_sql"] == "SUM(`Sales`)"
    assert "days not found in the extract" in plans["Days"]["reason"]
    assert "FORECAST is not supported" in plans["Forecast"]["reason"]


def test_low_cardinality_dimensions_are_chosen():
    dimensions = [{"dimension": "Region", "extract_column": "Region"}, {"dimension": "Order", "extract_column": "Order"}]
    assert choose_dimensions(dimensions, {"Region": 4, "Order": 5000}) == [dimensions[0]]


def test_comparison_queries_batch_every_measure():
    plans = [{"measure": "Sales", "comparable": True, "reference_sql": "SUM(`Sales`)", "family": "SUM"}]
    queries = comparison_queries(shadow_view="v", extract_table="x", plans=plans, dimension={"dimension": "Region", "extract_column": "Region"})
    assert queries["candidate"] == "SELECT `Region` AS g, MEASURE(`Sales`) AS m0 FROM v GROUP BY ALL"
    assert queries["reference"] == "SELECT `Region` AS g, SUM(`Sales`) AS m0 FROM x GROUP BY ALL"


def test_values_compare_exactly_within_tolerance_or_not():
    plans = [
        {"measure": "Sales", "comparable": True, "family": "SUM"},
        {"measure": "Orders", "comparable": True, "family": "ROW_COUNT"},
        {"measure": "Ratio", "comparable": True, "family": "CALCULATION"},
    ]
    candidate = [{"g": "East", "m0": 100.0, "m1": 10, "m2": 0.333333}, {"g": "West", "m0": 50.0, "m1": 6, "m2": None}]
    reference = [{"g": "East", "m0": 100.0, "m1": 10, "m2": 0.3333334}, {"g": "West", "m0": 50.0, "m1": 5, "m2": None}]
    results = compare_results(plans, candidate, reference, grouped_by="Region")
    assert results["Sales"]["status"] == "EXACT"
    assert results["Ratio"]["status"] == "WITHIN_TOLERANCE"
    assert results["Orders"]["status"] == "MISMATCH"
    assert results["Orders"]["differences"] == [{"group": "West", "candidate": 6, "reference": 5}]

    outcomes = {item["measure"]: item["status"] for item in measure_outcomes(plans + [{"measure": "Days", "comparable": False, "reason": "x"}], [results])}
    assert outcomes == {"Sales": "PASS_EXACT", "Orders": "FAILED_VALUE", "Ratio": "PASS_WITH_TOLERANCE", "Days": "NOT_COMPARABLE"}
    summary = parity_summary(measure_outcomes(plans, [results]), available=True)
    assert summary["status"] == "MISMATCH" and summary["compared_count"] == 3


def test_extract_columns_get_unique_delta_safe_names():
    from datasource_semantic_migration.parity import safe_column_names

    assert safe_column_names(["Business Unit", "Sub-Category", "Sub Category", "2024 Target", "Profit (bin)"]) == {
        "Business Unit": "business_unit",
        "Sub-Category": "sub_category",
        "Sub Category": "sub_category_2",
        "2024 Target": "c_2024_target",
        "Profit (bin)": "profit_bin",
    }


def test_candidate_computed_columns_are_recomputed_from_the_extract():
    source = (
        "SELECT s.business_valid_from AS order_date, s.fulfilled_date AS ship_date, s.mode AS ship_mode, "
        "DATE_ADD(s.business_valid_from, 1460) AS order_date_shifted, DATEDIFF(s.fulfilled_date, s.business_valid_from) AS days, "
        "CASE s.mode WHEN 'Same Day' THEN 0 ELSE 1 END AS scheduled, COUNT(1) OVER () AS total_records, "
        "s.net_cents / 100.0 AS sales_raw FROM orders s LEFT JOIN (SELECT * FROM c) c ON s.id = c.id"
    )
    bound = {"order_date": "order_date", "ship_date": "ship_date", "ship_mode": "ship_mode"}

    derived = derived_columns(source, bound)

    assert derived == {
        "order_date_shifted": "DATE_ADD(`order_date`, 1460)",
        "days": "DATEDIFF(`ship_date`, `order_date`)",
        "scheduled": "CASE `ship_mode` WHEN 'Same Day' THEN 0 ELSE 1 END",
        "total_records": "COUNT(1) OVER ()",
    }


def test_both_sides_empty_is_not_a_match():
    plans = [{"measure": "Sales", "comparable": True, "family": "SUM"}]
    results = compare_results(plans, [{"m0": None}], [{"m0": None}], grouped_by=None)

    assert results["Sales"]["status"] == "EMPTY" and results["Sales"]["values"] == [{"group": "total", "candidate": None, "reference": None}]
    assert measure_outcomes(plans, [results])[0]["status"] == "NOT_COMPARABLE"


def test_the_first_definition_of_a_measure_is_used():
    binding = bind_columns(OUTPUTS, EXTRACT, metric_view=METRIC_VIEW)
    sources = [{"display_name": "Sales", "_definition": 0}, {"display_name": "Sales", "_definition": 1}]
    plans = plan_measures(
        metric_view={"measures": [{"name": "Sales", "expr": "SUM(sales)"}]},
        source_measures=sources, output_columns=OUTPUTS, binding=binding,
        reference_for=lambda source: (f"SUM(x{source['_definition']})", "SUM"),
    )
    assert plans[0]["reference_sql"] == "SUM(x0)"


def test_tableau_automatic_table_count_is_marked_as_a_row_count():
    binding = bind_columns(OUTPUTS, EXTRACT, metric_view=METRIC_VIEW)
    sources = [
        {"display_name": "Orders.csv", "expression": {"kind": "field_aggregate",
                                                      "field_id": "[__tableau_internal_object_id__].[Orders.csv_0AB936AA4F5944138917E00DF07ACBA4]"}},
        {"display_name": "Sales", "expression": {"kind": "field_aggregate", "field_id": "[Sales]"}},
    ]
    plans = {plan["measure"]: plan for plan in plan_measures(
        metric_view={"measures": [{"name": "Orders.csv", "expr": "COUNT(1)"}, {"name": "Sales", "expr": "SUM(sales)"}]},
        source_measures=sources, output_columns=OUTPUTS, binding=binding, reference_for=lambda source: ("COUNT(*)", "ROW_COUNT"),
    )}
    assert plans["Orders.csv"].get("table_row_count") is True
    assert "table_row_count" not in plans["Sales"]


def test_spark_decimals_and_dates_are_stored_as_json(tmp_path):
    import datetime
    import json
    from decimal import Decimal

    from datasource_semantic_migration.artifacts import write_json_artifact

    plans = [{"measure": "Sales", "comparable": True, "family": "SUM"}]
    results = compare_results(
        plans,
        [{"g": datetime.date(2024, 1, 1), "m0": Decimal("2297200.8603")}],
        [{"g": datetime.date(2024, 1, 1), "m0": Decimal("2297200.8603")}],
        grouped_by="Order Date",
    )
    assert results["Sales"]["values"] == [{"group": "2024-01-01", "candidate": 2297200.8603, "reference": 2297200.8603}]

    path = write_json_artifact({"total": Decimal("12420"), "when": datetime.date(2024, 1, 1), "results": results}, tmp_path / "x.json")
    assert json.loads(path.read_text())["total"] == 12420


def test_dates_and_text_are_compared_by_equality_not_treated_as_empty():
    plans = [
        {"measure": "Maximum Date", "comparable": True, "family": "MAX"},
        {"measure": "Trend", "comparable": True, "family": "CALCULATION"},
        {"measure": "Label", "comparable": True, "family": "CALCULATION"},
    ]
    candidate = [{"g": "credit", "m0": date(2024, 12, 31), "m1": "Increase", "m2": "$0.0"}]
    reference = [{"g": "credit", "m0": date(2024, 12, 31), "m1": "Increase", "m2": "$0"}]
    results = compare_results(plans, candidate, reference, grouped_by="Card")
    assert results["Maximum Date"]["status"] == "EXACT"
    assert results["Trend"]["status"] == "EXACT"
    # The same number written differently in a text ('$0.0' and '$0') is the same value.
    assert results["Label"]["status"] == "EXACT" and results["Label"]["differences"] == []


@pytest.mark.parametrize(("candidate", "reference", "same"), [
    ("accounting for 23% of late orders.", "accounting for 23.0% of late orders.", True),
    ("Margin 0.3274", "Margin 0.327443", True),  # Shown with fewer decimals.
    ("23.04%", "23%", True),
    ("$1", "$2", False),
    ("23%", "23.6%", False),  # 23.6 shown with no decimals is 24.
    ("23% of late orders", "23% of all orders", False),
    ("Increase", "Decrease", False),
    ("1 and 2", "1", False),
])
def test_text_with_the_same_numbers_written_differently_matches(candidate, reference, same):
    from datasource_semantic_migration.parity import same_numbers_in_text

    assert same_numbers_in_text(candidate, reference) is same


UNION_SOURCE = """SELECT * FROM (
  SELECT datetime_req, card_brand AS Card_Brand, 'pos_transactions' AS source_table
  FROM main.cards.pos_transactions WHERE card_brand IS NOT NULL
  UNION ALL
  SELECT datetime_req, card_brand AS Card_Brand, 'web_transactions' AS source_table
  FROM `main`.`cards`.`web_transactions`
)"""
CARD_MAPPING = {
    "table_mappings": [
        {"source": {"datasource": "POS transactions"}, "target": {"table": "main.cards.pos_transactions"}},
        {"source": {"datasource": "Web transactions"}, "target": {"table": "main.cards.web_transactions"}},
    ]
}
CARD_MEMBERS = [
    {"datasource_name": "POS transactions", "table": "c.stage.extract_pos", "columns": ["datetime_req", "card_brand"]},
    {"datasource_name": "Web transactions", "table": "c.stage.extract_web", "columns": ["Datetime Req", "card_brand"]},
]


def test_union_branches_tables_and_constants_are_read_from_the_source():
    branches = union_branches(UNION_SOURCE)
    assert [branch_table(branch) for branch in branches] == ["main.cards.pos_transactions", "main.cards.web_transactions"]
    assert [branch_literals(branch) for branch in branches] == [
        {"source_table": "'pos_transactions'"}, {"source_table": "'web_transactions'"}
    ]
    assert union_branches("SELECT a FROM t WHERE b IN (SELECT 1 UNION ALL SELECT 2)") == []


def test_each_member_gets_its_branch_constant_and_its_own_rows():
    labels = member_labels(UNION_SOURCE, CARD_MEMBERS, CARD_MAPPING, ["source_table"])
    assert labels == {"source_table": "CASE `_member` WHEN 0 THEN 'pos_transactions' WHEN 1 THEN 'web_transactions' END"}
    # Without a mapping to tell the branches apart, nothing is guessed.
    assert member_labels(UNION_SOURCE, CARD_MEMBERS, {}, ["source_table"]) == {}

    relation = member_relation_sql(CARD_MEMBERS, ["datetime_req", "card_brand"])
    assert relation == (
        "(SELECT `datetime_req` AS `datetime_req`, `card_brand` AS `card_brand`, 0 AS `_member` FROM `c`.`stage`.`extract_pos`"
        " UNION ALL SELECT `Datetime Req` AS `datetime_req`, `card_brand` AS `card_brand`, 1 AS `_member` FROM `c`.`stage`.`extract_web`)"
        " AS extract_rows"
    )
    assert "extract_web" not in member_relation_sql(CARD_MEMBERS, ["card_brand"], include={0})


def test_a_column_the_source_computes_is_not_reported_as_a_missing_mapping():
    outputs = [("datetime_req", "date"), ("Card_Brand", "string"), ("source_table", "string")]
    view = {"source": UNION_SOURCE, "measures": [{"name": "POS rows", "expr": "COUNT(1) FILTER (WHERE source_table = 'pos_transactions')"}]}
    binding = bind_columns(outputs, ["datetime_req", "card_brand"], metric_view=view)
    assert binding["unbound"] == ["source_table"] and binding["computed"] == ["source_table"]
    plans = plan_measures(
        metric_view=view, source_measures=[{"display_name": "POS rows"}], output_columns=outputs, binding=binding,
        reference_for=lambda source: ("COUNT(*)", "ROW_COUNT"),
    )
    assert "computed by the candidate's source query" in plans[0]["reason"]


def test_extracts_are_combined_only_when_the_candidate_stacks_every_member():
    assert combines_members(UNION_SOURCE, CARD_MEMBERS, CARD_MAPPING)
    join_source = "SELECT f.amount, d.region FROM main.cards.pos_transactions f JOIN main.cards.web_transactions d ON f.id = d.id"
    assert not combines_members(join_source, CARD_MEMBERS, CARD_MAPPING)
    assert not combines_members(UNION_SOURCE, CARD_MEMBERS[:1], CARD_MAPPING)
    assert not combines_members(UNION_SOURCE, CARD_MEMBERS, {})


def test_parameters_in_a_source_are_replaced_by_their_defaults_outside_quotes():
    parameters = [{"name": "metric_selection", "default": "'Patients'"}, {"name": "period", "default": "'month'"}]
    sql = "SELECT CASE WHEN metric_selection = 'Patients' THEN 1 END AS m, 'period' AS label, `period` AS p FROM t"
    assert with_parameter_defaults(sql, parameters) == (
        "SELECT CASE WHEN ('Patients') = 'Patients' THEN 1 END AS m, 'period' AS label, `period` AS p FROM t"
    )
    assert with_parameter_defaults(sql, []) == sql


def test_joined_columns_are_read_from_the_extract_and_missing_ones_are_left_out():
    view = {
        "source": "SELECT * FROM main.hr.facts",
        "joins": [{"name": "emp", "source": "main.hr.employees", "on": "source.employee_id = emp.employee_id"}],
        "dimensions": [{"name": "Age", "expr": "emp.age"}, {"name": "Badge", "expr": "emp.badge_color"}],
        "measures": [
            {"name": "Average age", "expr": "AVG(emp.age)"},
            {"name": "Badges", "expr": "COUNT(DISTINCT emp.badge_color)"},
            {"name": "Badges per age", "expr": "MEASURE(`Badges`) / MEASURE(`Average age`)"},
            {"name": "Label", "expr": "MAX('emp.age')"},
        ],
    }
    shadow, joined, missing = rewrite_join_references(view, ["Age", "employee_id"])
    assert "joins" not in shadow and joined == {"emp__age": "Age"}
    assert [item["expr"] for item in shadow["dimensions"]] == ["`emp__age`"]
    assert [item["name"] for item in shadow["measures"]] == ["Average age", "Label"]
    assert shadow["measures"][0]["expr"] == "AVG(`emp__age`)" and shadow["measures"][1]["expr"] == "MAX('emp.age')"
    assert missing["Badge"] == ["emp.badge_color"] and "Badges per age" in missing
    assert shadow_source_sql("x", [("a", "int")], {"bound": {"a": "a"}, "joined": joined}) == "SELECT `a` AS `a`, `Age` AS `emp__age` FROM x"


def test_one_datasource_with_differently_labelled_tables_gets_no_guessed_label():
    source = """SELECT 'employee' AS record_type, id FROM main.hr.employees
    UNION ALL SELECT 'store' AS record_type, id FROM main.hr.stores"""
    mapping = {"table_mappings": [
        {"source": {"datasource": "HR Data"}, "target": {"table": "main.hr.employees"}},
        {"source": {"datasource": "HR Data"}, "target": {"table": "main.hr.stores"}},
    ]}
    members = [{"datasource_name": "HR Data", "table": "c.s.extract_hr", "columns": ["id"]}]
    assert member_labels(source, members, mapping, ["record_type"]) == {}


def test_a_label_that_differs_between_union_branches_is_not_rebuilt_from_the_first_branch():
    source = """SELECT 'employee' AS record_type, id FROM main.hr.employees
    UNION ALL SELECT 'store' AS record_type, id FROM main.hr.stores"""
    binding = bind_columns([("record_type", "string"), ("id", "int")], ["id"], metric_view={"source": source})
    assert binding["derived"] == {} and binding["unbound"] == ["record_type"] and binding["computed"] == ["record_type"]


def test_renamed_measures_pair_with_their_own_datasource_and_nothing_is_guessed():
    definitions = [
        {"display_name": "Profit Cy ", "_datasource_name": "Orders", "_workbook": "Super Stores Regional Dashboard"},
        {"display_name": "Profit Cy", "_datasource_name": "Orders", "_workbook": "SuperStore Financial Insights"},
        {"display_name": "# Customers", "_datasource_name": "DATA", "_workbook": "SuperStore SuperInteractivity"},
    ]
    view = {"measures": [{"name": "Profit Cy"}, {"name": "Profit Cy (Financial Insights)"}, {"name": "Count of Customers"},
                         {"name": "Sales (East)"}]}
    paired = renamed_measures(view, definitions)
    # The suffix names exactly one workbook; the plain name keeps the first definition; no similar-name guessing.
    assert paired == {"Profit Cy (Financial Insights)": definitions[1]}

    reported = [{"source_name": "# Customers", "datasource": "DATA", "metric_view_name": "Count of Customers"}]
    assert renamed_measures(view, definitions, reported)["Count of Customers"] is definitions[2]


def test_tables_of_one_datasource_are_matched_by_object_id_or_name():
    assert relation_name("monthly!performance_E83B09850BF14656A82B111EC71D63F1") == "monthly_performance"
    assert same_relation("Extract.monthly_performance_E83B09850BF14656A82B111EC71D63F1", "monthly!performance_E83B09850BF14656A82B111EC71D63F1")
    assert not same_relation("stores_0715F296AACF472E961028CC40E49324", "monthly!performance_E83B09850BF14656A82B111EC71D63F1")
    assert same_relation("stores_0715F296AACF472E961028CC40E49324", "stores")
    # A table name may contain dots: only the extract schema is dropped.
    assert relation_name("mock_daily_utilization.csv_0AB936AA4F5944138917E00DF07ACBA4") == "mock_daily_utilization.csv"
    assert relation_name("Extract.Hospital ER.csv_F885EF537B5D4EB3B3344811E832E5F8") == "hospital er.csv"
    assert same_relation("Extract.Hospital ER.csv_F885EF537B5D4EB3B3344811E832E5F8", "Hospital ER.csv_F885EF537B5D4EB3B3344811E832E5F8")
    assert not same_relation("Hospital ER.csv_F885EF537B5D4EB3B3344811E832E5F8", "mock_daily_utilization.csv_0AB936AA4F5944138917E00DF07ACBA4")

    source = """SELECT 'employee' AS record_type, id FROM main.hr.employees
    UNION ALL SELECT 'store' AS record_type, id FROM main.hr.stores"""
    mapping = {"table_mappings": [
        {"source": {"datasource": "HR Data", "table": "employees"}, "target": {"table": "main.hr.employees"}},
        {"source": {"datasource": "HR Data", "table": "stores"}, "target": {"table": "main.hr.stores"}},
    ]}
    members = [
        {"datasource_name": "HR Data", "relation": "stores_0715F296AACF472E961028CC40E49324", "columns": ["id"]},
        {"datasource_name": "HR Data", "relation": "employees_8578571B3C434851877B4084511F93B1", "columns": ["id"]},
    ]
    assert branch_members(source, members, mapping) == [1, 0]
    assert combines_members(source, members, mapping)
    assert member_labels(source, members, mapping, ["record_type"]) == {
        "record_type": "CASE `_member` WHEN 0 THEN 'store' WHEN 1 THEN 'employee' END"
    }


def test_a_computed_column_built_from_other_source_columns_is_rebuilt_from_them():
    source = (
        "SELECT s.business_valid_from AS order_date, s.net_amount_cents / 100.0 AS sales, "
        "(s.net_amount_cents - s.cost_amount_cents) / 100.0 AS profit, "
        "SUM(s.net_amount_cents / 100.0) OVER (PARTITION BY YEAR(s.business_valid_from)) AS sales_year_total, "
        "SUM((s.net_amount_cents - s.cost_amount_cents) / 100.0) OVER (PARTITION BY YEAR(s.business_valid_from)) AS profit_year_total, "
        "SUM(s.discount_cents) OVER () AS discount_total FROM main.sales.lines s"
    )
    derived = derived_columns(source, {"order_date": "Order Date", "sales": "Sales", "profit": "Profit"})
    assert derived["sales_year_total"] == "SUM(`Sales`) OVER (PARTITION BY YEAR(`Order Date`))"
    assert derived["profit_year_total"] == "SUM(`Profit`) OVER (PARTITION BY YEAR(`Order Date`))"
    # A column no bound column explains stays unbound.
    assert "discount_total" not in derived


def test_date_and_year_parameters_shift_together_and_pair_one_to_one():
    assert shift_parameter_value("#2021-10-01#", 3) == "#2024-10-01#"
    assert shift_parameter_value("DATE'2020-02-29'", 1) == "DATE'2021-02-28'"
    assert shift_parameter_value("2024", -1) == "2023"
    assert shift_parameter_value("'Prior Period'", 1) is None and shift_parameter_value("10", 1) is None

    tableau = [
        {"name": "Minimum Date", "default_value": "#2021-10-01#"},
        {"name": "Year P", "default_value": "2024"},
        {"name": "Region", "default_value": '"East"'},
        {"name": "Start", "default_value": "#2020-01-01#"},
    ]
    metric_view = [
        {"name": "min_date", "default": "'2021-10-01'"},
        {"name": "year_p", "default": "2024"},
        {"name": "region", "default": "'East'"},
        {"name": "start_a", "default": "DATE'2020-01-01'"},
        {"name": "start_b", "default": "DATE'2020-01-01'"},
    ]
    # Same name, or one equal default; strings never shift; two equal defaults are ambiguous.
    assert pair_parameters(tableau, metric_view) == {"Minimum Date": "min_date", "Year P": "year_p"}


def test_engine_rounding_is_exact_and_larger_rounding_is_named():
    plans = [
        {"measure": "Sales", "comparable": True, "family": "SUM"},
        {"measure": "Margin diff", "comparable": True, "family": "CALCULATION"},
        {"measure": "Profit", "comparable": True, "family": "SUM"},
    ]
    candidate = [{"m0": 2297200.8603000003, "m1": 0.00331, "m2": 100.0}]
    reference = [{"m0": 2297200.8603, "m1": 0.003310262810748643, "m2": 101.0}]
    results = compare_results(plans, candidate, reference, grouped_by=None)
    assert results["Sales"]["status"] == "EXACT"
    assert results["Margin diff"]["status"] == "WITHIN_TOLERANCE"
    assert 7e-5 < results["Margin diff"]["largest_rounding"] < 8e-5
    assert results["Profit"]["status"] == "MISMATCH"
    outcome = next(item for item in measure_outcomes(plans, [results]) if item["measure"] == "Margin diff")
    assert outcome["status"] == "PASS_WITH_TOLERANCE" and "rounding difference of up to 7.9e-05" in outcome["reason"]


HOSPITAL_MAPPING = {"table_mappings": [
    {"source": {"datasource": "Hospital ER", "table": "Hospital ER.csv"}, "target": {"table": "main.er.er_visits"}},
    {"source": {"datasource": "Hospital ER", "table": "mock_daily_utilization.csv"}, "target": {"table": "main.er.daily_utilization"}},
    {"source": {"datasource": "Hospital ER", "table": "Sheet1"}, "target": {"table": "main.er.point_scaffold"}},
]}
HOSPITAL_MEMBERS = [
    {"datasource_id": "h", "datasource_name": "Hospital ER", "table": "c.s.extract_k_0",
     "relation": "Hospital ER.csv_F885EF537B5D4EB3B3344811E832E5F8", "columns": ["date", "patient_id"]},
    {"datasource_id": "h", "datasource_name": "Hospital ER", "table": "c.s.extract_k_1",
     "relation": "mock_daily_utilization.csv_0AB936AA4F5944138917E00DF07ACBA4", "columns": ["date", "doctors_on_shift"]},
    {"datasource_id": "h", "datasource_name": "Hospital ER", "table": "c.s.extract_k_2",
     "relation": "Sheet1_ACB86A65939E4DB29F265966F96D98E0", "columns": ["Point ID"]},
]
HOSPITAL_VIEW = {
    "source": "SELECT e.* FROM main.er.er_visits e",
    "joins": [{"name": "daily_utilization", "source": "main.er.daily_utilization",
               "on": "CAST(source.date AS DATE) = daily_utilization.date"}],
    "dimensions": [{"name": "Patient", "expr": "patient_id"}],
    "measures": [
        {"name": "Doctors", "expr": "SUM(daily_utilization.doctors_on_shift)"},
        {"name": "Per doctor", "expr": "SUM(daily_utilization.patients_per_doctor)"},
        {"name": "Ratio", "expr": "MEASURE(`Per doctor`) / MEASURE(`Doctors`)"},
        {"name": "Visits", "expr": "COUNT(1)"},
    ],
}


def test_a_relationships_extract_is_joined_as_the_metric_view_joins_its_tables():
    from datasource_semantic_migration.parity import joined_members

    found = joined_members(HOSPITAL_VIEW, HOSPITAL_MEMBERS, HOSPITAL_MAPPING)
    assert found == {"main": 0, "joins": {"daily_utilization": {"member": 1, "table": "main.er.daily_utilization"}}}
    # A pre-joined extract (one table), or a join to a table no extract table holds, keeps the old way.
    assert joined_members(HOSPITAL_VIEW, HOSPITAL_MEMBERS[:1], HOSPITAL_MAPPING) is None
    unmapped = {**HOSPITAL_VIEW, "joins": [{**HOSPITAL_VIEW["joins"][0], "source": "main.er.staffing"}]}
    assert joined_members(unmapped, HOSPITAL_MEMBERS, HOSPITAL_MAPPING) is None


def test_a_join_view_gives_the_extract_table_the_databricks_columns_and_lists_what_it_lacks():
    from datasource_semantic_migration.parity import join_view_sql

    sql, missing = join_view_sql(
        "c.s.extract_k_1", ["date", "doctors_on_shift"],
        [("date", "date"), ("doctors_on_shift", "bigint"), ("patients_per_doctor", "double")],
    )
    assert sql == (
        "SELECT CAST(`date` AS date) AS `date`, CAST(`doctors_on_shift` AS bigint) AS `doctors_on_shift`, "
        "CAST(NULL AS double) AS `patients_per_doctor` FROM `c`.`s`.`extract_k_1`"
    )
    assert missing == ["patients_per_doctor"]


def test_the_shadow_keeps_the_joins_and_leaves_out_what_reads_a_missing_column():
    from datasource_semantic_migration.parity import shadow_with_joins

    view, missing = shadow_with_joins(HOSPITAL_VIEW, {"daily_utilization": "`c`.`s`.`shadow_j`"}, {"daily_utilization": ["patients_per_doctor"]})
    assert view["joins"][0]["source"] == "`c`.`s`.`shadow_j`" and view["joins"][0]["on"] == HOSPITAL_VIEW["joins"][0]["on"]
    assert [measure["name"] for measure in view["measures"]] == ["Doctors", "Visits"]
    assert missing == {"Per doctor": ["daily_utilization.patients_per_doctor"], "Ratio": ["a measure that uses a missing joined column"]}
    assert HOSPITAL_VIEW["joins"][0]["source"] == "main.er.daily_utilization"  # The candidate itself is unchanged.



def test_a_shadow_keeps_only_joins_that_read_an_extract_view():
    from datasource_semantic_migration.parity import (
        shadow_metric_view,
        shadow_with_joins,
    )

    view, _ = shadow_with_joins(HOSPITAL_VIEW, {"daily_utilization": "`c`.`s`.`shadow_j`"}, {"daily_utilization": []})
    kept = shadow_metric_view(view, "SELECT * FROM c.s.extract_k_0", ["`c`.`s`.`shadow_j`"])
    assert [join["source"] for join in kept["joins"]] == ["`c`.`s`.`shadow_j`"]
    # A join that still reads a Databricks table never reaches the shadow view.
    assert "joins" not in shadow_metric_view(HOSPITAL_VIEW, "SELECT * FROM c.s.extract_k_0", ["`c`.`s`.`shadow_j`"])


def test_a_column_of_a_joined_subquery_is_computed_not_a_missing_column():
    from datasource_semantic_migration.parity import computed_outputs

    source = (
        "SELECT e.*, h.mv AS max_volume_by_hour, e.date AS visit_date FROM main.er.er_visits e "
        "CROSS JOIN (SELECT MAX(cnt) AS mv FROM (SELECT COUNT(*) AS cnt FROM main.er.er_visits GROUP BY HOUR(date)) k) h"
    )
    assert computed_outputs(source) == {"max_volume_by_hour"}


def test_tables_are_replaced_by_name_outside_quoted_text():
    from datasource_semantic_migration.parity import replace_tables

    sql = "SELECT * FROM main.er.er_visits e CROSS JOIN (SELECT 1 FROM `main`.`er`.`ER_VISITS`) h WHERE x = 'main.er.er_visits'"
    assert replace_tables(sql, {"main.er.er_visits": "`c`.`s`.`v`"}) == (
        "SELECT * FROM `c`.`s`.`v` e CROSS JOIN (SELECT 1 FROM `c`.`s`.`v`) h WHERE x = 'main.er.er_visits'"
    )


def test_a_saved_number_check_is_read_with_todays_rule_for_numbers_written_differently():
    from datasource_semantic_migration.metric_repair import number_coverage
    from datasource_semantic_migration.parity import with_number_formats

    written = {"group": "total", "candidate": "carrier delays, 23% of late orders.", "reference": "carrier delays, 23.0% of late orders."}
    parity = {"summary": {"status": "MISMATCH", "FAILED_VALUE": 2}, "outcomes": [
        {"measure": "Driver Text", "status": "FAILED_VALUE", "reference_sql": "x", "checks": [
            {"status": "MISMATCH", "grouped_by": None, "differences": [written], "difference_count": 1, "values": [written]},
            {"status": "EXACT", "grouped_by": "Region", "differences": [], "difference_count": 0, "values": []},
        ]},
        # A real difference stays one.
        {"measure": "Sales", "status": "FAILED_VALUE", "checks": [
            {"status": "MISMATCH", "differences": [{"group": "total", "candidate": 1, "reference": 2}], "difference_count": 1}]},
        # More differences than recorded: cannot be told, so left as it is.
        {"measure": "Label", "status": "FAILED_VALUE", "checks": [
            {"status": "MISMATCH", "differences": [{"group": "a", "candidate": "1.0", "reference": "1"}], "difference_count": 9}]},
    ]}
    rechecked = with_number_formats(parity)
    driver, sales, label = rechecked["outcomes"]
    assert driver["status"] == "PASS_EXACT" and driver["reference_sql"] == "x"
    assert (sales["status"], label["status"]) == ("FAILED_VALUE", "FAILED_VALUE")
    assert rechecked["summary"]["FAILED_VALUE"] == 2 and rechecked["summary"]["PASS_EXACT"] == 1
    coverage = number_coverage(rechecked)
    assert (coverage["number_matched_count"], coverage["number_rounding_count"], coverage["number_mismatch_count"]) == (1, 0, 2)
    assert with_number_formats({"outcomes": []}) == {"outcomes": []} and with_number_formats(None) is None


def test_a_measure_the_latest_number_check_matches_is_no_longer_a_value_failure():
    from datasource_semantic_migration.metric_repair import with_number_check

    card = {"source_name": "Driver Text", "target_name": "Driver Text", "status": "FAILED_VALUE",
            "failure_codes": ["VALUE_MISMATCH"], "repair_route": "HUMAN_DECISION", "queryability": "PASS"}
    still_wrong = {"source_name": "Sales", "target_name": "Sales", "status": "FAILED_VALUE",
                   "failure_codes": ["VALUE_MISMATCH"], "queryability": "PASS"}
    evaluation = {"scorecards": [card, still_wrong], "blocking_findings": [card, still_wrong], "relationship_blockers": []}
    parity = {"outcomes": [
        {"measure": "Driver Text", "status": "PASS_EXACT", "checks": []},
        {"measure": "Sales", "status": "FAILED_VALUE", "checks": []},
    ]}
    current = with_number_check(evaluation, parity)
    assert [item["status"] for item in current["scorecards"]] == ["PASS_EXACT", "FAILED_VALUE"]
    assert current["scorecards"][0]["failure_codes"] == [] and current["scorecards"][0]["repair_route"] == "NONE"
    assert [item["source_name"] for item in current["blocking_findings"]] == ["Sales"]
    assert current["coverage"]["number_matched_count"] == 1
    # Nothing to change: the same evaluation back.
    assert with_number_check(evaluation, {"outcomes": []}) is evaluation
