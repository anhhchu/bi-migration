from datasource_semantic_migration.column_reads import column_reads


def ir(name, tables, fields=(), calculations=()):
    """A parsed datasource: tables with their columns, fields (name, column, table), and calculation names."""
    return {
        "datasource_name": name,
        "relations": [
            {"relation_type": "join", "name": None, "children": ["r:2", "r:3"]},
            *(
                {"relation_type": "table", "name": table, "columns": [{"name": column} for column in columns]}
                for table, columns in tables.items()
            ),
        ],
        "fields": [{"name": field, "remote_name": column, "relation_name": table} for field, column, table in fields],
        "calculations": [{"name": calculation} for calculation in calculations],
    }


def profile(**tables):
    return {"targets": [{"table": f"main.s.{table}", "columns": {column: "string" for column in columns}} for table, columns in tables.items()]}


def reads_of(rows):
    return {
        (row["table"], row["column"]): (
            [f"{read['table'].split('.')[-1]}.{read['column']}" for read in row["reads"]],
            row["expression"],
        )
        for row in rows
    }


def test_reads_columns_through_aliases_derived_tables_and_computed_columns():
    metric_view = {
        "source": (
            "SELECT s.sales_line_id AS row_id, c.city_name AS city, s.net_amount_cents / 100.0 AS sales, "
            "CASE WHEN r.returned_flag THEN 'Yes' END AS returned "
            "FROM main.s.order_lines s "
            "LEFT JOIN (SELECT * FROM main.s.customers WHERE system_recorded_to = TIMESTAMP'9999-12-31') c "
            "ON s.customer_id = c.customer_id "
            "LEFT JOIN main.s.returns AS r ON s.order_id = r.order_id"
        ),
        "dimensions": [{"name": "Row ID", "expr": "row_id"}, {"name": "City", "expr": "city"}],
        "measures": [{"name": "Sales", "expr": "SUM(sales)"}],
    }
    datasource = ir("Superstore", {"Orders": ["Row ID", "City", "Sales", "Segment"], "Returns": ["Returned"]})
    rows = reads_of(column_reads(metric_view, [datasource]))
    assert rows[("Orders", "Row ID")] == (["order_lines.sales_line_id"], None)
    assert rows[("Orders", "City")] == (["customers.city_name"], None)
    assert rows[("Orders", "Sales")] == (["order_lines.net_amount_cents"], "s.net_amount_cents / 100.0")
    assert rows[("Returns", "Returned")] == (["returns.returned_flag"], "CASE WHEN r.returned_flag THEN 'Yes' END")
    assert ("Orders", "Segment") not in rows  # The Metric View does not use it: nothing is guessed.


def test_reads_each_union_branch_and_expands_star_from_the_target_profile():
    metric_view = {
        "source": (
            "SELECT * FROM (SELECT card_brand AS Card_Brand, amount, 'pos' AS source_table FROM main.s.pos "
            "UNION ALL SELECT card_brand AS Card_Brand, amount, 'web' AS source_table FROM main.s.web)"
        ),
        "dimensions": [{"name": "Card_Brand", "expr": "Card_Brand"}],
    }
    datasource = ir("Cards", {"pos.csv": ["Card_Brand", "amount"]})
    rows = reads_of(column_reads(metric_view, [datasource], profile(pos=["card_brand", "amount"], web=["card_brand", "amount"])))
    assert rows[("pos.csv", "Card_Brand")] == (["pos.card_brand", "web.card_brand"], None)
    assert rows[("pos.csv", "amount")] == (["pos.amount", "web.amount"], None)

    star = {"source": "SELECT e.*, h.mv AS peak FROM main.s.visits e CROSS JOIN (SELECT MAX(cnt) AS mv FROM x) h"}
    rows = reads_of(column_reads(star, [ir("ER", {"ER.csv": ["date", "wait"]})], profile(visits=["date", "wait"])))
    assert rows[("ER.csv", "date")] == (["visits.date"], None)


def test_finds_renamed_columns_by_their_field_and_keeps_case_sensitive_names_apart():
    metric_view = {
        "source": "main.s.visits",
        "joins": [{"name": "util", "source": "main.s.daily", "on": "source.date = util.date"}],
        "dimensions": [
            {"name": "date", "expr": "source.date"},
            {"name": "date (daily.csv)", "expr": "util.date"},
        ],
        "measures": [
            {"name": "Patients", "expr": "COUNT(source.patient_id)"},
            {
                "name": "doctors_on_shift",
                "expr": "AGGREGATE(COLLECT_SET(NAMED_STRUCT('d', util.date, 'v', util.doctors_on_shift)), 0D, (a, x) -> a + x.v)",
            },
        ],
    }
    datasource = ir(
        "ER",
        {"visits.csv": ["date", "patient_id"], "daily.csv": ["date", "patients", "doctors_on_shift"]},
        fields=[("date", "date", "visits.csv"), ("date (daily.csv)", "date", "daily.csv_0AB936AA4F5944138917E00DF07ACBA4")],
        calculations=["Patients"],
    )
    rows = reads_of(column_reads(metric_view, [datasource], profile(visits=["date", "patient_id"], daily=["date", "patients", "doctors_on_shift"])))
    assert rows[("visits.csv", "date")] == (["visits.date"], None)
    assert rows[("daily.csv", "date")] == (["daily.date"], None)
    # A measure on one column, with the date it counts once per: the column named like the BI column.
    assert rows[("daily.csv", "doctors_on_shift")] == (["daily.doctors_on_shift"], None)
    # The calculation Patients (a count of visits) is not the column patients.
    assert ("daily.csv", "patients") not in rows


def test_a_field_built_on_one_column_reads_it_and_a_table_source_needs_no_profile():
    metric_view = {
        "source": "main.s.finance",
        "dimensions": [
            {"name": "Business Unit", "expr": "source.business_unit"},
            {"name": "Referral", "expr": "CASE WHEN source.referral = 'None' THEN 'No Referrals' ELSE source.referral END"},
        ],
    }
    rows = reads_of(column_reads(metric_view, [ir("Finance", {"Finance.csv": ["Business Unit", "Referral", "Year"]})]))
    assert rows[("Finance.csv", "Business Unit")] == (["finance.business_unit"], None)
    assert rows[("Finance.csv", "Referral")] == (["finance.referral"], None)
    assert column_reads(None, [ir("Finance", {"Finance.csv": ["Year"]})]) == []
