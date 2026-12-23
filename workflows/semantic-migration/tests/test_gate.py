import pytest

from datasource_semantic_migration.gate import build_gate, infer_additivity, missing_extracts


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("SUM(trxn_amount_major) FILTER (WHERE `Current Period T/F`)", "additive"),
        ("COUNT(1)", "additive"),
        ("(MEASURE(`Current Value`) - MEASURE(`Prior Value`)) / MEASURE(`Prior Value`)", "non_additive"),
        ("SUM(profit) / SUM(sales)", "non_additive"),
        ("COUNT(DISTINCT customer_id)", "non_additive"),
        ("AVG(days_to_ship)", "non_additive"),
        ("MAX(order_date)", "semi_additive"),
        ("CASE WHEN MEASURE(`% MOM Value`) > 0 THEN 'Increase' ELSE 'Decline' END", "label"),
        ("MEASURE(`Current Value`) + MEASURE(`Current Volume`)", "derived"),
        ("days_to_ship", "unknown"),
    ],
)
def test_additivity_is_inferred_from_the_expression(expression, expected):
    assert infer_additivity(expression)["additivity"] == expected


def gate(**overrides):
    arguments = {
        "has_candidate": True,
        "repair": {"status": "READY", "coverage_after": {"translated_metric_count": 2, "source_business_metric_count": 2}},
        "scorecard_evaluation": {
            "scorecards": [{"status": "PASS_SEMANTIC_ONLY"}, {"status": "PASS_SEMANTIC_ONLY"}],
            "blocking_findings": [],
            "relationship_blockers": [],
        },
        "metric_view": {"measures": [{"name": "Sales", "expr": "SUM(sales)"}]},
        "group_mapping": {"table_mappings": [{"target": {"table": "main.gold.orders", "grain": "one row per order line"}}]},
        "untranslated": [],
        "review_actions": [],
    }
    return build_gate(**{**arguments, **overrides})


def statuses(result):
    return {stage["key"]: stage["status"] for stage in result["stages"]}


def test_clean_candidate_is_ready_for_parity_and_never_claims_parity():
    result = gate()

    assert result["status"] == "READY_FOR_PARITY"
    assert statuses(result) == {
        "translation": "PASS",
        "contract": "PASS",
        "design": "PASS",
        "parity": "NOT_RUN",
        "performance": "NOT_RUN",
        "certify": "NOT_RUN",
    }


def test_blocking_measure_blocks_at_design_with_a_next_step():
    result = gate(
        repair={"status": "NO_PROGRESS", "coverage_after": {}},
        scorecard_evaluation={
            "scorecards": [{"status": "FAILED_SEMANTICS"}],
            "blocking_findings": [{"source_name": "Profit Ratio"}],
            "relationship_blockers": [],
        },
    )

    assert result["status"] == "BLOCKED"
    assert result["headline"] == "Blocked at Design."
    assert "Profit Ratio" in result["next_step"]


def test_design_counts_only_the_measures_in_the_metric_view():
    def card(name, status, in_view=True):
        return {"source_name": name, "target_name": name if in_view else None, "status": status}

    scorecards = [
        card("Sales", "PASS_EXACT"), card("Profit", "FAILED_VALUE"), card("Ratio", "FAILED_SEMANTICS"),
        card("Rank", "EXCLUDED_UNSUPPORTED", in_view=False), card("Lost", "FAILED_MISSING", in_view=False),
    ]
    design = lambda result: next(stage for stage in result["stages"] if stage["key"] == "design")  # noqa: E731
    passing = gate(scorecard_evaluation={"scorecards": scorecards[:2] + scorecards[3:4], "blocking_findings": [], "relationship_blockers": []})
    # Different numbers are Parity's; what was left out is Translation's.
    assert design(passing)["summary"] == "All 2 measures in the Metric View pass the checks."
    failing = gate(scorecard_evaluation={
        "scorecards": scorecards, "blocking_findings": [scorecards[2], scorecards[4]], "relationship_blockers": [{}],
    })
    assert design(failing)["summary"].startswith(
        "1 of 3 measures in the Metric View need a fix (Ratio). 1 missing from it (Lost). 1 unsafe join(s)."
    )


def test_an_unknown_grain_is_information_and_review_actions_still_need_review():
    result = gate(
        group_mapping={"table_mappings": [{"target": {"table": "main.gold.orders"}}]},
        review_actions=[{"priority": "REVIEW", "title": "Check how these measures are totalled"}],
    )
    contract = next(stage for stage in result["stages"] if stage["key"] == "contract")

    assert result["status"] == "NEEDS_REVIEW"
    assert contract["status"] == "PASS" and contract["summary"] == "Grain known for 0 of 1 table."
    assert "grain" not in str(contract["next_step"] or "")
    assert statuses(result)["design"] == "WARN"


def test_pending_checks_are_not_reported_as_ready():
    assert gate(scorecard_evaluation=None)["status"] == "CHECKS_PENDING"


def test_missing_candidate_blocks_at_translation():
    result = gate(has_candidate=False)

    assert result["status"] == "BLOCKED"
    assert statuses(result)["translation"] == "FAIL"


def test_unmet_repair_gates_keep_the_gate_from_reporting_ready():
    result = gate(
        scorecard_evaluation={
            "scorecards": [{"status": "PASS_SEMANTIC_ONLY"}],
            "blocking_findings": [],
            "relationship_blockers": [],
            "gates": {"overall_metric_translation_coverage": False, "measure_queryability": True},
        }
    )

    design = next(stage for stage in result["stages"] if stage["key"] == "design")
    assert result["status"] == "NEEDS_REVIEW"
    assert design["status"] == "WARN"
    assert "Below target: measures in the Metric View" in design["summary"]


def _parity(statuses, reason=None):
    from datasource_semantic_migration.parity import parity_summary

    outcomes = [
        {"measure": f"M{index}", "status": status, "reason": reason, "checks": [{"status": "MISMATCH", "grouped_by": None, "differences": [{"group": "total", "candidate": 1, "reference": 2}], "difference_count": 1}] if status == "FAILED_VALUE" else []}
        for index, status in enumerate(statuses)
    ]
    return {"summary": parity_summary(outcomes, available=bool(outcomes), reason=reason), "outcomes": outcomes}


def test_parity_stage_reports_the_number_check():
    def parity_stage(parity):
        return next(stage for stage in gate(parity=parity)["stages"] if stage["key"] == "parity")

    assert parity_stage(None)["status"] == "NOT_RUN"
    assert parity_stage(_parity(["PASS_EXACT", "PASS_WITH_TOLERANCE"]))["status"] == "PASS"
    assert gate(parity=_parity(["PASS_EXACT"]))["status"] == "READY_FOR_SIGN_OFF"
    # Unchecked is not proven: Parity stays Review and says where to see why; no person's answer is asked.
    skipped = parity_stage(_parity(["PASS_EXACT", "NOT_COMPARABLE"]))
    assert skipped["status"] == "WARN" and "1 could not be compared" in skipped["summary"]
    assert "signing off accepts them unchecked" in skipped["next_step"]
    failed = gate(parity=_parity(["PASS_EXACT", "FAILED_VALUE"]))
    assert failed["status"] == "BLOCKED" and "differ from Tableau" in failed["headline"] + str(failed["stages"])
    assert parity_stage(_parity([], reason="no extract"))["status"] == "NOT_RUN"


def test_each_stage_says_what_it_asks():
    stages = {stage["key"]: stage["help"] for stage in gate(source="Power BI")["stages"]}
    assert set(stages) == {"translation", "contract", "design", "parity", "performance", "certify"}
    assert stages["translation"] == "Did each Power BI measure make it into the Metric View?"
    assert all(text.endswith("?") for text in stages.values())


def summary(*origins):
    return {
        "datasources": [
            {"datasource_name": name, "extract_origin": {"kind": kind, "extract_in_upload": uploaded}}
            for name, kind, uploaded in origins
        ]
    }


def parity_stage(result):
    return next(stage for stage in result["stages"] if stage["key"] == "parity")


def test_a_live_connection_says_there_is_nothing_to_compare_and_points_to_sign_off():
    gaps = missing_extracts(summary(("Usage", "LIVE", False)))
    result = gate(extract_gaps=gaps)

    assert gaps == {"live": ["Usage"], "not_uploaded": []}
    assert "Usage uses a live connection" in parity_stage(result)["summary"]
    assert parity_stage(result)["next_step"] == "Sign off to accept the numbers unchecked."
    assert result["headline"] == "Checks pass. Numbers can't be compared with Tableau (live connection). Next: sign-off."
    assert result["status"] == "READY_FOR_PARITY"


def test_an_extract_left_out_of_the_upload_asks_for_it_and_names_live_ones_too():
    gaps = missing_extracts(summary(("Orders", "TABLEAU_EXTRACT", False), ("Usage", "LIVE", False)))
    stage = parity_stage(gate(extract_gaps=gaps))

    assert "does not include the extract of Orders" in stage["summary"]
    assert "Usage uses a live connection" in stage["summary"]
    assert stage["next_step"] == "Upload the TDSX or TWBX with its extract."


def test_without_a_source_summary_the_advice_is_unchanged():
    stage = parity_stage(gate(extract_gaps=missing_extracts(None)))

    assert stage["next_step"] == "Run the number check; it needs the TDSX or TWBX with its extract."
    assert gate()["headline"] == "Checks pass. Next: compare numbers with Tableau."
