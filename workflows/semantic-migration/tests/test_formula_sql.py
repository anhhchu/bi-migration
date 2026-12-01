import pytest

from datasource_semantic_migration.sources.tableau.formula_sql import FormulaTranslator, Untranslatable

IR = {
    "fields": [
        {"field_id": "[Amount]", "name": "Amount", "remote_name": "Amount"},
        {"field_id": "[Metric Type]", "name": "Metric Type", "remote_name": "Metric Type"},
        {"field_id": "[Order Date]", "name": "Order Date", "remote_name": "Order Date", "datatype": "date"},
        {"field_id": "[Ship Date]", "name": "Ship Date", "remote_name": "Ship Date", "datatype": "date"},
        {"field_id": "[Customer]", "name": "Customer", "remote_name": "Customer Name"},
    ],
    "calculations": [
        {"calculation_id": "[Calculation_1]", "name": "Actual", "formula": "if [Metric Type]='Actual' THEN [Amount] END"},
        {"calculation_id": "[Calculation_2]", "name": "Budget", "formula": "IF [Metric Type]=\"Budget\" THEN [Amount] END"},
        {"calculation_id": "[Calculation_3]", "name": "Gap", "formula": "SUM([Calculation_1]) - SUM([Calculation_2])"},
        {"calculation_id": "[Order Date]", "name": "Order Date", "datatype": "date", "formula": "DATEADD('year', 4, [Order Date])"},
    ],
    "parameters": [
        {"parameter_id": "[Parameter 1]", "name": "Unit", "default_value": '"Software"'},
        {"parameter_id": "[Parameter 2]", "name": "Year", "default_value": "2024"},
        {"parameter_id": "[Parameter 4]", "name": "Minimum Date", "datatype": "date", "default_value": "#2021-10-01#"},
    ],
}
COLUMNS = ["Amount", "Metric Type", "Order Date", "Ship Date", "Customer Name"]


@pytest.fixture
def translator():
    return FormulaTranslator(IR, COLUMNS)


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("[Calculation_1]", "(CASE WHEN `Metric Type` = 'Actual' THEN `Amount` END)"),
        ("ZN(SUM([Amount]))", "COALESCE(SUM(`Amount`), 0)"),
        ("COUNTD([Customer])", "COUNT(DISTINCT `Customer Name`)"),
        ("IIF([Amount] > 0, 1, 0)", "CASE WHEN `Amount` > 0 THEN 1 ELSE 0 END"),
        ("[Metric Type] == 'Actual' AND [Amount] >= 10", "`Metric Type` = 'Actual' AND `Amount` >= 10"),
        ("[Parameters].[Parameter 1] = 'x'", "'Software' = 'x'"),
        # [Order Date] is replaced by a calculation of the same name, so it means the shifted date, as in Tableau.
        ("DATEDIFF('day', [Order Date], TODAY())", "CAST(DATEDIFF(DAY, (DATEADD(YEAR, 4, `Order Date`)), CURRENT_DATE()) AS INT)"),
        # Tableau's date - date is a number of days; Databricks would return an interval.
        ("[Ship Date] - [Order Date]", "CAST(DATEDIFF(DAY, (DATEADD(YEAR, 4, `Order Date`)), `Ship Date`) AS INT)"),
        # date - number stays date arithmetic, with DATEDIFF cast to INT for it.
        (
            "[Parameters].[Parameter 4] - (DATEDIFF('day', [Ship Date], [Ship Date]) + 1)",
            "TO_DATE('2021-10-01') - (CAST(DATEDIFF(DAY, `Ship Date`, `Ship Date`) AS INT) + 1)",
        ),
        ("MAX([Amount], 0)", "GREATEST(`Amount`, 0)"),
        ("// a comment\nSUM([Amount])", "SUM(`Amount`)"),
    ],
)
def test_common_formulas_translate(translator, formula, expected):
    assert translator.translate(formula) == expected


@pytest.mark.parametrize(
    ("formula", "reason"),
    [
        ("{ INCLUDE [Customer] : SUM([Amount]) }", "INCLUDE"),
        ("RUNNING_SUM(SUM([Amount]))", "table calculation"),
        ("[Other Source].[Amount]", "another datasource"),
        ("REGEXP_MATCH([Customer], 'a')", "not supported"),
        ("[Unknown Field]", "unknown field"),
    ],
)
def test_unsupported_formulas_are_refused_with_a_reason(translator, formula, reason):
    with pytest.raises(Untranslatable, match=reason):
        translator.translate(formula)


def test_calculation_replacing_a_field_reads_the_field_inside_its_formula(translator):
    assert translator.translate("[Order Date]") == "(DATEADD(YEAR, 4, `Order Date`))"


def _measure(formula, semantic_type):
    return {"expression": {"kind": "source_calculation", "formula": formula, "classification": {"semantic_type": semantic_type}}}


def test_measure_references_total_row_level_calculations_once(translator):
    assert translator.measure_reference(_measure("[Calculation_1]", "ROW_LEVEL"))[0] == (
        "SUM((CASE WHEN `Metric Type` = 'Actual' THEN `Amount` END))"
    )
    # Aggregated only through the calculations it references: not wrapped in SUM again.
    assert translator.measure_reference(_measure("[Calculation_3]", "ROW_LEVEL"))[0].startswith("(SUM(")
    field = {"expression": {"kind": "field_aggregate", "field_id": "[Amount]"}, "aggregation": "AVG"}
    assert translator.measure_reference(field) == ("AVG(`Amount`)", "AVG", True)
    with pytest.raises(Untranslatable, match="EXCLUDE"):
        translator.measure_reference(_measure("{EXCLUDE [Customer]: SUM([Amount])}", "LOD_EXCLUDE"))


def test_formulas_name_fields_by_id_even_when_a_calculation_has_the_same_caption():
    # Real Superstore pattern: a calculation captioned "Order Date" shifts the field [Order Date].
    ir = {
        "fields": [
            {"field_id": "[Order Date]", "name": "Order Date", "datatype": "date"},
            {"field_id": "[Ship Date]", "name": "Ship Date", "datatype": "date"},
        ],
        "calculations": [
            {"calculation_id": "[Calculation_9]", "name": "Order Date", "datatype": "date", "formula": "[Order Date]+365+365+365+365"},
            {"calculation_id": "[Calculation_7]", "name": "Days to Ship", "datatype": "integer", "formula": "[Ship Date]-[Order Date]"},
            {"calculation_id": "[Calculation_5]", "name": "In Window", "formula": "[Calculation_9] >= #2021-10-01#"},
        ],
        "parameters": [],
    }
    translator = FormulaTranslator(ir, ["Order Date", "Ship Date"])

    # Days to Ship reads the field, not the shifted calculation.
    assert translator.translate("[Calculation_7]") == "(CAST(DATEDIFF(DAY, `Order Date`, `Ship Date`) AS INT))"
    # The shift is applied once.
    assert translator.translate("[Calculation_9]") == "(`Order Date` + 365 + 365 + 365 + 365)"



def test_references_with_nested_calculations_parameters_or_dates_are_not_trusted(translator):
    simple = translator.measure_reference(_measure("SUM(IF [Metric Type]='Actual' THEN [Amount] END)", "AGGREGATE"))
    nested = translator.measure_reference(_measure("[Calculation_3]", "ROW_LEVEL"))
    parameter = translator.measure_reference(_measure("SUM(IF [Parameters].[Parameter 1] = 'x' THEN [Amount] END)", "AGGREGATE"))

    assert simple[2] is True
    assert nested[2] is False and parameter[2] is False
    shifted = translator.measure_reference(_measure("SUM(IF YEAR([Ship Date]) = 2024 THEN [Amount] END)", "AGGREGATE"))
    assert shifted[2] is False


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        # Tableau returns empty for x / 0; Databricks raises DIVIDE_BY_ZERO.
        ("SUM([Amount]) / SUM([Amount])", "SUM(`Amount`) / NULLIF(SUM(`Amount`), 0)"),
        ("([Amount] - 1) / ([Amount] + 1) * 100", "(`Amount` - 1) / NULLIF((`Amount` + 1), 0) * 100"),
        # A unary minus after / is left alone rather than wrapped on its own.
        ("[Amount] / -2", "`Amount` / - 2"),
        # Text + text joins the text.
        ('"$" + STR(ROUND(SUM([Amount]), 1)) + "M"', "'$' || CAST(ROUND(SUM(`Amount`), 1) AS STRING) || 'M'"),
        ("[Metric Type] + ' total'", "`Metric Type` || ' total'"),
        ("[Amount] + 1", "`Amount` + 1"),
        # IF followed by a bracket is the IF keyword, not a function.
        ("IF ([Amount] > 0) THEN 1 ELSE 0 END", "CASE WHEN (`Amount` > 0) THEN 1 ELSE 0 END"),
    ],
)
def test_translation_keeps_tableau_meaning_of_division_text_and_if(formula, expected):
    translator = FormulaTranslator(
        {**IR, "fields": [*IR["fields"][:1], {**IR["fields"][1], "datatype": "string"}, *IR["fields"][2:]]}, COLUMNS
    )
    assert translator.translate(formula) == expected


def test_a_measure_of_only_parameters_is_not_totalled_but_a_literal_counts_rows(translator):
    constant = {"display_name": "Selected Year", "expression": {"kind": "calculation", "formula": "[Parameters].[Parameter 2]"}}
    assert translator.measure_reference(constant)[0] == "MAX(2024)"
    row_level = {"display_name": "Doubled", "expression": {"kind": "calculation", "formula": "[Amount] * 2"}}
    assert translator.measure_reference(row_level)[0] == "SUM(`Amount` * 2)"
    records = {"display_name": "Number of Records", "expression": {"kind": "calculation", "formula": "1"}}
    assert translator.measure_reference(records)[0] == "SUM(1)"


def test_datediff_week_start_is_ignored_except_for_weeks(translator):
    assert translator.translate("DATEDIFF('day', [Order Date], [Ship Date], 'Sunday')") == (
        "CAST(DATEDIFF(DAY, (DATEADD(YEAR, 4, `Order Date`)), `Ship Date`) AS INT)"
    )
    with pytest.raises(Untranslatable):
        translator.translate("DATEDIFF('week', [Order Date], [Ship Date], 'Sunday')")


def test_the_tables_a_measure_reads_are_recorded():
    ir = {
        "fields": [
            {"field_id": "[Flag]", "name": "Salary_Increase_Flag", "relation_name": "monthly!performance_E83B"},
            {"field_id": "[Age]", "name": "Age", "relation_name": "employees_8578"},
        ],
        "calculations": [],
    }
    translator = FormulaTranslator(ir, ["Salary_Increase_Flag", "Age"])
    translator.measure_reference({"expression": {"kind": "calculation", "formula": "IF [Flag] THEN 1 ELSE 0 END"}})
    assert translator.usage["relations"] == {"monthly!performance_E83B"}
    translator.measure_reference(
        {"aggregation": "ROW_COUNT", "expression": {"kind": "field_aggregate", "field_id": "[__tableau_internal_object_id__].[stores_0715]"}}
    )
    assert translator.usage["relations"] == {"stores_0715"}


def test_fixed_and_table_lods_become_window_columns_computed_in_layers(translator):
    reference, _family, trusted = translator.measure_reference(
        _measure("COUNT(IF [Order Date] = {MAX([Order Date])} THEN [Customer] END)", "ROW_LEVEL")
    )
    lods = translator.usage["lods"]
    assert len(lods) == 1 and not trusted
    (name, (window, layer)), = lods.items()
    assert window == "MAX((DATEADD(YEAR, 4, `Order Date`))) OVER ()" and layer == 1
    assert reference == f"COUNT(CASE WHEN (DATEADD(YEAR, 4, `Order Date`)) = `{name}` THEN `Customer Name` END)"

    translator.measure_reference(_measure("{MAX({FIXED [Metric Type]: COUNTD([Customer])})}", "LOD_FIXED"))
    windows = sorted(translator.usage["lods"].values(), key=lambda item: item[1])
    assert windows[0] == ("SIZE(COLLECT_SET(`Customer Name`) OVER (PARTITION BY `Metric Type`))", 1)
    assert windows[1][0].startswith("MAX(`__lod_") and windows[1][0].endswith("OVER ()") and windows[1][1] == 2


def test_a_total_of_a_table_lod_is_its_value_and_constants_are_values(translator):
    lod = translator.measure_reference(_measure("{SUM([Amount])} / {SUM([Amount]) / SUM([Amount])}", "LOD_TABLE"))[0]
    assert lod.startswith("MAX(") and "SUM(" not in lod.replace("MAX(", "")
    explicit = translator.measure_reference(_measure("SUM(1) <> SUM({FIXED: SUM([Amount])})", "ROW_LEVEL"))[0]
    assert explicit.startswith("SUM(1) <> MAX(")
    assert translator.measure_reference(_measure("10", "ROW_LEVEL"))[0] == "MAX(10)"
    assert translator.measure_reference(_measure("1", "ROW_LEVEL"))[0] == "SUM(1)"
    with pytest.raises(Untranslatable, match="FIXED LOD over its dimension"):
        translator.measure_reference(_measure("{FIXED [Customer]: SUM([Amount])}", "LOD_FIXED"))
    # A table LOD over a FIXED LOD (Max Volume by Hour) is one value too: the inner LOD's columns count once.
    nested = translator.measure_reference(_measure("{MAX({FIXED [Metric Type]: COUNTD([Customer])})}", "LOD_FIXED"))[0]
    assert nested.startswith("MAX(`__lod_") and translator.usage["lod_column_reads"] == translator.usage["columns"]


def test_weekday_counts_from_the_datasource_week_start():
    from datasource_semantic_migration.sources.tableau.formula_sql import _weekday

    assert _weekday(["'weekday'", "`date`"], "sunday") == "(MOD(DAYOFWEEK(`date`) - 1 - 0 + 7, 7) + 1)"
    assert _weekday(["'weekday'", "`date`"], "monday") == "(MOD(DAYOFWEEK(`date`) - 1 - 1 + 7, 7) + 1)"
    # A week start given in the formula wins over the datasource's.
    assert _weekday(["'weekday'", "`date`", "'saturday'"], "monday") == "(MOD(DAYOFWEEK(`date`) - 1 - 6 + 7, 7) + 1)"
