# Databricks notebook source
# Planted-error test of the number check: break each group's measures on purpose (another aggregate,
# constant, filter, or column) in copies of its Metric View, run the number check on each copy, and count
# how many broken measures it reports as different. Nothing is changed in the group: the copies exist
# only as temporary shadow views. Writes groups/<group>/_internal/parity/planted-errors.json.
import json
from collections import Counter
from pathlib import Path

import yaml

from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.mutations import KINDS, mutate_view, score
from datasource_semantic_migration.number_check import _output_columns, prepare_extract, run_number_check

for widget_name in ("group_paths", "catalog", "staging_schema"):
    dbutils.widgets.text(widget_name, "")
catalog = dbutils.widgets.get("catalog").strip()
staging_schema = dbutils.widgets.get("staging_schema").strip()
NUMERIC = ("tinyint", "smallint", "int", "bigint", "float", "double", "decimal")

summary = {}
for group_path in [Path(item.strip().rstrip("/")) for item in dbutils.widgets.get("group_paths").split(",") if item.strip()]:
    internal_path = group_path / "_internal"
    manifest = json.loads((internal_path / "group-manifest.json").read_text(encoding="utf-8"))
    metric_view = yaml.safe_load((group_path / "metric-view.yaml").read_text(encoding="utf-8")) or {}
    group_mapping = yaml.safe_load((group_path / "mapping.yaml").read_text(encoding="utf-8")) or {}
    extract_record = prepare_extract(spark, group_path=group_path, catalog=catalog, staging_schema=staging_schema)
    common = {"manifest": manifest, "group_mapping": group_mapping, "extract_record": extract_record,
              "catalog": catalog, "staging_schema": staging_schema}
    baseline = run_number_check(spark, metric_view=metric_view, label="pe_base", **common)
    numeric_columns = [
        name for name, data_type in _output_columns(spark, str(metric_view.get("source") or ""), metric_view.get("parameters"))
        if data_type.lower().startswith(NUMERIC)
    ]
    results = []
    for kind in KINDS:
        mutated_view, changed = mutate_view(metric_view, kind, numeric_columns)
        if not changed:
            continue
        # Compared at the baseline's parameter values, so a change of window cannot hide or fake a difference.
        shifts = {item["measure"]: item["parameter_shift_years"] for item in baseline["outcomes"] if item.get("parameter_shift_years")}
        mutated = run_number_check(spark, metric_view=mutated_view, label=f"pe_{kind}", fixed_parameter_shifts=shifts, **common)
        for item in score(baseline, mutated, changed):
            results.append({"kind": kind, **item})
    counts = Counter(item["verdict"] for item in results)
    caught, missed = counts.get("CAUGHT", 0), counts.get("MISSED", 0)
    group_summary = {
        "group": manifest["group_id"],
        "baseline_matches": sum(item["status"] in {"PASS_EXACT", "PASS_WITH_TOLERANCE"} for item in baseline["outcomes"]),
        "planted": len(results),
        "caught": caught,
        "missed": missed,
        "no_effect": counts.get("NO_EFFECT", 0),
        "not_compared": counts.get("NOT_COMPARED", 0),
        "catch_rate": caught / (caught + missed) if caught + missed else None,
        "by_kind": {kind: dict(Counter(item["verdict"] for item in results if item["kind"] == kind)) for kind in KINDS},
    }
    write_json_artifact({**group_summary, "results": results}, internal_path / "parity" / "planted-errors.json")
    summary[manifest["group_id"]] = group_summary
    print(json.dumps(group_summary, indent=2))
    for item in results:
        if item["verdict"] == "MISSED":
            print(f"  MISSED {item['kind']}: {item['measure']} -> {item['expression']}")

print(json.dumps(summary, indent=2))
dbutils.notebook.exit(json.dumps(summary))
