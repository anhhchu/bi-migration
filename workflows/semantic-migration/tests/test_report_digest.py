from __future__ import annotations

import zipfile
from pathlib import Path

from datasource_semantic_migration.sources.tableau.report_digest import report_digest, workbook_digest

WORKBOOK = Path(__file__).resolve().parent / "fixtures" / "workbook" / "Sales Review.twb"


def _digest() -> dict:
    return workbook_digest(
        WORKBOOK.read_bytes(), workbook="Sales Review", source_path=str(WORKBOOK), datasource_names=["Orders"]
    )


def _sheet(digest: dict, name: str) -> dict:
    return next(sheet for sheet in digest["sheets"] if sheet["name"] == name)


def test_digest_lists_only_sheets_with_numbers_from_the_group_datasources():
    digest = _digest()

    assert digest["datasources"] == ["Orders"]
    assert digest["sheets_read"] == 10
    assert [sheet["name"] for sheet in digest["sheets"]] == [
        "Sales by Region",
        "Profit Ratio Trend",
        "Top Customers",
        "Total Sales",
        "Sales and Profit by Category",
        "Share of Sales",
        "Sales vs Target",
    ]
    # Region List shows no numbers; Target Gauge reads only a datasource outside the group.
    assert digest["left_out"] == {"no_numbers": 1, "other_datasources": 1, "same_as_another_sheet": 1}


def test_digest_reads_fields_with_captions_filters_and_sorts():
    sheet = _sheet(_digest(), "Sales by Region")

    assert sheet["title"] == "Sales by <Region>"
    assert sheet["measures"] == [{"field": "Sales", "datasource": "Orders", "aggregation": "SUM", "on": ["columns"]}]
    assert sheet["dimensions"] == [{"field": "Region", "datasource": "Orders", "on": ["rows", "color"]}]
    assert sheet["filters"] == [{"field": "Category", "datasource": "Orders", "keep": ["Furniture", "Technology"]}]
    assert sheet["sorts"] == [{"field": "Region", "order": "descending", "by": "SUM(Sales)"}]
    assert sheet["dashboards"] == ["Executive Overview"]


def test_digest_reads_calculation_captions_date_parts_ranges_and_left_out_values():
    sheet = _sheet(_digest(), "Profit Ratio Trend")

    # The calculation aggregates itself (SUM([Profit])/SUM([Sales])), so no aggregation is added.
    assert sheet["measures"] == [{"field": "Profit Ratio", "datasource": "Orders", "on": ["rows"]}]
    assert sheet["dimensions"] == [{"field": "Order Date", "datasource": "Orders", "date_part": "TRUNC_MONTH", "on": ["columns"]}]
    assert sheet["caption"] == "Monthly profit ratio, East and West only."
    assert sheet["filters"] == [
        {"field": "Order Date", "datasource": "Orders", "from": "2023-01-01", "to": "2023-12-31"},
        {"field": "Region", "datasource": "Orders", "leave_out": ["Central", None]},
    ]


def test_digest_reads_top_n_filters_date_part_filters_and_parameters():
    sheet = _sheet(_digest(), "Top Customers")

    assert sheet["dimensions"] == [{"field": "Customer", "datasource": "Orders", "on": ["rows"]}]
    assert sheet["filters"] == [
        {"field": "Customer", "datasource": "Orders", "top": 10, "by": "SUM([Sales])"},
        {"field": "Order Date", "datasource": "Orders", "date_part": "YEAR", "keep": [2023]},
    ]
    assert sheet["parameters"] == [{"name": "Top N", "value": 10}]


def test_digest_reads_measure_names_and_table_calculations():
    digest = _digest()

    assert [(item["field"], item["on"]) for item in _sheet(digest, "Sales and Profit by Category")["measures"]] == [
        ("Sales", ["measure values"]),
        ("Profit", ["measure values"]),
    ]
    assert _sheet(digest, "Share of Sales")["measures"] == [{
        "field": "Sales", "datasource": "Orders", "aggregation": "SUM", "table_calculation": "percent of total",
        "on": ["angle"],
    }]


def test_digest_merges_identical_sheets_and_names_the_dashboards_they_are_on():
    digest = _digest()

    assert _sheet(digest, "Total Sales")["same_as"] == ["Total Sales (2)"]
    assert digest["dashboards"] == [{
        "name": "Executive Overview",
        "sheets": ["Sales by Region", "Profit Ratio Trend", "Total Sales"],
        "text": ["Executive overview Sales and profit at a glance."],
    }]


def test_digest_lists_fields_from_datasources_outside_the_group():
    sheet = _sheet(_digest(), "Sales vs Target")

    assert [item["field"] for item in sheet["measures"]] == ["Sales"]
    assert sheet["fields_from_other_datasources"] == ["SUM(Target) (Targets)"]


def test_report_digest_reads_packaged_workbooks_and_skips_standalone_datasources(tmp_path):
    package = tmp_path / "Sales Review.twbx"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("Sales Review.twb", WORKBOOK.read_bytes())
        archive.writestr("Data/orders.csv", "Sales\n1\n")
    manifest = {
        "group_id": "group-1",
        "candidate_metric_view_fqn": "main.sales.sales_review",
        "datasources": [
            {"source_path": str(package), "document_path": "Sales Review.twb#Orders"},
            {"source_path": str(tmp_path / "Finance.tdsx"), "document_path": "Finance.tds"},
        ],
    }

    digest = report_digest(manifest)

    assert digest["problems"] == []
    assert [workbook["workbook"] for workbook in digest["workbooks"]] == ["Sales Review"]
    assert len(digest["sheets"]) == 7
    assert {sheet["workbook"] for sheet in digest["sheets"]} == {"Sales Review"}
    assert len({sheet["sheet_id"] for sheet in digest["sheets"]}) == 7


def test_report_digest_lists_a_workbook_it_cannot_read(tmp_path):
    broken = tmp_path / "Broken.twbx"
    broken.write_bytes(b"not a zip")

    digest = report_digest({"datasources": [{"source_path": str(broken), "document_path": "Broken.twb#Orders"}]})

    assert digest["sheets"] == []
    assert [problem["workbook"] for problem in digest["problems"]] == ["Broken"]


def test_digest_trims_captions_and_leaves_out_the_value_list_tableau_saves_under_a_top_n():
    members = "".join(
        f"<groupfilter function='member' level='[none:Customer Name:nk]' member='&quot;C{index}&quot;' />"
        for index in range(60)
    )
    document = (
        WORKBOOK.read_text(encoding="utf-8")
        .replace("caption='Customer'", "caption='Customer '")
        .replace(
            "<groupfilter function='level-members' level='[none:Customer Name:nk]' user:ui-enumeration='all' user:ui-marker='enumerate' />",
            f"<groupfilter function='union'>{members}</groupfilter>",
        )
    )

    digest = workbook_digest(document.encode("utf-8"), workbook="Sales Review", source_path="x", datasource_names=["Orders"])

    sheet = _sheet(digest, "Top Customers")
    assert sheet["dimensions"][0]["field"] == "Customer"
    assert sheet["filters"][0] == {"field": "Customer", "datasource": "Orders", "top": 10, "by": "SUM([Sales])"}
