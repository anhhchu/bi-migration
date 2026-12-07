"""Apply the step 2 table answers to the groups before they are migrated.

In step 2 a person confirms or changes the tables of a datasource, or leaves it out. The App saves the answers in
the proposal's run folder, ``decisions/grouping-and-tables.json``:

    {"schema_version": "1.0",
     "datasources": {"<datasource id>": {"tables": ["main.sales.orders"], "left_out": false,
                                          "decided_by": "...", "decided_at": "..."}}}

The migration Job applies them first: a datasource's table matching rows in its group mapping are replaced by rows
for the chosen tables (each paired with the Tableau table whose columns it has most), and a datasource left out
is set aside in its group. A group with no datasource left is not migrated, and is built later when an answer is
undone (the build of one group applies the answers first). Applying twice gives the same result.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from .artifacts import write_json_artifact
from .semantic_groups import _normalized
from .table_matching import _Datasource, _tableau_table_for, datasource_columns

DECISIONS_FILE = Path("decisions") / "grouping-and-tables.json"
LEFT_OUT = "LEFT_OUT"
READY = "READY_FOR_PREFLIGHT"


def load_table_decisions(run_root: str | Path) -> dict[str, Any]:
    path = Path(run_root) / DECISIONS_FILE
    if not path.is_file():
        return {"schema_version": "1.0", "datasources": {}}
    document = json.loads(path.read_text(encoding="utf-8"))
    document.setdefault("datasources", {})
    return document


def _plain(name: str) -> str:
    return ".".join(part.strip("`") for part in str(name).split("."))


def _read_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _matched_rows(mapping: dict[str, Any] | None, name: str) -> list[dict[str, Any]]:
    """The table matching rows a run's normalized mapping has for one datasource."""
    return [
        row
        for row in (mapping or {}).get("table_mappings") or []
        if row.get("match") and _normalized(row["source"].get("datasource")) == name
    ]


def apply_table_decisions(
    groups_index: dict[str, Any],
    decisions: dict[str, Any],
    *,
    catalog: Any,
    normalized_mapping: dict[str, Any] | None = None,
    only_group: str | None = None,
    skip_groups: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Rewrite each group's mapping, manifest, and source summary for the saved answers; returns what changed.

    A datasource left out is set aside in its group (``left_out_datasources``), and comes back when its answer is
    undone, with its rows from the run's ``normalized_mapping``: a group left out at approval can be built later.
    ``catalog`` is a ``unity_catalog.UnityCatalog``: it reads each chosen table's columns, to pair it with a Tableau
    table. A group with no datasource left gets the status ``LEFT_OUT``; one brought back is ready again.
    ``only_group`` applies the answers to one group (the build of one group); ``skip_groups`` (group IDs) are left
    as they are: groups built already, whose mapping step 3 may have changed since.
    """
    answers = decisions.get("datasources") or {}
    applied: list[dict[str, Any]] = []
    for group in groups_index.get("groups") or []:
        if (only_group and group["group_id"] != only_group) or group["group_id"] in skip_groups:
            continue
        manifest_path = Path(group["group_manifest_path"])
        manifest = _read_json(manifest_path)
        roles = {key: list(manifest.get(key, [])) for key in ("datasources", "supporting_datasources")}
        set_aside = list(manifest.get("left_out_datasources", []))
        restore = [item for item in set_aside if not (answers.get(item["datasource_id"]) or {}).get("left_out")]
        if not restore and not any(member["datasource_id"] in answers for members in roles.values() for member in members):
            # Nothing to apply. A run that stopped after bringing datasources back left the group's files ready but
            # the index saying left out: the index follows the files.
            if group.get("status") == LEFT_OUT and manifest.get("datasources"):
                group["status"] = READY
            continue
        mapping_path = Path(manifest["mapping_path"])
        mapping = yaml.safe_load(mapping_path.read_text(encoding="utf-8")) or {}
        rows = list(mapping.get("table_mappings") or [])
        summary_path = Path(group["source_summary_path"]) if group.get("source_summary_path") else None
        summary = _read_json(summary_path) if summary_path and summary_path.is_file() else None
        summary_aside = list((summary or {}).get("left_out_datasources", []))
        for item in restore:
            role = item.get("role", "datasources")
            roles[role].append({key: value for key, value in item.items() if key != "role"})
            name = _normalized(item["datasource_name"])
            rows.extend(row for row in _matched_rows(normalized_mapping, name) if row not in rows)
            if summary is not None:
                for entry in [entry for entry in summary_aside if entry["datasource_id"] == item["datasource_id"]]:
                    summary_aside.remove(entry)
                    summary.setdefault(entry.get("role", "datasources"), []).append(
                        {key: value for key, value in entry.items() if key != "role"}
                    )
            applied.append({"group_id": group["group_id"], "datasource": item["datasource_name"], "brought_back": True})
        set_aside = [item for item in set_aside if item not in restore]
        for role, members in roles.items():
            for member in list(members):
                answer = answers.get(member["datasource_id"])
                if not answer:
                    continue
                name = _normalized(member["datasource_name"])
                # The rows table matching (or an earlier answer) wrote for this datasource; a detailed mapping's stay.
                rows = [row for row in rows if not (row.get("match") and _normalized(row["source"].get("datasource")) == name)]
                if answer.get("left_out"):
                    members.remove(member)
                    set_aside.append({**member, "role": role})
                    if summary is not None:
                        for entry in [entry for entry in summary.get(role, []) if entry["datasource_id"] == member["datasource_id"]]:
                            summary[role].remove(entry)
                            summary_aside.append({**entry, "role": role})
                    applied.append({"group_id": group["group_id"], "datasource": member["datasource_name"], "left_out": True})
                    continue
                datasource = _Datasource(datasource_columns(_read_json(member["datasource_ir_path"])))
                for table in answer.get("tables") or []:
                    record = catalog.get_table(table) or {"columns": []}
                    row = {
                        "source": {
                            "table": _tableau_table_for(datasource, datasource.coverage(record)),
                            "datasource": member["datasource_name"],
                        },
                        "target": {"table": _plain(table)},
                        "match": {"outcome": "chosen", "how": "chosen", "provisional": False,
                                  "chosen_by": answer.get("decided_by")},
                    }
                    if not any(
                        existing["target"]["table"] == row["target"]["table"]
                        and existing["source"].get("table") == row["source"]["table"]
                        and _normalized(existing["source"].get("datasource")) == name
                        for existing in rows
                    ):
                        rows.append(row)
                applied.append(
                    {"group_id": group["group_id"], "datasource": member["datasource_name"], "tables": answer.get("tables") or []}
                )
        targets = sorted({row["target"]["table"] for row in rows})
        mapping["table_mappings"] = rows
        mapping["relationships"] = [
            relationship
            for relationship in mapping.get("relationships") or []
            if relationship["left"]["table"] in targets and relationship["right"]["table"] in targets
        ]
        mapping_path.write_text(yaml.safe_dump(mapping, sort_keys=False), encoding="utf-8")
        manifest.update(roles)
        manifest["left_out_datasources"] = set_aside
        manifest["target_tables"] = targets
        status = LEFT_OUT if not manifest["datasources"] else READY
        manifest["status"] = status
        group["status"] = status
        write_json_artifact(manifest, manifest_path)
        if summary is not None and summary_path is not None:
            summary["left_out_datasources"] = summary_aside
            summary["datasource_count"] = len(summary.get("datasources", []))
            summary["supporting_datasource_count"] = len(summary.get("supporting_datasources", []))
            summary["target_tables"] = targets
            write_json_artifact(summary, summary_path)
    return {
        "applied": applied,
        "left_out_groups": [group["display_name"] for group in groups_index.get("groups") or [] if group["status"] == LEFT_OUT],
    }


def datasources_without_tables(
    groups_index: dict[str, Any], decisions: dict[str, Any], group_ids: set[str] | None = None
) -> list[str]:
    """Main datasources of the groups to build whose tables are not settled: none found, or a close call.

    Grouping reads Tableau only, so a datasource without Databricks tables can be a main member; step 2 asks for
    them, and the build stops here when it was started without the answers (the same rule as the App's approve).
    Runs proposed before table matching have no matches: there is nothing to check.
    """
    matches = {match["datasource_id"]: match for match in groups_index.get("table_matches") or []}
    if not matches:
        return []
    answers = decisions.get("datasources") or {}
    missing = []
    for group in groups_index.get("groups") or []:
        if group_ids is not None and group["group_id"] not in group_ids:
            continue
        for member in _read_json(group["group_manifest_path"]).get("datasources") or []:
            answer = answers.get(member["datasource_id"]) or {}
            match = matches.get(member["datasource_id"]) or {}
            if answer.get("left_out") or answer.get("tables"):
                continue
            if match.get("outcome") != "needs_choice" and (match.get("tables") or match.get("detailed_mapping_tables")):
                continue
            missing.append(f"{member['datasource_name']} ({group['display_name']})")
    return missing


def load_normalized_mapping(run_root: str | Path) -> dict[str, Any] | None:
    """The run's normalized mapping, which holds every table matching row, to bring datasources back from."""
    path = Path(run_root) / "_internal" / "table-mapping.normalized.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
