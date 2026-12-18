"""People's decisions on action items, and the exact Metric View edits they ask for.

A group's decisions live in groups/<group>/decisions.json, next to metric-view.yaml. The App writes them as the
signed-in user; the repair Job, in decisions mode, applies their edits exactly as written and records the outcome.

A decision answers one action item. It names the item's kind and measure names (not its title or wording, which
change between runs), the option picked, the edit when the option makes one, a note, and who decided when. Items
are matched by kind and name, so a decision still applies when items are merged or split differently later.

A decision whose option is work done outside the workflow (outside: rename a calculation in Tableau, map a table,
include a table in the extract) keeps its item open, waiting on that person, until a later run no longer reports it.
Decisions carry into the next run of the same inputs (carry_forward), so nothing decided is decided twice.

A decision may ask Genie Code to build or fix its fields (op genie_draft). Repair and recheck applies what Genie
Code changes in those fields, like any edit: it stays only if every number that matched before still matches. The
decision then records Genie Code's edits (genie_edits), so Undo puts the fields back as they were. When Genie Code
builds only some of a request's fields, the others get a decision of their own, UNCHANGED, and stay open.

Decision status:
* DECIDED: nothing to apply (accepted as it is), an edit or Genie Code request waiting for "Repair and recheck",
  or work outside;
* APPLIED: the repair Job deployed the edit (or Genie Code's) and the numbers that matched before still match;
* UNCHANGED: Genie Code tried the request and changed none of its fields; the item stays open, and asking again
  needs a note saying what to do differently;
* ROLLED_BACK: the edit broke a measure that matched before, so the previous Metric View was restored;
* STALE: the edit no longer fits the Metric View as written (it changed since, or the new name is taken), with
  the reason;
* DRAFT_READY: written by earlier versions (a Genie Code suggestion for a person to use); it waits for Repair and
  recheck again, which now applies Genie Code's fix;
* REVERTED: a later decision on the item replaced this applied edit, and Repair and recheck put the Metric View
  back as it was before it.

A person can change a decision or undo it (option "undo") at any time. A changed or undone decision on an edit that
was applied waits for "Repair and recheck", which first reverts that edit (from what it replaced, or the field as
the repair run's Metric View held it before removing it), then applies the new decision's edit, if any.

Repair and recheck runs only what the App shows: a waiting decision whose item the review no longer lists (a rebuild
replaced the item) is set aside, not run (set_aside_unlisted).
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
EDIT_OPS = {"set_measure_expression", "add_measure", "add_dimension", "remove_field", "rename_measure", "set_filter"}
# A request for Genie Code to draft a fix; never deployed without a person using the draft.
GENIE_DRAFT = "genie_draft"
# A table the Metric View reads that a person approved in step 3; not a Metric View edit (approve_tables applies it).
APPROVE_TABLE = "approve_table"
OPEN_STATUSES = {"DECIDED"}
# Genie Code tried a request and changed none of its fields.
UNCHANGED = "UNCHANGED"
# Only in the copy Repair and recheck works from: a waiting decision whose item the review no longer lists.
SET_ASIDE = "SET_ASIDE"
# The option of a decision that withdraws the item's previous one: the item opens again.
UNDO = "undo"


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


def is_undo(decision: dict[str, Any]) -> bool:
    return decision.get("option_id") == UNDO


def resolves_item(decision: dict[str, Any]) -> bool:
    """Whether a decision settles its item: accepted as it is, or an edit that was applied. Work outside the workflow
    does not: the item stays open until a later run no longer reports it. Nor does an undo: the item opens again."""
    if is_undo(decision):
        return False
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
    """After a group is built again (a changed mapping), its applied edits, Genie Code's included, wait for Repair and
    recheck again: the new Metric View does not have them. Accepted decisions stay settled. Returns the number of
    edits reopened."""
    document = load_decisions(group_path)
    reopened = 0
    for decision in document["decisions"]:
        if decision.get("status") == "APPLIED" and ((decision.get("operation") or {}).get("op") in EDIT_OPS or decision.get("genie_edits")):
            decision.pop("genie_edits", None)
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
    edits wait for Repair and recheck again, since this run's Metric View was built anew; Genie Code requests and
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


def _item_key(decision: dict[str, Any]) -> str:
    """The item a decision answers; a decision without one stands alone."""
    return str(decision.get("item_id") or f"#{decision.get('id')}")


def latest_by_item(document: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The latest decision for each item, in the order they were made: a changed decision replaces the earlier one."""
    latest: dict[str, dict[str, Any]] = {}
    for decision in (document or {}).get("decisions", []):
        latest.pop(_item_key(decision), None)
        latest[_item_key(decision)] = decision
    return list(latest.values())


def superseded_edit(document: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any] | None:
    """The applied edit a later decision on the same item replaces, which Repair and recheck reverts first."""
    earlier = []
    for entry in document.get("decisions", []):
        if entry is decision:
            break
        if _item_key(entry) == _item_key(decision):
            earlier.append(entry)
    for entry in reversed(earlier):
        if entry.get("status") == "REVERTED":
            return None
        if entry.get("status") == "APPLIED" and ((entry.get("operation") or {}).get("op") in EDIT_OPS or entry.get("genie_edits")):
            return entry
    return None


def pending_edits(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Latest decisions that wait for "Repair and recheck": an edit not applied yet, or a change or undo of an edit
    that was applied (which Repair and recheck reverts)."""
    return [
        decision for decision in latest_by_item(document)
        if decision.get("status") in OPEN_STATUSES
        and ((decision.get("operation") or {}).get("op") in EDIT_OPS or superseded_edit(document, decision))
    ]


def pending_table_approvals(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Latest answers "Yes, use this table" not applied yet: a table the Metric View reads that nobody approved in
    step 2, which a person approved in step 3."""
    return [
        decision for decision in latest_by_item(document)
        if decision.get("status") in OPEN_STATUSES and (decision.get("operation") or {}).get("op") == APPROVE_TABLE
    ]


def approve_tables(manifest: dict[str, Any], mapping: dict[str, Any], approvals: list[dict[str, Any]]) -> list[str]:
    """Add each approved table to the group's tables (``manifest["target_tables"]``) and its mapping, with a row like
    a step 2 choice that records who approved it; returns the IDs of the approvals applied."""
    targets = list(manifest.get("target_tables") or [])
    rows = mapping.setdefault("table_mappings", [])
    applied = []
    for decision in approvals:
        table = str((decision.get("operation") or {}).get("table") or "").strip()
        if not table:
            continue
        if table.casefold() not in {target.casefold() for target in targets}:
            targets.append(table)
        if not any(str((row.get("target") or {}).get("table") or "").casefold() == table.casefold() for row in rows):
            rows.append({
                "source": {"table": table},
                "target": {"table": table},
                "match": {"outcome": "chosen", "how": "approved_in_review", "provisional": False,
                          "chosen_by": decision.get("decided_by")},
            })
        applied.append(str(decision.get("id")))
    manifest["target_tables"] = sorted(targets)
    return applied


def genie_requests(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Latest decisions asking Genie Code to build or fix their fields, also a suggestion earlier versions left for
    a person (DRAFT_READY): Repair and recheck now applies Genie Code's fix."""
    return [
        decision for decision in latest_by_item(document)
        if decision.get("status") in OPEN_STATUSES | {"DRAFT_READY"}
        and (decision.get("operation") or {}).get("op") == GENIE_DRAFT
    ]


def set_aside_unlisted(document: dict[str, Any], action_groups: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The decisions Repair and recheck works from, and the waiting ones it sets aside: an edit or Genie Code request
    whose item the group's review (action_groups, built now) no longer lists, as when a rebuild replaced the item.

    The App does not show such a decision, so it is not run and Genie Code does not follow it. A decision is listed
    by its item's id, or when the review shows it on an item (matched by name). decisions.json is not changed: a
    decision set aside runs again once a run lists its item again.
    """
    entries = [item for group in action_groups.get("groups") or [] for item in group.get("items") or []]
    entries += list(action_groups.get("decided") or [])
    items = {str(entry["id"]) for entry in entries if entry.get("id")}
    shown = {str(entry["decision"]["id"]) for entry in entries if (entry.get("decision") or {}).get("id")}
    working = copy.deepcopy(document)
    waiting = {id(decision): decision for decision in pending_edits(working) + genie_requests(working)}.values()
    set_aside = [
        decision for decision in waiting
        if str(decision.get("item_id")) not in items and str(decision.get("id")) not in shown
    ]
    for decision in set_aside:
        decision["status"] = SET_ASIDE
    return working, set_aside


def inverse_operation(decision: dict[str, Any]) -> dict[str, Any]:
    """The edit that puts back what an applied decision changed; ValueError when it cannot be told.

    A removed field comes back as the repair run's Metric View held it before removing it (candidate-before.yaml
    in the run's attempt folder), with its display name, format, and comment.
    """
    operation = decision.get("operation") or {}
    op = operation.get("op")
    if op == "set_measure_expression":
        return {"op": op, "measure": operation.get("measure"), "before": operation.get("after"), "after": operation.get("before")}
    if op == "set_filter":
        return {"op": op, "before": operation.get("after") or "", "after": operation.get("before") or ""}
    if op == "rename_measure":
        return {"op": op, "measure": operation.get("after_name"), "after_name": operation.get("measure")}
    if op == "add_measure":
        return {"op": "remove_field", "name": operation.get("measure"), "before": operation.get("after")}
    if op == "add_dimension":
        return {"op": "remove_field", "name": operation.get("name"), "before": operation.get("after")}
    if op == "remove_field":
        import yaml

        attempt = (decision.get("applied_by_run") or {}).get("attempt_dir")
        before = Path(str(attempt)) / "candidate-before.yaml" if attempt else None
        snapshot = yaml.safe_load(before.read_text(encoding="utf-8")) if before and before.is_file() else None
        for section in ("measures", "dimensions"):
            for position, item in enumerate((snapshot or {}).get(section) or []):
                if isinstance(item, dict) and item.get("name") == operation.get("name"):
                    return {"op": "restore_field", "section": section, "item": item, "position": position}
        raise ValueError(f"The Metric View from before {operation.get('name')} was removed is not kept, so it cannot be put back")
    raise ValueError(f"An edit of kind {op} cannot be reverted")


def inverse_operations(decision: dict[str, Any]) -> list[dict[str, Any]]:
    """The edits that put back what an applied decision changed. For Genie Code's edits (genie_edits), each field
    is removed as Genie Code left it, and the field it replaced, if any, is put back as it was."""
    if not decision.get("genie_edits"):
        return [inverse_operation(decision)]
    steps = []
    for edit in reversed(decision["genie_edits"]):
        steps.append({"op": "remove_field", "name": edit["name"], "before": (edit.get("after") or {}).get("expr")})
        if edit.get("before"):
            steps.append({"op": "restore_field", "section": edit["before_section"], "item": edit["before"],
                          "position": edit.get("position") or 0})
    return steps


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
        # A changed or undone decision first puts back the applied edit it replaces, then makes its own edit.
        steps = []
        try:
            replaced = superseded_edit(document, decision)
            if replaced:
                steps.extend({**step, "decision_id": decision.get("id"), "reverts": replaced.get("id")} for step in inverse_operations(replaced))
            if (decision.get("operation") or {}).get("op") in EDIT_OPS:
                steps.append({**decision["operation"], "decision_id": decision.get("id")})
            working = apply_metric_patch(working, {"operations": steps})
        except ValueError as error:
            stale[str(decision.get("id"))] = str(error)
            continue
        operations.extend(steps)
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


def field_changes(base: dict[str, Any], candidate: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each measure or dimension the candidate adds or changes compared with base, by name key: its name, the field
    after, and the field before with its section and position (none when it is new)."""
    def fields(document: dict[str, Any]) -> dict[str, tuple[str, int, dict[str, Any]]]:
        return {
            _name_key(item.get("name")): (section, position, item)
            for section in ("measures", "dimensions")
            for position, item in enumerate(document.get(section) or [])
            if isinstance(item, dict) and item.get("name")
        }

    old, new = fields(base), fields(candidate)
    changes = {}
    for key, (_section, _position, item) in new.items():
        before = old.get(key)
        if before is None or before[2] != item:
            changes[key] = {
                "name": item["name"], "after": item,
                "before": before[2] if before else None,
                "before_section": before[0] if before else None,
                "position": before[1] if before else None,
            }
    return changes


def genie_result(names: list[str], base: dict[str, Any], candidate: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[str]]:
    """What Genie Code's candidate did with a request's fields: its edits to them, and the names it left as they
    were (all of them without a candidate). A name listing several fields ("A, B") counts by its parts."""
    changes = field_changes(base, candidate) if candidate else {}
    edits: list[dict[str, Any]] = []
    left: list[str] = []
    for name in names:
        parts = [name] if _name_key(name) in changes else [part for part in str(name).split(",") if part.strip()]
        found = [changes[_name_key(part)] for part in parts if _name_key(part) in changes]
        edits.extend(edit for edit in found if edit not in edits)
        if not found:
            left.append(name)
    return edits, left


def record_outcome(
    document: dict[str, Any],
    *,
    applied: list[str],
    rolled_back: list[str],
    stale: dict[str, str],
    run: dict[str, Any],
    reverted: list[str] = (),
    genie: dict[str, tuple[list[dict[str, Any]], list[str]]] | None = None,
) -> dict[str, Any]:
    """The decisions document with this repair run's outcome on each decision it acted on. reverted are applied
    edits a later decision replaced, which this run put back. genie is genie_result for each Genie Code request:
    one Genie Code changed nothing in is UNCHANGED; one it changed is APPLIED with its edits, and the names it left
    as they were get a decision of their own (UNCHANGED, split_from), so their item stays open."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    updated = copy.deepcopy(document)
    genie = genie or {}
    recorded = []
    for decision in updated.get("decisions", []):
        recorded.append(decision)
        identifier = decision.get("id")
        if identifier in genie and identifier not in rolled_back:
            decision.pop("draft", None)  # A suggestion earlier versions saved.
            edits, left = genie[identifier]
            if not edits:
                decision.update(status=UNCHANGED, applied_at=now, applied_by_run=run)
                continue
            if left:
                operation = decision.get("operation") or {}
                recorded.append({
                    **{key: value for key, value in decision.items() if key not in {"genie_edits", "reopened_by_rebuild"}},
                    "id": f"{identifier}-not-built", "item_id": item_id(str(decision.get("kind")), left), "names": left,
                    "operation": {**operation, "measures": left}, "status": UNCHANGED, "split_from": identifier,
                    "applied_at": now, "applied_by_run": run,
                })
                built = [name for name in decision.get("names") or [] if name not in left]
                decision["names"] = built
                if decision.get("operation"):
                    decision["operation"] = {**decision["operation"], "measures": built}
            decision.update(status="APPLIED", genie_edits=edits, applied_at=now, applied_by_run=run)
        elif identifier in reverted:
            decision.update(status="REVERTED", reverted_at=now, reverted_by_run=run)
        elif identifier in applied:
            decision.update(status="APPLIED", applied_at=now, applied_by_run=run)
        elif identifier in rolled_back:
            decision.update(status="ROLLED_BACK", applied_at=now, applied_by_run=run)
        elif identifier in stale:
            decision.update(status="STALE", not_applied_reason=stale[identifier], applied_at=now, applied_by_run=run)
    updated["decisions"] = recorded
    return updated


def decisions_for_genie(document: dict[str, Any] | None) -> list[dict[str, Any]]:
    """People's decisions on the group's review items, as Genie Code reads them in a repair request: the fields, the
    answer, the person's note, the edit when there is one, and where it stands. An undone decision is left out: its
    item is open again. So is one set aside: its item is no longer listed."""
    rules = []
    for decision in latest_by_item(document):
        if is_undo(decision) or decision.get("status") in {"REVERTED", SET_ASIDE}:
            continue
        rules.append({
            "fields": list(decision.get("names") or []),
            "item_kind": decision.get("kind"),
            "answer": decision.get("label"),
            "note": decision.get("note") or "",
            "status": decision.get("status"),
            **({"edit": decision["operation"]} if decision.get("operation") else {}),
        })
    return rules


def kept_fields(document: dict[str, Any] | None) -> set[str]:
    """Fields (name keys) a person settled without an edit: kept as they are, left out, or accepted unchecked."""
    return {
        _name_key(name)
        for decision in latest_by_item(document)
        if not is_undo(decision) and decision.get("status") == "DECIDED"
        and not decision.get("operation") and not decision.get("outside")
        for name in decision.get("names") or []
    }


def respect_decisions(evaluation: dict[str, Any], document: dict[str, Any] | None) -> dict[str, Any]:
    """The evaluation with every field a person settled routed to no repair: neither the code's rewrites nor Genie
    Code change a measure a person decided to keep (decisions carry over into a rebuilt group)."""
    kept = kept_fields(document)
    if not kept:
        return evaluation

    def settled(card: dict[str, Any]) -> dict[str, Any]:
        names = {_name_key(card.get("source_name")), _name_key(card.get("target_name"))} - {""}
        return {**card, "repair_route": "NONE", "kept_by_person": True} if names & kept else card

    return {
        **evaluation,
        "scorecards": [settled(card) for card in evaluation.get("scorecards") or []],
        "blocking_findings": [settled(card) for card in evaluation.get("blocking_findings") or []],
    }


def field_formulas(datasource_irs: list[dict[str, Any]]) -> dict[str, str]:
    """Each Tableau calculation's formula by name key, from the group's datasource definitions."""
    return {
        _name_key(calculation.get("name")): str(calculation["formula"])
        for ir in datasource_irs for calculation in ir.get("calculations") or []
        if calculation.get("name") and calculation.get("formula")
    }
