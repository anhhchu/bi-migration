"""Run number checks with Spark: load a group's extract, build the shadow Metric View, compare.

Shared by the load_extracts task, the repair steps (before and after a patch), and the standalone
Datasource number check notebook. The pure logic lives in parity.py and sources/tableau/.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .artifacts import write_json_artifact
from .metric_repair import create_metric_view_sql
from .parity import (
    bind_columns,
    candidate_dimensions,
    choose_dimensions,
    compare_results,
    comparison_queries,
    measure_outcomes,
    parity_summary,
    plan_measures,
    quote,
    safe_column_names,
    shadow_metric_view,
    shadow_source_sql,
)
from .sources.tableau.extracts import copy_extract, datasource_extracts, export_parquet, main_table
from .sources.tableau.formula_sql import FormulaTranslator

EXTRACT_RECORD = "extract.json"
# One aggregate around one argument without parentheses: SUM(source.amount), COUNT(DISTINCT id),
# SUM(CASE WHEN ... END). Only these get alternative aggregates tried against the numbers.
SINGLE_AGGREGATE = re.compile(r"^\s*([A-Za-z_]+)\s*\(\s*(DISTINCT\s+)?([^()]+?)\s*\)\s*$", re.IGNORECASE)
ALTERNATIVES = ("SUM({a})", "AVG({a})", "MIN({a})", "MAX({a})", "COUNT({a})", "COUNT(DISTINCT {a})")
MAXIMUM_REWRITE_MEASURES = 10


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _read(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def column_mappings(group_mapping: dict[str, Any]) -> dict[str, str]:
    """Optional column mappings: table entries may carry `columns: {Tableau field: Databricks column}`."""
    return {
        str(tableau): str(databricks)
        for entry in (group_mapping or {}).get("table_mappings", [])
        for tableau, databricks in (entry.get("columns") or {}).items()
    }


def locate_extract(manifest: dict[str, Any], inventory: dict[str, Any]) -> dict[str, Any] | None:
    """The first datasource of the group with an extract in the upload, and that extract."""
    for datasource in manifest["datasources"]:
        extracts = datasource_extracts(inventory, _read(datasource["datasource_ir_path"]))
        if extracts:
            return {"datasource": datasource, "extract": extracts[0]}
    return None


def extract_table_name(catalog: str, staging_schema: str, key: str) -> str:
    return f"{quote(catalog)}.{quote(staging_schema)}.{quote('bim_x_' + key)}"


def ensure_extract_table(
    spark: Any, *, extract: dict[str, Any], run_root: Path, catalog: str, staging_schema: str
) -> dict[str, Any]:
    """The extract as a staging table, loaded once (cached by content key) with Delta-safe column names."""
    table = extract_table_name(catalog, staging_schema, extract["key"])
    record: dict[str, Any] = {"table": table.replace("`", ""), "loaded_now": False}
    if not spark.catalog.tableExists(f"{catalog}.{staging_schema}.bim_x_{extract['key']}"):
        work = Path(tempfile.mkdtemp(prefix="extract-"))
        try:
            local_hyper = work / "extract.hyper"
            copy_extract(extract["package_path"], extract["member_path"], local_hyper)
            tables = export_parquet(local_hyper, run_root / "_internal" / "extracts" / extract["key"], work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        chosen = main_table(tables)
        safe_names = safe_column_names(chosen["columns"])
        select_list = ", ".join(f"{quote(original)} AS {quote(safe)}" for original, safe in safe_names.items())
        spark.sql(f"CREATE TABLE IF NOT EXISTS {table} AS SELECT {select_list} FROM parquet.`{chosen['parquet_path']}`")
        spark.sql(
            f"COMMENT ON TABLE {table} IS "
            + json.dumps(f"Tableau extract {extract['member_path']} from {Path(extract['package_path']).name}; for number checks")
        )
        for original, safe in safe_names.items():
            spark.sql(f"ALTER TABLE {table} ALTER COLUMN {quote(safe)} COMMENT " + json.dumps(f"Tableau field: {original}"))
        record.update(loaded_now=True, tables=[{key: item[key] for key in ("table", "rows")} for item in tables],
                      column_names=safe_names)
    record["columns"] = spark.table(table).columns
    return record


def write_extract_record(internal_path: Path, record: dict[str, Any]) -> Path:
    return write_json_artifact(record, internal_path / "parity" / EXTRACT_RECORD)


def read_extract_record(internal_path: Path) -> dict[str, Any] | None:
    path = internal_path / "parity" / EXTRACT_RECORD
    return _read(path) if path.is_file() else None


def prepare_extract(spark: Any, *, group_path: Path, catalog: str, staging_schema: str) -> dict[str, Any]:
    """Locate and load the group's extract; record which one, or why there is none."""
    internal_path = group_path / "_internal"
    manifest = _read(internal_path / "group-manifest.json")
    run_root = group_path.parents[1]
    located = locate_extract(manifest, _read(run_root / "_internal" / "inventory" / "input-inventory.json"))
    if located is None:
        record = {
            "status": "NO_EXTRACT",
            "reason": "no datasource in this group has an extract in the upload (TDS and TWB files contain no data)",
            "recorded_at": _now(),
        }
    else:
        extract = located["extract"]
        table = ensure_extract_table(spark, extract=extract, run_root=run_root, catalog=catalog, staging_schema=staging_schema)
        record = {
            "status": "LOADED",
            "datasource_id": located["datasource"]["datasource_id"],
            "datasource_name": located["datasource"]["datasource_name"],
            "extract": {key: extract[key] for key in ("package_path", "member_path", "byte_size", "key")},
            **table,
            "recorded_at": _now(),
        }
    write_extract_record(internal_path, record)
    return record


def rewrite_alternatives(expression: str) -> list[str]:
    """Other single aggregates of the same argument, for a mismatch to try against the numbers."""
    match = SINGLE_AGGREGATE.match(expression or "")
    if not match:
        return []
    current = re.sub(r"\s+", "", expression).casefold()
    alternatives = [template.format(a=match.group(3).strip()) for template in ALTERNATIVES]
    return [item for item in alternatives if re.sub(r"\s+", "", item).casefold() != current]


def _search_rewrites(
    spark: Any,
    *,
    metric_view: dict[str, Any],
    source_sql: str,
    plans: list[dict[str, Any]],
    outcomes: list[dict[str, Any]],
    dimensions: list[dict[str, str]],
    extract_table: str,
    shadow_view: str,
) -> dict[str, str]:
    """For trusted mismatches with a single aggregate: an alternative aggregate that reproduces the
    reference at the total and every grouping. All alternatives go in one shadow view and one query per
    grouping, so the search costs a few queries."""
    by_name = {plan["measure"]: plan for plan in plans}
    candidates = [
        outcome for outcome in outcomes
        if outcome["status"] == "FAILED_VALUE" and outcome.get("trusted_reference")
        and rewrite_alternatives(outcome.get("candidate_expression") or "")
    ][:MAXIMUM_REWRITE_MEASURES]
    if not candidates:
        return {}
    shadow = shadow_metric_view(metric_view, source_sql)
    trial_plans: list[dict[str, Any]] = []
    for position, outcome in enumerate(candidates):
        for index, expression in enumerate(rewrite_alternatives(outcome["candidate_expression"])):
            name = f"bim_try_{position}_{index}"
            shadow.setdefault("measures", []).append({"name": name, "expr": expression})
            trial_plans.append({**by_name[outcome["measure"]], "measure": name, "comparable": True,
                                "_original": outcome["measure"], "_expression": expression})
    view = shadow_view.replace("`", "") + "_try"
    try:
        spark.sql(create_metric_view_sql(view, shadow))
        quoted_view = ".".join(quote(part) for part in view.split("."))
        verified: dict[str, list[str]] = {}
        for dimension in [None, *dimensions]:
            queries = comparison_queries(shadow_view=quoted_view, extract_table=extract_table, plans=trial_plans, dimension=dimension)
            results = compare_results(
                trial_plans,
                [row.asDict() for row in spark.sql(queries["candidate"]).collect()],
                [row.asDict() for row in spark.sql(queries["reference"]).collect()],
                grouped_by=dimension["dimension"] if dimension else None,
            )
            for plan in trial_plans:
                status = results[plan["measure"]]["status"]
                verified.setdefault(plan["measure"], []).append(status)
        suggestions: dict[str, str] = {}
        for plan in trial_plans:
            statuses = verified.get(plan["measure"], [])
            if statuses and all(status in {"EXACT", "WITHIN_TOLERANCE"} for status in statuses):
                suggestions.setdefault(plan["_original"], plan["_expression"])
        return suggestions
    except Exception:
        return {}
    finally:
        spark.sql(f"DROP VIEW IF EXISTS {'.'.join(quote(part) for part in view.split('.'))}")


def _output_columns(spark: Any, source: str) -> list[tuple[str, str]]:
    source = source.strip()
    is_query = bool(source) and source.split(None, 1)[0].upper() in {"SELECT", "WITH"}
    rows = spark.sql(f"DESCRIBE QUERY {source}" if is_query else f"DESCRIBE TABLE {source}").collect()
    return [(row["col_name"], row["data_type"]) for row in rows if row["col_name"] and not row["col_name"].startswith("#")]


def run_number_check(
    spark: Any,
    *,
    manifest: dict[str, Any],
    metric_view: dict[str, Any],
    group_mapping: dict[str, Any],
    extract_record: dict[str, Any] | None,
    catalog: str,
    staging_schema: str,
    label: str = "",
    search_rewrites: bool = False,
) -> dict[str, Any]:
    """Compare one candidate definition with the extract. Never raises: problems become reasons.

    With search_rewrites, trusted mismatches get an alternative aggregate verified by the numbers
    (outcome suggested_expression), for repair to apply.
    """
    result: dict[str, Any] = {
        "schema_version": "1.0",
        "group_id": manifest["group_id"],
        "group_name": manifest.get("display_name"),
        "metric_view_fqn": manifest["candidate_metric_view_fqn"],
        "started_at": _now(),
        "outcomes": [],
    }

    def finish(reason: str | None = None) -> dict[str, Any]:
        result["summary"] = parity_summary(result["outcomes"], available=bool(result["outcomes"]), reason=reason)
        result["finished_at"] = _now()
        return result

    if not extract_record or extract_record.get("status") != "LOADED":
        return finish((extract_record or {}).get("reason") or "the group's extract was not loaded")
    extract_table = ".".join(quote(part) for part in extract_record["table"].split("."))
    if not spark.catalog.tableExists(extract_record["table"]):
        return finish("the cached extract table no longer exists; run the Datasource number check to reload it")
    suffix = f"_{label}" if label else ""
    shadow_view = (
        f"{quote(catalog)}.{quote(staging_schema)}."
        + quote(f"bim_shadow_{manifest['group_id'].replace('-', '_')[:36]}_{extract_record['extract']['key'][:8]}{suffix}")
    )
    result.update(
        datasource=extract_record.get("datasource_name"),
        extract=extract_record.get("extract"),
        extract_table=extract_record["table"],
        shadow_metric_view=shadow_view.replace("`", ""),
    )
    extract_columns = list(extract_record.get("columns") or spark.table(extract_table).columns)
    plans: list[dict[str, Any]] = []
    try:
        output_columns = _output_columns(spark, str(metric_view.get("source") or ""))
        binding = bind_columns(
            output_columns, extract_columns, metric_view=metric_view, column_mappings=column_mappings(group_mapping)
        )
        result["binding"] = binding
        # Measures from every datasource in the group, the one with the extract first; each is translated
        # with its own definition, over this extract's columns (the datasources share the same fields).
        primary = extract_record.get("datasource_id")
        ordered = sorted(manifest["datasources"], key=lambda item: item["datasource_id"] != primary)
        source_measures, translators = [], []
        for position, item in enumerate(ordered):
            translators.append(FormulaTranslator(_read(item["datasource_ir_path"]), extract_columns))
            for measure in _read(item["metric_ir_path"])["measures"]:
                source_measures.append({**measure, "_definition": position})
        plans = plan_measures(
            metric_view=metric_view,
            source_measures=source_measures,
            output_columns=output_columns,
            binding=binding,
            reference_for=lambda measure: translators[measure["_definition"]].measure_reference(measure),
        )
        source_sql = shadow_source_sql(extract_table, output_columns, binding)
        spark.sql(create_metric_view_sql(shadow_view.replace("`", ""), shadow_metric_view(metric_view, source_sql)))
        dimensions = candidate_dimensions(metric_view, binding)
        distinct_counts: dict[str, int] = {}
        if dimensions:
            columns = sorted({item["extract_column"] for item in dimensions})
            row = spark.sql(
                "SELECT " + ", ".join(f"COUNT(DISTINCT {quote(column)}) AS c{index}" for index, column in enumerate(columns))
                + f" FROM {extract_table}"
            ).collect()[0]
            distinct_counts = {column: row[f"c{index}"] for index, column in enumerate(columns)}
        chosen = choose_dimensions(dimensions, distinct_counts)
        result["dimensions"] = chosen

        def run(subset: list[dict[str, Any]], dimension: dict[str, str] | None) -> dict[str, Any]:
            queries = comparison_queries(shadow_view=shadow_view, extract_table=extract_table, plans=subset, dimension=dimension)
            candidate_rows = [item.asDict() for item in spark.sql(queries["candidate"]).collect()]
            reference_rows = [item.asDict() for item in spark.sql(queries["reference"]).collect()]
            return compare_results(subset, candidate_rows, reference_rows, grouped_by=dimension["dimension"] if dimension else None)

        comparable = [plan for plan in plans if plan["comparable"]]
        comparisons, query_errors = [], {}
        for dimension in [None, *chosen]:
            try:
                comparisons.append(run(comparable, dimension))
            except Exception:
                # One failing measure must not hide the others: retry one measure at a time.
                merged: dict[str, Any] = {}
                for plan in comparable:
                    try:
                        merged.update(run([plan], dimension))
                    except Exception as error:
                        query_errors.setdefault(plan["measure"], str(error)[:500])
                comparisons.append(merged)
        for plan in plans:
            if plan["comparable"] and plan["measure"] in query_errors:
                plan.update(comparable=False, reason=f"Comparison query failed: {query_errors[plan['measure']]}")
        result["plans"] = plans
        result["outcomes"] = measure_outcomes(plans, comparisons)
        if search_rewrites:
            suggestions = _search_rewrites(
                spark, metric_view=metric_view, source_sql=source_sql, plans=plans, outcomes=result["outcomes"],
                dimensions=chosen, extract_table=extract_table, shadow_view=shadow_view,
            )
            for outcome in result["outcomes"]:
                if outcome["measure"] in suggestions:
                    outcome["suggested_expression"] = suggestions[outcome["measure"]]
        return finish()
    except Exception as error:
        result["plans"] = plans
        result["error"] = str(error)[:2000]
        return finish(f"the shadow Metric View could not be created or queried: {str(error)[:300]}")
    finally:
        spark.sql(f"DROP VIEW IF EXISTS {shadow_view}")
