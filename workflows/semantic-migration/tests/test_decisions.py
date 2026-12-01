import json

import pytest

from datasource_semantic_migration.action_items import build_action_groups
from datasource_semantic_migration.decisions import (
    decision_patch,
    draft_changes,
    genie_requests,
    intended_changes,
    load_decisions,
    record_outcome,
    save_decisions,
)
from datasource_semantic_migration.metric_repair import apply_metric_patch

VIEW = {
    "source": "main.gold.orders",
    "measures": [
        {"name": "Days to Ship", "expr": "AVG(days_to_ship)"},
        {"name": "Sales", "expr": "SUM(sales)"},
        {"name": "Count of Customers", "expr": "COUNT(DISTINCT customer_id)"},
    ],
    "dimensions": [{"name": "Returned", "expr": "CASE WHEN returned THEN 'Yes' END"}],
}


def actions(decisions=None, **overrides):
    arguments = {
        "scorecard_evaluation": {"scorecards": [], "blocking_findings": [], "relationship_blockers": []},
        "evaluation_findings": [],
        "business_untranslated": [],
        "approximations": [{"name": "Returned", "kind": "value", "detail": "true became Yes."}],
        "aggregation_items": [{"name": "Days to Ship", "expression": "AVG(days_to_ship)"}],
        "group_mapping": {"table_mappings": [{"target": {"table": "main.gold.orders", "grain": "one row per order"}}]},
        "repair": {"status": "READY"},
        "has_candidate": True,
        "parity": {"outcomes": [{"measure": "Sales", "status": "PASS_EXACT", "checks": []}]},
        "metric_view": VIEW,
        "decisions": decisions,
    }
    return build_action_groups(**{**arguments, **overrides})


def item(result, title):
    return next(entry for group in result["groups"] for entry in group["items"] if entry["title"] == title)


def decide(result, title, option_index, *, status="DECIDED", **operation_fields):
    """The decision the App writes for one option of an item."""
    entry = item(result, title)
    option = entry["options"][option_index]
    operation = {**option["operation"], **operation_fields} if option.get("operation") else None
    return {
        "id": f"d-{title}", "item_id": entry["id"], "kind": entry["kind"], "names": entry["names"],
        "option_id": option["id"], "label": option["label"], "operation": operation, "note": "",
        "decided_by": "someone@example.com", "decided_at": "2026-12-01T00:00:00+00:00", "status": status,
    }


def test_an_accepted_item_moves_to_decided_and_an_edit_waits_for_recheck():
    before = actions()
    keep_returned = decide(before, "Returned", 0)
    total_days = decide(before, "Days to Ship", 1)
    after = actions({"decisions": [keep_returned, total_days]})

    assert [entry["title"] for entry in after["decided"]] == ["Returned"]
    assert after["decided"][0]["decision"]["label"].startswith("Keep it")
    assert after["review_count"] == before["review_count"] - 1
    # The edit is not applied yet, so the item stays, carrying its decision.
    assert item(after, "Days to Ship")["decision"]["operation"]["after"] == "SUM(days_to_ship)"
    # Once the repair Job applied it, the item is settled.
    applied = actions({"decisions": [keep_returned, {**total_days, "status": "APPLIED"}]})
    assert {entry["title"] for entry in applied["decided"]} == {"Returned", "Days to Ship"}


def test_a_decision_is_found_again_by_kind_and_name_not_by_wording():
    first = actions()
    decision = decide(first, "Returned", 0)
    reworded = actions({"decisions": [decision]}, approximations=[{"name": "Returned", "kind": "value", "detail": "Other words."}])
    assert [entry["title"] for entry in reworded["decided"]] == ["Returned"]
    # The same name as another kind of item is a different item.
    assert item(actions({"decisions": [{**decision, "kind": "average"}]}), "Returned").get("decision") is None


def test_item_ids_are_stable_between_runs():
    assert item(actions(), "Returned")["id"] == item(actions(), "Returned")["id"]
    assert item(actions(), "Returned")["id"] != item(actions(), "Days to Ship")["id"]


def test_pending_edits_become_one_patch_and_an_edit_for_an_older_metric_view_is_stale():
    document = {"decisions": [
        {"id": "a", "status": "DECIDED", "operation": {"op": "set_measure_expression", "measure": "Days to Ship",
                                                      "before": "AVG(days_to_ship)", "after": "SUM(days_to_ship)"}},
        {"id": "b", "status": "DECIDED", "operation": {"op": "rename_measure", "measure": "Count of Customers", "after_name": "# Customers"}},
        {"id": "c", "status": "DECIDED", "operation": {"op": "remove_field", "name": "Returned"}},
        {"id": "d", "status": "DECIDED", "operation": {"op": "set_filter", "before": "", "after": "country = 'United States'"}},
        # Written when Sales was SUM(net_sales): no longer applies as written.
        {"id": "e", "status": "DECIDED", "operation": {"op": "set_measure_expression", "measure": "Sales",
                                                      "before": "SUM(net_sales)", "after": "SUM(gross_sales)"}},
        {"id": "f", "status": "APPLIED", "operation": {"op": "remove_field", "name": "Sales"}},
        {"id": "g", "status": "DECIDED", "operation": None},
        {"id": "h", "status": "DECIDED", "operation": {"op": "add_measure", "measure": "Threshold Top", "after": "MAX(sales)"}},
    ]}
    patch, stale = decision_patch(document, VIEW)
    assert [operation["decision_id"] for operation in patch["operations"]] == ["a", "b", "c", "d", "h"]
    assert stale == {"e": "Patch precondition failed for measure Sales"}
    patched = apply_metric_patch(VIEW, patch)
    assert [measure["name"] for measure in patched["measures"]] == ["Days to Ship", "Sales", "# Customers", "Threshold Top"]
    assert patched["measures"][0]["expr"] == "SUM(days_to_ship)" and patched["dimensions"] == []
    assert patched["filter"] == "country = 'United States'"
    assert intended_changes(patch) == ({"Returned"}, {"Count of Customers": "# Customers"})


@pytest.mark.parametrize("operation", [
    {"op": "set_measure_expression", "measure": "Sales", "before": "SUM(sales)", "after": " "},
    {"op": "rename_measure", "measure": "Sales", "after_name": "Days to Ship"},
    {"op": "remove_field", "name": "Profit"},
    {"op": "add_measure", "measure": "Sales", "after": "SUM(net_sales)"},
    {"op": "set_filter", "before": "region = 'East'", "after": ""},
    {"op": "drop_table"},
])
def test_an_edit_that_does_not_fit_the_metric_view_is_refused(operation):
    with pytest.raises(ValueError):
        apply_metric_patch(VIEW, {"operations": [operation]})


def test_removing_the_last_measure_is_refused():
    view = {"measures": [{"name": "Sales", "expr": "SUM(sales)"}]}
    with pytest.raises(ValueError):
        apply_metric_patch(view, {"operations": [{"op": "remove_field", "name": "Sales"}]})


def test_a_genie_draft_offers_only_measure_expressions_and_lists_other_changes():
    draft = {**VIEW, "source": "SELECT *, COUNT(*) OVER () AS total FROM main.gold.orders",
             "measures": [{"name": "Days to Ship", "expr": "SUM(days_to_ship)"}, *VIEW["measures"][1:],
                          {"name": "Threshold", "expr": "MAX(total)"}]}
    changes = draft_changes(VIEW, draft)
    assert changes["measures"] == [
        {"measure": "Days to Ship", "before": "AVG(days_to_ship)", "after": "SUM(days_to_ship)"},
        {"measure": "Threshold", "before": None, "after": "MAX(total)"},
    ]
    assert changes["other_changes"] == ["source"]


def test_the_repair_outcome_is_recorded_on_each_decision(tmp_path):
    document = {"schema_version": "1.0", "decisions": [
        {"id": "a", "status": "DECIDED", "operation": {"op": "remove_field", "name": "Returned"}},
        {"id": "b", "status": "DECIDED", "operation": {"op": "genie_draft", "measures": ["Sales"]}, "note": "use net sales"},
        {"id": "c", "status": "DECIDED", "operation": None},
    ]}
    assert [entry["id"] for entry in genie_requests(document)] == ["b"]
    run = {"job_run_id": "1", "attempt_dir": "/Volumes/x"}
    updated = record_outcome(document, applied=["a"], rolled_back=[], stale={}, drafts={"b": {"measures": []}}, run=run)
    assert [entry["status"] for entry in updated["decisions"]] == ["APPLIED", "DRAFT_READY", "DECIDED"]
    assert updated["decisions"][1]["draft"] == {"measures": []} and document["decisions"][0]["status"] == "DECIDED"
    save_decisions(tmp_path, updated)
    assert load_decisions(tmp_path)["decisions"][0]["applied_by_run"] == run
    assert load_decisions(tmp_path / "missing")["decisions"] == []


def test_work_outside_the_workflow_keeps_the_item_open_until_a_run_no_longer_reports_it():
    untranslated = [{"name": "patients", "reason": "column that does not exist in the approved target table daily_utilization"}]
    before = actions(business_untranslated=untranslated)
    outside = decide(before, "patients", 0)
    assert item(before, "patients")["options"][0]["outside"] is True
    outside["outside"] = True  # The App saves the option's outside flag with the decision.
    waiting = actions({"decisions": [outside]}, business_untranslated=untranslated)
    assert item(waiting, "patients")["decision"]["outside"] and waiting["review_count"] == before["review_count"]
    # The next run no longer reports it (the person mapped the column): it is listed as done.
    done = actions({"decisions": [outside]})
    assert [(entry["title"], entry["detail"]) for entry in done["decided"]] == [("patients", "Done: the latest run no longer reports it.")]


def test_an_applied_edit_whose_item_is_gone_stays_visible():
    applied = {"id": "a", "item_id": "x", "kind": "not_compared", "names": ["Count of Customers"], "status": "APPLIED",
               "label": "It is not a Tableau measure: remove it", "operation": {"op": "remove_field", "name": "Count of Customers"}}
    result = actions({"decisions": [applied]})
    assert [entry["detail"] for entry in result["decided"] if entry["title"] == "Count of Customers"] == [
        "Applied by Repair and recheck; nothing is left to do."
    ]


def _run(root, folder, created, inputs="/Volumes/c/s/v/upload-test"):
    run = root / folder
    (run / "groups" / "orders").mkdir(parents=True)
    (run / "manifest.json").write_text(json.dumps({"created_at": created, "input": {"input_volume_path": inputs}}))
    return run / "groups" / "orders"


def test_decisions_carry_into_the_next_run_of_the_same_inputs(tmp_path):
    from datasource_semantic_migration.decisions import carry_forward

    old = _run(tmp_path, "1--a", "2026-11-30T00:00:00Z")
    other_inputs = _run(tmp_path, "2--b", "2026-11-30T12:00:00Z", inputs="/Volumes/c/s/v/elsewhere")
    save_decisions(old, {"schema_version": "1.0", "decisions": [
        {"id": "keep", "kind": "approximation", "names": ["Returned"], "status": "DECIDED", "operation": None},
        {"id": "edit", "kind": "average", "names": ["Days"], "status": "APPLIED", "applied_at": "x",
         "operation": {"op": "set_measure_expression", "measure": "Days", "before": "AVG(d)", "after": "SUM(d)"}},
        {"id": "genie", "kind": "value_mismatch", "names": ["Sales"], "status": "DRAFT_READY", "operation": {"op": "genie_draft"}},
        {"id": "broke", "kind": "value_mismatch", "names": ["Profit"], "status": "ROLLED_BACK", "operation": {"op": "remove_field"}},
    ]})
    save_decisions(other_inputs, {"schema_version": "1.0", "decisions": [{"id": "elsewhere", "names": ["x"], "status": "DECIDED"}]})
    new = _run(tmp_path, "3--c", "2026-12-01T00:00:00Z")

    carried = carry_forward(new)
    assert [(entry["id"], entry["status"], entry["carried_from"]) for entry in carried["decisions"]] == [
        ("keep", "DECIDED", "1--a"), ("edit", "DECIDED", "1--a"),
    ]
    assert "applied_at" not in carried["decisions"][1] and load_decisions(new) == carried
    # A group that already has decisions keeps its own.
    assert carry_forward(new) is None



def test_a_decision_saved_before_its_option_was_outside_work_keeps_the_item_open():
    untranslated = [{"name": "patients", "reason": "column that does not exist in the approved target table daily_utilization"}]
    before = actions(business_untranslated=untranslated)
    older = decide(before, "patients", 0)  # Saved without the outside flag, as earlier App versions did.
    assert "outside" not in older
    result = actions({"decisions": [older]}, business_untranslated=untranslated)
    assert item(result, "patients")["decision"]["outside"] is True and result["decided"] == []


def test_a_measure_a_person_removed_is_neither_missing_nor_sent_to_genie():
    from datasource_semantic_migration.decisions import removed_by_decision
    from datasource_semantic_migration.metric_repair import evaluate_candidate

    applied = {"id": "a", "kind": "approximation", "names": ["Hour Label"], "status": "APPLIED",
               "operation": {"op": "remove_field", "name": "Hour Label"}}
    pending = {"operations": [{"op": "remove_field", "name": "Weekday Label"}]}
    removed = removed_by_decision({"decisions": [applied]}, pending)
    assert removed == {"Hour Label", "Weekday Label"}
    source = {"measures": [{"measure_id": name, "display_name": name, "status": "READY", "aggregation": "SUM", "dependencies": []}
                           for name in ["Hour Label", "Weekday Label", "Sales"]]}
    evaluation = evaluate_candidate(
        source_metric_irs=[source], metric_view={"measures": [{"name": "Sales", "expr": "SUM(sales)"}]},
        target_profile={"relationships": []}, query_results={"Sales": {"status": "PASS"}}, removed_by_decision=removed,
    )
    cards = {card["source_name"]: card for card in evaluation["scorecards"]}
    assert cards["Hour Label"]["status"] == "EXCLUDED_BY_DECISION" and cards["Hour Label"]["repair_route"] == "NONE"
    assert not [card for card in evaluation["blocking_findings"] if card["source_name"] != "Sales"]
    # The report also drops an older evaluation's missing-measure finding for a measure removed by an applied decision.
    stale = {"scorecards": [], "relationship_blockers": [], "blocking_findings": [
        {"source_name": "Hour Label", "target_name": None, "failure_codes": ["MISSING_TARGET_MEASURE", "NEEDS_SEMANTIC_TRANSLATION"]},
    ]}
    result = actions({"decisions": [applied]}, scorecard_evaluation=stale)
    assert result["blocking_count"] == 0


def test_a_rebuild_reopens_applied_edits_and_keeps_accepted_decisions(tmp_path):
    from datasource_semantic_migration.decisions import mapping_target_tables, reopen_after_rebuild

    save_decisions(tmp_path, {"schema_version": "1.0", "decisions": [
        {"id": "max", "status": "APPLIED", "operation": {"op": "set_measure_expression", "measure": "M", "before": "SUM(x)", "after": "MAX(x)"}},
        {"id": "keep", "status": "DECIDED", "operation": None},
    ]})
    assert reopen_after_rebuild(tmp_path) == 1
    statuses = [(entry["id"], entry["status"]) for entry in load_decisions(tmp_path)["decisions"]]
    assert statuses == [("max", "DECIDED"), ("keep", "DECIDED")] and reopen_after_rebuild(tmp_path) == 0
    mapping = {"table_mappings": [{"target": {"table": "c.s.b"}}, {"target": {"table": "c.s.a"}}, {"target": {"table": "c.s.a"}}]}
    assert mapping_target_tables(mapping) == ["c.s.a", "c.s.b"]
