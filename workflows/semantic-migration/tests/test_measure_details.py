from datasource_semantic_migration.measure_details import (
    GATE_BUCKETS,
    bucket_refs,
    measure_breakdown,
)
from datasource_semantic_migration.reporting import build_repair_review


def card(name, status, *, target=True, query="PASS", **extra):
    return {
        "source_name": name,
        "target_name": name if target else None,
        "target": {"name": name, "expr": f"SUM({name.lower()})"} if target else {},
        "status": status,
        "queryability": query if target else "NOT_APPLICABLE",
        **extra,
    }


SCORECARDS = [
    card("Sales", "PASS_EXACT"),
    card("Profit Ratio", "PASS_EXACT"),
    card("Metric Select", "PASS_SEMANTIC_ONLY"),
    card("Above Target", "EXCLUDED_BY_IMPORT", target=False, failure_details=[{"meaning": "Left out on purpose."}]),
    card("Rank", "EXCLUDED_UNSUPPORTED", target=False, translation={"differences": [
        {"field": "dependency", "dependency": "Index", "reason": "a table calculation (INDEX)"}]}),
    card("Count of Customers", "EXCLUDED_BY_DECISION", target=False),
]
PARITY = {"outcomes": [
    {"measure": "Sales", "status": "PASS_EXACT", "checks": []},
    {"measure": "Profit Ratio", "status": "PASS_WITH_TOLERANCE", "checks": [
        {"largest_rounding": 7.9e-05, "values": [{"group": "total", "candidate": 0.00331, "reference": 0.0033103}], "differences": []}]},
    {"measure": "Metric Select", "status": "NOT_COMPARABLE", "reason": "No row of the extract gives it a value."},
]}


def test_every_measure_is_in_one_bucket_with_what_a_person_needs():
    breakdown = {bucket["key"]: bucket for bucket in measure_breakdown(
        SCORECARDS, parity=PARITY, reasons={"Above Target": "a table calculation over the worksheet"},
    )}
    assert {key: bucket["count"] for key, bucket in breakdown.items()} == {
        "numbers_match": 2, "numbers_not_compared": 1,
        "left_out": 3,
    }
    # A match within rounding is a match, listed with the others.
    assert [item["name"] for item in breakdown["numbers_match"]["items"]] == ["Profit Ratio", "Sales"]
    assert "detail" not in breakdown["numbers_match"]["items"][0]
    assert breakdown["numbers_not_compared"]["items"][0]["detail"] == "No row of the extract gives it a value."
    # One list of what is not in the Metric View, each with its own reason (the import's, not a generic one).
    assert {item["name"]: item["detail"] for item in breakdown["left_out"]["items"]} == {
        "Above Target": "a table calculation over the worksheet",
        "Count of Customers": "A person removed it from the Metric View.",
        "Rank": "Built on Index (a table calculation (INDEX)).",
    }
    assert breakdown["numbers_match"]["items"][1]["expression"] == "SUM(sales)"


def test_each_count_opens_into_the_buckets_it_counts_and_leaves_out():
    breakdown = measure_breakdown(SCORECARDS, parity=PARITY)
    refs = bucket_refs(GATE_BUCKETS["translation_coverage"], breakdown)
    assert [(ref["role"], ref["bucket"], ref["count"]) for ref in refs] == [
        ("counted", "numbers_match", 2), ("counted", "numbers_not_compared", 1),
        ("not_counted", "left_out", 3),
    ]
    parity_refs = bucket_refs(GATE_BUCKETS["number_parity"], breakdown)
    assert [(ref["role"], ref["bucket"]) for ref in parity_refs] == [
        ("counted", "numbers_match"), ("not_counted", "numbers_not_compared"),
    ]


def test_translation_counts_the_measures_a_metric_view_can_hold_also_for_an_older_summary():
    # Written before measures left out on purpose stopped counting against translation.
    summary = {"coverage_after": {
        "source_business_metric_count": 207, "translated_metric_count": 157, "excluded_metric_count": 50,
        "translation_coverage": 157 / 207,
    }, "policy": {"overall_metric_translation_coverage": 0.95}}
    review = build_repair_review(summary=summary, evaluation={"scorecards": SCORECARDS})
    translation = next(gate for gate in review["coverage_gates"] if gate["metric"] == "translation_coverage")
    assert (translation["after_formula"], translation["status"]) == ("157/157", "PASS")
    assert {ref["bucket"] for ref in translation["details"]} >= {"left_out"}
    assert review["measure_breakdown"]


def test_reports_say_which_version_wrote_them():
    from datasource_semantic_migration.reporting import REPORT_VERSION

    review = build_repair_review(summary={}, evaluation={"scorecards": []})
    assert review["report_version"] == REPORT_VERSION >= 2


def test_the_app_reads_the_report_version_the_workflow_writes():
    import re
    from pathlib import Path

    import pytest

    from datasource_semantic_migration.reporting import REPORT_VERSION

    app_version = Path(__file__).resolve().parents[3] / "app/bi-migration-review/client/src/lib/report-version.ts"
    if not app_version.is_file():
        pytest.skip("The App is not in this checkout.")
    found = re.search(r"REPORT_VERSION = (\d+);", app_version.read_text(encoding="utf-8"))
    assert found and int(found.group(1)) == REPORT_VERSION


def test_a_repair_that_stopped_is_ready_once_every_gate_passes():
    stopped = {
        "status": "UNRESOLVABLE_AUTOMATICALLY", "readiness": "NEEDS_REPAIR",
        "stop_reason": "Genie already saw every remaining failure in this attempt and could not fix it.",
        "policy": {"overall_metric_translation_coverage": 0.95},
        "coverage_after": {"source_business_metric_count": 2, "translated_metric_count": 2, "translatable_metric_count": 2,
                           "translation_coverage": 1.0, "governed_metric_count": 2, "governed_disposition_coverage": 1.0,
                           "evidenced_metric_count": 2, "evidence_candidate_count": 2, "evidence_coverage": 1.0,
                           "query_pass_count": 2, "query_candidate_count": 2, "measure_queryability": 1.0},
    }
    review = build_repair_review(summary=stopped, evaluation={"scorecards": [], "blocking_findings": []})
    assert (review["status"], review["readiness"]) == ("READY", "READY")
    assert review["headline"] == "All repair gates pass; no measure needs a fix."
    assert not any("stopped" in reason for reason in review["decision_reasons"])
    # A measure that still needs a fix keeps the run's verdict.
    blocked = build_repair_review(summary=stopped, evaluation={"scorecards": [], "blocking_findings": [
        {"source_name": "Sales", "status": "FAILED_VALUE", "failure_codes": ["VALUE_MISMATCH"], "query": {"status": "PASS"}}]})
    assert blocked["status"] == "UNRESOLVABLE_AUTOMATICALLY" and "stopped" in blocked["decision_reasons"][0]


def test_the_repair_report_counts_a_measure_a_person_removed_as_the_release_gate_does():
    from datasource_semantic_migration.reporting import current_repair_inputs

    removed = {"source_name": "Hour Label", "target_name": None, "status": "FAILED_SEMANTICS",
               "failure_codes": ["MISSING_TARGET_MEASURE"], "queryability": "NOT_APPLICABLE"}
    kept = {"source_name": "Visits", "target_name": "Visits", "status": "PASS_EXACT", "failure_codes": [], "queryability": "PASS"}
    evaluation = {"scorecards": [removed, kept], "blocking_findings": [removed], "relationship_blockers": []}
    decisions = {"decisions": [{"id": "d", "item_id": "x", "kind": "approximation", "names": ["Hour Label"], "status": "APPLIED",
                                "operation": {"op": "remove_field", "name": "Hour Label"}}]}
    summary, current = current_repair_inputs({"status": "DECISIONS_APPLIED", "coverage_after": {}}, evaluation, None, decisions)
    assert current["blocking_findings"] == []
    assert (summary["coverage_after"]["translated_metric_count"], summary["coverage_after"]["translatable_metric_count"]) == (1, 1)
