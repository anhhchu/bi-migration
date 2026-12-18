from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml

from .table_mapping import load_table_mapping  # noqa: F401  (re-exported)

from . import __version__
from .source_systems import source_system_of
from .sources.tableau.extract_origin import EXTRACT_CLASSES, extract_origin, relation_connections, source_identity
from .table_mapping import TableMappingError
from .artifacts import write_json_artifact


FEATURE_WEIGHTS = {
    "relations": 0.35,
    "calculations": 0.30,
    "fields": 0.20,
    "connections": 0.10,
    "metadata": 0.05,
}


def _normalized(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").strip()).casefold()


def _relation_name(value: str | None) -> str:
    normalized = (value or "").strip().strip("'\"")
    bracketed_parts = re.findall(r"\[([^\]]+)\]", normalized)
    if bracketed_parts:
        normalized = bracketed_parts[-1]
    else:
        file_suffixes = (".csv", ".hyper", ".json", ".parquet", ".tde", ".txt", ".xls", ".xlsx")
        if "." in normalized and not normalized.casefold().endswith(file_suffixes):
            normalized = normalized.split(".")[-1]
    normalized = re.sub(r"#(csv|txt|xls|xlsx)$", r".\1", normalized, flags=re.IGNORECASE)
    if normalized.endswith("$"):
        normalized = normalized[:-1]
    return _normalized(normalized)


def _slug(value: str, maximum_length: int = 36) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug[:maximum_length].rstrip("-") or "semantic-group"


def is_custom_sql(relation: dict[str, Any]) -> bool:
    return relation.get("relation_type") == "text" and bool(relation.get("custom_sql"))


def tables_read(datasource_ir: dict[str, Any]) -> list[dict[str, Any]]:
    """Each table a datasource reads: its Tableau tables, and the tables its custom SQL reads, also through the
    temp tables its connection's Initial SQL builds. ``through`` is ``table``, ``custom_sql``, or ``temp_table``."""
    rows: list[dict[str, Any]] = []
    for relation in datasource_ir["relations"]:
        if is_custom_sql(relation):
            read = relation.get("custom_sql_read") or {}
            via_temp = {table for temp in read.get("temp_tables") or [] for table in temp.get("tables") or []}
            for table in read.get("tables") or []:
                rows.append(
                    {
                        "table": table,
                        "through": "temp_table" if table in via_temp else "custom_sql",
                        "relation": relation.get("name"),
                    }
                )
        elif relation.get("relation_type") == "table" and (relation.get("table") or relation.get("name")):
            # Brackets and an Excel sheet's trailing $ are not part of the name.
            table = re.sub(r"\$$", "", re.sub(r"[\[\]]", "", str(relation.get("table") or relation.get("name"))))
            rows.append({"table": table, "through": "table", "relation": relation.get("name")})
    return rows


def _certain_targets(mapping_entries: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Databricks tables per Tableau table name, where they are certain: from the user's mapping or table list, or
    found with no question. A table that still needs a choice in step 2 is left out, because step 2 may change it."""
    targets: dict[str, list[str]] = {}
    for entry in mapping_entries:
        if (entry.get("match") or {}).get("provisional"):
            continue
        key = _relation_name((entry.get("source") or {}).get("table"))
        target = (entry.get("target") or {}).get("table")
        if key and target and target not in targets.setdefault(key, []):
            targets[key].append(target)
    return targets


def _custom_sql_values(relation: dict[str, Any], certain: dict[str, list[str]]) -> set[str]:
    """A custom SQL relation counts as the tables its SQL reads and a hash of the SQL, never as its name."""
    read = relation.get("custom_sql_read")
    sql_hash = (read or {}).get("sql_hash") or hashlib.sha256(
        _normalized(relation.get("custom_sql")).encode("utf-8")
    ).hexdigest()
    values = {f"sql:{sql_hash}"}
    for table in (read or {}).get("tables") or []:
        values.update(_table_values([table], "table", certain))
    return values


def _table_values(names: list[str | None], relation_type: str, certain: dict[str, list[str]]) -> set[str]:
    """A table counts as its certain Databricks tables, otherwise under its first name (as before custom SQL)."""
    keys = [_relation_name(name) for name in names if name]
    for key in keys:
        if key in certain:
            return {f"databricks:{target.casefold()}" for target in certain[key]}
    return {f"{keys[0] if keys else ''}|{_normalized(relation_type)}"}


def _relation_values(datasource_ir: dict[str, Any], certain: dict[str, list[str]] | None = None) -> set[str]:
    certain = certain or {}
    values: set[str] = set()
    for item in datasource_ir["relations"]:
        if is_custom_sql(item):
            values.update(_custom_sql_values(item, certain))
        elif item.get("relation_type") == "table":
            values.update(_table_values([item.get("name"), item.get("table")], "table", certain))
        else:
            values.add(f"{_relation_name(item.get('name'))}|{_normalized(item.get('relation_type'))}")
    return values


def semantic_features(
    datasource_ir: dict[str, Any],
    metric_ir: dict[str, Any],
    mapping_entries: list[dict[str, Any]] | None = None,
) -> dict[str, set[str]]:
    """The five lists grouping compares. ``mapping_entries`` are the datasource's rows of the normalized mapping:
    a Databricks table that is certain stands for the Tableau or custom SQL table it holds."""
    return {
        "relations": _relation_values(datasource_ir, _certain_targets(mapping_entries or [])),
        "calculations": {
            hashlib.sha256(_normalized(item.get("formula")).encode("utf-8")).hexdigest()
            for item in datasource_ir["calculations"]
        },
        "fields": {
            f"{_normalized(item.get('name'))}|{_normalized(item.get('datatype'))}"
            for item in datasource_ir["fields"]
        },
        "connections": {_normalized(item.get("class")) for item in datasource_ir["connections"]},
        "metadata": {
            *(_normalized(item.get("name")) for item in datasource_ir["metadata"].get("groups", [])),
            *(_normalized(item.get("name")) for item in datasource_ir["metadata"].get("drill_paths", [])),
            *(f"measure:{_normalized(item.get('display_name'))}" for item in metric_ir["measures"]),
        },
    }


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left and not right:
        return 1.0
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def semantic_similarity(left: dict[str, set[str]], right: dict[str, set[str]]) -> tuple[float, dict[str, float]]:
    components = {name: _jaccard(left[name], right[name]) for name in FEATURE_WEIGHTS}
    score = sum(FEATURE_WEIGHTS[name] * value for name, value in components.items())
    return score, components


def _name_parts(value: str | None) -> list[str]:
    """A table name's parts without brackets, quotes, or backticks: ``[dbo].[Orders]`` is ``["dbo", "Orders"]``."""
    text = str(value or "").strip()
    parts = re.findall(r"\[([^\]]+)\]|`([^`]+)`|\"([^\"]+)\"|([^.\[\]`\"]+)", text)
    return [next(part for part in found if part).strip() for found in parts if any(part.strip() for part in found)]


def _table_identities(datasource_ir: dict[str, Any]) -> dict[str, list[tuple[str | None, str | None]]]:
    """Each table name a mapping row may use for the datasource, with the schema and database it lives in when the
    Tableau file says (``None`` when it does not): its relations' names and tables, and the tables its custom SQL
    reads (whose short names the connection completed)."""
    identities: dict[str, list[tuple[str | None, str | None]]] = {}

    def add(name: str | None, schema: str | None, database: str | None) -> None:
        if key := _relation_name(name):
            identities.setdefault(key, []).append((schema, database))

    for relation, connection in relation_connections(datasource_ir):
        attributes = (connection or {}).get("attributes") or {}
        parts = _name_parts(relation.get("table"))
        schema = (parts[-2] if len(parts) > 1 else attributes.get("schema")) if parts else None
        database = (parts[-3] if len(parts) > 2 else attributes.get("dbname")) if schema else None
        # The relation's display name lives where its table does.
        add(relation.get("name"), schema, database)
        if parts:
            add(relation.get("table"), schema, database)
    for item in tables_read(datasource_ir):
        if item["through"] != "table":
            parts = _name_parts(item["table"])
            add(item["table"], parts[-2] if len(parts) > 1 else None, parts[-3] if len(parts) > 2 else None)
    return identities


def _source_matches(source: dict[str, Any], identities: dict[str, list[tuple[str | None, str | None]]]) -> bool:
    """Whether a mapping row's source names one of the datasource's tables. A row that gives a schema or database (in
    the name, ``SALES.PUBLIC.ORDERS``, or as ``schema``/``database``) pairs only with a table of that schema and
    database; where the Tableau file does not say a table's schema, the bare name pairs, as before."""
    places = identities.get(_relation_name(source.get("table")))
    if not places:
        return False
    parts = _name_parts(source.get("table"))
    schema = source.get("schema") or (parts[-2] if len(parts) > 1 else None)
    database = source.get("database") or (parts[-3] if len(parts) > 2 else None)

    def same(wanted: str | None, known: str | None) -> bool:
        return not wanted or not known or str(wanted).casefold() == str(known).casefold()

    return any(same(schema, known_schema) and same(database, known_database) for known_schema, known_database in places)


def _mapping_targets(mapping: dict[str, Any], datasource_ir: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    identities = _table_identities(datasource_ir)
    datasource_name = _normalized(datasource_ir.get("datasource_name"))
    selected = []
    for entry in mapping["table_mappings"]:
        source = entry.get("source", {})
        if not _source_matches(source, identities):
            continue
        datasource_hint = source.get("datasource")
        if datasource_hint and _normalized(datasource_hint) != datasource_name:
            continue
        selected.append(entry)
    targets = sorted({entry["target"]["table"] for entry in selected})
    return selected, targets


def _mapped_extract_sources(entry: dict[str, Any], datasource_ir: dict[str, Any]) -> set[str]:
    """Extract files behind the datasource's tables that a mapping row matches.

    Only tables read from an extract count: every extract built outside Tableau names its table
    Extract, so a shared name says nothing about shared data. Other tables sharing a name (an Excel
    and a CSV copy of Orders) are a deliberate mapping choice.
    """
    table = _relation_name(entry.get("source", {}).get("table"))
    return {
        source_identity(connection, relation.get("table") or relation.get("name"))
        for relation, connection in relation_connections(datasource_ir)
        if connection
        and str(connection.get("class") or "").casefold() in EXTRACT_CLASSES
        and table in {_relation_name(relation.get("name")), _relation_name(relation.get("table"))}
    }


def _check_unambiguous_mapping(mapping: dict[str, Any], matches: dict[int, list[tuple[str, set[str]]]]) -> None:
    """Stop when one row without a datasource maps different extracts to one target.

    Datasources reading the same extract may share a row; datasources whose extracts merely share a
    table name (every Alteryx output is called Extract) must each get their own row.
    """
    problems = []
    for index, matched in sorted(matches.items()):
        entry = mapping["table_mappings"][index]
        if entry.get("source", {}).get("datasource") or len(matched) < 2:
            continue
        if len(set().union(*(sources for _, sources in matched))) < 2:
            continue
        names = ", ".join(sorted(name for name, _ in matched))
        problems.append(
            f"source table '{entry['source']['table']}' -> {entry['target']['table']} matches datasources that read "
            f"different extracts: {names}. Give each its own row with a datasource, for example "
            f"{{source: {{table: {entry['source']['table']}, datasource: <datasource name>}}, target: {{table: <its table>}}}}."
        )
    if problems:
        raise TableMappingError("Ambiguous table mapping: " + " | ".join(problems))


def _extract_files(inventory: dict[str, Any] | None, datasource_ir: dict[str, Any]) -> list[str]:
    for asset in (inventory or {}).get("assets", []):
        if asset.get("source_path") != datasource_ir.get("source_path"):
            continue
        for document in asset.get("tds_documents", []):
            if document.get("document_path", asset.get("relative_path")) == datasource_ir.get("document_path"):
                return list(document.get("extracts") or [])
        # Older inventories did not link extracts to documents: any extract in the package counts.
        return [item["relative_path"] for item in asset.get("embedded_extracts", [])]
    return []


def _semantic_assets(
    *,
    datasource_ir_index: dict[str, Any],
    metric_ir_index: dict[str, Any],
    mapping: dict[str, Any],
    inventory: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    datasource_entries = {item["datasource_id"]: item for item in datasource_ir_index["datasources"]}
    metric_entries = {item["datasource_id"]: item for item in metric_ir_index["datasources"]}
    semantic_assets = []
    row_matches: dict[int, list[tuple[str, set[str]]]] = {}
    row_index = {id(entry): index for index, entry in enumerate(mapping["table_mappings"])}
    for datasource_id in sorted(datasource_entries):
        datasource_entry = datasource_entries[datasource_id]
        metric_entry = metric_entries[datasource_id]
        datasource_ir = json.loads(Path(datasource_entry["output_path"]).read_text(encoding="utf-8"))
        metric_ir = json.loads(Path(metric_entry["output_path"]).read_text(encoding="utf-8"))
        selected_mapping, targets = _mapping_targets(mapping, datasource_ir)
        for entry in selected_mapping:
            row_matches.setdefault(row_index[id(entry)], []).append(
                (str(datasource_ir["datasource_name"]), _mapped_extract_sources(entry, datasource_ir))
            )
        origin = (
            extract_origin(datasource_ir, _extract_files(inventory, datasource_ir))
            if source_system_of(datasource_ir) == "tableau"
            else None
        )
        semantic_assets.append(
            {
                "datasource_id": datasource_id,
                "datasource_name": datasource_ir["datasource_name"],
                "source_system": source_system_of(datasource_ir),
                "extract_origin": origin,
                "source_path": datasource_ir["source_path"],
                "document_path": datasource_ir["document_path"],
                "datasource_ir_path": datasource_entry["output_path"],
                "metric_ir_path": metric_entry["output_path"],
                "features": semantic_features(datasource_ir, metric_ir, selected_mapping),
                "mapping_entries": selected_mapping,
                "target_tables": targets,
                "target_schemas": sorted({table.split(".")[1] for table in targets}),
                "source_databases": sorted(
                    {entry["source"]["database"] for entry in selected_mapping if entry["source"].get("database")}
                ),
                "business_domains": sorted(
                    {
                        entry["source"]["business_domain"]
                        for entry in selected_mapping
                        if entry["source"].get("business_domain")
                    }
                ),
                "mapping_display_names": sorted(
                    {
                        entry["source"]["display_name"]
                        for entry in selected_mapping
                        if entry["source"].get("display_name")
                    }
                ),
                "relations": _relation_labels(datasource_ir),
                "tables_read": _tables_read_evidence(datasource_ir, selected_mapping),
                "custom_sql": _custom_sql_evidence(datasource_ir),
                "fields": sorted(
                    {field.get("name") for field in datasource_ir["fields"] if field.get("name")},
                    key=str.casefold,
                ),
                "calculations": sorted(
                    {item.get("display_name") for item in metric_ir["measures"] if item.get("display_name")},
                    key=str.casefold,
                ),
            }
        )
    _check_unambiguous_mapping(mapping, row_matches)
    return semantic_assets


def _tables_read_evidence(datasource_ir: dict[str, Any], mapping_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tables read, each with its Databricks table and how that table is known (for the grouping request)."""
    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    for entry in mapping_entries:
        rows_by_table.setdefault(_relation_name((entry.get("source") or {}).get("table")), []).append(entry)
    evidence = []
    seen: set[tuple[str, str]] = set()
    for item in tables_read(datasource_ir):
        if (item["table"], item["through"]) in seen:
            continue
        seen.add((item["table"], item["through"]))
        rows = next((rows_by_table[key] for key in _table_keys(item) if key in rows_by_table), [])
        match = (rows[0].get("match") or {}) if rows else {}
        how = None
        if rows:
            how = "needs_choice" if match.get("provisional") else (match.get("how") or "mapping")
        evidence.append(
            {
                "table": item["table"],
                "through": item["through"],
                "databricks_tables": sorted({row["target"]["table"] for row in rows if row.get("target")}),
                "how": how,
            }
        )
    return evidence


def _table_keys(item: dict[str, Any]) -> list[str]:
    """Names a mapping row may use for a table read: a Tableau table by its relation name or its table, a custom
    SQL table by its name in the SQL."""
    keys = [_relation_name(item["relation"])] if item["through"] == "table" and item.get("relation") else []
    return [*keys, _relation_name(item["table"])]


def _relation_labels(datasource_ir: dict[str, Any]) -> list[str]:
    labels = set()
    for relation in datasource_ir["relations"]:
        if is_custom_sql(relation):
            labels.add(f'custom SQL "{relation.get("name") or "Custom SQL Query"}"')
        elif name := _relation_name(relation.get("name") or relation.get("table")):
            labels.add(name)
    return sorted(labels)


def _custom_sql_evidence(datasource_ir: dict[str, Any]) -> list[dict[str, Any]]:
    evidence = []
    for relation in datasource_ir["relations"]:
        if not is_custom_sql(relation):
            continue
        read = relation.get("custom_sql_read") or {}
        evidence.append(
            {
                "relation": relation.get("name") or "Custom SQL Query",
                "dialect": read.get("dialect"),
                "query_id": str(read.get("sql_hash") or "")[:12] or None,
                "tables": read.get("tables") or [],
                "temp_tables": [item.get("name") for item in read.get("temp_tables") or []],
                "parameters": [item.get("parameter") for item in read.get("parameters") or []],
                "readable": bool(read.get("readable")),
                # How its rows differ from its tables' rows (groups_by, filters, distinct, limit); none: the same.
                **({"rows": read["shape"]} if read.get("shape") else {}),
                **({"reason": read["error"]} if read.get("error") else {}),
            }
        )
    return evidence


def _similarity_edges(semantic_assets: list[dict[str, Any]], minimum_score: float = 0.10) -> list[dict[str, Any]]:
    edges = []
    for left_index, left in enumerate(semantic_assets):
        for right in semantic_assets[left_index + 1 :]:
            score, components = semantic_similarity(left["features"], right["features"])
            if score < minimum_score:
                continue
            edges.append(
                {
                    "left_datasource_id": left["datasource_id"],
                    "right_datasource_id": right["datasource_id"],
                    "score": round(score, 6),
                    "components": components,
                }
            )
    return sorted(edges, key=lambda item: (-item["score"], item["left_datasource_id"], item["right_datasource_id"]))


def build_grouping_request(
    *,
    inventory: dict[str, Any],
    datasource_ir_index: dict[str, Any],
    metric_ir_index: dict[str, Any],
    mapping_path: str | Path,
    grouping_result_path: str | Path,
) -> dict[str, Any]:
    mapping = load_table_mapping(mapping_path, allow_empty=True)  # empty when no tables were found
    semantic_assets = _semantic_assets(
        datasource_ir_index=datasource_ir_index,
        metric_ir_index=metric_ir_index,
        mapping=mapping,
        inventory=inventory,
    )
    return {
        "schema_version": "1.0",
        "workflow_run_id": inventory["workflow_run_id"],
        "status": "READY_FOR_GENIE",
        "mapping_path": Path(mapping_path).as_posix(),
        "grouping_result_path": Path(grouping_result_path).as_posix(),
        "datasources": [
            {
                key: asset[key]
                for key in (
                    "datasource_id",
                    "datasource_name",
                    "extract_origin",
                    "source_path",
                    "document_path",
                    "datasource_ir_path",
                    "metric_ir_path",
                    "source_databases",
                    "business_domains",
                    "mapping_display_names",
                    "relations",
                    "tables_read",
                    "custom_sql",
                    "fields",
                    "calculations",
                )
            }
            for asset in semantic_assets
        ],
        "deterministic_similarity_evidence": _similarity_edges(semantic_assets),
        "rules": {
            "business_datasource_definition": (
                "A datasource that holds business data: tables, fields, and measures. Whether its Databricks tables "
                "were found does not decide whether it is a business datasource (step 2 asks for them)"
            ),
            "helper_datasource_definition": "A navigation, annotation, clipboard, scaffold, or display-only datasource",
            "required_business_membership": "Every business datasource must be a primary member of exactly one group",
            "required_helper_membership": "Every helper must be attached to one group or classified UI_HELPER",
            "unsure": (
                "A datasource you cannot place is left out of the proposal: a person places it in the review"
            ),
            "naming": "Use a concise human-readable business domain name, never an internal Tableau identifier",
        },
    }


def _load_grouping_proposal(path: str | Path) -> dict[str, Any]:
    proposal_path = Path(path)
    if not proposal_path.is_file():
        raise FileNotFoundError(f"Genie semantic grouping proposal does not exist: {proposal_path}")
    proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
    if proposal.get("schema_version") != "1.0" or proposal.get("status") != "COMPLETE":
        raise ValueError("Genie semantic grouping proposal must have schema_version 1.0 and status COMPLETE")
    if not isinstance(proposal.get("groups"), list) or not isinstance(proposal.get("ungrouped_datasources"), list):
        raise ValueError("Genie semantic grouping proposal requires groups and ungrouped_datasources arrays")
    return proposal


PROPOSED_GROUPING_FILE = Path("_internal") / "semantic-groups-proposed.json"
# What the group files keep of each datasource.
DATASOURCE_KEYS = ("datasource_id", "datasource_name", "source_path", "document_path", "datasource_ir_path", "metric_ir_path")


def check_grouping_proposal(proposal: dict[str, Any], semantic_assets: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep the proposed groups that follow the rules; datasources the proposal did not place well wait for a person.

    A datasource whose Databricks tables were not found can be a main member, and step 2 asks for its tables. Every
    group keeps Genie Code's confidence (0 to 1); step 2 marks the groups it was less sure of for a person to check,
    so a low confidence does not stop a group. A group that breaks a rule (no readable name, a name used twice, BI
    tools mixed, no main member) is not kept: its datasources are listed for step 2, where a person places them, as
    are datasources placed twice or not at all. Raises only when no group is left.

    Returns ``groups``, ``unplaced`` (each with a plain ``reason`` and, when there is one, the ``suggested_group``),
    ``ungrouped`` (display helpers that are not migrated), and ``problems`` (one line each, for the review).
    """
    assets = {asset["datasource_id"]: asset for asset in semantic_assets}
    problems: list[str] = []
    unplaced: dict[str, dict[str, Any]] = {}

    def place_later(datasource_id: str, reason: str, suggested: str | None = None) -> None:
        if datasource_id in assets and datasource_id not in unplaced:
            unplaced[datasource_id] = {
                "datasource_id": datasource_id,
                "reason": reason,
                **({"suggested_group": suggested} if suggested else {}),
            }

    groups = [group for group in proposal.get("groups") or [] if isinstance(group, dict)]
    ungrouped_items = [item for item in proposal.get("ungrouped_datasources") or [] if isinstance(item, dict)]
    places: dict[str, list[str]] = {}
    for position, group in enumerate(groups, start=1):
        name = str(group.get("display_name") or "").strip() or f"group {position}"
        for datasource_id in dict.fromkeys(
            [*(group.get("member_datasource_ids") or []), *(group.get("helper_datasource_ids") or [])]
        ):
            places.setdefault(datasource_id, []).append(name)
    for item in ungrouped_items:
        places.setdefault(item.get("datasource_id"), []).append("not migrated")
    unknown = sorted(str(datasource_id) for datasource_id in set(places) - set(assets))
    if unknown:
        problems.append(f"Genie Code named datasources that are not in this migration; they were ignored: {unknown}")
    twice = {datasource_id for datasource_id, where in places.items() if datasource_id in assets and len(where) > 1}
    for datasource_id in sorted(twice):
        place_later(datasource_id, f"Genie Code put it in more than one place: {', '.join(places[datasource_id])}.")

    kept: list[dict[str, Any]] = []
    names: set[str] = set()
    for position, group in enumerate(groups, start=1):
        display_name = str(group.get("display_name") or "").strip()
        usable = lambda key: [  # noqa: E731
            datasource_id
            for datasource_id in dict.fromkeys(group.get(key) or [])
            if datasource_id in assets and datasource_id not in twice
        ]
        member_ids = usable("member_datasource_ids")
        helper_ids = [datasource_id for datasource_id in usable("helper_datasource_ids") if datasource_id not in member_ids]
        try:
            confidence = min(1.0, max(0.0, float(group.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0.0
        problem = None
        if len(display_name) < 3:
            problem = "Genie Code gave its group no readable name."
        elif display_name.casefold() in names:
            problem = f"Genie Code proposed two groups named {display_name}."
        elif not member_ids:
            problem = f"Genie Code's group {display_name} has no main datasource."
        elif len({assets[datasource_id]["source_system"] for datasource_id in [*member_ids, *helper_ids]}) > 1:
            problem = f"Genie Code's group {display_name} mixes BI tools."
        if problem:
            problems.append(f"{display_name or f'Group {position}'}: {problem}")
            for datasource_id in [*member_ids, *helper_ids]:
                place_later(datasource_id, problem, display_name if len(display_name) >= 3 else None)
            continue
        names.add(display_name.casefold())
        kept.append(
            {
                "display_name": display_name,
                "domain": str(group.get("domain") or display_name).strip(),
                "confidence": confidence,
                "rationale": str(group.get("rationale") or "").strip(),
                "member_datasource_ids": member_ids,
                "helper_datasource_ids": helper_ids,
            }
        )

    ungrouped = []
    for item in ungrouped_items:
        datasource_id = item.get("datasource_id")
        if datasource_id not in assets or datasource_id in twice:
            continue
        if item.get("classification") != "UI_HELPER":
            place_later(datasource_id, "Genie Code left it out of every group without calling it a display helper.")
            continue
        ungrouped.append(
            {"datasource_id": datasource_id, "classification": "UI_HELPER", "reason": str(item.get("reason") or "")}
        )
    placed = {
        datasource_id
        for group in kept
        for datasource_id in [*group["member_datasource_ids"], *group["helper_datasource_ids"]]
    } | {item["datasource_id"] for item in ungrouped}
    for datasource_id in sorted(set(assets) - placed - set(unplaced)):
        place_later(datasource_id, "Genie Code did not place it in a group.")
    if not kept:
        raise ValueError(
            "Genie Code proposed no group that can be built: " + (" | ".join(problems) or "the proposal has no groups")
        )
    return {
        "groups": kept,
        "unplaced": sorted(unplaced.values(), key=lambda item: str(assets[item["datasource_id"]]["datasource_name"]).casefold()),
        "ungrouped": ungrouped,
        "problems": problems,
    }


def semantic_hash_of(primary_assets: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The fingerprint of a group's main datasources and their tables, and those tables."""
    target_tables = sorted({target for asset in primary_assets for target in asset["target_tables"]})
    basis = {"datasource_ids": sorted(asset["datasource_id"] for asset in primary_assets), "target_tables": target_tables}
    return hashlib.sha256(json.dumps(basis, separators=(",", ":"), sort_keys=True).encode("utf-8")).hexdigest(), target_tables


def unique_slug(display_name: str, semantic_hash: str, used: set[str]) -> str:
    """The group's folder name: its name as a slug, made unique with the fingerprint when another group has it."""
    base_slug = _slug(display_name)
    slug = base_slug if base_slug not in used else f"{base_slug[:27]}-{semantic_hash[:8]}"
    used.add(slug)
    return slug


def write_group(
    *,
    group: dict[str, Any],
    assets_by_id: dict[str, dict[str, Any]],
    mapping: dict[str, Any],
    run_root: str | Path,
    slug: str,
    workflow_run_id: str,
    candidate_catalog: str,
    candidate_schema: str,
) -> dict[str, Any]:
    """Write one group's folder (mapping subset, manifest, source summary); returns its groups index entry.

    ``group`` has display_name, domain, confidence, rationale, member_datasource_ids, helper_datasource_ids, and
    ``step2_key``: the key step 2 answers use for it (its Propose folder name, or the key of a group made in step 2).
    """
    primary_assets = [assets_by_id[datasource_id] for datasource_id in group["member_datasource_ids"]]
    helper_assets = [assets_by_id[datasource_id] for datasource_id in group["helper_datasource_ids"]]
    source_system = primary_assets[0]["source_system"]
    semantic_hash, target_tables = semantic_hash_of(primary_assets)
    run_root_path = Path(run_root)
    group_path = run_root_path / "groups" / slug
    group_path.mkdir(parents=True, exist_ok=True)
    group_internal_path = group_path / "_internal"
    group_internal_path.mkdir(parents=True, exist_ok=True)
    group_report_path = run_root_path / "reports" / "groups" / slug
    immutable_mapping_path = group_path / "mapping.yaml"
    mapping_subset = {
        "version": "1.0",
        "table_mappings": [entry for entry in mapping["table_mappings"] if entry["target"]["table"] in target_tables],
        "relationships": [
            relationship
            for relationship in mapping.get("relationships", [])
            if relationship["left"]["table"] in target_tables and relationship["right"]["table"] in target_tables
        ],
    }
    immutable_mapping_path.write_text(yaml.safe_dump(mapping_subset, sort_keys=False), encoding="utf-8")
    # One stable name per group: a rerun replaces the view; run history stays in the output Volume.
    candidate_name = f"{slug.replace('-', '_')}_candidate"
    candidate_fqn = f"{candidate_catalog}.{candidate_schema}.{candidate_name}"
    group_manifest = {
        "schema_version": "1.0",
        "workflow_run_id": workflow_run_id,
        "group_id": slug,
        "display_name": group["display_name"],
        "source_system": source_system,
        "domain": group["domain"],
        "grouping_confidence": group["confidence"],
        "grouping_rationale": group["rationale"],
        "semantic_hash": semantic_hash,
        "group_path": group_path.as_posix(),
        "internal_path": group_internal_path.as_posix(),
        "report_path": group_report_path.as_posix(),
        "candidate_metric_view_fqn": candidate_fqn,
        "mapping_path": immutable_mapping_path.as_posix(),
        "target_tables": target_tables,
        "datasources": [{key: asset[key] for key in DATASOURCE_KEYS} for asset in primary_assets],
        "supporting_datasources": [{key: asset[key] for key in DATASOURCE_KEYS} for asset in helper_assets],
        "status": "READY_FOR_PREFLIGHT",
        "provenance": {"generator": {"name": "datasource-semantic-migration", "version": __version__}},
    }
    source_summary = {
        "schema_version": "1.0",
        "workflow_run_id": workflow_run_id,
        "group_id": slug,
        "display_name": group["display_name"],
        "domain": group["domain"],
        "grouping_confidence": group["confidence"],
        "grouping_rationale": group["rationale"],
        "semantic_hash": semantic_hash,
        "source_system": source_system,
        "datasource_count": len(primary_assets),
        "supporting_datasource_count": len(helper_assets),
        "datasources": [
            {
                "datasource_id": asset["datasource_id"],
                "datasource_name": asset["datasource_name"],
                "source_path": asset["source_path"],
                "extract_origin": asset["extract_origin"],
                "relation_count": len(asset["features"]["relations"]),
                "calculation_count": len(asset["features"]["calculations"]),
                "field_count": len(asset["features"]["fields"]),
            }
            for asset in primary_assets
        ],
        "supporting_datasources": [
            {
                "datasource_id": asset["datasource_id"],
                "datasource_name": asset["datasource_name"],
                "source_path": asset["source_path"],
                "extract_origin": asset["extract_origin"],
            }
            for asset in helper_assets
        ],
        "target_tables": target_tables,
        "grouping_basis": "Genie Code semantic proposal validated against deterministic membership rules",
    }
    source_summary_path = write_json_artifact(source_summary, group_internal_path / "source-summary.json")
    group_manifest_path = write_json_artifact(group_manifest, group_internal_path / "group-manifest.json")
    return {
        "group_id": slug,
        "step2_key": group.get("step2_key") or slug,
        "display_name": group["display_name"],
        "source_system": source_system,
        "group_path": group_path.as_posix(),
        "internal_path": group_internal_path.as_posix(),
        "report_path": group_report_path.as_posix(),
        "group_manifest_path": group_manifest_path.as_posix(),
        "candidate_metric_view_fqn": candidate_fqn,
        "source_summary_path": source_summary_path.as_posix(),
        "status": group_manifest["status"],
    }


def unplaced_entries(unplaced: list[dict[str, Any]], assets_by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Datasources waiting for a person to place them, with the names and files step 2 shows."""
    return [
        {
            **item,
            "datasource_name": assets_by_id[item["datasource_id"]]["datasource_name"],
            "source_path": assets_by_id[item["datasource_id"]]["source_path"],
        }
        for item in unplaced
        if item["datasource_id"] in assets_by_id
    ]


def build_semantic_groups(
    *,
    inventory: dict[str, Any],
    datasource_ir_index: dict[str, Any],
    metric_ir_index: dict[str, Any],
    mapping_path: str | Path,
    grouping_proposal_path: str | Path,
    run_root: str | Path,
    candidate_catalog: str,
    candidate_schema: str,
) -> dict[str, Any]:
    mapping = load_table_mapping(mapping_path, allow_empty=True)  # empty when no tables were found
    semantic_assets = _semantic_assets(
        datasource_ir_index=datasource_ir_index,
        metric_ir_index=metric_ir_index,
        mapping=mapping,
        inventory=inventory,
    )
    proposal = _load_grouping_proposal(grouping_proposal_path)
    checked = check_grouping_proposal(proposal, semantic_assets)
    assets_by_id = {asset["datasource_id"]: asset for asset in semantic_assets}

    group_entries = []
    used_slugs: set[str] = set()
    ordered = sorted(checked["groups"], key=lambda item: item["display_name"].casefold())
    for proposed_group in ordered:
        primary_assets = [assets_by_id[datasource_id] for datasource_id in proposed_group["member_datasource_ids"]]
        slug = unique_slug(proposed_group["display_name"], semantic_hash_of(primary_assets)[0], used_slugs)
        group_entries.append(
            write_group(
                group={**proposed_group, "step2_key": slug},
                assets_by_id=assets_by_id,
                mapping=mapping,
                run_root=run_root,
                slug=slug,
                workflow_run_id=inventory["workflow_run_id"],
                candidate_catalog=candidate_catalog,
                candidate_schema=candidate_schema,
            )
        )
    # Propose's grouping as it was: step 2 works out the groups people see from it and their answers.
    write_json_artifact(
        {
            "schema_version": "1.0",
            "groups": [
                {
                    "key": entry["group_id"],
                    "display_name": group["display_name"],
                    "domain": group["domain"],
                    "confidence": group["confidence"],
                    "rationale": group["rationale"],
                    "members": group["member_datasource_ids"],
                    "helpers": group["helper_datasource_ids"],
                }
                for entry, group in zip(group_entries, ordered)
            ],
            "unplaced": checked["unplaced"],
            "ungrouped": checked["ungrouped"],
            "datasources": {
                asset["datasource_id"]: {
                    **{key: asset[key] for key in DATASOURCE_KEYS},
                    "source_system": asset["source_system"],
                }
                for asset in semantic_assets
            },
        },
        Path(run_root) / PROPOSED_GROUPING_FILE,
    )
    return {
        "schema_version": "1.0",
        "workflow_run_id": inventory["workflow_run_id"],
        "created_at": inventory["created_at"],
        "status": "COMPLETE",
        "grouping_proposal_path": Path(grouping_proposal_path).as_posix(),
        "groups": group_entries,
        "ungrouped_datasources": checked["ungrouped"],
        # Datasources the proposal did not place well: step 2 asks which group each belongs to.
        "unplaced_datasources": unplaced_entries(checked["unplaced"], assets_by_id),
        "grouping_problems": checked["problems"],
        "summary": {
            "datasource_count": len(semantic_assets),
            "semantic_group_count": len(group_entries),
            "ready_group_count": len(group_entries),
            "blocked_group_count": 0,
            "excluded_helper_count": len(checked["ungrouped"]),
            "unplaced_datasource_count": len(checked["unplaced"]),
        },
        "provenance": {"generator": {"name": "datasource-semantic-migration", "version": __version__}},
    }
