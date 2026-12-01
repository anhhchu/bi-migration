from datasource_semantic_migration.mutations import (
    mutate_expression,
    mutate_view,
    score,
)


def test_each_planted_error_changes_the_measure_one_way():
    expression = "SUM(sales) FILTER (WHERE YEAR(order_date) = 2023 AND region = 'East 1') / 100.0"
    assert mutate_expression(expression, "aggregate", []) == (
        "AVG(sales) FILTER (WHERE YEAR(order_date) = 2023 AND region = 'East 1') / 100.0"
    )
    assert mutate_expression(expression, "constant", []) == (
        "SUM(sales) FILTER (WHERE YEAR(order_date) = 2024 AND region = 'East 1') / 100.0"
    )
    assert mutate_expression(expression, "filter", []) == "SUM(sales) / 100.0"
    assert mutate_expression(expression, "column", ["sales", "profit"]) == (
        "SUM(profit) FILTER (WHERE YEAR(order_date) = 2023 AND region = 'East 1') / 100.0"
    )
    assert mutate_expression("COUNT(DISTINCT order_id)", "aggregate", []) == "COUNT(order_id)"
    assert mutate_expression("COUNT(1)", "aggregate", []) is None
    assert mutate_expression("MEASURE(`Sales`) * 2", "column", ["Sales"]) is None


def test_a_change_counts_only_when_values_change_and_must_be_caught():
    baseline = {"outcomes": [
        {"measure": "Sales", "status": "PASS_EXACT", "checks": [{"grouped_by": None, "values": [{"group": "total", "candidate": 10}]}]},
        {"measure": "Peak", "status": "PASS_EXACT", "checks": [{"grouped_by": None, "values": [{"group": "total", "candidate": 5}]}]},
        {"measure": "Ratio", "status": "PASS_EXACT", "checks": [{"grouped_by": None, "values": [{"group": "total", "candidate": 2}]}]},
    ]}
    mutated = {"outcomes": [
        {"measure": "Sales", "status": "FAILED_VALUE", "checks": [{"grouped_by": None, "values": [{"group": "total", "candidate": 3}]}]},
        {"measure": "Peak", "status": "PASS_EXACT", "checks": [{"grouped_by": None, "values": [{"group": "total", "candidate": 5}]}]},
        {"measure": "Ratio", "status": "PASS_EXACT", "checks": [{"grouped_by": None, "values": [{"group": "total", "candidate": 7}]}]},
    ]}
    verdicts = {item["measure"]: item["verdict"] for item in score(baseline, mutated, {"Sales": "AVG(sales)", "Peak": "MIN(x)"})}
    assert verdicts == {"Sales": "CAUGHT", "Peak": "NO_EFFECT", "Ratio": "MISSED"}
    view, changed = mutate_view({"measures": [{"name": "A", "expr": "SUM(a)"}, {"name": "B", "expr": "MEASURE(`A`)"}]}, "aggregate", [])
    assert changed == {"A": "AVG(a)"} and view["measures"][0]["expr"] == "AVG(a)"


def test_a_missing_group_and_zero_are_the_same_values():
    baseline = {"outcomes": [{"measure": "Raises", "status": "PASS_EXACT",
                              "checks": [{"grouped_by": "Dept", "values": [{"group": "∅", "candidate": 3209}]}]}]}
    mutated = {"outcomes": [{"measure": "Raises", "status": "PASS_EXACT", "checks": [{"grouped_by": "Dept", "values": [
        {"group": "∅", "candidate": 3209}, {"group": "Sales", "candidate": 0}]}]}]}
    assert score(baseline, mutated, {"Raises": "SUM(x)"})[0]["verdict"] == "NO_EFFECT"
