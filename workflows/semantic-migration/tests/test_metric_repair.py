import pytest

from datasource_semantic_migration.metric_repair import (
    apply_metric_patch,
    build_deterministic_patch,
    create_metric_view_sql,
    evaluate_candidate,
    evaluate_progress,
    import_exclusions,
    next_attempt_decision,
    pair_measures,
    query_measures,
    query_results_record,
    target_lineage,
)


def measure(name, *, status="READY", dependencies=None):
    return {
        "measure_id": f"measure-{name}",
        "display_name": name,
        "status": status,
        "aggregation": "SOURCE_DEFAULT" if status == "NEEDS_AGGREGATION_COMPILATION" else "SUM",
        "dependencies": dependencies or [],
    }


def test_evaluation_confirms_aggregate_and_blocks_unmapped_external_metric():
    source = {
        "measures": [
            measure("Sales"),
            measure("Days to Ship", status="NEEDS_AGGREGATION_COMPILATION"),
            measure("Sales above Target?", dependencies=[{"kind": "external_field"}]),
        ]
    }
    target = {
        "source": "SELECT * FROM main.gold.orders",
        "measures": [
            {"name": "Sales", "expr": "SUM(sales)"},
            {"name": "Days to Ship", "expr": "SUM(days_to_ship)"},
        ],
    }

    evaluation = evaluate_candidate(
        source_metric_irs=[source],
        metric_view=target,
        target_profile={"relationships": []},
        query_results={"sales": {"status": "PASS"}, "days to ship": {"status": "PASS"}},
    )

    assert evaluation["readiness"] == "BLOCKED_EVIDENCE"
    assert evaluation["coverage"]["translation_coverage"] == 2 / 3
    assert evaluation["needs_genie"] is False
    assert next(item for item in evaluation["scorecards"] if item["source_name"] == "Days to Ship")[
        "status"
    ] == "PASS_SEMANTIC_ONLY"


def test_missing_supported_measure_routes_once_to_genie_patch():
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Gross Margin")]}],
        metric_view={"source": "SELECT * FROM main.gold.orders", "measures": []},
        target_profile={"relationships": []},
    )

    assert evaluation["readiness"] == "NEEDS_REPAIR"
    assert evaluation["needs_genie"] is True
    assert evaluation["scorecards"][0]["repair_route"] == "GENIE_PATCH"


def test_queryability_does_not_count_not_run_as_pass():
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Sales")]}],
        metric_view={"source": "SELECT * FROM main.gold.orders", "measures": [{"name": "Sales", "expr": "SUM(sales)"}]},
        target_profile={"relationships": []},
        query_results={},
    )

    assert evaluation["coverage"]["measure_queryability"] == 0.0
    assert evaluation["coverage"]["query_not_run_count"] == 1
    assert evaluation["gates"]["measure_queryability"] is False


def test_progress_requires_coverage_or_blocker_improvement():
    before = {
        "readiness": "NEEDS_REPAIR",
        "coverage": {
            "translated_metric_count": 6,
            "governed_metric_count": 6,
            "evidenced_metric_count": 5,
            "query_pass_count": 6,
        },
        "blocking_findings": [{"metric_id": "a"}],
        "relationship_blockers": [],
    }
    unchanged = evaluate_progress(before, before)
    improved = evaluate_progress(
        before,
        {
            **before,
            "coverage": {**before["coverage"], "evidenced_metric_count": 6},
            "blocking_findings": [],
        },
    )

    assert unchanged["measurable_improvement"] is False
    assert improved["measurable_improvement"] is True


def test_deterministic_patch_wraps_only_bare_row_expression():
    target = {"measures": [{"name": "Days to Ship", "expr": "days_to_ship"}]}
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Days to Ship", status="NEEDS_AGGREGATION_COMPILATION")]}],
        metric_view=target,
        target_profile={"relationships": []},
    )

    patch = build_deterministic_patch(evaluation, target)
    updated = apply_metric_patch(target, patch)

    assert patch["operations"] == [
        {
            "op": "set_measure_expression",
            "measure": "Days to Ship",
            "before": "days_to_ship",
            "after": "SUM(days_to_ship)",
            "failure_codes": ["AGGREGATION_MISMATCH"],
        }
    ]
    assert updated["measures"][0]["expr"] == "SUM(days_to_ship)"


def test_lineage_reads_the_sql_so_a_struct_field_or_a_cte_is_never_a_table():
    from datasource_semantic_migration.metric_repair import lineage_columns

    document = {
        "source": (
            "WITH priced AS (SELECT u.usage_date, ROUND(SUM(u.usage_quantity * p.pricing.default), 2) AS usage_usd "
            "FROM system.billing.usage u JOIN system.billing.list_prices p ON p.sku_name = u.sku_name GROUP BY 1) "
            "SELECT * FROM priced"
        ),
        "joins": [{"name": "calendar", "source": "main.ref.calendar"}],
    }

    # p.pricing.default is the struct field default of list_prices' column pricing; priced is a CTE.
    assert target_lineage(document) == ["main.ref.calendar", "system.billing.list_prices", "system.billing.usage"]
    assert lineage_columns(document)["system.billing.list_prices"] == ["pricing", "sku_name"]


def test_lineage_and_create_sql_are_catalog_safe():
    document = {
        "version": 1.1,
        "source": "SELECT * FROM `main`.`gold`.`orders` JOIN main.gold.customers USING (customer_id)",
        "measures": [{"name": "Sales", "expr": "SUM(sales)"}],
    }

    assert target_lineage(document) == ["main.gold.customers", "main.gold.orders"]
    sql = create_metric_view_sql("main.metrics.sales", document)
    assert sql.startswith("CREATE OR REPLACE VIEW `main`.`metrics`.`sales` WITH METRICS LANGUAGE YAML AS $$")


def test_measures_composed_from_other_measures_count_as_aggregated():
    # Regression: Card Payment Transactions run flagged these correct translations as AGGREGATION_MISMATCH.
    names = ["% MOM Value Color", "Select Current Measure", "Approved Count"]
    target = {
        "measures": [
            {"name": "% MOM Value", "expr": "SUM(value)"},
            {
                "name": "% MOM Value Color",
                "expr": "CASE WHEN MEASURE(`% MOM Value`) > 0 THEN 'Increase' ELSE 'Decline' END",
            },
            {
                "name": "Select Current Measure",
                "expr": "CASE WHEN select_measure = 'Value' THEN MEASURE(`Current Value`) ELSE MEASURE(`Current Volume`) END",
            },
            {"name": "Approved Count", "expr": "COUNT_IF(status = 'APPROVED')"},
        ]
    }
    evaluation = evaluate_candidate(
        source_metric_irs=[
            {"measures": [measure(name, status="NEEDS_AGGREGATION_COMPILATION") for name in names]}
        ],
        metric_view=target,
        target_profile={"relationships": []},
        query_results={name.casefold(): {"status": "PASS"} for name in names},
    )

    statuses = {item["source_name"]: item["status"] for item in evaluation["scorecards"]}
    assert all(statuses[name] == "PASS_SEMANTIC_ONLY" for name in names), statuses


PROFILE = {"relationships": []}
ORDERS = "SELECT * FROM main.gold.orders"


def test_measure_left_out_by_import_goes_to_genie_code_before_a_person():
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Sales"), measure("Rank")]}],
        metric_view={"source": ORDERS, "measures": [{"name": "Sales", "expr": "SUM(sales)"}]},
        target_profile=PROFILE,
        query_results={"sales": {"status": "PASS"}},
        excluded_measures=["rank"],
    )

    rank = next(item for item in evaluation["scorecards"] if item["source_name"] == "Rank")
    assert rank["status"] == "EXCLUDED_BY_IMPORT"
    assert rank["repair_route"] == "HUMAN_DECISION"
    # Genie Code tries to build it in the one automatic attempt; a person sees what it could not do.
    assert evaluation["needs_genie"] is True
    assert "left it out" in evaluation["genie_decision"]["genie_items"][0]["why"]
    assert evaluation["blocking_findings"] == []
    # A measure left out on purpose counts against neither evidence nor translation coverage: the release gate's
    # Translation stage lists it for a person, and the translated count (1 of 2) still shows it.
    assert evaluation["coverage"]["evidence_coverage"] == 1.0
    assert evaluation["coverage"]["governed_disposition_coverage"] == 1.0
    assert evaluation["coverage"]["translation_coverage"] == 1.0
    assert (evaluation["coverage"]["translated_metric_count"], evaluation["coverage"]["source_business_metric_count"]) == (1, 2)
    assert evaluation["excluded_measures"] == ["rank"]


def test_a_mapping_problem_holds_back_only_the_measure_it_is_about():
    evaluation = evaluate_candidate(
        source_metric_irs=[
            {"measures": [measure("Gross Margin"), measure("Target", dependencies=[{"kind": "external_field"}])]}
        ],
        metric_view={"source": ORDERS, "measures": []},
        target_profile=PROFILE,
    )

    assert evaluation["readiness"] == "BLOCKED_EVIDENCE"
    # Target waits for the mapping; Gross Margin, missing from the Metric View, still goes to Genie Code.
    assert evaluation["needs_genie"] is True
    assert [entry["measure"] for entry in evaluation["genie_decision"]["genie_items"]] == ["Gross Margin"]
    assert [entry["measure"] for entry in evaluation["genie_decision"]["waiting_for_people"]] == ["Target"]


def test_missing_aggregate_on_a_non_column_expression_goes_to_genie():
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Late Orders", status="NEEDS_AGGREGATION_COMPILATION")]}],
        metric_view={"source": ORDERS, "measures": [{"name": "Late Orders", "expr": "CASE WHEN late THEN 1 END"}]},
        target_profile=PROFILE,
        query_results={"late orders": {"status": "PASS"}},
    )

    assert evaluation["scorecards"][0]["repair_route"] == "GENIE_PATCH"
    assert evaluation["needs_genie"] is True
    assert build_deterministic_patch(evaluation, {"measures": []})["operations"] == []


def test_deterministic_patch_never_wraps_unquoted_names_with_spaces():
    evaluation = {
        "scorecards": [
            {"failure_codes": ["AGGREGATION_MISMATCH"], "repair_route": "DETERMINISTIC_METRIC_PATCH", "target": {"name": "Margin", "expr": "profit margin"}},
            {"failure_codes": ["AGGREGATION_MISMATCH"], "repair_route": "DETERMINISTIC_METRIC_PATCH", "target": {"name": "Cost", "expr": "`unit cost`"}},
        ]
    }

    operations = build_deterministic_patch(evaluation, {"measures": []})["operations"]

    assert [item["after"] for item in operations] == ["SUM(`unit cost`)"]


def _finding(metric_id, route):
    return {"metric_id": metric_id, "repair_route": route}


def test_retry_stops_when_genie_already_saw_every_remaining_failure():
    before = {
        "failure_signature": "a",
        "blocking_findings": [_finding("A", "DETERMINISTIC_METRIC_PATCH"), _finding("B", "GENIE_PATCH")],
    }
    after = {"failure_signature": "b", "blocking_findings": [_finding("B", "GENIE_PATCH")]}

    decision = next_attempt_decision(before, after, genie_ran=True)

    assert decision["retry"] is False
    assert "Genie already saw" in decision["reason"]
    assert next_attempt_decision(before, after, genie_ran=False)["retry"] is True


def test_retry_stops_when_the_same_failures_remain():
    findings = [_finding("B", "GENIE_PATCH")]
    decision = next_attempt_decision(
        {"failure_signature": "same", "blocking_findings": findings},
        {"failure_signature": "same", "blocking_findings": findings},
        genie_ran=False,
    )

    assert decision["retry"] is False


def test_import_exclusions_reads_every_field_name(tmp_path):
    path = tmp_path / "importbi-result.json"
    path.write_text(
        '{"items_not_translated": [{"name": "Rank, Index", "reason": "Table calculation"}, {"name": "Flag", "reason": "UI"}]}',
        encoding="utf-8",
    )

    assert import_exclusions(path) == ["Rank", "Index", "Flag"]
    assert import_exclusions(tmp_path / "missing.json") == []


def field_measure(name, aggregation):
    return {
        "measure_id": f"measure-{name}",
        "display_name": name,
        "status": "READY",
        "aggregation": aggregation,
        "expression": {"kind": "field_aggregate", "field_id": name},
        "dependencies": [],
    }


def formula_measure(name, formula, functions):
    return {
        "measure_id": f"measure-{name}",
        "display_name": name,
        "status": "READY",
        "aggregation": "FORMULA",
        "expression": {"kind": "source_calculation", "formula": formula, "classification": {"aggregate_functions": functions}},
        "dependencies": [],
    }


def _evaluate(source_measures, target_measures, **extra):
    return evaluate_candidate(
        source_metric_irs=[{"measures": source_measures}],
        metric_view={"source": ORDERS, "measures": target_measures},
        target_profile=PROFILE,
        query_results={item["name"].casefold(): {"status": "PASS"} for item in target_measures},
        **extra,
    )


@pytest.mark.parametrize(
    ("aggregation", "target_expression", "suggested"),
    [
        ("AVG", "SUM(price)", "AVG(price)"),
        ("COUNT_DISTINCT", "COUNT(customer_id)", "COUNT(DISTINCT customer_id)"),
        ("MAX", "SUM(order_date)", "MAX(order_date)"),
    ],
)
def test_base_field_with_a_different_aggregate_is_rewritten_deterministically(aggregation, target_expression, suggested):
    evaluation = _evaluate([field_measure("Metric", aggregation)], [{"name": "Metric", "expr": target_expression}])

    scorecard = evaluation["scorecards"][0]
    assert scorecard["failure_codes"] == ["AGGREGATION_MISMATCH"]
    assert scorecard["repair_route"] == "DETERMINISTIC_METRIC_PATCH"
    patch = build_deterministic_patch(evaluation, {"measures": []})
    assert [item["after"] for item in patch["operations"]] == [suggested]


@pytest.mark.parametrize(
    ("aggregation", "target_expression"),
    [
        ("SUM", "SUM(sales)"),
        ("SUM", "COUNT_IF(returned)"),
        ("COUNT", "SUM(CASE WHEN id IS NOT NULL THEN 1 END)"),
        ("COUNT_DISTINCT", "COUNT(DISTINCT customer_id)"),
        ("AVG", "MEASURE(`Total`) / MEASURE(`Orders`)"),
    ],
)
def test_matching_or_composed_aggregates_pass(aggregation, target_expression):
    evaluation = _evaluate([field_measure("Metric", aggregation)], [{"name": "Metric", "expr": target_expression}])

    assert evaluation["scorecards"][0]["status"] == "PASS_SEMANTIC_ONLY"


def test_calculations_and_unreadable_totals_are_not_aggregation_checked():
    # Real translations from earlier runs: LOD values taken with MAX, and join-safe totals via AGGREGATE().
    evaluation = _evaluate(
        [
            formula_measure("Fixed Profit", "SUM([Profit Year Total])", ["SUM"]),
            field_measure("Doctors", "SUM"),
        ],
        [
            {"name": "Fixed Profit", "expr": "MAX(profit_year_total) FILTER (WHERE YEAR(order_date) = year_parameter)"},
            {"name": "Doctors", "expr": "AGGREGATE(TRANSFORM(COLLECT_SET(v), x -> x), 0, (acc, x) -> acc + x)"},
        ],
    )

    assert {item["status"] for item in evaluation["scorecards"]} == {"PASS_SEMANTIC_ONLY"}


@pytest.mark.parametrize("target_expression", ["COUNT(1)", "COUNT(*)", "COUNT(DISTINCT asset.asset_id)", "COUNT_IF(channel = 'POS')"])
def test_row_count_fields_accept_any_row_count(target_expression):
    evaluation = _evaluate([field_measure("Orders", "ROW_COUNT")], [{"name": "Orders", "expr": target_expression}])

    assert evaluation["scorecards"][0]["status"] == "PASS_SEMANTIC_ONLY"


def test_translated_measure_without_query_evidence_is_not_a_pass():
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Sales")]}],
        metric_view={"source": ORDERS, "measures": [{"name": "Sales", "expr": "SUM(sales)"}]},
        target_profile=PROFILE,
    )

    scorecard = evaluation["scorecards"][0]
    assert scorecard["status"] == "FAILED_VALUE"
    assert scorecard["failure_codes"] == ["QUERY_NOT_RUN"]
    assert evaluation["needs_genie"] is False
    assert next_attempt_decision(evaluation, {**evaluation, "failure_signature": "x"}, genie_ran=False)["retry"] is False


def test_join_to_an_unapproved_table_blocks_the_candidate():
    metric_view = {
        "source": ORDERS,
        "joins": [
            {"name": "customer", "source": "main.gold.customers", "on": "source.customer_id = customer.id",
             "joins": [{"name": "pii", "source": "main.gold.customers_pii", "on": "customer.id = pii.id"}]},
        ],
        "measures": [{"name": "Sales", "expr": "SUM(sales)"}],
    }

    assert target_lineage(metric_view) == ["main.gold.customers", "main.gold.customers_pii", "main.gold.orders"]
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Sales")]}],
        metric_view=metric_view,
        target_profile=PROFILE,
        query_results={"sales": {"status": "PASS"}},
        allowed_tables=["main.gold.orders", "MAIN.gold.customers"],
    )

    assert evaluation["readiness"] == "BLOCKED_EVIDENCE"
    assert [item["name"] for item in evaluation["relationship_blockers"]] == ["Reads main.gold.customers_pii"]


def test_same_named_measures_with_different_definitions_need_a_person():
    sales_sum = field_measure("Sales", "SUM")
    sales_avg = {**field_measure("Sales", "AVG"), "measure_id": "measure-Sales-2"}
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [sales_sum]}, {"measures": [sales_avg]}, {"measures": [dict(sales_sum)]}],
        metric_view={"source": ORDERS, "measures": [{"name": "Sales", "expr": "SUM(sales)"}]},
        target_profile=PROFILE,
        query_results={"sales": {"status": "PASS"}},
    )

    statuses = sorted((item["metric_id"], item["status"]) for item in evaluation["scorecards"])
    assert statuses == [("measure-Sales", "PASS_SEMANTIC_ONLY"), ("measure-Sales-2", "FAILED_SEMANTICS")]
    conflict = next(item for item in evaluation["scorecards"] if item["metric_id"] == "measure-Sales-2")
    assert conflict["failure_codes"] == ["DUPLICATE_MEASURE_NAME"]
    assert conflict["repair_route"] == "HUMAN_DECISION"
    assert evaluation["needs_genie"] is False


def test_query_results_match_names_with_repeated_spaces():
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("%  MOM Value Color")]}],
        metric_view={"source": ORDERS, "measures": [{"name": "%  MOM Value Color", "expr": "MEASURE(`% MOM Value`)"}]},
        target_profile=PROFILE,
        query_results={"%  mom value color": {"status": "PASS"}},
    )

    assert evaluation["scorecards"][0]["status"] == "PASS_SEMANTIC_ONLY"



@pytest.mark.parametrize(
    "target_expression",
    [
        "try_sum(amount)",
        "try_avg(price)",
        "ANY_VALUE(total)",
        "MAX_BY(price, order_date)",
        "APPROX_COUNT_DISTINCT(id)",
        "SUM(amount) OVER (PARTITION BY region)",
        "CASE WHEN flag THEN amount END",
        "try_sum(amount) + COUNT(id)",
    ],
)
def test_unrecognized_aggregates_are_skipped_not_flagged(target_expression):
    evaluation = _evaluate([field_measure("Metric", "SUM")], [{"name": "Metric", "expr": target_expression}])

    assert evaluation["scorecards"][0]["status"] == "PASS_SEMANTIC_ONLY"


def test_sum_distinct_is_not_a_sum():
    evaluation = _evaluate([field_measure("Amount", "SUM")], [{"name": "Amount", "expr": "SUM(DISTINCT amount)"}])

    scorecard = evaluation["scorecards"][0]
    assert scorecard["failure_codes"] == ["AGGREGATION_MISMATCH"]
    assert build_deterministic_patch(evaluation, {"measures": []})["operations"][0]["after"] == "SUM(amount)"


def test_genie_decision_explains_each_measure_sent_to_genie():
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Gross Margin"), measure("Sales"), field_measure("Price", "AVG")]}],
        metric_view={
            "source": ORDERS,
            "measures": [{"name": "Sales", "expr": "SUM(sales)"}, {"name": "Price", "expr": "SUM(price)"}],
        },
        target_profile=PROFILE,
        query_results={"sales": {"status": "FAIL", "error": "UNRESOLVED_COLUMN sales\nmore"}, "price": {"status": "PASS"}},
    )

    decision = evaluation["genie_decision"]
    assert decision["use_genie"] is True and evaluation["needs_genie"] is True
    assert decision["summary"] == "Genie Code asked about 2 measure(s): Gross Margin, Sales."
    reasons = {entry["measure"]: entry["why"] for entry in decision["genie_items"]}
    assert "no measure" in reasons["Gross Margin"]
    assert "UNRESOLVED_COLUMN sales" in reasons["Sales"] and "more" not in reasons["Sales"]
    assert decision["deterministic_items"][0]["why"] == "Rewritten by the code: `SUM(price)` → `AVG(price)`."


def test_genie_decision_says_why_genie_is_not_used():
    blocked = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Gross Margin"), measure("Target", dependencies=[{"kind": "external_field"}])]}],
        metric_view={"source": ORDERS, "measures": []},
        target_profile=PROFILE,
    )["genie_decision"]
    assert blocked["use_genie"] is True
    assert "Target (unmapped datasource) wait for the table mapping" in blocked["summary"]

    clean = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Sales")]}],
        metric_view={"source": ORDERS, "measures": [{"name": "Sales", "expr": "SUM(sales)"}]},
        target_profile=PROFILE,
        query_results={"sales": {"status": "PASS"}},
    )["genie_decision"]
    assert clean["summary"] == "Genie Code not needed: no measure has an issue a Metric View change could settle."


def test_any_sql_aggregate_satisfies_a_per_row_formula():
    evaluation = evaluate_candidate(
        source_metric_irs=[{"measures": [measure("Hour Label", status="NEEDS_AGGREGATION_COMPILATION")]}],
        metric_view={"source": ORDERS, "measures": [{"name": "Hour Label", "expr": "ST_UNION_AGG(ST_POINT(8.5, -0.5 - `Hour`, 4326))"}]},
        target_profile=PROFILE,
        query_results={"hour label": {"status": "PASS"}},
    )

    assert evaluation["scorecards"][0]["status"] == "PASS_SEMANTIC_ONLY"
    assert evaluation["needs_genie"] is False


def _number_check(measure_name, status, *, trusted=True, suggested=None, candidate="SUM(price)"):
    check = {"grouped_by": None, "status": "MISMATCH" if status == "FAILED_VALUE" else "EXACT",
             "values": [{"group": "total", "candidate": 10, "reference": 12}],
             "differences": [{"group": "total", "candidate": 10, "reference": 12}] if status == "FAILED_VALUE" else []}
    outcome = {"measure": measure_name, "status": status, "checks": [check], "trusted_reference": trusted,
               "candidate_expression": candidate, "reference_sql": "AVG(`price`)"}
    if suggested:
        outcome["suggested_expression"] = suggested
    return {"outcomes": [outcome], "summary": {}}


def _evaluate_with(number_check, source_measure, expression):
    return evaluate_candidate(
        source_metric_irs=[{"measures": [source_measure]}],
        metric_view={"source": ORDERS, "measures": [{"name": source_measure["display_name"], "expr": expression}]},
        target_profile=PROFILE,
        query_results={source_measure["display_name"].casefold(): {"status": "PASS"}},
        parity=number_check,
    )


def test_matching_numbers_override_a_heuristic_aggregation_flag():
    evaluation = _evaluate_with(_number_check("Price", "PASS_EXACT"), field_measure("Price", "AVG"), "SUM(price)")

    scorecard = evaluation["scorecards"][0]
    assert scorecard["status"] == "PASS_EXACT" and scorecard["evidence_level"] == "EXACT"
    assert scorecard["failure_codes"] == [] and evaluation["needs_genie"] is False


def test_a_rewrite_verified_by_numbers_is_applied_by_the_code():
    evaluation = _evaluate_with(
        _number_check("Price", "FAILED_VALUE", suggested="AVG(price)"), field_measure("Price", "SUM"), "SUM(price)"
    )

    scorecard = evaluation["scorecards"][0]
    assert scorecard["failure_codes"] == ["VALUE_MISMATCH"]
    assert scorecard["repair_route"] == "DETERMINISTIC_METRIC_PATCH"
    patch = build_deterministic_patch(evaluation, {"measures": []})
    assert [item["after"] for item in patch["operations"]] == ["AVG(price)"]


def test_every_number_mismatch_goes_to_genie_code_with_what_to_check():
    trusted = _evaluate_with(_number_check("Price", "FAILED_VALUE", trusted=True), field_measure("Price", "SUM"), "SUM(price)")
    untrusted = _evaluate_with(_number_check("Price", "FAILED_VALUE", trusted=False), field_measure("Price", "SUM"), "SUM(price)")

    assert trusted["scorecards"][0]["repair_route"] == "GENIE_PATCH" and trusted["needs_genie"] is True
    assert "Metric View 10 vs extract 12 in total" in trusted["genie_decision"]["genie_items"][0]["why"]
    # A complex reference may itself be wrong: Genie Code checks the Tableau formula and says which side is right.
    assert untrusted["scorecards"][0]["repair_route"] == "HUMAN_DECISION" and untrusted["needs_genie"] is True
    assert "say in your note which side is right" in untrusted["genie_decision"]["genie_items"][0]["why"]
    assert untrusted["readiness"] != "READY"


def test_rewrite_alternatives_swap_a_single_aggregate_and_take_sums_of_repeated_values_once():
    from datasource_semantic_migration.number_check import rewrite_alternatives

    assert rewrite_alternatives("SUM(source.price)") == [
        "AVG(source.price)", "MIN(source.price)", "MAX(source.price)", "COUNT(source.price)", "COUNT(DISTINCT source.price)",
    ]
    assert "SUM(CASE WHEN a THEN b END)" in rewrite_alternatives("AVG(CASE WHEN a THEN b END)")
    # Any expression that sums also tries every SUM as MAX: a value the source repeats on every row (Bar Length).
    assert rewrite_alternatives("try_divide(MEASURE(`Volume`), SUM(CASE WHEN x IS NULL THEN NULL ELSE GREATEST(x, y) END)) * 10") == [
        "try_divide(MEASURE(`Volume`), MAX(CASE WHEN x IS NULL THEN NULL ELSE GREATEST(x, y) END)) * 10",
    ]
    assert rewrite_alternatives("SUM(a) / SUM(b)") == ["MAX(a) / MAX(b)"]
    assert rewrite_alternatives("try_sum(a) / 2") == [] and rewrite_alternatives("AVG(a) / COUNT(b)") == []


def _recording_sql(failing=()):
    executed = []

    def run_sql(sql):
        executed.append(sql)
        if any(name in sql for name in failing):
            raise RuntimeError("UNRESOLVED_COLUMN")

    return executed, run_sql


def test_measure_queries_record_pass_and_failure_per_measure():
    view = {"measures": [{"name": "Sales", "expr": "SUM(sales)"}, {"name": "Profit `Ratio`", "expr": "x"}]}
    executed, run_sql = _recording_sql(failing=("Profit",))

    results, reused = query_measures(run_sql, "main.bi.finance", view)

    assert not reused
    assert executed[0] == "SELECT MEASURE(`Sales`) FROM `main`.`bi`.`finance`"
    assert executed[1] == "SELECT MEASURE(`Profit ``Ratio```) FROM `main`.`bi`.`finance`"
    assert results["sales"]["status"] == "PASS"
    assert results["profit `ratio`"]["status"] == "FAIL"
    assert "UNRESOLVED_COLUMN" in results["profit `ratio`"]["error"]


def test_measure_queries_are_reused_only_for_the_same_definition_and_view():
    view = {"measures": [{"name": "Sales", "expr": "SUM(sales)"}]}
    stored = query_results_record("main.bi.finance", view, {"sales": {"status": "PASS", "sql": "stored"}})
    executed, run_sql = _recording_sql()

    results, reused = query_measures(run_sql, "main.bi.finance", view, reuse=stored)
    assert reused and results == stored["results"] and executed == []

    changed = {"measures": [{"name": "Sales", "expr": "SUM(net_sales)"}]}
    _, reused_changed = query_measures(run_sql, "main.bi.finance", changed, reuse=stored)
    _, reused_other_view = query_measures(run_sql, "main.bi.other", view, reuse=stored)
    assert not reused_changed and not reused_other_view
    assert len(executed) == 2


def test_measures_pair_by_exact_name_first_then_ignoring_case():
    assert pair_measures(["patients", "Patients", "Discount Cy "], ["Patients", "Discount CY"]) == {
        "Patients": "Patients", "Discount Cy": "Discount CY",
    }
    # Two sources that differ only in case and no exact target: neither is guessed.
    assert pair_measures(["patients", "PATIENTS"], ["Patients"]) == {}


def test_a_column_sum_named_like_a_count_is_not_scored_against_the_count():
    source = {"measures": [
        {"measure_id": "m1", "display_name": "patients", "status": "READY", "aggregation": "SUM", "dependencies": []},
        {"measure_id": "m2", "display_name": "Patients", "status": "READY", "aggregation": "COUNT", "dependencies": []},
    ]}
    view = {"measures": [{"name": "Patients", "expr": "COUNT(source.patient_id)"}]}
    evaluation = evaluate_candidate(
        source_metric_irs=[source], metric_view=view, target_profile={"relationships": []},
        query_results={"Patients": {"status": "PASS"}}, excluded_measures=["patients"],
    )
    cards = {card["source_name"]: card for card in evaluation["scorecards"]}
    assert cards["Patients"]["target_name"] == "Patients" and "AGGREGATION_MISMATCH" not in cards["Patients"]["failure_codes"]
    assert cards["patients"]["status"] == "EXCLUDED_BY_IMPORT"
    assert not [card for card in evaluation["scorecards"] if "DUPLICATE_MEASURE_NAME" in card["failure_codes"]]


def test_a_measure_renamed_for_its_datasource_is_scored_against_its_twin_not_sent_to_genie():
    def measure(name):
        return {"measure_id": name, "display_name": name, "status": "READY", "aggregation": "SUM", "dependencies": []}
    interactivity = {"datasource_name": "DATA", "source_path": "/Volumes/c/s/v/SuperStore SuperInteractivity.twbx",
                     "measures": [measure("Discount CY")]}
    financial = {"datasource_name": "Orders", "source_path": "/Volumes/c/s/v/SuperStore Financial Insights.twbx",
                 "measures": [measure("Discount Cy"), measure("Profit Py "), measure("Sales PY")]}
    view = {"measures": [
        {"name": "Discount CY", "expr": "SUM(source.discount)"},
        {"name": "Discount Cy (Financial Insights)", "expr": "SUM(source.discount)"},
        {"name": "Profit Last Year", "expr": "SUM(source.profit)"},
    ]}
    evaluation = evaluate_candidate(
        source_metric_irs=[interactivity, financial], metric_view=view, target_profile={"relationships": []},
        query_results={name: {"status": "PASS"} for name in ["Discount CY", "Discount Cy (Financial Insights)", "Profit Last Year"]},
        renames=[{"source_name": "Profit Py", "datasource": "Orders", "metric_view_name": "Profit Last Year"}],
    )
    cards = {card["source_name"]: card for card in evaluation["scorecards"]}
    assert cards["Discount CY"]["target_name"] == "Discount CY"
    # The suffix names the workbook; the import's reported rename pairs a name that has no suffix.
    assert cards["Discount Cy"]["target_name"] == "Discount Cy (Financial Insights)"
    assert cards["Profit Py "]["target_name"] == "Profit Last Year"
    assert cards["Discount Cy"]["status"] == cards["Profit Py "]["status"] == "PASS_SEMANTIC_ONLY"
    # A measure with no twin is still missing.
    assert cards["Sales PY"]["repair_route"] == "GENIE_PATCH"


def test_a_measure_built_on_a_table_calculation_is_not_sent_to_genie():
    def calc(name, deps=(), semantic="ROW_LEVEL", functions=(), status="NEEDS_AGGREGATION_COMPILATION"):
        return {"measure_id": name, "display_name": name, "status": status, "aggregation": "SOURCE_DEFAULT",
                "expression": {"kind": "source_calculation", "classification": {"semantic_type": semantic, "table_calculation_functions": list(functions)}},
                "dependencies": [{"kind": "calculation", "target_name": dep} for dep in deps]}
    source = {"measures": [
        calc("Customer Name Index", semantic="TABLE_CALCULATION", functions=["INDEX"], status="UNSUPPORTED"),
        calc("Page Customer Name Index", deps=["Customer Name Index"]),
        calc("page number", deps=["Page Customer Name Index"]),
        calc("Orders up", deps=["Order Diff"]),
        calc("Order Diff", semantic="AGGREGATE", status="READY"),
        calc("Sales", status="READY"),
    ]}
    evaluation = evaluate_candidate(
        source_metric_irs=[source], metric_view={"measures": []}, target_profile={"relationships": []},
        excluded_measures=["Order Diff"],
    )
    cards = {card["source_name"]: card for card in evaluation["scorecards"]}
    assert cards["page number"]["failure_codes"] == ["DEPENDS_ON_UNSUPPORTED"]
    assert cards["page number"]["translation"]["differences"][0] == {
        "field": "dependency", "dependency": "Customer Name Index", "reason": "a table calculation (INDEX)",
        "via": "Page Customer Name Index",
    }
    assert cards["Orders up"]["failure_codes"] == ["DEPENDS_ON_UNSUPPORTED"]
    assert "left out by the import" in cards["Orders up"]["translation"]["differences"][0]["reason"]
    # A measure that is simply missing still goes to Genie.
    assert cards["Sales"]["repair_route"] == "GENIE_PATCH"
    assert all(card["repair_route"] != "GENIE_PATCH" for name, card in cards.items() if name != "Sales")



def test_repair_applies_a_verified_rewrite_by_itself_only_for_a_simple_reference():
    from datasource_semantic_migration.metric_repair import _apply_number_check

    outcome = {"status": "FAILED_VALUE", "suggested_expression": "MAX(x)", "checks": []}
    assert _apply_number_check({**outcome, "trusted_reference": True}, "PASS_SEMANTIC_ONLY", [], "NONE", [], "SUM(x)")[2] == "DETERMINISTIC_METRIC_PATCH"
    status, codes, route, differences = _apply_number_check({**outcome, "trusted_reference": False}, "PASS_SEMANTIC_ONLY", [], "NONE", [], "SUM(x)")
    assert route == "HUMAN_DECISION" and differences[-1]["suggested"] == "MAX(x)"



def test_max_is_suggested_over_avg_when_both_reproduce_the_numbers():
    from datasource_semantic_migration.number_check import preferred_rewrite

    assert preferred_rewrite(["AVG(source.max_volume_by_hour)", "MAX(source.max_volume_by_hour)"]) == "MAX(source.max_volume_by_hour)"
    assert preferred_rewrite(["AVG(source.price)"]) == "AVG(source.price)"
    assert preferred_rewrite(["MIN(x)", "MAX(x)"]) == "MIN(x)"


def test_a_saved_evaluation_is_counted_with_todays_rules():
    from datasource_semantic_migration.metric_repair import current_evaluation

    # Written when measures left out on purpose still counted against translation: 1/2, below target.
    evaluation = {
        "scorecards": [
            {"source_name": "Sales", "target_name": "Sales", "status": "PASS_SEMANTIC_ONLY", "queryability": "PASS",
             "failure_codes": []},
            {"source_name": "Rank", "target_name": None, "status": "EXCLUDED_UNSUPPORTED", "queryability": "NOT_APPLICABLE",
             "failure_codes": []},
        ],
        "blocking_findings": [], "relationship_blockers": [],
        "coverage": {"translation_coverage": 0.5}, "gates": {"overall_metric_translation_coverage": False},
        "readiness": "NEEDS_REPAIR",
    }
    current = current_evaluation(evaluation, None)
    assert current["coverage"]["translation_coverage"] == 1.0
    assert all(current["gates"].values()) and current["readiness"] == "READY"
    assert current_evaluation(None, None) is None


def test_a_measure_renamed_with_the_same_expression_is_a_rename_never_a_guess():
    from datasource_semantic_migration.metric_repair import renamed_in

    before = {"measures": [
        {"name": "Usage USD", "expr": "SUM(source.usage_usd)"},
        {"name": "Total Cost", "expr": "SUM(source.usage_usd)"},
        {"name": "DBUs", "expr": "SUM(source.dbus)"},
    ]}
    after = {"measures": [
        {"name": "usage_usd", "expr": "SUM( source.usage_usd )", "display_name": "Usage USD"},
        {"name": "Total Cost", "expr": "SUM(source.usage_usd)"},
        {"name": "DBUs", "expr": "SUM(source.dbus)"},
    ]}

    assert renamed_in(before, after) == {"Usage USD": "usage_usd"}
    # Two measures gone with one expression: which became the new one is not known, so nothing pairs.
    both = {"measures": [{"name": "A", "expr": "SUM(x)"}, {"name": "B", "expr": "SUM(x)"}]}
    assert renamed_in(both, {"measures": [{"name": "C", "expr": "SUM(x)"}]}) == {}
    assert renamed_in(before, before) == {}
