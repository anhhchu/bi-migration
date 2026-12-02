import json

import yaml

from datasource_semantic_migration.report_refresh import current_group_review, rebuild_group_reports


def test_a_saved_decision_reaches_the_rebuilt_reports_and_run_index(tmp_path):
    group = tmp_path / "runs" / "1--2026-12-01T00-00Z" / "groups" / "orders"
    internal = group / "_internal"
    internal.mkdir(parents=True)
    (internal / "group-manifest.json").write_text(json.dumps({"group_id": "orders", "workflow_run_id": "1", "display_name": "Orders"}))
    (internal / "evaluation.json").write_text(json.dumps({
        "agent_result": {"measures_created": ["Returned"],
                         "approximations": [{"name": "Returned", "kind": "value", "detail": "true became Yes."}]},
    }))
    (internal / "final-result.json").write_text(json.dumps({"status": "PARTIAL", "metric_view_fqn": "main.bi.orders"}))
    (group / "metric-view.yaml").write_text(yaml.safe_dump({"measures": [{"name": "Returned", "expr": "MAX(returned)"}]}))
    # What Repair and recheck reads: the review as the App shows it, built without writing any report.
    shown = current_group_review(group)
    assert not (tmp_path / "runs" / "1--2026-12-01T00-00Z" / "reports").exists()
    before = rebuild_group_reports(group)
    assert shown["action_groups"] == before["action_groups"]
    item = next(entry for g in before["action_groups"]["groups"] for entry in g["items"] if entry["title"] == "Returned")

    (group / "decisions.json").write_text(json.dumps({"schema_version": "1.0", "decisions": [{
        "id": "d1", "item_id": item["id"], "kind": item["kind"], "names": item["names"], "option_id": item["options"][0]["id"],
        "label": item["options"][0]["label"], "operation": None, "note": "", "decided_by": "someone@example.com",
        "decided_at": "2026-12-01T00:00:00+00:00", "status": "DECIDED",
    }]}))
    after = rebuild_group_reports(group)

    assert [entry["title"] for entry in after["action_groups"]["decided"]] == ["Returned"]
    assert after["action_groups"]["review_count"] == before["action_groups"]["review_count"] - 1
    reports = tmp_path / "runs" / "1--2026-12-01T00-00Z" / "reports"
    assert "Decided" in (reports / "groups" / "orders" / "migration-review.html").read_text()
    assert json.loads((reports / "index.json").read_text())["groups"][0]["group_id"] == "orders"


def test_reports_written_before_options_carried_edits_still_render():
    # The run index renders every group's stored report, including ones written by older code.
    from datasource_semantic_migration.report_html import _action_items

    older = {
        "groups": [{"category": "decide", "label": "Confirm differences from Tableau", "owner": "Metric owner", "why_human": "x",
                    "blocking": False, "items": [{"title": "Region filter", "detail": "d", "what_to_do": "Pick one.",
                                                  "blocking": False, "options": ["Add the filter", "No filter needed"]}]}],
        "automatic": [], "dashboard_only": [], "blocking_count": 0, "review_count": 1,
    }
    assert "No filter needed" in _action_items(older, [])
