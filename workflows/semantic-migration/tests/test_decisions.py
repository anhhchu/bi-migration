import json

import pytest

from datasource_semantic_migration.action_items import build_action_groups
from datasource_semantic_migration.decisions import (
    UNDO,
    decision_patch,
    genie_requests,
    genie_result,
    intended_changes,
    load_decisions,
    record_outcome,
    resolves_item,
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
    keep_returned = decide(before, "Returned", 1)  # Keep it as it is.
    total_days = decide(before, "Days to Ship", 0)  # Fix it: total it with SUM.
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
    decision = decide(first, "Returned", 1)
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


def test_genie_codes_result_is_its_edits_to_the_requested_fields_and_the_names_it_left():
    candidate = {**VIEW, "source": "SELECT *, COUNT(*) OVER () AS total FROM main.gold.orders",
                 "measures": [{"name": "Days to Ship", "expr": "SUM(days_to_ship)"}, *VIEW["measures"][1:],
                              {"name": "Threshold", "expr": "MAX(total)"}],
                 "dimensions": [*VIEW["dimensions"], {"name": "Unasked", "expr": "region"}]}
    edits, left = genie_result(["Days to Ship", "Threshold", "Profit (bin)"], VIEW, candidate)
    assert [(edit["name"], (edit["before"] or {}).get("expr"), edit["after"]["expr"]) for edit in edits] == [
        ("Days to Ship", "AVG(days_to_ship)", "SUM(days_to_ship)"), ("Threshold", None, "MAX(total)"),
    ]
    assert left == ["Profit (bin)"]
    # A name listing several fields counts by its parts; without a candidate, every name is left as it was.
    assert [edit["name"] for edit in genie_result(["Days to Ship, Margin"], VIEW, candidate)[0]] == ["Days to Ship"]
    assert genie_result(["Days to Ship"], VIEW, None) == ([], ["Days to Ship"])


def test_the_repair_outcome_is_recorded_on_each_decision(tmp_path):
    from datasource_semantic_migration.decisions import item_id

    build = {"op": "genie_draft", "measures": ["Threshold", "Profit (bin)"]}
    document = {"schema_version": "1.0", "decisions": [
        {"id": "a", "status": "DECIDED", "operation": {"op": "remove_field", "name": "Returned"}},
        {"id": "b", "kind": "not_migrated", "names": ["Threshold", "Profit (bin)"], "status": "DECIDED", "operation": build},
        {"id": "c", "status": "DECIDED", "operation": None},
        # A suggestion an earlier version saved waits for Repair and recheck again.
        {"id": "d", "kind": "approximation", "names": ["Returned"], "status": "DRAFT_READY", "draft": {"measures": []},
         "operation": {"op": "genie_draft", "measures": ["Returned"]}},
    ]}
    assert [entry["id"] for entry in genie_requests(document)] == ["b", "d"]
    run = {"job_run_id": "1", "attempt_dir": "/Volumes/x"}
    threshold = {"name": "Threshold", "after": {"name": "Threshold", "expr": "MAX(total)"}, "before": None}
    updated = record_outcome(document, applied=["a"], rolled_back=[], stale={}, run=run,
                             genie={"b": ([threshold], ["Profit (bin)"]), "d": ([], ["Returned"])})
    # Genie Code built Threshold, not Profit (bin): that name gets a decision of its own and its item stays open.
    assert [(entry["id"], entry["status"], entry.get("names")) for entry in updated["decisions"]] == [
        ("a", "APPLIED", None), ("b", "APPLIED", ["Threshold"]),
        ("b-not-built", "UNCHANGED", ["Profit (bin)"]), ("c", "DECIDED", None), ("d", "UNCHANGED", ["Returned"]),
    ]
    split = updated["decisions"][2]
    assert split["item_id"] == item_id("not_migrated", ["Profit (bin)"]) and split["operation"]["measures"] == ["Profit (bin)"]
    assert updated["decisions"][1]["genie_edits"] == [threshold] and "draft" not in updated["decisions"][4]
    assert document["decisions"][0]["status"] == "DECIDED"
    # Rolled back with the run: the requests Genie Code changed fields for are not kept.
    rolled = record_outcome(document, applied=[], rolled_back=["a", "b"], stale={}, run=run,
                            genie={"b": ([threshold], ["Profit (bin)"]), "d": ([], ["Returned"])})
    assert [entry["status"] for entry in rolled["decisions"]] == ["ROLLED_BACK", "ROLLED_BACK", "DECIDED", "UNCHANGED"]
    save_decisions(tmp_path, updated)
    assert load_decisions(tmp_path)["decisions"][0]["applied_by_run"] == run
    assert load_decisions(tmp_path / "missing")["decisions"] == []


def test_work_outside_the_workflow_keeps_the_item_open_until_a_run_no_longer_reports_it():
    untranslated = [{"name": "patients", "reason": "column that does not exist in the approved target table daily_utilization"}]
    before = actions(business_untranslated=untranslated)
    # An answer earlier versions offered: a promise of work outside the workflow, saved with its outside flag.
    outside = {**decide(before, "patients", 1), "option_id": "i-will-map-a-table-or-column-for-it-then-propose",
               "label": "I will map a table or column for it, then propose again", "outside": True}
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


def test_repair_sets_aside_a_waiting_decision_whose_item_is_no_longer_listed():
    from datasource_semantic_migration.decisions import (
        decisions_for_genie,
        pending_edits,
        set_aside_unlisted,
    )

    def gone(id_, kind, name, label, operation, **extra):
        return {"id": id_, "item_id": f"{kind}-{name}", "kind": kind, "names": [name], "status": "DECIDED",
                "label": label, "operation": operation, **extra}

    total_days = decide(actions(), "Days to Ship", 0)  # An edit on an item the run still lists.
    document = {"decisions": [
        total_days,
        # Applied once, reopened by a rebuild whose run no longer reports the item.
        gone("g1", "not_compared", "Count of Customers", "Remove it", {"op": "remove_field", "name": "Count of Customers"},
             reopened_by_rebuild=True),
        # The rebuild replaced State Alias's item: its decisions, the earlier one included, wait on nothing listed.
        gone("g2", "not_migrated", "State Alias", "Make it read state_code", {"op": "add_dimension", "name": "State Alias", "after": "state_code"}),
        gone("g3", "not_migrated", "State Alias", "Adapt it", {"op": "genie_draft", "measures": ["State Alias"]}),
        # Undoing an applied removal whose item is gone: the review lists it, so it runs and puts Margin back.
        gone("a", "not_compared", "Margin", "Remove it", {"op": "remove_field", "name": "Margin"}, status="APPLIED"),
        gone("u", "not_compared", "Margin", "Undo", None, option_id=UNDO),
    ]}
    working, set_aside = set_aside_unlisted(document, actions(document))

    assert [decision["id"] for decision in set_aside] == ["g1", "g3"]
    assert [decision["id"] for decision in pending_edits(working)] == ["d-Days to Ship", "u"]
    assert genie_requests(working) == []
    assert [rule["fields"] for rule in decisions_for_genie(working)] == [["Days to Ship"]]
    # decisions.json is not changed: a later run that lists the item again runs the decision.
    assert [decision["status"] for decision in document["decisions"]] == ["DECIDED"] * 4 + ["APPLIED", "DECIDED"]
    # A decision the review shows on an item matched by name runs, whatever item id it was saved with.
    earlier_id = {"decisions": [{**total_days, "item_id": "value_mismatch-from-an-earlier-run"}]}
    assert set_aside_unlisted(earlier_id, actions(earlier_id))[1] == []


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
    # Saved without the outside flag, as earlier App versions did.
    older = {**decide(before, "patients", 1), "label": "I will map a table or column for it, then propose again"}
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


def test_a_changed_decision_replaces_the_earlier_one_before_repair():
    document = {"decisions": [
        {"id": "a", "item_id": "x", "status": "DECIDED",
         "operation": {"op": "set_measure_expression", "measure": "Sales", "before": "SUM(sales)", "after": "MAX(sales)"}},
        {"id": "b", "item_id": "x", "status": "DECIDED", "operation": None},
    ]}
    patch, stale = decision_patch(document, VIEW)
    # Only the latest decision counts: nothing was applied, so there is nothing to revert either.
    assert patch["operations"] == [] and stale == {}


def test_changing_or_undoing_an_applied_edit_reverts_it_first(tmp_path):
    attempt = tmp_path / "attempt-01"
    attempt.mkdir()
    before = {**VIEW, "dimensions": [{"name": "Returned", "expr": "CASE WHEN returned THEN 'Yes' END", "display_name": "Returned?"}]}
    (attempt / "candidate-before.yaml").write_text(json.dumps(before), encoding="utf-8")
    applied_max = {"id": "a", "item_id": "x", "status": "APPLIED",
                   "operation": {"op": "set_measure_expression", "measure": "Sales", "before": "SUM(sales)", "after": "MAX(sales)"}}
    applied_removal = {"id": "c", "item_id": "y", "status": "APPLIED", "applied_by_run": {"attempt_dir": str(attempt)},
                       "operation": {"op": "remove_field", "name": "Returned", "before": "CASE WHEN returned THEN 'Yes' END"}}
    view = apply_metric_patch(VIEW, {"operations": [applied_max["operation"], applied_removal["operation"]]})
    document = {"decisions": [
        applied_max,
        applied_removal,
        # Sales changed to another edit; Returned's removal undone.
        {"id": "b", "item_id": "x", "status": "DECIDED",
         "operation": {"op": "set_measure_expression", "measure": "Sales", "before": "SUM(sales)", "after": "SUM(net_sales)"}},
        {"id": "u", "item_id": "y", "status": "DECIDED", "option_id": UNDO, "operation": None},
    ]}
    patch, stale = decision_patch(document, view)
    assert stale == {}
    assert [(operation["op"], operation["decision_id"], operation.get("reverts")) for operation in patch["operations"]] == [
        ("set_measure_expression", "b", "a"), ("set_measure_expression", "b", None), ("restore_field", "u", "c"),
    ]
    patched = apply_metric_patch(view, patch)
    assert next(item for item in patched["measures"] if item["name"] == "Sales")["expr"] == "SUM(net_sales)"
    # The removed field comes back as it was, with its display name.
    assert patched["dimensions"] == before["dimensions"]

    recorded = record_outcome(document, applied=["b", "u"], rolled_back=[], stale={}, run={}, reverted=["a", "c"])
    assert [decision["status"] for decision in recorded["decisions"]] == ["REVERTED", "REVERTED", "APPLIED", "APPLIED"]
    # A later decision on Sales replaces the edit applied last; on Returned, the removal is already reverted.
    later = {**recorded, "decisions": [
        *recorded["decisions"],
        {"id": "d", "item_id": "x", "status": "DECIDED", "operation": None},
        {"id": "e", "item_id": "y", "status": "DECIDED", "operation": None},
    ]}
    assert [(operation["decision_id"], operation.get("reverts")) for operation in decision_patch(later, patched)[0]["operations"]] == [
        ("d", "b"),
    ]
    # An undo never settles its item: it opens again.
    assert not resolves_item(recorded["decisions"][3]) and resolves_item(recorded["decisions"][2])


def test_a_removal_whose_earlier_metric_view_was_not_kept_cannot_be_undone():
    document = {"decisions": [
        {"id": "c", "item_id": "y", "status": "APPLIED", "operation": {"op": "remove_field", "name": "Returned"}},
        {"id": "u", "item_id": "y", "status": "DECIDED", "option_id": UNDO, "operation": None},
    ]}
    view = apply_metric_patch(VIEW, {"operations": [{"op": "remove_field", "name": "Returned"}]})
    patch, stale = decision_patch(document, view)
    assert patch["operations"] == [] and "cannot be put back" in stale["u"]


def test_a_dimension_a_decision_adds_is_removed_by_undo():
    from datasource_semantic_migration.decisions import inverse_operation
    from datasource_semantic_migration.metric_repair import apply_metric_patch

    view = {"measures": [{"name": "Sales", "expr": "SUM(sales)"}], "dimensions": [{"name": "State", "expr": "c.state_code"}]}
    added = {"op": "add_dimension", "name": "State Alias", "after": "c.state_code"}
    changed = apply_metric_patch(view, {"operations": [added]})
    assert changed["dimensions"][-1] == {"name": "State Alias", "expr": "c.state_code"}
    assert apply_metric_patch(changed, {"operations": [inverse_operation({"operation": added})]}) == view
    import pytest
    with pytest.raises(ValueError):
        apply_metric_patch(changed, {"operations": [added]})  # The name is used now.


def test_after_genie_code_builds_some_fields_the_rest_stay_open_and_asking_again_needs_a_note():
    reason = "bin size not present in the parsed Tableau definition"
    left_out = [{"name": "Threshold", "reason": reason}, {"name": "Profit (bin)", "reason": reason}]
    before = actions(business_untranslated=left_out)
    build = decide(before, "2 items", 0)
    assert build["operation"]["op"] == "genie_draft" and build["operation"]["measures"] == ["Threshold", "Profit (bin)"]
    built_view = {**VIEW, "measures": [*VIEW["measures"], {"name": "Threshold", "expr": "MAX(sales)"}]}
    recorded = record_outcome({"decisions": [build]}, applied=[], rolled_back=[], stale={}, run={},
                              genie={build["id"]: genie_result(build["names"], VIEW, built_view)})
    repair = {"status": "DECISIONS_APPLIED", "mode": "decisions", "genie_note": "Built Threshold. Profit (bin) has no bin size."}
    after = actions(recorded, business_untranslated=left_out, metric_view=built_view, repair=repair)

    # Threshold is built: listed with the decision that built it, to undo. Profit (bin) stays open, tried.
    assert [(entry["title"], entry["decision"]["status"]) for entry in after["decided"]] == [("Threshold", "APPLIED")]
    open_item = item(after, "Profit (bin)")
    assert open_item["decision"]["status"] == "UNCHANGED"
    genie_answer = next(option for option in open_item["options"] if option["operation"]["op"] == "genie_draft")
    assert (genie_answer["label"], genie_answer["needs"]) == ("Yes, build it: tell Genie Code how", "note")
    assert after["genie_note"] == "Built Threshold. Profit (bin) has no bin size."
    # Tried in the automatic repair (its note): asking again needs a note too. Built there: handled automatically.
    automatic_run = {"status": "READY", "genie_notes": [
        {"field": "Profit (bin)", "result": "could_not", "note": "No bin size."},
        {"field": "Threshold", "result": "built", "note": "Built as a measure."},
    ]}
    automatic = actions(business_untranslated=left_out, metric_view=built_view, repair=automatic_run)
    assert item(automatic, "Profit (bin)")["options"][0]["label"] == "Yes, build it: tell Genie Code how"
    assert ("Threshold", "Genie Code built it in the Metric View.") in [(entry["title"], entry["detail"]) for entry in automatic["automatic"]]
    assert automatic["genie_note"] is None


def test_undoing_genie_codes_fix_puts_its_fields_back_as_they_were():
    base = {"measures": [{"name": "Sales", "expr": "SUM(sales)"}],
            "dimensions": [{"name": "State", "expr": "state_province"}, {"name": "State Alias", "expr": "state_code"}]}
    fixed = {**base, "dimensions": [base["dimensions"][0], {"name": "State Alias", "expr": "upper(state_code)", "comment": "x"},
                                    {"name": "Region", "expr": "region"}]}
    edits, left = genie_result(["State Alias", "Region"], base, fixed)
    assert left == []
    document = {"decisions": [
        {"id": "g", "item_id": "x", "status": "APPLIED", "operation": {"op": "genie_draft"}, "genie_edits": edits},
        {"id": "u", "item_id": "x", "status": "DECIDED", "option_id": UNDO, "operation": None},
    ]}
    patch, stale = decision_patch(document, fixed)
    assert stale == {} and {operation["reverts"] for operation in patch["operations"]} == {"g"}
    # The changed dimension comes back as it was, in its place; the added one goes.
    assert apply_metric_patch(fixed, patch) == base


def test_genie_code_sees_every_latest_decision_and_repair_leaves_kept_fields_alone():
    from datasource_semantic_migration.decisions import (
        decisions_for_genie,
        field_formulas,
        kept_fields,
        respect_decisions,
    )

    def decision(id_, names, label, status="DECIDED", operation=None, **extra):
        return {"id": id_, "item_id": f"item-{names[0]}", "kind": "value_mismatch", "names": names, "label": label,
                "status": status, "operation": operation, "note": "", **extra}

    document = {"decisions": [
        decision("a", ["Sales"], "Fix it", operation={"op": "genie_draft", "measures": ["Sales"]}),
        decision("b", ["Sales"], "Keep it as it is"),  # Changed: the latest one counts.
        decision("c", ["Margin"], "Remove it", status="APPLIED", operation={"op": "remove_field", "name": "Margin"}),
        decision("d", ["Rank"], "No, leave it out"),
        decision("e", ["Rank"], "Undo: No, leave it out", option_id="undo"),  # Undone: open again.
        decision("f", ["Region"], "I will map it", outside=True),
    ]}
    assert [(rule["fields"], rule["answer"], rule["status"]) for rule in decisions_for_genie(document)] == [
        (["Sales"], "Keep it as it is", "DECIDED"),
        (["Margin"], "Remove it", "APPLIED"),
        (["Region"], "I will map it", "DECIDED"),
    ]
    assert decisions_for_genie(document)[1]["edit"] == {"op": "remove_field", "name": "Margin"}
    # Kept as it is: neither the code nor Genie Code repairs it. Work outside the workflow and undone items are not kept.
    assert kept_fields(document) == {"sales"}
    evaluation = {"needs_genie": True, "scorecards": [
        {"source_name": "Sales", "target_name": "Sales", "repair_route": "GENIE_PATCH"},
        {"source_name": "Profit", "target_name": "Profit", "repair_route": "GENIE_PATCH"},
    ]}
    evaluation["blocking_findings"] = list(evaluation["scorecards"])
    respected = respect_decisions(evaluation, document)
    assert [card["repair_route"] for card in respected["blocking_findings"]] == ["NONE", "GENIE_PATCH"]
    assert respect_decisions(evaluation, {"decisions": []}) is evaluation
    assert field_formulas([{"calculations": [{"name": "State Alias", "formula": "CASE [State] WHEN 'Alabama' THEN 'AL' END"}]}]) == {
        "state alias": "CASE [State] WHEN 'Alabama' THEN 'AL' END"
    }


def test_a_table_approved_in_step_3_joins_the_groups_tables_and_mapping():
    from datasource_semantic_migration.decisions import approve_tables, pending_table_approvals

    document = {"decisions": [
        {"id": "d1", "item_id": "lineage-1", "kind": "lineage", "names": ["main.gold.customers"], "status": "DECIDED",
         "operation": {"op": "approve_table", "table": "main.gold.customers"}, "decided_by": "ana@example.com"},
        {"id": "d2", "item_id": "measure-1", "kind": "measure", "names": ["Sales"], "status": "DECIDED",
         "operation": {"op": "remove_field", "name": "Sales"}},
    ]}
    manifest = {"target_tables": ["main.gold.orders"]}
    mapping = {"table_mappings": [{"source": {"table": "Orders"}, "target": {"table": "main.gold.orders"}}]}

    approvals = pending_table_approvals(document)
    applied = approve_tables(manifest, mapping, approvals)

    assert [decision["id"] for decision in approvals] == ["d1"]
    assert applied == ["d1"]
    assert manifest["target_tables"] == ["main.gold.customers", "main.gold.orders"]
    assert mapping["table_mappings"][-1]["match"] == {
        "outcome": "chosen", "how": "approved_in_review", "provisional": False, "chosen_by": "ana@example.com",
    }
    # Applying it again adds nothing twice.
    approve_tables(manifest, mapping, approvals)
    assert len(mapping["table_mappings"]) == 2
