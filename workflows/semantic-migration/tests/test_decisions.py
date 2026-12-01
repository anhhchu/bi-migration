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
