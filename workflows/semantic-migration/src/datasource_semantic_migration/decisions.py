"""People's decisions on action items, and the exact Metric View edits they ask for.

A group's decisions live in groups/<group>/decisions.json, next to metric-view.yaml. The App writes them as the
signed-in user; the repair Job, in decisions mode, applies their edits exactly as written and records the outcome.

A decision answers one action item. It names the item's kind and measure names (not its title or wording, which
change between runs), the option picked, the edit when the option makes one, a note, and who decided when. Items
are matched by kind and name, so a decision still applies when items are merged or split differently later.

A decision whose option is work done outside the workflow (outside: rename a calculation in Tableau, map a table,
include a table in the extract) keeps its item open, waiting on that person, until a later run no longer reports it.
Decisions carry into the next run of the same inputs (carry_forward), so nothing decided is decided twice.

Decision status:
* DECIDED: nothing to apply (accepted as it is), an edit waiting for "Repair and recheck", or work outside;
* APPLIED: the repair Job deployed the edit and the numbers that matched before still match;
* ROLLED_BACK: the edit broke a measure that matched before, so the previous Metric View was restored;
* STALE: the edit no longer fits the Metric View as written (it changed since, or the new name is taken), with
  the reason;
* DRAFT_READY: Genie Code drafted a fix, waiting for a person to use it (or not).
"""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DECISIONS_FILE = "decisions.json"
# Edits a decision can make to a Metric View, applied by metric_repair.apply_metric_patch.
EDIT_OPS = {"set_measure_expression", "add_measure", "remove_field", "rename_measure", "set_filter"}
# A request for Genie Code to draft a fix; never deployed without a person using the draft.
GENIE_DRAFT = "genie_draft"
OPEN_STATUSES = {"DECIDED"}


def item_id(kind: str, names: list[str]) -> str:
    """A stable id for an action item: its kind and names, not its wording."""
    key = kind + "\n" + "\n".join(sorted(name.strip().casefold() for name in names))
    return f"{kind}-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:10]}"


def empty_document() -> dict[str, Any]:
    return {"schema_version": "1.0", "decisions": []}


def load_decisions(group_path: str | Path) -> dict[str, Any]:
    """groups/<group>/decisions.json, or an empty document when nobody has decided anything yet."""
    path = Path(group_path) / DECISIONS_FILE
    if not path.is_file():
        return empty_document()
    document = json.loads(path.read_text(encoding="utf-8")) or {}
    return {**empty_document(), **document, "decisions": list(document.get("decisions") or [])}


def save_decisions(group_path: str | Path, document: dict[str, Any]) -> None:
    path = Path(group_path) / DECISIONS_FILE
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _name_key(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def decided_names(document: dict[str, Any] | None) -> dict[tuple[str, str], dict[str, Any]]:
    """The latest decision for each (kind, name); later entries replace earlier ones."""
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for decision in (document or {}).get("decisions", []):
        for name in decision.get("names") or []:
            result[(str(decision.get("kind")), _name_key(name))] = decision
    return result


def decision_for(item: dict[str, Any], decided: dict[tuple[str, str], dict[str, Any]]) -> dict[str, Any] | None:
    """The decision covering every name of an item, when one decision covers them all."""
    names = item.get("names") or [item.get("title")]
    found = [decided.get((str(item.get("kind")), _name_key(name))) for name in names]
    if not found or any(entry is None for entry in found):
        return None
    first = found[0]
    return first if all(entry is first for entry in found) else None


def resolves_item(decision: dict[str, Any]) -> bool:
    """Whether a decision settles its item: accepted as it is, or an edit that was applied. Work outside the workflow
    does not: the item stays open until a later run no longer reports it."""
    if decision.get("status") == "APPLIED":
        return True
    return decision.get("status") == "DECIDED" and not decision.get("operation") and not decision.get("outside")


def removed_by_decision(document: dict[str, Any] | None, patch: dict[str, Any] | None = None) -> set[str]:
    """Fields people removed from the Metric View: applied remove_field decisions, and those in the patch being applied."""
    names = {
        str((decision.get("operation") or {}).get("name"))
        for decision in latest_decisions(document)
        if decision.get("status") == "APPLIED" and (decision.get("operation") or {}).get("op") == "remove_field"
    }
    return names | intended_changes(patch or {})[0]


def reopen_after_rebuild(group_path: str | Path) -> int:
    """After a group is built again (a changed mapping), its applied edits wait for Repair and recheck again: the new
    Metric View does not have them. Accepted decisions stay settled. Returns the number of edits reopened."""
    document = load_decisions(group_path)
    reopened = 0
    for decision in document["decisions"]:
        if decision.get("status") == "APPLIED" and (decision.get("operation") or {}).get("op") in EDIT_OPS:
            decision.update(status="DECIDED", reopened_by_rebuild=True)
            reopened += 1
    if reopened:
        save_decisions(group_path, document)
    return reopened


def mapping_target_tables(mapping: dict[str, Any]) -> list[str]:
    """The Databricks tables a group mapping maps, sorted; the tables its Metric View may read."""
    return sorted({
        str((entry.get("target") or {}).get("table")) for entry in (mapping or {}).get("table_mappings") or []
        if (entry.get("target") or {}).get("table")
    })


def latest_decisions(document: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Each decision that is still the latest for at least one of its names."""
    latest = {id(decision): decision for decision in decided_names(document).values()}
    return list(latest.values())


def carry_forward(group_path: str | Path) -> dict[str, Any] | None:
    """Copy the decisions of the newest earlier run of the same inputs into this group, when it has none yet.

    Runs are folders of runs/, each with manifest.json (input.input_volume_path, created_at); a group is the same
    when its folder has the same name. Accepted decisions and work outside the workflow carry over as they are;
    edits wait for Repair and recheck again, since this run's Metric View was built anew; Genie Code drafts and
    edits that were not kept are left behind. Returns the document written, or None.
    """
    group_path = Path(group_path)
    if (group_path / DECISIONS_FILE).is_file():
        return None
    run_root = group_path.parents[1]
    manifest_path = run_root / "manifest.json"
    if not manifest_path.is_file() or not run_root.parent.is_dir():
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    inputs, created = (manifest.get("input") or {}).get("input_volume_path"), str(manifest.get("created_at") or "")
    earlier = []
    for other in run_root.parent.iterdir():
        found = other / "groups" / group_path.name / DECISIONS_FILE
        other_manifest = other / "manifest.json"
        if other == run_root or not found.is_file() or not other_manifest.is_file():
            continue
        details = json.loads(other_manifest.read_text(encoding="utf-8"))
        if (details.get("input") or {}).get("input_volume_path") == inputs and str(details.get("created_at") or "") < created:
            earlier.append((str(details.get("created_at") or ""), other))
    if not earlier:
        return None
    _, source = max(earlier)
    carried = []
    for decision in load_decisions(source / "groups" / group_path.name)["decisions"]:
        op = (decision.get("operation") or {}).get("op")
        if op == GENIE_DRAFT or decision.get("status") in {"ROLLED_BACK", "STALE", "DRAFT_READY"}:
            continue
        entry = {key: value for key, value in decision.items() if key not in {"applied_at", "applied_by_run", "not_applied_reason", "draft"}}
        carried.append({**entry, "status": "DECIDED", "carried_from": source.name})
    if not carried:
        return None
    document = {**empty_document(), "decisions": carried}
    save_decisions(group_path, document)
    return document


def pending_edits(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Decisions whose Metric View edit waits for "Repair and recheck"."""
    return [
        decision for decision in document.get("decisions", [])
        if decision.get("status") in OPEN_STATUSES and (decision.get("operation") or {}).get("op") in EDIT_OPS
    ]


def genie_requests(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Decisions asking Genie Code to draft a fix."""
    return [
        decision for decision in document.get("decisions", [])
        if decision.get("status") in OPEN_STATUSES and (decision.get("operation") or {}).get("op") == GENIE_DRAFT
    ]


def decision_patch(document: dict[str, Any], metric_view: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """The patch of every pending edit, in decision order, and why each edit that does not fit was left out.

    Each edit is checked against the Metric View as it is now (the measure exists, its expression is still the one
    the person saw); an edit that does not match is left out and reported stale rather than guessed.
    """
    from .metric_repair import apply_metric_patch, document_hash

    working = copy.deepcopy(metric_view)
    operations: list[dict[str, Any]] = []
    stale: dict[str, str] = {}
    for decision in pending_edits(document):
        operation = {**decision["operation"], "decision_id": decision.get("id")}
        try:
            working = apply_metric_patch(working, {"operations": [operation]})
        except ValueError as error:
            stale[str(decision.get("id"))] = str(error)
            continue
        operations.append(operation)
    return {
        "schema_version": "1.0",
        "patch_id": document_hash({"candidate": document_hash(metric_view), "operations": operations})[:24],
        "target": "METRIC_VIEW",
        "operations": operations,
        "preconditions": [{"metric_view_hash": document_hash(metric_view)}],
        "expected_test_ids": [operation.get("measure") for operation in operations if operation.get("measure")],
        "confidence": 1.0 if operations else 0.0,
        "provenance": {"generator": "people's decisions"},
    }, stale


def intended_changes(patch: dict[str, Any]) -> tuple[set[str], dict[str, str]]:
    """Measures a person removed, and old name -> new name for renames: not regressions when they go."""
    removed = {str(op["name"]) for op in patch.get("operations", []) if op.get("op") == "remove_field"}
    renamed = {str(op["measure"]): str(op["after_name"]) for op in patch.get("operations", []) if op.get("op") == "rename_measure"}
    return removed, renamed


def draft_changes(base: dict[str, Any], draft: dict[str, Any]) -> dict[str, Any]:
    """What a Genie Code draft changes: per-measure expressions a person can take one by one, and anything else.

    Only measure expressions are offered as edits. A changed source, join, filter, or dimension changes every
    measure, so it is listed for the person to read but never applied from a draft.
    """
    before = {str(item.get("name")): str(item.get("expr", "")).strip() for item in base.get("measures", [])}
    after = {str(item.get("name")): str(item.get("expr", "")).strip() for item in draft.get("measures", [])}
    measures = [
        {"measure": name, "before": before.get(name), "after": expression}
        for name, expression in after.items()
        if before.get(name) != expression
    ]
    other = [
        key for key in sorted(set(base) | set(draft))
        if key != "measures" and base.get(key) != draft.get(key)
    ]
    return {"measures": measures, "other_changes": other}


def record_outcome(
    document: dict[str, Any],
    *,
    applied: list[str],
    rolled_back: list[str],
    stale: dict[str, str],
    drafts: dict[str, dict[str, Any]],
    run: dict[str, Any],
) -> dict[str, Any]:
    """The decisions document with this repair run's outcome on each decision it acted on."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    updated = copy.deepcopy(document)
    for decision in updated.get("decisions", []):
        identifier = decision.get("id")
        if identifier in applied:
            decision.update(status="APPLIED", applied_at=now, applied_by_run=run)
        elif identifier in rolled_back:
            decision.update(status="ROLLED_BACK", applied_at=now, applied_by_run=run)
        elif identifier in stale:
            decision.update(status="STALE", not_applied_reason=stale[identifier], applied_at=now, applied_by_run=run)
        elif identifier in drafts:
            decision.update(status="DRAFT_READY", draft=drafts[identifier], applied_at=now, applied_by_run=run)
    return updated
