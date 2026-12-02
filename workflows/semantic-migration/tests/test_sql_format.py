import pytest

from datasource_semantic_migration.sql_format import WIDTH, format_sql, tokens

LONG_CASE = (
    "CASE WHEN MEASURE(`Warehouse Capacity – Last 7 Days`) >= MEASURE(`Stock Unavailable – Last 7 Days`) "
    "AND MEASURE(`Warehouse Capacity – Last 7 Days`) >= MEASURE(`Carrier Delay – Last 7 Days`) THEN 'warehouse capacity' "
    "WHEN MEASURE(`Stock Unavailable – Last 7 Days`) >= MEASURE(`Carrier Delay – Last 7 Days`) THEN 'stock unavailable' "
    "ELSE 'system issues' END"
)
QUERY = (
    "SELECT s.sales_line_id AS row_id, c.city_name AS city, s.net_amount_cents / 100.0 AS sales "
    "FROM main.s.order_lines s LEFT JOIN (SELECT * FROM main.s.customers WHERE system_recorded_to = "
    "TIMESTAMP'9999-12-31 00:00:00') c ON s.customer_id = c.customer_id AND s.valid_from >= c.valid_from "
    "WHERE s.system_recorded_to = TIMESTAMP'9999-12-31 00:00:00'"
)


@pytest.mark.parametrize("sql", [
    LONG_CASE,
    QUERY,
    "SUM(sales)",
    "'It''s' || `a``b` || \"q\" -- trailing note\n|| x",
    "CASE WHEN x BETWEEN 1 AND 2 THEN 'a, b' END",
    "COUNT(DISTINCT customer_id) FILTER (WHERE YEAR(order_date) = year_parameter - 1)",
])
def test_formatting_changes_only_whitespace(sql):
    formatted = format_sql(sql)
    assert tokens(formatted) == tokens(sql)
    assert all(len(line) <= WIDTH or "'" in line or "`" in line for line in formatted.splitlines())


def test_short_sql_stays_on_one_line():
    assert format_sql("SUM(sales)") == "SUM(sales)"
    assert format_sql("  CONCAT('a', MEASURE(`b`))  ") == "CONCAT('a', MEASURE(`b`))"
    assert format_sql(None) == "" and format_sql("") == ""


def test_long_sql_breaks_at_case_branches_conditions_and_clauses():
    case = format_sql(LONG_CASE).splitlines()
    assert case[0] == "CASE" and case[-1] == "END"
    assert case[1].startswith("  WHEN MEASURE(`Warehouse Capacity")
    assert case[2].startswith("    AND MEASURE(")
    # A condition spread over lines puts THEN on its own line.
    assert case[3] == "    THEN 'warehouse capacity'"
    assert "  ELSE 'system issues'" in case

    query = format_sql(QUERY).splitlines()
    assert query[0] == "SELECT" and query[1] == "  s.sales_line_id AS row_id,"
    assert "FROM" in query and any(line.startswith("LEFT JOIN") for line in query)
    assert any(line.startswith("  ON s.customer_id = c.customer_id") for line in query)
    assert query[-2:] == ["WHERE", "  s.system_recorded_to = TIMESTAMP '9999-12-31 00:00:00'"]


def test_a_line_comment_always_ends_its_line():
    formatted = format_sql("a -- note\n+ b")
    assert formatted.splitlines()[0].endswith("-- note")
    assert tokens(formatted) == tokens("a -- note\n+ b")


def test_reports_lay_out_the_sql_they_show_but_not_the_edits_they_apply():
    from datasource_semantic_migration.reporting import _display_sql

    edit = {"op": "set_measure_expression", "measure": "Driver", "before": LONG_CASE, "after": ""}
    review = _display_sql({
        "action_groups": {"groups": [{"items": [{
            "title": "Driver", "expression": LONG_CASE, "options": [{"id": "write", "operation": dict(edit)}],
            "sql": [{"label": "Reference", "sql": QUERY}],
        }]}], "decided": []},
        "measure_breakdown": [{"key": "numbers_different", "items": [{"name": "Driver", "expression": LONG_CASE}]}],
    })
    item = review["action_groups"]["groups"][0]["items"][0]
    assert item["expression"] == format_sql(LONG_CASE) and "\n" in item["expression"]
    assert item["sql"][0]["sql"] == format_sql(QUERY)
    assert review["measure_breakdown"][0]["items"][0]["expression"] == format_sql(LONG_CASE)
    # The edit's precondition must match the Metric View's text exactly.
    assert item["options"][0]["operation"] == edit
    # Laying out laid-out SQL changes nothing.
    assert format_sql(item["expression"]) == item["expression"]
