"""Apply the step 2 group answers: a datasource moved to another group or its own, a group renamed.

The answers sit beside the table answers in the run folder's ``decisions/grouping-and-tables.json``:

    {"placements": {"<datasource id>": {"group": "<group key>", "decided_by": "...", "decided_at": "..."}},
     "groups": {"<group key>": {"display_name": "Store operations", "new": true, "decided_by": "...", ...}}}

A group key is the folder name Propose gave the group (``step2_key`` in the groups index), or ``new-…`` for a group
made in step 2. The groups people see are worked out from Propose's grouping (``_internal/semantic-groups-proposed
.json``, never changed) and these answers, the same way here and in the App (server/table-choices.ts): a placed
datasource leaves the group Propose gave it and joins its new group as a main member; a group without a main
datasource is dropped. Before a build, the migration Job writes them: a changed group gets its folder, mapping,
manifest, and Metric View name written again, and a renamed group's folder and Metric View follow its new name.
Groups approved and built already never change.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .artifacts import write_json_artifact
from .semantic_groups import (
    DATASOURCE_KEYS,
    PROPOSED_GROUPING_FILE,
    _semantic_assets,
    semantic_hash_of,
    unique_slug,
    unplaced_entries,
    write_group,
)
from .table_mapping import load_table_mapping

# A group not built yet after the first approval, waiting for a later "Approve and build".
NOT_BUILT = "NOT_BUILT"
NOT_BUILT_STATUSES = {"LEFT_OUT", NOT_BUILT}
# What Propose writes in a group folder: a folder holding nothing else can be removed when its group changes.
PROPOSE_FILES = {"mapping.yaml", "_internal/group-manifest.json", "_internal/source-summary.json"}


def _read_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def group_key(entry: dict[str, Any]) -> str:
    return entry.get("step2_key") or entry["group_id"]


def proposed_grouping_from_index(groups_index: dict[str, Any]) -> dict[str, Any]:
    """Propose's grouping for runs proposed before it was saved: the index's groups, left-out datasources included."""
    groups = []
    datasources: dict[str, dict[str, Any]] = {}
    for entry in groups_index.get("groups") or []:
        manifest = _read_json(entry["group_manifest_path"])
        aside = manifest.get("left_out_datasources") or []
        members = [
            *(manifest.get("datasources") or []),
            *(item for item in aside if item.get("role", "datasources") == "datasources"),
        ]
        helpers = [
            *(manifest.get("supporting_datasources") or []),
            *(item for item in aside if item.get("role") == "supporting_datasources"),
        ]
        for member in [*members, *helpers]:
            datasources[member["datasource_id"]] = {key: member[key] for key in DATASOURCE_KEYS if key in member}
        groups.append(
            {
                "key": group_key(entry),
                "display_name": entry.get("display_name") or entry["group_id"],
                "domain": manifest.get("domain"),
                "confidence": manifest.get("grouping_confidence"),
                "rationale": manifest.get("grouping_rationale"),
                "members": [member["datasource_id"] for member in members],
                "helpers": [member["datasource_id"] for member in helpers],
            }
        )
    return {
        "schema_version": "1.0",
        "groups": groups,
        "unplaced": list(groups_index.get("unplaced_datasources") or []),
        "ungrouped": list(groups_index.get("ungrouped_datasources") or []),
        "datasources": datasources,
    }


def load_proposed_grouping(run_root: str | Path, groups_index: dict[str, Any]) -> dict[str, Any]:
    path = Path(run_root) / PROPOSED_GROUPING_FILE
    return _read_json(path) if path.is_file() else proposed_grouping_from_index(groups_index)


def effective_groups(proposed: dict[str, Any], decisions: dict[str, Any]) -> dict[str, Any]:
    """The groups step 2 shows: Propose's groups with people's moves and names, in Propose's order, then new groups.

    Returns ``groups`` (each with key, display_name, proposed_name, domain, confidence, rationale, members, helpers,
    new), ``unplaced`` and ``ungrouped`` (the datasources still not in a group). A group whose main datasources all
    moved away is dropped, with its display helpers.
    """
    placements = decisions.get("placements") or {}
    names = decisions.get("groups") or {}
    groups: dict[str, dict[str, Any]] = {}
    for group in proposed.get("groups") or []:
        renamed = (names.get(group["key"]) or {}).get("display_name")
        groups[group["key"]] = {
            **group,
            "display_name": renamed or group["display_name"],
            "proposed_name": group["display_name"],
            "members": [],
            "helpers": [],
            "new": False,
        }
    for key, entry in names.items():
        if entry.get("new") and key not in groups and entry.get("display_name"):
            groups[key] = {
                "key": key,
                "display_name": entry["display_name"],
                "proposed_name": None,
                "domain": entry["display_name"],
                "confidence": None,
                "rationale": "Made in step 2.",
                "members": [],
                "helpers": [],
                "new": True,
            }

    def placed(datasource_id: str) -> str | None:
        target = (placements.get(datasource_id) or {}).get("group")
        return target if target in groups else None

    for group in proposed.get("groups") or []:
        target = groups[group["key"]]
        target["members"].extend(item for item in group.get("members") or [] if not placed(item))
        target["helpers"].extend(item for item in group.get("helpers") or [] if not placed(item))
    for datasource_id in placements:
        key = placed(datasource_id)
        if key and datasource_id not in groups[key]["members"]:
            groups[key]["members"].append(datasource_id)
    return {
        "groups": [group for group in groups.values() if group["members"]],
        "unplaced": [item for item in proposed.get("unplaced") or [] if not placed(item["datasource_id"])],
        "ungrouped": [item for item in proposed.get("ungrouped") or [] if not placed(item["datasource_id"])],
    }


def locked_groups(groups_index: dict[str, Any], approved: bool) -> set[str]:
    """Groups approved and built already (by group ID): after the first approval, every group not waiting to build."""
    if not approved:
        return set()
    return {entry["group_id"] for entry in groups_index.get("groups") or [] if entry.get("status") not in NOT_BUILT_STATUSES}


def _membership(entry: dict[str, Any]) -> tuple[list[str], list[str]]:
    manifest = _read_json(entry["group_manifest_path"])
    aside = manifest.get("left_out_datasources") or []
    members = [item["datasource_id"] for item in manifest.get("datasources") or []]
    members += [item["datasource_id"] for item in aside if item.get("role", "datasources") == "datasources"]
    helpers = [item["datasource_id"] for item in manifest.get("supporting_datasources") or []]
    helpers += [item["datasource_id"] for item in aside if item.get("role") == "supporting_datasources"]
    return members, helpers


def _unchanged(entry: dict[str, Any], group: dict[str, Any]) -> bool:
    members, helpers = _membership(entry)
    return (
        entry.get("display_name") == group["display_name"]
        and set(members) == set(group["members"])
        and set(helpers) == set(group["helpers"])
    )


def remove_unbuilt_folder(entry: dict[str, Any]) -> bool:
    """Remove a group folder holding only what Propose wrote; a folder with anything else stays, so nothing is lost."""
    folder = Path(entry["group_path"])
    if not folder.is_dir():
        return False
    files = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}
    if not files <= PROPOSE_FILES:
        return False
    shutil.rmtree(folder)
    return True


def semantic_assets_for_run(run_root: str | Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Each datasource of a run as grouping reads it, and the run's normalized mapping."""
    internal = Path(run_root) / "_internal"
    mapping = load_table_mapping(internal / "table-mapping.normalized.yaml", allow_empty=True)
    inventory_path = internal / "inventory" / "input-inventory.json"
    assets = _semantic_assets(
        datasource_ir_index=_read_json(internal / "ir" / "datasource-ir-index.json"),
        metric_ir_index=_read_json(internal / "metric-ir" / "metric-ir-index.json"),
        mapping=mapping,
        inventory=_read_json(inventory_path) if inventory_path.is_file() else None,
    )
    return assets, mapping


def apply_group_decisions(
    groups_index: dict[str, Any],
    decisions: dict[str, Any],
    *,
    run_root: str | Path,
    semantic_assets: list[dict[str, Any]],
    mapping: dict[str, Any],
    candidate_catalog: str,
    candidate_schema: str,
    locked: set[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Write the groups people see in step 2 into the groups index and group folders; returns what changed.

    Only groups not in ``locked`` (group IDs) change. A changed group is written again (status ready; the table
    answers are applied after this), a renamed one in a folder named after its new name; a group left without a
    main datasource leaves the index; a new group is added at the end. Groups keep their places in the index, so
    a group Job started earlier still finds its group. Applying twice changes nothing the second time.
    """
    run_root = Path(run_root)
    snapshot = run_root / PROPOSED_GROUPING_FILE
    proposed = load_proposed_grouping(run_root, groups_index)
    if not snapshot.is_file():
        write_json_artifact(proposed, snapshot)
    wanted = {group["key"]: group for group in effective_groups(proposed, decisions)["groups"]}
    entries = list(groups_index.get("groups") or [])
    keys = {group_key(entry) for entry in entries}
    kept_as_is = {
        entry["group_id"]
        for entry in entries
        if entry["group_id"] in locked or (group_key(entry) in wanted and _unchanged(entry, wanted[group_key(entry)]))
    }
    # A group placed into a locked group, or a locked group renamed, is not applied: built groups never change.
    used = set(kept_as_is)
    assets_by_id = {asset["datasource_id"]: asset for asset in semantic_assets}
    changes: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []

    def written(group: dict[str, Any]) -> dict[str, Any]:
        members = [item for item in group["members"] if item in assets_by_id]
        primary = [assets_by_id[item] for item in members]
        slug = unique_slug(group["display_name"], semantic_hash_of(primary)[0], used)
        return write_group(
            group={
                "display_name": group["display_name"],
                "domain": group.get("domain") or group["display_name"],
                "confidence": group.get("confidence"),
                "rationale": group.get("rationale") or "",
                "member_datasource_ids": members,
                "helper_datasource_ids": [item for item in group["helpers"] if item in assets_by_id and item not in members],
                "step2_key": group["key"],
            },
            assets_by_id=assets_by_id,
            mapping=mapping,
            run_root=run_root,
            slug=slug,
            workflow_run_id=str(groups_index.get("workflow_run_id") or ""),
            candidate_catalog=candidate_catalog,
            candidate_schema=candidate_schema,
        )

    result: list[dict[str, Any]] = []
    for entry in entries:
        key = group_key(entry)
        if entry["group_id"] in kept_as_is:
            result.append(entry)
            continue
        group = wanted.get(key)
        if group is None or not any(item in assets_by_id for item in group["members"]):
            removed.append(entry)
            changes.append({"group": entry.get("display_name"), "removed": True})
            continue
        replacement = written(group)
        if replacement["group_id"] != entry["group_id"]:
            removed.append(entry)
        result.append(replacement)
        changes.append(
            {"group": replacement["display_name"], "was": entry.get("display_name"), "group_id": replacement["group_id"]}
        )
    for key, group in wanted.items():
        if key in keys or not any(item in assets_by_id for item in group["members"]):
            continue
        replacement = written(group)
        result.append(replacement)
        changes.append({"group": replacement["display_name"], "new": True, "group_id": replacement["group_id"]})
    current = {entry["group_id"] for entry in result}
    for entry in removed:
        if entry["group_id"] not in current:
            remove_unbuilt_folder(entry)
    if not changes:
        return changes
    groups_index["groups"] = result
    remaining = effective_groups(proposed, decisions)
    groups_index["unplaced_datasources"] = unplaced_entries(remaining["unplaced"], assets_by_id)
    groups_index["ungrouped_datasources"] = remaining["ungrouped"]
    summary = groups_index.setdefault("summary", {})
    summary.update(
        {
            "semantic_group_count": len(result),
            "ready_group_count": len([entry for entry in result if entry.get("status") == "READY_FOR_PREFLIGHT"]),
            "excluded_helper_count": len(remaining["ungrouped"]),
            "unplaced_datasource_count": len(remaining["unplaced"]),
        }
    )
    return changes


def unplaced_without_answer(proposed: dict[str, Any], decisions: dict[str, Any]) -> list[str]:
    """Datasources still waiting for a person to place them: not placed, and not left out."""
    answers = decisions.get("datasources") or {}
    return [
        item["datasource_id"]
        for item in effective_groups(proposed, decisions)["unplaced"]
        if not (answers.get(item["datasource_id"]) or {}).get("left_out")
    ]


def built_by_another_run(group: dict[str, Any], this_run_id: str, run_is_active: Callable[[str], bool]) -> bool:
    """A group another migration run is building now, with no result yet: its report waits for that run.

    Each run records itself on the groups it builds (``migration_run_id``). A group approved and built later, in
    its own run, is not this run's to report while that run is active; once it ends, a group without a result is
    reported as failed, as before.
    """
    other = str(group.get("migration_run_id") or "")
    if not other or other == str(this_run_id):
        return False
    internal = Path(group.get("internal_path") or Path(group["group_path"]) / "_internal")
    if (internal / "final-result.json").is_file():
        return False
    return run_is_active(other)
