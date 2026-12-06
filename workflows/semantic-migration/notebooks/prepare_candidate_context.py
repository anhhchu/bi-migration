# Databricks notebook source
import json
from pathlib import Path

import yaml
from databricks.sdk import WorkspaceClient
from pyspark.sql import functions as F

from datasource_semantic_migration.decisions import carry_forward, mapping_target_tables, reopen_after_rebuild
from datasource_semantic_migration.notebook_results import format_notebook_result, render_volume_links_html
from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.business_questions import DIGEST_FILE, FROM_IMPORT_FILE, QUESTIONS_FILE, questions_dir
from datasource_semantic_migration.source_systems import source_system_of
from datasource_semantic_migration.sources.tableau.report_digest import report_digest
from datasource_semantic_migration.grain import apply_to_mapping, key_candidates, versioning, work_out_grain
from datasource_semantic_migration.table_decisions import (
    LEFT_OUT,
    apply_table_decisions,
    load_normalized_mapping,
    load_table_decisions,
)
from datasource_semantic_migration.table_matching import genie_context
from datasource_semantic_migration.unity_catalog import UnityCatalog


for widget_name in ("semantic_groups_index_path", "group_selector", "warehouse_id"):
    dbutils.widgets.text(widget_name, "")


def current_records(dataframe, relationship, side):
    rule = relationship.get("current_record")
    if not rule or rule["side"] not in {side, "both"}:
        return dataframe
    column_name = rule["recorded_to_column"]
    field = next(item for item in dataframe.schema.fields if item.name == column_name)
    value = rule["current_value"]
    predicate = F.col(column_name).isNull() if value is None else F.col(column_name) == F.lit(value).cast(field.dataType)
    return dataframe.filter(predicate)


def profile_relationship(relationship):
    left_definition = relationship["left"]
    right_definition = relationship["right"]
    left = spark.table(left_definition["table"])
    right = spark.table(right_definition["table"])
    left_columns = {field.name for field in left.schema.fields}
    right_columns = {field.name for field in right.schema.fields}
    required_left = set(left_definition["columns"]) | set(left_definition.get("unique_key", []))
    required_right = set(right_definition["columns"]) | set(right_definition.get("unique_key", []))
    temporal = relationship.get("temporal")
    if temporal:
        required_left.add(temporal["event_column"])
        required_right.update((temporal["valid_from_column"], temporal["valid_to_column"]))
    current = relationship.get("current_record")
    if current:
        if current["side"] in {"left", "both"}:
            required_left.add(current["recorded_to_column"])
        if current["side"] in {"right", "both"}:
            required_right.add(current["recorded_to_column"])
    missing_left = sorted(required_left - left_columns)
    missing_right = sorted(required_right - right_columns)
    result = {
        "name": relationship["name"],
        "cardinality": relationship["cardinality"],
        "left_table": left_definition["table"],
        "right_table": right_definition["table"],
        "missing_left_columns": missing_left,
        "missing_right_columns": missing_right,
    }
    if missing_left or missing_right:
        return {**result, "status": "BLOCKED"}

    left = current_records(left, relationship, "left")
    right = current_records(right, relationship, "right")
    left_alias = left.alias("left")
    right_alias = right.alias("right")
    predicates = [
        F.col(f"left.{left_column}") == F.col(f"right.{right_column}")
        for left_column, right_column in zip(left_definition["columns"], right_definition["columns"], strict=True)
    ]
    if temporal:
        predicates.append(F.col(f"left.{temporal['event_column']}") >= F.col(f"right.{temporal['valid_from_column']}"))
        upper_operator = F.col(f"left.{temporal['event_column']}") <= F.col(f"right.{temporal['valid_to_column']}")
        if not temporal.get("valid_to_inclusive", False):
            upper_operator = F.col(f"left.{temporal['event_column']}") < F.col(f"right.{temporal['valid_to_column']}")
        predicates.append(upper_operator)
    condition = predicates[0]
    for predicate in predicates[1:]:
        condition = condition & predicate
    unique_key = left_definition.get("unique_key") or left_definition["columns"]
    right_marker = (right_definition.get("unique_key") or right_definition["columns"])[0]
    joined = left_alias.join(right_alias, condition, "left").select(
        *(F.col(f"left.{column}").alias(column) for column in unique_key),
        F.col(f"right.{right_marker}").alias("__right_match"),
    )
    matches = joined.groupBy(*unique_key).agg(F.count("__right_match").alias("match_count"))
    left_count = left.count()
    left_identity_count = left.select(*unique_key).distinct().count()
    statistics = matches.agg(
        F.max("match_count").alias("maximum_matches"),
        F.sum(F.when(F.col("match_count") == 0, 1).otherwise(0)).alias("orphan_count"),
        F.sum(F.when(F.col("match_count") > 1, 1).otherwise(0)).alias("fanout_count"),
    ).first()
    maximum_matches = int(statistics.maximum_matches or 0)
    fanout_count = int(statistics.fanout_count or 0)
    orphan_count = int(statistics.orphan_count or 0)
    return {
        **result,
        "status": "READY" if maximum_matches <= 1 and left_count == left_identity_count else "BLOCKED",
        "left_row_count": left_count,
        "left_identity_count": left_identity_count,
        "maximum_matches_per_left_row": maximum_matches,
        "fanout_row_count": fanout_count,
        "orphan_row_count": orphan_count,
        "orphan_rate": orphan_count / left_identity_count if left_identity_count else 0.0,
    }


groups_index_path = Path(dbutils.widgets.get("semantic_groups_index_path"))
groups_index = json.loads(groups_index_path.read_text(encoding="utf-8"))
group_selector = dbutils.widgets.get("group_selector")
group_index = int(group_selector.split("|", 1)[0])
group = groups_index["groups"][group_index]
# The step 2 answers for this group, as they are now: a group left out at approval is built when an answer is undone
# (its datasources come back). Applied again in the migration Job, they change nothing.
run_root = groups_index_path.parent.parent
table_decisions = load_table_decisions(run_root)
status_before = group["status"]
if table_decisions["datasources"] or json.loads(Path(group["group_manifest_path"]).read_text(encoding="utf-8")).get(
    "left_out_datasources"
):
    apply_table_decisions(
        groups_index,
        table_decisions,
        catalog=UnityCatalog(WorkspaceClient()),
        normalized_mapping=load_normalized_mapping(run_root),
        only_group=group["group_id"],
    )
    if group["status"] != status_before:
        write_json_artifact(groups_index, groups_index_path)
if group["status"] == LEFT_OUT:
    raise ValueError(
        f"Every datasource of {group['display_name']} was left out in step 2. Bring one back to build this group."
    )
group_manifest_path = Path(group["group_manifest_path"])
group_manifest = json.loads(group_manifest_path.read_text(encoding="utf-8"))
mapping = yaml.safe_load(Path(group_manifest["mapping_path"]).read_text(encoding="utf-8"))
group_internal_path = Path(group_manifest["internal_path"])
# People's decisions on this group in the previous run of the same inputs, so nothing is decided twice.
carried = carry_forward(Path(group["group_path"]))
if carried:
    print(f"Carried {len(carried['decisions'])} decision(s) from run {carried['decisions'][0]['carried_from']}")
# A mapping changed in the App ("Rebuild this group"): the Metric View may read exactly the tables it maps now.
mapped_tables = mapping_target_tables(mapping)
if mapped_tables and mapped_tables != sorted(group_manifest["target_tables"]):
    print(f"Mapping changed: target tables {sorted(group_manifest['target_tables'])} -> {mapped_tables}")
    group_manifest["target_tables"] = mapped_tables
    write_json_artifact(group_manifest, group_manifest_path)
# Built again: edits applied to the previous Metric View wait for Repair and recheck again.
reopened = reopen_after_rebuild(Path(group["group_path"])) if (Path(group["group_path"]) / "metric-view.yaml").is_file() else 0
if reopened:
    print(f"{reopened} applied edit(s) wait for Repair and recheck again on the rebuilt Metric View")

def column(name):
    return F.col("`" + name.replace("`", "``") + "`")


catalog = UnityCatalog(WorkspaceClient())
mapping_changed = False
target_profiles = []
for target_table in group_manifest["target_tables"]:
    dataframe = spark.table(target_table)
    columns = {field.name: field.dataType.simpleString() for field in dataframe.schema.fields}
    record = catalog.get_table(target_table) or {}
    # Grain and business key, worked out from the data as information (a mapping that states them wins). One pass
    # counts the rows and the approximate distinct values of each candidate key; a few candidates are checked exactly.
    candidates = key_candidates(
        list(columns), table_name=target_table.split(".")[-1], versioned=versioning(list(columns))
    )
    statistics = dataframe.agg(
        F.count(F.lit(1)).alias("row_count"),
        *(
            # A multi-column key is counted by a hash of its columns, which approx_count_distinct always supports.
            F.approx_count_distinct(F.xxhash64(*map(column, key)) if len(key) > 1 else column(key[0])).alias(f"key_{index}")
            for index, key in enumerate(candidates)
        ),
    ).first()
    row_count = int(statistics["row_count"])
    worked_out = work_out_grain(
        list(columns),
        table_name=target_table.split(".")[-1],
        row_count=row_count,
        distinct_counts={tuple(key): int(statistics[f"key_{index}"] or 0) for index, key in enumerate(candidates)},
        is_unique=lambda key, frame=dataframe: frame.groupBy(*map(column, key)).count().filter("count > 1").limit(1).count() == 0,
        declared_key=record.get("primary_key"),
    )
    mapping_changed = apply_to_mapping(mapping, target_table, worked_out) or mapping_changed
    matching_mappings = [entry for entry in mapping["table_mappings"] if entry["target"]["table"] == target_table]
    business_keys = sorted({key for entry in matching_mappings for key in entry["target"].get("business_keys", [])})
    missing_keys = [key for key in business_keys if key not in columns]
    stated_grain = next((entry["target"]["grain"] for entry in matching_mappings if entry["target"].get("grain")), None)
    target_profiles.append(
        {
            "table": target_table,
            "comment": record.get("comment"),
            "columns": columns,
            "business_keys": business_keys,
            "missing_business_keys": missing_keys,
            "temporal_models": sorted({entry["target"].get("temporal_model", "none") for entry in matching_mappings}),
            "row_count": row_count,
            "grain": stated_grain or worked_out["grain"],
            "key_evidence": worked_out["key_evidence"],
            "worked_out_key": worked_out["business_key"],
            "versioned": worked_out["versioned"],
            "declared_key": record.get("primary_key") or [],
            "foreign_keys": record.get("foreign_keys") or [],
        }
    )
    print(f"{target_table}: {stated_grain or worked_out['grain'] or worked_out['key_evidence']} ({row_count:,} rows)")
if mapping_changed:
    # The worked-out grain goes into the group mapping (grain_source: data), where the build and the report read it.
    Path(group_manifest["mapping_path"]).write_text(yaml.safe_dump(mapping, sort_keys=False), encoding="utf-8")

relationship_profiles = [profile_relationship(relationship) for relationship in mapping.get("relationships", [])]
profile_status = "READY"
if any(item["missing_business_keys"] for item in target_profiles) or any(
    item["status"] == "BLOCKED" for item in relationship_profiles
):
    profile_status = "BLOCKED"
profile = {
    "schema_version": "1.0",
    "workflow_run_id": groups_index["workflow_run_id"],
    "group_id": group["group_id"],
    "candidate_metric_view_fqn": group_manifest["candidate_metric_view_fqn"],
    "allowed_target_tables": group_manifest["target_tables"],
    "targets": target_profiles,
    "relationships": relationship_profiles,
    "status": profile_status,
    # Table matching's hints (columns found by name, versioned tables) and the user's table list text.
    **genie_context(
        groups_index_path.parent,
        [item["datasource_id"] for item in group_manifest["datasources"] + group_manifest.get("supporting_datasources", [])],
    ),
}
profile_path = write_json_artifact(profile, group_internal_path / "target-profile.json")

# The candidate name is stable per group, so a rerun replaces the previous run's view. Drop it before
# the import, so the reconcile step only finds a view this run created. Only a Metric View is dropped.
candidate_fqn = group_manifest["candidate_metric_view_fqn"]
if spark.catalog.tableExists(candidate_fqn):
    quoted_candidate = ".".join(f"`{part}`" for part in candidate_fqn.split("."))
    existing_definition = "\n".join(str(row[0]) for row in spark.sql(f"SHOW CREATE TABLE {quoted_candidate}").collect())
    if "WITH METRICS" not in existing_definition.upper():
        raise RuntimeError(
            f"{candidate_fqn} already exists and is not a Metric View, so it was not replaced. "
            "Rename or remove it, or install into another schema."
        )
    spark.sql(f"DROP VIEW {quoted_candidate}")
    print(f"Dropped the previous candidate {candidate_fqn}; this run's import creates it again.")
# What each report sheet on these datasources shows, read from the workbooks by code: the import's Genie Code
# session writes the business questions each sheet answers from it. A workbook it cannot read never stops the build.
business_questions_folder = questions_dir(group_internal_path)
for stale_name in (FROM_IMPORT_FILE, QUESTIONS_FILE):
    (business_questions_folder / stale_name).unlink(missing_ok=True)
digest = {"schema_version": "1.0", "workbooks": [], "sheets": [], "problems": []}
try:
    if source_system_of(group_manifest) == "tableau":
        digest = report_digest(group_manifest)
except Exception as error:  # noqa: BLE001 - the digest is optional for the import
    digest["problems"].append({"reason": str(error)})
digest_path = write_json_artifact(digest, business_questions_folder / DIGEST_FILE)
business_questions_path = business_questions_folder / FROM_IMPORT_FILE
print(f"Report digest: {len(digest['sheets'])} sheet(s) from {len(digest['workbooks'])} workbook(s), "
      f"{len(digest.get('kpis') or [])} KPI(s) from {len(digest.get('datasources') or [])} datasource(s) without reports"
      + (f"; not read: {digest['problems']}" if digest["problems"] else ""))
result_path = group_internal_path / "importbi-result.json"
prompt_path = group_internal_path / "importbi-prompt.md"
prompt_path.write_text(
    f"""/importBI

Run unattended in semantic-only mode for the datasource group defined at:
`{group_manifest_path}`

Use the immutable table mapping:
`{group_manifest['mapping_path']}`

Use the deterministic target profile:
`{profile_path}`

Create or replace exactly this candidate Unity Catalog Metric View:
`{group_manifest['candidate_metric_view_fqn']}`

Do not create or modify dashboards or Genie Agents. Write only the result and business questions files named in this prompt; save no other file, such as a copy of the Metric View YAML. Use only the exact physical Databricks tables declared in the mapping. Preserve supported calculations, relationships, filters, aggregations, LOD semantics, parameters, units, formats, comments, display names, and synonyms. Never approximate business logic: if a translation could change any number or which rows are counted, leave the item out and list it in items_not_translated with the reason. A translation may differ from the source only in form (for example a boolean shown as Yes/No, a display format, or a rounding display); list each such difference in approximations.

Write a JSON result to `{result_path}` with these fields:

- metric_view_fqn: the Metric View created or replaced, or null if none was saved.
- status: SUCCESS, PARTIAL, or FAILED.
- dimensions_created, measures_created: lists of field names, not counts.
- items_not_translated: list of objects with name and reason for every Tableau field left out.
- source_tables_used: list of physical tables the Metric View reads.
- notes: list of strings.
- Optional: parameters_created (list of names) and approximations (objects with name, kind, and detail) for translated items that differ from the source only in form, never in results. Set kind to display when only how the value is shown differs (number or date format, arrows or other symbols, colors) and the values are identical; set it to value when the values themselves look different (for example text built with STR(), or Yes/No instead of true/false).
- Optional: renamed (objects with source_name, datasource, and metric_view_name) for every measure or dimension whose Metric View name differs from its Tableau caption, for example when two datasources define the same name differently and one gets a suffix.

If no Metric View is saved, write FAILED and fail the task.

After the Metric View is saved and the result is written, write the business questions the reports answer. The report digest `{digest_path}` lists each Tableau sheet built on these datasources: the fields it shows (aggregation, date part, table calculation), its filters, sorts, top-N, parameters, and the dashboards it is on. A datasource published on its own has no sheets: for it, the digest's `datasources` list its KPIs (its measures, calculated ones with their formulas), dimensions, dates, and hierarchies. Write its questions about the KPIs a business person tracks, skipping helpers that only draw a chart, each broken down by a dimension, hierarchy level, or period it is naturally analysed by, and spread across the KPIs. Write JSON to `{business_questions_path}` with `questions`: at most 15, the ones people read these reports for most. Cover every dashboard of every workbook in the digest once before writing a second question from any dashboard, starting with each dashboard's main numbers; sheets on no dashboard come last. Write one question for sheets that differ only in a filter value (sales for each region is one question by region), and write none for a sheet that only draws the dashboard (navigation arrows, labels, legends, spacers). Each question has:

- sheet_ids: the digest sheet_id of each sheet it comes from.
- kpi_ids: instead of sheet_ids, for a question from a datasource's KPIs: the digest kpi_id of each KPI it asks about.
- question: what a business person reads the sheet to answer, in plain words, with the sheet's fixed filters (for example "in 2023"), without Tableau or SQL terms.
- phrasings: two other ways a person would ask it.
- sql: one Databricks SQL query against `{group_manifest['candidate_metric_view_fqn']}` that answers it: MEASURE(<name>) for each measure, the sheet's dimensions in SELECT with GROUP BY ALL, its filters in WHERE, its sort and top-N as ORDER BY and LIMIT, a parameter at the value the digest gives; name each column, never SELECT *. Code runs every query after the build, so run one yourself only when unsure of its syntax.
- waiting_on: when the question needs a field you left out of the Metric View, that field's name as listed in items_not_translated, and no sql.
- note: when this Metric View can never answer it (a field from another datasource, a table calculation SQL cannot express), one plain sentence why, and no sql.

Write {{"questions": []}} when the digest lists no sheets and no KPIs. These questions never change the Metric View or the import result, and a problem writing them must not fail the task.
""",
    encoding="utf-8",
)
for key, value in {
    "group_path": group["group_path"],
    "group_manifest_path": str(group_manifest_path),
    "mapping_path": group_manifest["mapping_path"],
    "target_profile_path": str(profile_path),
    "prompt_path": str(prompt_path),
    "metric_view_fqn": group_manifest["candidate_metric_view_fqn"],
    "importbi_result_path": str(result_path),
    "report_digest_path": str(digest_path),
    "business_questions_path": str(business_questions_path),
}.items():
    dbutils.jobs.taskValues.set(key=key, value=value)
result = {
    "group_id": group["group_id"],
    "group_manifest_path": str(group_manifest_path),
    "target_profile_path": str(profile_path),
    "prompt_path": str(prompt_path),
    "metric_view_fqn": group_manifest["candidate_metric_view_fqn"],
    "report_digest_path": str(digest_path),
    "report_sheets": len(digest["sheets"]),
    "status": profile["status"],
}
if profile["status"] != "READY":
    raise RuntimeError(f"Target profile blocked candidate creation: {result}")
print("\n=== Prepare Candidate Context ===")
print(format_notebook_result(result))
displayHTML(render_volume_links_html(result))
dbutils.notebook.exit(format_notebook_result(result))
