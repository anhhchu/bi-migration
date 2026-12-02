import json

import yaml

from datasource_semantic_migration.repair_history import (
    describe,
    history_entry,
    history_for_report,
    load_history,
    matched_count,
    record_run,
    requesters,
    saved_runs,
)
from datasource_semantic_migration.report_refresh import current_group_review


def check(*statuses):
    return {"outcomes": [{"measure": f"m{index}", "status": status} for index, status in enumerate(statuses)]}


def url(run_id):
    return f"https://workspace/jobs/7/runs/{run_id}"


def test_each_run_is_one_plain_sentence():
    recheck = {"mode": "decisions", "decisions_applied": ["a"], "genie_asked": 6, "genie_built": ["b", "c"]}
    entry = history_entry(recheck, attempt_dir="/r/1/attempt-01", job_run_id="1", job_url=url("1"),
                          finished_at="2026-12-02T20:00:00+00:00", matched_before=156, matched_after=160)
    assert entry["summary"] == "Applied 1 edit(s), Genie Code changed fields for 2 of 6 request(s). 160 measures match (was 156)."
    undone = {**entry, "rolled_back": True, "rollback_reason": "NUMBER_REGRESSION", "stopped_matching": ["Sales"]}
    assert describe(undone) == "Undone: Sales stopped matching, so the Metric View was put back."
    automatic = {"mode": "automatic", "status": "UNRESOLVABLE_AUTOMATICALLY", "matched_after": 155, "matched_before": 155}
    assert describe(automatic) == "The rest is left for people. 155 measures match."
    assert describe({"mode": "decisions"}) == "Nothing to apply."
    # Earlier versions saved Genie Code's fixes as suggestions.
    assert describe({"mode": "decisions", "genie_suggested": 7}) == (
        "Genie Code suggested fixes for 7 request(s); suggestions were not applied."
    )
    assert matched_count(check("PASS_EXACT", "PASS_WITH_TOLERANCE", "NOT_COMPARABLE")) == 2 and matched_count(None) is None


def test_a_recorded_run_also_lists_the_saved_runs_and_replaces_the_apps_started_entry(tmp_path):
    earlier = tmp_path / "repair" / "runs" / "100" / "attempt-01"
    earlier.mkdir(parents=True)
    (earlier / "summary.json").write_text(json.dumps({"status": "UNRESOLVABLE_AUTOMATICALLY", "finished_at": "2026-12-01T00:00:00+00:00"}))
    (earlier / "parity-before.json").write_text(json.dumps(check("PASS_EXACT", "VALUE_MISMATCH")))
    (earlier / "parity-after.json").write_text(json.dumps(check("PASS_EXACT", "PASS_EXACT")))
    current = tmp_path / "repair" / "runs" / "200" / "attempt-01"
    current.mkdir(parents=True)
    summary = {"mode": "decisions", "decisions_applied": ["a"], "requested_by": "someone@example.com"}
    (current / "summary.json").write_text(json.dumps(summary))
    entry = history_entry(summary, attempt_dir=str(current), job_run_id="200", job_url=url("200"),
                          finished_at="2026-12-02T00:00:00+00:00", matched_before=2, matched_after=2)

    # The App wrote the run when it started it: the last step replaces that entry, keeping when it started.
    started = {"attempt_dir": str(current), "job_run_id": "200", "job_url": url("200"), "mode": "decisions",
               "status": "STARTED", "started_at": "2026-12-01T23:40:00+00:00"}
    assert describe(started).startswith("No result recorded")
    (tmp_path / "repair" / "history.json").write_text(json.dumps({"schema_version": "1.0", "runs": [started]}))
    history = record_run(tmp_path, entry, url)
    assert [(run["job_run_id"], run["job_url"], run["matched_after"]) for run in history["runs"]] == [
        ("100", url("100"), 2), ("200", url("200"), 2),
    ]
    assert history["runs"][1]["started_at"] == "2026-12-01T23:40:00+00:00" and "status" in history["runs"][1]
    # Recording the same run again replaces it; the report lists the newest first.
    record_run(tmp_path, {**entry, "edits_applied": 2}, url)
    shown = history_for_report(load_history(tmp_path))
    assert [run["job_run_id"] for run in shown] == ["200", "100"] and shown[0]["summary"].startswith("Applied 2 edit(s)")


def test_the_group_review_carries_the_repair_history(tmp_path):
    group = tmp_path / "runs" / "1--2026-12-01T00-00Z" / "groups" / "orders"
    internal = group / "_internal"
    (internal / "repair").mkdir(parents=True)
    (internal / "group-manifest.json").write_text(json.dumps({"group_id": "orders", "workflow_run_id": "1"}))
    (internal / "evaluation.json").write_text(json.dumps({"agent_result": {}}))
    (group / "metric-view.yaml").write_text(yaml.safe_dump({"measures": [{"name": "Sales", "expr": "SUM(sales)"}]}))
    entry = history_entry({"mode": "decisions"}, attempt_dir="/r/9/attempt-01", job_run_id="9", job_url=url("9"),
                          finished_at="2026-12-02T00:00:00+00:00", matched_before=None, matched_after=None)
    (internal / "repair" / "history.json").write_text(json.dumps({"schema_version": "1.0", "runs": [entry]}))
    assert [run["summary"] for run in current_group_review(group)["repair_history"]] == ["Nothing to apply."]


def test_before_any_run_records_history_the_report_lists_the_saved_runs_with_who_asked(tmp_path):
    group = tmp_path / "runs" / "1--2026-12-01T00-00Z" / "groups" / "orders"
    internal = group / "_internal"
    attempt = internal / "repair" / "runs" / "300" / "attempt-01"
    attempt.mkdir(parents=True)
    (attempt / "summary.json").write_text(json.dumps({"mode": "decisions", "decisions_applied": ["a"]}))
    (internal / "group-manifest.json").write_text(json.dumps({"group_id": "orders", "workflow_run_id": "1"}))
    (internal / "evaluation.json").write_text(json.dumps({"agent_result": {}}))
    (group / "metric-view.yaml").write_text(yaml.safe_dump({"measures": [{"name": "Sales", "expr": "SUM(sales)"}]}))
    decisions = {"decisions": [{"id": "a", "status": "APPLIED",
                                "applied_by_run": {"attempt_dir": str(attempt), "requested_by": "someone@example.com"}}]}
    (group / "decisions.json").write_text(json.dumps(decisions))
    assert requesters(decisions) == {str(attempt): "someone@example.com"}
    assert saved_runs(internal, url)[0]["requested_by"] is None
    shown = current_group_review(group)["repair_history"]
    assert [(run["job_run_id"], run["requested_by"], run["job_url"]) for run in shown] == [("300", "someone@example.com", None)]
    assert shown[0]["summary"] == "Applied 1 edit(s)."
