from __future__ import annotations

from datasource_semantic_migration.custom_sql import read_query, read_setup_sql, split_statements
from datasource_semantic_migration.sources.tableau.custom_sql import (
    connection_defaults,
    dialect_for,
    read_relation_sql,
    tableau_sql,
)

SYNAPSE_SETUP = """
--EXEC dbo.LoadOrders;
DECLARE @AsOf AS DATE = (SELECT MAX(CalendarDate) FROM ref.FiscalCalendar)
IF OBJECT_ID('tempdb..#orders') IS NOT NULL BEGIN DROP TABLE #orders END
CREATE TABLE #orders WITH (DISTRIBUTION = ROUND_ROBIN, CLUSTERED COLUMNSTORE INDEX) AS
SELECT o.StoreID AS store_id, o.NetAmountUSD AS net, (o.Tax + o.Fee) AS charges, pr.Category,
       CASE WHEN pr.Category IN ('A', 'B') THEN 'Core' ELSE 'Other' END AS segment
FROM sales.OrderLine o JOIN ref.Product pr ON o.ProductID = pr.ProductID
WHERE o.OrderDate <= @AsOf
OPTION (FORCE ORDER)
SELECT store_id, SUM(net) AS store_net INTO #store FROM #orders GROUP BY store_id
"""


def test_a_script_without_semicolons_splits_into_its_statements():
    script = "DECLARE @d DATE = (SELECT MAX(x) FROM t)\nSELECT a, CASE WHEN b > 1 THEN 1 END AS c INTO #x FROM s\nSELECT 1"

    assert split_statements(script, "tsql") == [
        "DECLARE @d DATE = (SELECT MAX(x) FROM t)",
        "SELECT a, CASE WHEN b > 1 THEN 1 END AS c INTO #x FROM s",
        "SELECT 1",
    ]


def test_unions_ctes_and_create_as_stay_one_statement():
    assert len(split_statements("SELECT a FROM t UNION ALL SELECT a FROM u", "tsql")) == 1
    assert len(split_statements("WITH c AS (SELECT a FROM t) SELECT a FROM c", "tsql")) == 1
    assert len(split_statements("CREATE TABLE #x AS SELECT a FROM t", "tsql")) == 1
    assert len(split_statements("UPDATE t SET a = 1 WHERE b = 2", "tsql")) == 1
    assert len(split_statements("SELECT ';' AS a -- SELECT b\nFROM t", "tsql")) == 1


def test_initial_sql_temp_tables_are_read_from_synapse_and_select_into():
    setup = read_setup_sql(SYNAPSE_SETUP, "tsql")

    assert setup.errors == []
    assert set(setup.temp_tables) == {"#orders", "#store"}
    assert setup.variable_tables == {"ref.FiscalCalendar"}


def test_custom_sql_over_temp_tables_reads_the_real_tables():
    setup = read_setup_sql(SYNAPSE_SETUP, "tsql")

    read = read_query(
        "SELECT * FROM #orders o JOIN #store s ON o.store_id = s.store_id",
        "tsql",
        defaults={"catalog": "SalesDW", "database": None},
        setup=setup,
        setup_sql=SYNAPSE_SETUP,
    )

    assert read["readable"] is True
    assert read["error"] is None
    assert read["tables"] == ["SalesDW.sales.OrderLine", "SalesDW.ref.Product"]
    assert [item["name"] for item in read["temp_tables"]] == ["#orders", "#store"]
    assert read["temp_tables"][1]["tables"] == ["SalesDW.ref.Product", "SalesDW.sales.OrderLine"]
    assert read["variable_tables"] == ["ref.FiscalCalendar"]
    columns = {column["name"]: column for column in read["columns"]}
    assert columns["net"]["kind"] == "renamed"
    assert columns["net"]["reads"] == [{"table": "SalesDW.sales.OrderLine", "column": "NetAmountUSD"}]
    assert columns["charges"]["kind"] == "computed"
    assert {item["column"] for item in columns["charges"]["reads"]} == {"Tax", "Fee"}
    assert columns["Category"]["kind"] == "column"
    assert columns["store_net"]["kind"] == "aggregate"
    assert columns["store_net"]["reads"] == [{"table": "SalesDW.sales.OrderLine", "column": "NetAmountUSD"}]


def test_a_real_table_with_a_temp_tables_bare_name_is_not_replaced():
    setup = read_setup_sql("SELECT a INTO #orders FROM sales.OrderLine", "tsql")

    read = read_query("SELECT o.a FROM orders o JOIN #orders t ON o.a = t.a", "tsql", setup=setup)

    assert read["tables"] == ["orders", "sales.OrderLine"]


def test_several_inserts_into_one_temp_table_read_as_a_union():
    setup = read_setup_sql(
        "CREATE TABLE #t (id INT, amount INT)\n"
        "INSERT INTO #t (id, amount) SELECT StoreID, Net FROM sales.Online\n"
        "INSERT INTO #t (id, amount) SELECT StoreID, Net FROM sales.InStore",
        "tsql",
    )

    read = read_query("SELECT id, amount FROM #t", "tsql", setup=setup)

    assert sorted(read["tables"]) == ["sales.InStore", "sales.Online"]
    amount = next(column for column in read["columns"] if column["name"] == "amount")
    assert {item["table"] for item in amount["reads"]} == {"sales.InStore", "sales.Online"}


def test_a_temp_table_not_built_in_the_initial_sql_is_unreadable_but_named():
    read = read_query("SELECT * FROM #loaded_by_procedure", "tsql", setup=read_setup_sql("EXEC dbo.Load", "tsql"))

    assert read["readable"] is False
    assert read["tables"] == ["#loaded_by_procedure"]
    assert "does not build" in read["error"]
    assert any("stored procedure" in note for note in read["notes"])


def test_a_procedure_call_or_several_statements_are_not_read_as_tables():
    call = read_query("EXEC dbo.GetSales @Year = 2024", "tsql")
    several = read_query("SELECT 1; SELECT 2", "tsql")

    assert call["readable"] is False and call["tables"] == []
    assert "not a query" in call["error"]
    assert several["readable"] is False and "2 statements" in several["error"]


def test_unqualified_columns_over_several_tables_keep_the_tables():
    read = read_query("SELECT a, b FROM s.t1 JOIN s.t2 ON t1.id = t2.id", "tsql")

    assert read["readable"] is True
    assert read["tables"] == ["s.t1", "s.t2"]


def test_tableau_escaping_is_undone_and_parameter_markers_become_their_default():
    raw = "SELECT a FROM t WHERE a <<>> 'x' AND b >>= 2 AND c = <[Parameters].[Region]>\r\nAND d << 5"
    parameters = [{"parameter_id": "[Region]", "name": "Region", "default_value": '"West"'}]

    shown, parsed, markers = tableau_sql(raw, parameters)

    assert shown == "SELECT a FROM t WHERE a <> 'x' AND b >= 2 AND c = <[Parameters].[Region]>\nAND d < 5"
    assert parsed == "SELECT a FROM t WHERE a <> 'x' AND b >= 2 AND c = 'West'\nAND d < 5"
    assert markers == [{"marker": "<[Parameters].[Region]>", "parameter": "Region", "default_value": '"West"'}]


def test_output_columns_keep_the_names_the_sql_gives_them():
    read = read_query("SELECT s.Region AS region, s.StoreName AS store FROM ref.Store s", "tsql")

    assert [(column["name"], column["reads"][0]["column"]) for column in read["columns"]] == [
        ("region", "Region"),
        ("store", "StoreName"),
    ]


def test_people_see_the_sql_as_tableaus_custom_sql_dialog_shows_it():
    raw = "SELECT a FROM t WHERE a >>= 2 AND c = <[Parameters].[Start Date]>"
    parameters = [{"parameter_id": "[Start Date]", "name": "Start Date", "default_value": "#2024-01-01#"}]

    read = read_relation_sql({"name": "Orders", "custom_sql": raw}, {"class": "sqlserver"}, parameters, {})

    assert read["sql"] == "SELECT a FROM t WHERE a >= 2 AND c = <[Parameters].[Start Date]>"
    assert read["dialog_sql"] == "SELECT a FROM t WHERE a >= 2 AND c = <Parameters.Start Date>"


def test_connection_class_gives_the_dialect_and_case():
    assert dialect_for({"class": "azure_sql_dw"}) == ("tsql", "B")
    assert dialect_for({"class": "azure_sqldb"}) == ("tsql", "B")
    assert dialect_for({"class": "databricks"}) == ("databricks", "A")
    assert dialect_for({"class": "spark", "attributes": {"server": "abc.cloud.databricks.com"}}) == ("databricks", "A")
    assert dialect_for({"class": "spark", "attributes": {"server": "hive.example.com"}}) == (None, "B")
    assert connection_defaults({"attributes": {"dbname": "SalesDW"}}, "tsql") == {"catalog": "SalesDW", "database": None}
    assert connection_defaults({"attributes": {"dbname": "db", "schema": "public"}}, "postgres") == {
        "catalog": None, "database": "public",
    }


def test_a_relation_reads_with_its_connections_initial_sql_once():
    connection = {"name": "c1", "class": "sqlserver", "attributes": {"dbname": "SalesDW", "one-time-sql": SYNAPSE_SETUP}}
    cache: dict = {}

    first = read_relation_sql({"name": "Orders", "custom_sql": "SELECT * FROM #orders"}, connection, [], cache)
    second = read_relation_sql({"name": "Stores", "custom_sql": "select * from [#store]"}, connection, [], cache)

    assert len(cache) == 1
    assert first["dialect"] == "tsql" and first["case"] == "B" and first["relation"] == "Orders"
    assert first["tables"] == ["SalesDW.sales.OrderLine", "SalesDW.ref.Product"]
    assert first["initial_sql"] == SYNAPSE_SETUP
    assert second["readable"] is True
    assert first["sql_hash"] != second["sql_hash"]


def test_the_same_query_on_another_initial_sql_has_another_hash():
    one = read_query("SELECT * FROM #orders", "tsql", setup=read_setup_sql(SYNAPSE_SETUP, "tsql"), setup_sql=SYNAPSE_SETUP)
    other_setup = "SELECT a INTO #orders FROM other.Table1"
    other = read_query("SELECT * FROM #orders", "tsql", setup=read_setup_sql(other_setup, "tsql"), setup_sql=other_setup)
    plain = read_query("SELECT  a FROM t", "tsql")

    assert one["sql_hash"] != other["sql_hash"]
    assert plain["sql_hash"] == read_query("select a\nfrom T", "tsql")["sql_hash"]


def test_a_struct_field_counts_as_its_top_level_column():
    read = read_query(
        "SELECT u.usage_date AS day, ROUND(u.usage_quantity * p.pricing.default, 2) AS usage_usd, "
        "u.usage_metadata.job_id AS job FROM system.billing.usage u JOIN system.billing.list_prices p "
        "ON p.sku_name = u.sku_name WHERE p.pricing.effective_list.default > 0",
        "databricks",
    )

    assert read["error"] is None
    assert read["tables"] == ["system.billing.usage", "system.billing.list_prices"]
    columns = {column["name"]: column for column in read["columns"]}
    assert {item["column"] for item in columns["usage_usd"]["reads"]} == {"usage_quantity", "pricing"}
    assert columns["job"]["reads"] == [{"table": "system.billing.usage", "column": "usage_metadata"}]
    assert set(read["table_columns"]["system.billing.list_prices"]) == {"pricing", "sku_name"}


def test_the_row_shape_says_how_a_querys_rows_differ_from_its_tables_rows():
    daily = read_query(
        "SELECT u.usage_date AS day, u.sku_name, SUM(u.usage_quantity) AS dbus FROM system.billing.usage u "
        "JOIN system.billing.list_prices p ON p.sku_name = u.sku_name "
        "WHERE u.usage_date >= DATE'2026-11-01' GROUP BY 1, 2",
        "databricks",
    )
    through_temp = read_query(
        "SELECT * FROM #orders WHERE category <> 'Gift Card'", "tsql", setup=read_setup_sql(SYNAPSE_SETUP, "tsql"),
        setup_sql=SYNAPSE_SETUP,
    )

    # GROUP BY 1, 2 names the output columns; the join condition is not a filter.
    assert daily["shape"] == {"groups_by": ["day", "sku_name"], "filters": ["u.usage_date >= CAST('2026-11-01' AS DATE)"]}
    # A filter inside a temp table the Initial SQL builds counts too.
    assert "category <> 'Gift Card'" in through_temp["shape"]["filters"]
    assert any("OrderDate" in condition for condition in through_temp["shape"]["filters"])
    # A grouped expression that is also selected is named by its output column.
    named = read_query("SELECT w.name AS workspace, SUM(w.q) AS q FROM s.ws w GROUP BY w.name, w.region", "tsql")
    assert named["shape"]["groups_by"] == ["workspace", "w.region"]
    assert read_query("SELECT a, b FROM s.t", "tsql")["shape"] == {}
    assert read_query("SELECT SUM(a) AS a FROM s.t", "tsql")["shape"] == {"groups_by": []}
