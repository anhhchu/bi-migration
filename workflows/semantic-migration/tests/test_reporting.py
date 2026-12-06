from datasource_semantic_migration.reporting import (
    build_grouping_review,
    build_group_review,
    build_repair_review,
    build_workflow_review,
    render_grouping_review_html,
    render_repair_html,
    render_workflow_html,
)


def test_grouping_review_renders_membership_targets_and_approval_handoff():
    groups = [
        {
            "group_index": 0,
            "group_name": "Superstore",
            "status": "READY_FOR_PREFLIGHT",
            "will_migrate": True,
            "datasources": [
                {"name": "Orders", "file": "Superstore.tdsx", "role": "PRIMARY"},
                {"name": "Menu", "file": "Superstore.tdsx", "role": "SUPPORTING"},
            ],
            "target_tables": ["main.superstore.sales_order_line_bitemporal"],
            "candidate_metric_view": "main.bi_migration.superstore_candidate",
        }
    ]
    review = build_grouping_review(
        workflow_run_id="123",
        groups_index_path="/Volumes/main/bi/runs/123/_internal/semantic-groups-index.json",
        grouping_proposal_path="/Volumes/main/bi/runs/123/_internal/semantic-grouping-proposal.json",
        groups=groups,
        excluded_helpers=[{"datasource_id": "helper-1", "reason": "Navigation only"}],
        migration_job_id="456",
        migration_job_url="https://workspace.example/jobs/456",
    )
    html = render_grouping_review_html(review)

    assert review["status"] == "AWAITING_APPROVAL"
    assert "Superstore" in html
    assert "sales_order_line_bitemporal" in html
    assert "Open migration Job" in html
    assert "Navigation only" in html
    assert "href='https://workspace.example/jobs/456'" in html
    assert review["handoff"]["proposal_run_id"] == "123"
    assert "proposal_run_id <code>123</code>" in html
    assert "Run now with different parameters" in html
    assert "databricks jobs run-now 456" in html
    assert "force_rerun=true" in html
    assert review["table_mapping_skipped"] == []
    assert "Left out of the table mapping" not in html


def test_grouping_review_lists_table_mapping_rows_that_were_left_out():
    review = build_grouping_review(
        workflow_run_id="123",
        groups_index_path="/Volumes/main/bi/runs/123/_internal/semantic-groups-index.json",
        grouping_proposal_path="/Volumes/main/bi/runs/123/_internal/semantic-grouping-proposal.json",
        groups=[],
        excluded_helpers=[],
        table_mapping_skipped=[
            {"file": "superstore.yaml", "where": "line 9", "reason": "main.sales.peple was not found in Unity Catalog."}
        ],
    )
    html = render_grouping_review_html(review)

    assert review["table_mapping_skipped"][0]["where"] == "line 9"
    assert "Left out of the table mapping" in html
    assert "<td>superstore.yaml</td><td>line 9</td><td>main.sales.peple was not found" in html


def test_workflow_review_surfaces_actions_and_translation_evidence():
    group = {
        "group_id": "superstore",
        "group_path": "/Volumes/main/bi/runs/1/groups/superstore",
        "source_summary_path": "/Volumes/main/bi/runs/1/groups/superstore/source-summary.json",
    }
    final_result = {
        "status": "PARTIAL",
        "metric_view_fqn": "main.bi.superstore_candidate",
        "evaluation_path": "/Volumes/main/bi/runs/1/groups/superstore/evaluation.json",
    }
    evaluation = {
        "agent_result": {
            "dimensions_created": ["Region"],
            "measures_created": ["Sales"],
            "parameters_created": [],
            "items_not_translated": [
                {"name": "Sales above Target?", "reason": "No approved mapping"},
                {"name": ":Measure Names", "reason": "Tableau generated UI field"},
            ],
            "approximations": [{"name": "Returned", "detail": "Boolean translated to Yes"}],
            "validation": {"totals_match": True},
        },
        "findings": [
            {
                "code": "EXTERNAL_DATASOURCE_REFERENCE",
                "severity": "ERROR",
                "calculation_name": "Sales above Target?",
            },
            {
                "code": "AGGREGATION_REQUIRES_COMPILATION",
                "severity": "WARNING",
                "calculation_name": "Sales Forecast",
            },
        ],
    }

    group_review = build_group_review(group=group, final_result=final_result, evaluation=evaluation)
    workflow_review = build_workflow_review(workflow_run_id="1", groups=[group_review])
    html = render_workflow_html(workflow_review)

    assert workflow_review["status"] == "ACTION_REQUIRED"
    assert workflow_review["totals"]["blocked"] == 1
    assert workflow_review["totals"]["business_items_not_translated"] == 1
    assert [item["action_id"] for item in group_review["recommended_actions"]] == [
        "map_external_datasource",
        "confirm_aggregations",
        "review_approximations",
    ]
    assert "Sales above Target?" in html
    assert "Validation evidence" in html


def test_repair_review_renders_coverage_and_blocking_metric():
    summary = {
        "workflow_run_id": "1",
        "group_id": "superstore",
        "repair_series_id": "2",
        "attempt": 1,
        "status": "BLOCKED_EVIDENCE",
        "readiness": "BLOCKED_EVIDENCE",
        "coverage_before": {"translation_coverage": 0.8, "governed_disposition_coverage": 0.8},
        "coverage_after": {"translation_coverage": 0.9, "governed_disposition_coverage": 0.9},
        "candidate_changed": True,
        "rolled_back": False,
        "regressions": [],
        "attempt_dir": "/Volumes/main/bi/runs/1/groups/superstore/_internal/repair/runs/2/attempt-01",
    }
    evaluation = {
        "blocking_findings": [
            {
                "source_name": "Sales above Target?",
                "failure_codes": ["EXTERNAL_DATASOURCE_UNMAPPED"],
                "repair_route": "MAPPING_REVISION",
            }
        ],
        "relationship_blockers": [],
        "scorecards": [],
    }

    review = build_repair_review(summary=summary, evaluation=evaluation)
    html = render_repair_html(review)

    assert "coverage gate(s) failed" in review["headline"]
    assert "Sales above Target?" in html
    assert "Metric View repair review" in html
    assert "Coverage gates" in html
    assert "Evidence artifacts" in html


def test_repair_review_explains_gate_math_query_skip_and_repair_action():
    summary = {
        "workflow_run_id": "1",
        "group_id": "finance",
        "status": "NO_PROGRESS",
        "readiness": "NEEDS_REPAIR",
        "coverage_before": {
            "source_business_metric_count": 10,
            "translated_metric_count": 6,
            "governed_metric_count": 6,
            "evidenced_metric_count": 5,
            "query_candidate_count": 6,
            "query_pass_count": 5,
            "translation_coverage": 0.6,
            "governed_disposition_coverage": 0.6,
            "evidence_coverage": 0.5,
            "measure_queryability": 5 / 6,
        },
        "coverage_after": {
            "source_business_metric_count": 10,
            "translated_metric_count": 6,
            "governed_metric_count": 6,
            "evidenced_metric_count": 5,
            "query_candidate_count": 6,
            "query_pass_count": 5,
            "query_fail_count": 0,
            "query_not_run_count": 1,
            "translation_coverage": 0.6,
            "governed_disposition_coverage": 0.6,
            "evidence_coverage": 0.5,
            "measure_queryability": 5 / 6,
        },
        "policy": {
            "overall_metric_translation_coverage": 0.95,
            "governed_disposition_coverage": 1.0,
            "retained_metric_evidence_coverage": 1.0,
            "measure_queryability": 1.0,
        },
        "rolled_back": True,
        "rollback_reason": "NO_MEASURABLE_PROGRESS",
        "progress": {"measurable_improvement": False, "reason": "No metric count improved."},
        "attempt_dir": "/Volumes/main/bi/runs/1/groups/finance/_internal/repair/attempt-01",
    }
    missing = {
        "metric_id": "m1",
        "source_name": "Profit Ratio",
        "target_name": None,
        "status": "FAILED_SEMANTICS",
        "queryability": "NOT_APPLICABLE",
        "query": {"status": "NOT_APPLICABLE", "reason": "No target measure exists."},
        "failure_codes": ["MISSING_TARGET_MEASURE", "NEEDS_SEMANTIC_TRANSLATION"],
        "repair_route": "GENIE_PATCH",
    }
    review = build_repair_review(
        summary=summary,
        evaluation={"scorecards": [missing], "blocking_findings": [missing], "relationship_blockers": []},
    )
    html = render_repair_html(review)

    assert review["coverage_gates"][0]["after_formula"] == "6/10"
    assert review["coverage_gates"][0]["gap_count"] == 4
    assert review["query_execution"]["not_applicable_metrics"] == ["Profit Ratio"]
    assert review["blocking_findings"][0]["recommended_action"].startswith("Automatic repair asks Genie to add it")
    assert "No target measure exists" in html
    assert "NO_MEASURABLE_PROGRESS" in html


def test_default_sum_aggregation_is_handled_automatically():
    group = {
        "group_id": "cards",
        "group_path": "/Volumes/main/bi/runs/1/groups/cards",
        "source_summary_path": "/Volumes/main/bi/runs/1/groups/cards/_internal/source-summary.json",
    }
    evaluation = {
        "agent_result": {"measures_created": ["Current Value", "% MOM Value Color"]},
        "findings": [
            {"code": "AGGREGATION_REQUIRES_COMPILATION", "severity": "WARNING", "calculation_name": name}
            for name in ("Current Value", "% MOM Value Color")
        ],
    }
    metric_view = {
        "measures": [
            {"name": "Current Value", "expr": "SUM(trxn_amount_major) FILTER (WHERE `Current Period T/F`)"},
            {"name": "% MOM Value Color", "expr": "CASE WHEN MEASURE(`% MOM Value`) > 0 THEN 'Up' END"},
        ]
    }
    review = build_group_review(
        group=group,
        final_result={"status": "PARTIAL", "metric_view_fqn": "main.bi.cards"},
        evaluation=evaluation,
        metric_view=metric_view,
    )
    html = render_workflow_html(build_workflow_review(workflow_run_id="1", groups=[review]))
    automatic = {name: item["detail"] for item in review["action_groups"]["automatic"] for name in item["names"]}

    # SUM matches Tableau's default; the MEASURE()-based label inherits its aggregation. Neither needs a person.
    assert not any(item["action_id"] == "confirm_aggregations" for item in review["recommended_actions"])
    assert "Totals with SUM" in automatic["Current Value"]
    assert "% MOM Value Color" not in automatic
    assert "Handled automatically" in html and "Why a person is needed" in html
    assert review["gate"]["stages"][3]["key"] == "parity"
    # Reading order: next step, stage strip, action items, then collapsed evidence.
    assert html.index("class='next") < html.index("class='stages'") < html.index("<h3>Action items</h3>")
    assert html.index("<h3>Action items</h3>") < html.index("Stage evidence")
    assert "Not run" in html


def test_report_links_the_metric_view_to_catalog_explorer():
    from datasource_semantic_migration.report_html import catalog_explorer_url

    assert (
        catalog_explorer_url("https://w.example/", "main.bi_migration.sales_candidate")
        == "https://w.example/explore/data/main/bi_migration/sales_candidate"
    )
    assert catalog_explorer_url(None, "main.bi.x") is None
    review = build_group_review(
        group={"group_id": "sales", "group_path": "/Volumes/main/bi/runs/1/groups/sales"},
        final_result={"status": "PARTIAL", "metric_view_fqn": "main.bi.sales_candidate"},
        evaluation={"agent_result": {}, "findings": []},
    )
    html = render_workflow_html({"workspace_url": "https://w.example", **build_workflow_review(workflow_run_id="1", groups=[review])})
    assert "href='https://w.example/explore/data/main/bi/sales_candidate'" in html


def test_group_review_reports_unknown_coverage_for_result_rebuilt_from_catalog():
    review = build_group_review(
        group={"group_id": "sales", "group_path": "/Volumes/main/bi/runs/1/groups/sales"},
        final_result={"status": "PASS_SEMANTIC_ONLY", "metric_view_fqn": "main.bi.sales_candidate"},
        evaluation={
            "agent_result": {
                "status": "RECOVERED_FROM_CATALOG",
                "dimensions_created": ["Region", "Order Date"],
                "measures_created": ["Sales"],
                "items_not_translated": [],
            },
            "findings": [],
        },
    )
    assert review["coverage"]["semantic_coverage_percent"] is None
    assert review["coverage"]["dimensions_created"] == 2
    assert review["coverage"]["measures_created"] == 1
    html = render_workflow_html(build_workflow_review(workflow_run_id="1", groups=[review]))
    assert "None%" not in html


def test_group_review_accepts_created_item_counts_instead_of_names():
    review = build_group_review(
        group={"group_id": "sales", "group_path": "/Volumes/main/bi/runs/1/groups/sales"},
        final_result={"status": "PARTIAL", "metric_view_fqn": "main.bi.sales_candidate"},
        evaluation={
            "agent_result": {
                "dimensions_created": 3,
                "measures_created": 1,
                "items_not_translated": [{"name": "Profit Ratio", "reason": "Unsupported formula"}],
            },
            "findings": [],
        },
    )
    assert review["coverage"]["dimensions_created"] == 3
    assert review["coverage"]["measure_names"] == []
    assert review["coverage"]["semantic_coverage_percent"] == 80.0


def test_group_review_names_the_source_bi_tool():
    review = build_group_review(
        group={"group_id": "sales", "group_path": "/Volumes/main/bi/runs/1/groups/sales", "source_system": "powerbi"},
        final_result={"status": "PASS_SEMANTIC_ONLY", "metric_view_fqn": "main.bi.sales_candidate"},
        evaluation={
            "agent_result": {
                "dimensions_created": ["Region"],
                "measures_created": ["Sales"],
                "items_not_translated": [{"name": "Rank", "reason": "Metric IR marks it unsupported", "kind": "filter"}],
            },
            "findings": [],
        },
    )
    assert review["source_system"] == "powerbi"
    text = str(review)
    assert "Power BI" in text
    assert "Tableau" not in text
    repair = build_repair_review(summary={}, evaluation={"scorecards": []}, source="Power BI")
    assert "Tableau" not in str(repair)


def test_semantic_coverage_counts_each_field_in_a_grouped_entry():
    review = build_group_review(
        group={"group_id": "sales", "group_path": "/Volumes/main/bi/runs/1/groups/sales"},
        final_result={"status": "PARTIAL", "metric_view_fqn": "main.bi.sales_candidate"},
        evaluation={
            "agent_result": {
                "dimensions_created": ["Region"],
                "measures_created": ["Sales"],
                "items_not_translated": [{"name": "Profit, Margin, Ratio", "reason": "Unsupported formula"}],
            },
            "findings": [],
        },
    )
    assert review["coverage"]["business_items_not_translated"] == 3
    assert review["coverage"]["semantic_coverage_percent"] == 40.0
    translation = next(stage for stage in review["gate"]["stages"] if stage["key"] == "translation")
    assert "3 left out need a decision" in translation["summary"]


def test_repair_report_shows_the_genie_decision():
    decision = {
        "use_genie": True,
        "summary": "Genie used for 1 measure(s) that have no deterministic fix: Gross Margin.",
        "genie_items": [{"measure": "Gross Margin", "failure_codes": ["MISSING_TARGET_MEASURE"], "why": "The Metric View has no measure for it."}],
        "deterministic_items": [],
        "waiting_for_people": [],
        "blocked_by": [],
    }
    review = build_repair_review(summary={"genie_decision": decision}, evaluation={"scorecards": []})
    html = render_repair_html(review)

    assert review["genie_decision"] == decision
    assert "Genie repair decision" in html and "Sent to Genie" in html and "The Metric View has no measure for it." in html


def test_number_parity_gate_counts_matches_and_shows_what_was_not_compared():
    coverage = {
        "translation_coverage": 1.0, "translated_metric_count": 26, "source_business_metric_count": 26,
        "number_check_run": True, "number_compared_count": 11, "number_matched_count": 11,
        "number_mismatch_count": 0, "number_not_compared_count": 15, "number_parity": 1.0,
    }
    summary = {"status": "NO_PROGRESS", "readiness": "NEEDS_REPAIR", "coverage_before": coverage, "coverage_after": coverage,
               "attempt_dir": "/Volumes/main/bi/a"}
    review = build_repair_review(summary=summary, evaluation={"scorecards": [], "blocking_findings": []})
    gate = next(item for item in review["coverage_gates"] if item["metric"] == "number_parity")
    assert gate["passed"] and gate["status"] == "PASS"
    assert gate["after_formula"] == "11/11 matched, 15 not compared"
    rounding = {**coverage, "number_rounding_count": 2}
    review = build_repair_review(summary={**summary, "coverage_after": rounding}, evaluation={"scorecards": [], "blocking_findings": []})
    gate = next(item for item in review["coverage_gates"] if item["metric"] == "number_parity")
    # A match within rounding is a match: the line does not tell them apart.
    assert gate["after_formula"] == "11/11 matched, 15 not compared"
    assert "match Tableau" in gate["definition"]

    mismatch = {**coverage, "number_matched_count": 10, "number_mismatch_count": 1, "number_parity": 10 / 11}
    review = build_repair_review(summary={**summary, "coverage_after": mismatch}, evaluation={"scorecards": [], "blocking_findings": []})
    gate = next(item for item in review["coverage_gates"] if item["metric"] == "number_parity")
    assert gate["status"] == "FAIL" and gate["gap_count"] == 1
    assert "FAIL — 1 different number(s)" in render_repair_html(review)

    not_run = {**coverage, "number_check_run": False, "number_compared_count": 0, "number_matched_count": 0}
    review = build_repair_review(summary={**summary, "coverage_after": not_run}, evaluation={"scorecards": [], "blocking_findings": []})
    gate = next(item for item in review["coverage_gates"] if item["metric"] == "number_parity")
    assert gate["status"] == "NOT_RUN" and not gate["passed"]
    # Older summaries without number check counts show no Number Parity gate.
    review = build_repair_review(summary={**summary, "coverage_after": {"translation_coverage": 1.0}}, evaluation={"scorecards": []})
    assert all(item["metric"] != "number_parity" for item in review["coverage_gates"])


def test_design_stage_counts_only_design_items_and_the_report_shows_options_and_edits():
    group = {
        "group_id": "orders",
        "group_path": "/Volumes/main/bi/runs/1/groups/orders",
        "source_summary_path": "/Volumes/main/bi/runs/1/groups/orders/_internal/source-summary.json",
    }
    evaluation = {
        "agent_result": {
            "measures_created": ["Days to Ship"],
            "items_not_translated": [{"kind": "filter", "name": "Region filter", "reason": "No member selection"}],
        },
        "findings": [{"code": "AGGREGATION_REQUIRES_COMPILATION", "severity": "WARNING", "calculation_name": "Days to Ship"}],
    }
    review = build_group_review(
        group=group,
        final_result={"status": "PARTIAL", "metric_view_fqn": "main.bi.orders"},
        evaluation=evaluation,
        metric_view={"measures": [{"name": "Days to Ship", "expr": "AVG(days_to_ship)"}]},
        scorecard_evaluation={"scorecards": [], "blocking_findings": [], "relationship_blockers": []},
        group_mapping={"table_mappings": [{"target": {"table": "main.gold.orders"}}]},
    )
    design = next(stage for stage in review["gate"]["stages"] if stage["key"] == "design")
    # The missing grain is a design item; the filter and the average are choices reported under Translation.
    assert design["status"] == "WARN" and design["next_step"] == "Review the datasource and table mapping."
    html = render_workflow_html(build_workflow_review(workflow_run_id="1", groups=[review]))
    assert "Suggested expression" in html and "SUM(days_to_ship)" in html
    # Each item asks its question; each answer says what it does.
    assert "<ol class='options'>" in html and "Fix it, keep it, or remove it?" in html and "Keep it as it is" in html
    assert "Repair and recheck changes the Metric View, then checks the numbers again." in html


def test_the_design_stage_counts_number_matches_and_ignores_findings_closed_by_decisions():
    scorecards = (
        [{"source_name": f"m{index}", "target_name": f"m{index}", "status": "PASS_EXACT", "failure_codes": [],
          "queryability": "PASS"} for index in range(3)]
        + [{"source_name": "Left", "status": "EXCLUDED_BY_IMPORT", "failure_codes": ["EXCLUDED_WITH_REASON"]}]
    )
    removed = {"source_name": "Hour Label", "target_name": None, "status": "FAILED_SEMANTICS",
               "failure_codes": ["MISSING_TARGET_MEASURE", "NEEDS_SEMANTIC_TRANSLATION"], "repair_route": "GENIE_PATCH"}
    review = build_group_review(
        group={"group_id": "er", "group_path": "/Volumes/main/bi/runs/1/groups/er",
               "source_summary_path": "/Volumes/main/bi/runs/1/groups/er/_internal/source-summary.json"},
        final_result={"status": "PARTIAL", "metric_view_fqn": "main.bi.er"},
        evaluation={"agent_result": {"measures_created": ["m0", "m1", "m2"]}, "repair": {"status": "DECISIONS_APPLIED"}},
        metric_view={"measures": [{"name": f"m{index}", "expr": "COUNT(1)"} for index in range(3)]},
        scorecard_evaluation={"scorecards": [*scorecards, removed], "blocking_findings": [removed], "relationship_blockers": []},
        group_mapping={"table_mappings": [{"target": {"table": "main.er.visits", "grain": "one visit"}}]},
        decisions={"decisions": [{"id": "d", "kind": "approximation", "names": ["Hour Label"], "status": "APPLIED",
                                  "operation": {"op": "remove_field", "name": "Hour Label"}}]},
    )
    design = next(stage for stage in review["gate"]["stages"] if stage["key"] == "design")
    # The removed measure is left out on purpose too, so nothing blocks and every acceptance check is met.
    assert design["status"] != "FAIL", design
    assert design["summary"] == "All 3 measures in the Metric View pass the checks."


def test_grouping_review_lists_each_datasources_tables_and_how_they_were_found():
    review = build_grouping_review(
        workflow_run_id="123",
        groups_index_path="/Volumes/main/bi/runs/123/_internal/semantic-groups-index.json",
        grouping_proposal_path="/Volumes/main/bi/runs/123/_internal/semantic-grouping-proposal.json",
        groups=[],
        excluded_helpers=[],
        table_matches=[
            {"datasource_name": "Shipments", "outcome": "needs_choice", "covered_count": 19, "column_count": 21,
             "tables": [{"table": "main.logistics.shipments", "how": "found"}],
             "alternatives": ["main.logistics_archive.shipments"], "reason": "Another listed table has the same columns."},
        ],
    )
    html = render_grouping_review_html(review)

    assert "Databricks tables for each datasource" in html
    assert "<code>main.logistics.shipments</code>" in html
    assert "Also possible: main.logistics_archive.shipments" in html
    assert "Needs a choice" in html and "19 of 21" in html
