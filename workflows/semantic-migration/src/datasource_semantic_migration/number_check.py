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
from .metric_repair import create_metric_view_sql, normalized_name, target_lineage
from .parity import (
    bind_columns,
    candidate_dimensions,
    choose_dimensions,
    column_key,
    compare_results,
    comparison_queries,
    combines_members,
    member_labels,
    member_relation_sql,
    measure_outcomes,
    parity_summary,
    plan_measures,
    quote,
    pair_parameters,
    join_view_sql,
    joined_members,
    member_for_table,
    replace_tables,
    renamed_measures,
    rewrite_join_references,
    shift_parameter_value,
    same_relation,
    relation_name,
    safe_column_names,
    shadow_metric_view,
    shadow_with_joins,
    shadow_source_sql,
    with_parameter_defaults,
)
from .sources.tableau.extracts import copy_extract, datasource_extracts, export_parquet, main_table
from .sources.tableau.formula_sql import FormulaTranslator

EXTRACT_RECORD = "extract.json"


def _quoted(name: str) -> str:
    """A catalog.schema.name as a quoted SQL name."""
    return ".".join(quote(part) for part in name.split("."))
# One aggregate around one argument without parentheses: SUM(source.amount), COUNT(DISTINCT id),
# SUM(CASE WHEN ... END). Only these get alternative aggregates tried against the numbers.
SINGLE_AGGREGATE = re.compile(r"^\s*([A-Za-z_]+)\s*\(\s*(DISTINCT\s+)?([^()]+?)\s*\)\s*$", re.IGNORECASE)
ALTERNATIVES = ("SUM({a})", "AVG({a})", "MIN({a})", "MAX({a})", "COUNT({a})", "COUNT(DISTINCT {a})")
MAXIMUM_REWRITE_MEASURES = 10


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _read(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


_PLAIN_COLUMN = re.compile(r"\s*`?([A-Za-z_]\w*)`?\s*")


def column_mappings(group_mapping: dict[str, Any]) -> dict[str, str]:
    """Column mappings: table entries may carry `columns: {Tableau field: Databricks column}`, and a unit conversion
    whose expression is just a column (On-Time % -> on_time_pct) pairs those two the same way."""
    mappings = {}
    for entry in (group_mapping or {}).get("table_mappings", []):
        for conversion in entry.get("unit_conversions") or []:
            plain = _PLAIN_COLUMN.fullmatch(str(conversion.get("target_expression") or ""))
            if plain and conversion.get("source_field"):
                mappings[str(conversion["source_field"])] = plain.group(1)
        mappings.update({str(tableau): str(databricks) for tableau, databricks in (entry.get("columns") or {}).items()})
    return mappings


def locate_extracts(manifest: dict[str, Any], inventory: dict[str, Any]) -> list[dict[str, Any]]:
    """Every datasource of the group with an extract in the upload, each with its first extract."""
    located = []
    for datasource in manifest["datasources"]:
        extracts = datasource_extracts(inventory, _read(datasource["datasource_ir_path"]))
        if extracts:
            located.append({"datasource": datasource, "extract": extracts[0]})
    return located


def _load_table(spark: Any, table: str, item: dict[str, Any], extract: dict[str, Any]) -> dict[str, str]:
    """One exported extract table as a staging table with Delta-safe column names; returns the name mapping."""
    safe_names = safe_column_names(item["columns"])
    select_list = ", ".join(f"{quote(original)} AS {quote(safe)}" for original, safe in safe_names.items())
    spark.sql(f"CREATE TABLE IF NOT EXISTS {table} AS SELECT {select_list} FROM parquet.`{item['parquet_path']}`")
    spark.sql(
        f"COMMENT ON TABLE {table} IS "
        + json.dumps(
            f"Tableau extract {extract['member_path']} ({item['table']}) from {Path(extract['package_path']).name}; for number checks"
        )
    )
    for original, safe in safe_names.items():
        spark.sql(f"ALTER TABLE {table} ALTER COLUMN {quote(safe)} COMMENT " + json.dumps(f"Tableau field: {original}"))
    return safe_names


def ensure_extract_tables(
    spark: Any, *, extract: dict[str, Any], run_root: Path, catalog: str, staging_schema: str
) -> list[dict[str, Any]]:
    """The extract's tables as staging tables, loaded once (cached by content key).

    A single-table extract (or one with a table named Extract) is one staging table, extract_<key>. A
    multi-table extract (one Tableau datasource of related tables) gives every table its own staging table,
    extract_<key>_<n>, with its Tableau table name in `relation`. The list of tables is kept beside the exported
    Parquet, so later checks in the run do not export again.
    """
    export_directory = run_root / "_internal" / "extracts" / extract["key"]
    listing = export_directory / "tables.json"
    if listing.is_file():
        tables = _read(listing)["tables"]
    else:
        work = Path(tempfile.mkdtemp(prefix="extract-"))
        try:
            local_hyper = work / "extract.hyper"
            copy_extract(extract["package_path"], extract["member_path"], local_hyper)
            tables = export_parquet(local_hyper, export_directory, work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        write_json_artifact({"tables": tables}, listing)
    # Extract tables are named schema.table, and a table name may contain dots (Hospital ER.csv_F885...).
    single = len(tables) == 1 or any(item["table"].split(".", 1)[-1].casefold() == "extract" for item in tables)
    chosen = [main_table(tables)] if single else tables
    loaded = []
    for position, item in enumerate(chosen):
        name = f"extract_{extract['key']}" if single else f"extract_{extract['key']}_{position}"
        table = f"{quote(catalog)}.{quote(staging_schema)}.{quote(name)}"
        record: dict[str, Any] = {"table": table.replace("`", ""), "loaded_now": False, "rows": item.get("rows")}
        if not single:
            record["relation"] = item["table"].split(".", 1)[-1]
        if not spark.catalog.tableExists(f"{catalog}.{staging_schema}.{name}"):
            record.update(loaded_now=True, column_names=_load_table(spark, table, item, extract))
        record["columns"] = spark.table(table).columns
        loaded.append(record)
    return loaded


def write_extract_record(internal_path: Path, record: dict[str, Any]) -> Path:
    return write_json_artifact(record, internal_path / "parity" / EXTRACT_RECORD)


def read_extract_record(internal_path: Path) -> dict[str, Any] | None:
    path = internal_path / "parity" / EXTRACT_RECORD
    return _read(path) if path.is_file() else None


def prepare_extract(spark: Any, *, group_path: Path, catalog: str, staging_schema: str) -> dict[str, Any]:
    """Locate and load the extract of every datasource in the group; record them, or why there is none.

    The first member's fields are also at the top level of the record, as in records with one extract.
    """
    internal_path = group_path / "_internal"
    manifest = _read(internal_path / "group-manifest.json")
    run_root = group_path.parents[1]
    located = locate_extracts(manifest, _read(run_root / "_internal" / "inventory" / "input-inventory.json"))
    if not located:
        record = {
            "status": "NO_EXTRACT",
            "reason": "no datasource in this group has an extract in the upload (TDS and TWB files contain no data)",
            "recorded_at": _now(),
        }
    else:
        members = []
        for item in located:
            extract = item["extract"]
            for table in ensure_extract_tables(
                spark, extract=extract, run_root=run_root, catalog=catalog, staging_schema=staging_schema
            ):
                members.append(
                    {
                        "datasource_id": item["datasource"]["datasource_id"],
                        "datasource_name": item["datasource"]["datasource_name"],
                        "extract": {key: extract[key] for key in ("package_path", "member_path", "byte_size", "key")},
                        **table,
                    }
                )
        record = {"status": "LOADED", **members[0], "members": members, "recorded_at": _now()}
    write_extract_record(internal_path, record)
    return record


def with_lod_columns(relation: str, plans: list[dict[str, Any]]) -> str:
    """The reference rows with the LOD columns the plans read, one layer at a time (an LOD of an LOD later)."""
    columns: dict[str, tuple[str, int]] = {}
    for plan in plans:
        columns.update({name: (value[0], int(value[1])) for name, value in (plan.get("lod_columns") or {}).items()})
    for layer in sorted({layer for _, layer in columns.values()}):
        items = ", ".join(f"{window} AS {quote(name)}" for name, (window, level) in sorted(columns.items()) if level == layer)
        relation = f"(SELECT *, {items} FROM {relation}) AS lod_layer_{layer}"
    return relation


MAXIMUM_PARAMETER_SHIFTS = 12


def _compare_with_data_parameter_values(
    spark: Any,
    *,
    result: dict[str, Any],
    plans: list[dict[str, Any]],
    source_measures: list[dict[str, Any]],
    datasource_irs: list[dict[str, Any]],
    extract_columns: list[str],
    parameters_used: dict[tuple[int, str], set[str]],
    metric_view: dict[str, Any],
    source_sql: str,
    shadow_view: str,
    extract_table: str,
    output_columns: list[tuple[str, str]],
    binding: dict[str, Any],
    dimensions: list[dict[str, str]],
    run: Any,
    fixed_shifts: dict[str, int] | None = None,
    join_views: tuple[str, ...] = (),
) -> None:
    """Measures empty on both sides with the saved parameter values, compared again with values that select data.

    Only date and year parameters move, all by the same number of years so their ranges keep their shape, on
    both sides (Tableau's and the Metric View's parameters, paired by pair_parameters). The first shift that gives
    the Tableau reference a value is used, from the latest data back; the outcome records the values.
    """
    plan_by_measure = {plan["measure"]: plan for plan in plans}
    definitions = {(item["_definition"], normalized_name(item.get("display_name"))): item for item in source_measures}
    mv_parameters = list(metric_view.get("parameters") or [])
    pending = []
    for outcome in result["outcomes"]:
        plan = plan_by_measure.get(outcome["measure"])
        if outcome.get("reason_code") != "EMPTY_EVERYWHERE" or not plan or plan.get("source_definition") is None:
            continue
        key = (plan["source_definition"], normalized_name(plan.get("source_measure")))
        tableau_parameters = {item.get("name"): item for item in datasource_irs[plan["source_definition"]].get("parameters", [])}
        pairs = pair_parameters(list(tableau_parameters.values()), mv_parameters)
        shiftable = {name for name in parameters_used.get(key, set())
                     if shift_parameter_value((tableau_parameters.get(name) or {}).get("default_value"), 0) is not None}
        if shiftable and shiftable <= set(pairs) and key in definitions:
            pending.append((plan, key, pairs))
    if not pending:
        return
    # Years the data covers, from the date columns of the extract.
    date_columns = [binding["bound"][name] for name, data_type in output_columns
                    if name in binding["bound"] and data_type.lower().startswith(("date", "timestamp"))]
    if not date_columns:
        return
    row = spark.sql(
        "SELECT " + ", ".join(f"MIN(YEAR({quote(column)})) AS a{index}, MAX(YEAR({quote(column)})) AS b{index}"
                              for index, column in enumerate(sorted(set(date_columns))))
        + f" FROM {extract_table}"
    ).collect()[0].asDict()
    years = [value for value in row.values() if value is not None]
    if not years:
        return
    # The shifts tried depend on the group's parameters and data only, so every run tries the same ones.
    parameter_years = [
        int(match.group(1))
        for ir in datasource_irs
        for item in ir.get("parameters", [])
        if shift_parameter_value(item.get("default_value"), 0) is not None
        and (match := re.search(r"(\d{4})", str(item.get("default_value") or "")))
    ]
    if not parameter_years:
        return
    shifts = [target - max(parameter_years) for target in range(max(years) + 5, min(years) - 1, -1)]
    shifts = [shift for shift in dict.fromkeys(shifts) if shift][:MAXIMUM_PARAMETER_SHIFTS]
    shifts += [shift for shift in dict.fromkeys((fixed_shifts or {}).values()) if shift not in shifts]
    trial_view = shadow_view.replace("`", "") + "_parameters"
    quoted_trial_view = ".".join(quote(part) for part in trial_view.split("."))

    def trials_for(shift: int, items: list[tuple]) -> list[tuple]:
        translators = [
            FormulaTranslator({**ir, "parameters": [
                {**item, "default_value": shift_parameter_value(item.get("default_value"), shift) or item.get("default_value")}
                for item in ir.get("parameters", [])
            ]}, extract_columns)
            for ir in datasource_irs
        ]
        trials = []
        for plan, key, pairs in items:
            translator = translators[key[0]]
            try:
                reference_sql, family, _ = translator.measure_reference(definitions[key])
            except ValueError:
                continue
            trials.append(({**plan, "reference_sql": reference_sql, "family": family, "trusted": False,
                            "lod_columns": dict(translator.usage.get("lods") or {})}, key, pairs))
        return trials

    # 1. For each measure, the shift whose values cover the most groups (the densest window, latest on ties), so a
    #    window with one or two rows does not stand in for the measure. A fixed shift (planted-error tests) is kept.
    fixed = fixed_shifts or {}
    density: dict[str, dict[int, int]] = {}
    for shift in shifts:
        items = [item for item in pending if fixed.get(item[0]["measure"], shift) == shift]
        trials = trials_for(shift, items)
        if not trials:
            continue
        probe = comparison_queries(shadow_view=quoted_trial_view, extract_table=with_lod_columns(extract_table, [t[0] for t in trials]),
                                   plans=[t[0] for t in trials], dimension=dimensions[0] if dimensions else None)
        rows = [row.asDict() for row in spark.sql(probe["reference"]).collect()]
        for index, trial in enumerate(trials):
            groups = sum(row.get(f"m{index}") is not None for row in rows)
            if groups:
                density.setdefault(trial[0]["measure"], {})[shift] = groups
    chosen_shift = {measure: max(found, key=lambda shift: (found[shift], -shifts.index(shift))) for measure, found in density.items()}
    # 2. Compare each measure at its shift, both sides moved by the same years.
    for shift in dict.fromkeys(chosen_shift.values()):
        live = trials_for(shift, [item for item in pending if chosen_shift.get(item[0]["measure"]) == shift])
        if not live:
            continue
        names = {mv_name for _, _, pairs in live for mv_name in pairs.values()}
        shifted_view = {**metric_view, "parameters": [
            {**item, "default": shift_parameter_value(item.get("default"), shift) or item.get("default")} if item["name"] in names else item
            for item in mv_parameters
        ]}
        spark.sql(create_metric_view_sql(trial_view, shadow_metric_view(shifted_view, source_sql, join_views)))
        try:
            live_plans = [trial[0] for trial in live]
            comparisons = [run(live_plans, dimension, view=quoted_trial_view) for dimension in [None, *dimensions]]
        finally:
            spark.sql(f"DROP VIEW IF EXISTS {quoted_trial_view}")
        replaced = {outcome["measure"]: outcome for outcome in measure_outcomes(live_plans, comparisons)}
        for index, outcome in enumerate(result["outcomes"]):
            if outcome["measure"] not in replaced:
                continue
            trial = next(item for item in live if item[0]["measure"] == outcome["measure"])
            values_used = {
                tableau: shift_parameter_value(next((item.get("default_value") for item in datasource_irs[trial[1][0]].get("parameters", [])
                                                     if item.get("name") == tableau), None), shift)
                for tableau in trial[2]
            }
            result["outcomes"][index] = {**replaced[outcome["measure"]], "parameter_shift_years": shift,
                                         "parameter_values": {k: v for k, v in values_used.items() if v}}


def rewrite_alternatives(expression: str) -> list[str]:
    """Expressions for a mismatch to try against the numbers: other single aggregates of the same argument, and,
    for any expression that sums, every SUM taken as MAX (a value the source repeats on every row, such as a
    table-wide maximum, is summed once per row: SUM(max_volume_by_hour) is the row count times the maximum)."""
    expression = expression or ""
    alternatives = []
    match = SINGLE_AGGREGATE.match(expression)
    if match:
        alternatives = [template.format(a=match.group(3).strip()) for template in ALTERNATIVES]
    if re.search(r"\bSUM\s*\(", expression, flags=re.IGNORECASE):
        alternatives.append(re.sub(r"\bSUM\s*\(", "MAX(", expression, flags=re.IGNORECASE))
    current = re.sub(r"\s+", "", expression).casefold()
    seen, result = {current}, []
    for item in alternatives:
        key = re.sub(r"\s+", "", item).casefold()
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def preferred_rewrite(expressions: list[str]) -> str:
    """The rewrite to suggest among several the numbers verify: MAX over AVG, which pass together only when every row
    holds the same value (a value the source repeats), so the value taken once says what is meant; else the first."""
    averages = [item for item in expressions if re.match(r"\s*AVG\s*\(", item, flags=re.IGNORECASE)]
    maximums = [item for item in expressions if re.match(r"\s*MAX\s*\(", item, flags=re.IGNORECASE)]
    return maximums[0] if averages and maximums else expressions[0]


def _search_rewrites(
    spark: Any,
    *,
    metric_view: dict[str, Any],
    source_sql: str,
    plans: list[dict[str, Any]],
    outcomes: list[dict[str, Any]],
    dimensions: list[dict[str, str]],
    shadow_view: str,
    run: Any,
    join_views: tuple[str, ...] = (),
) -> dict[str, str]:
    """For mismatches: an alternative expression that reproduces the reference at the total and every grouping.

    All alternatives go in one shadow view, compared as the check compares measures (run: LOD columns, each
    reference's extract table), so the search costs a few queries. Whether a suggestion may be applied without a
    person depends on the reference (see metric_repair._apply_number_check).
    """
    by_name = {plan["measure"]: plan for plan in plans}
    candidates = [
        outcome for outcome in outcomes
        if outcome["status"] == "FAILED_VALUE" and outcome["measure"] in by_name
        and rewrite_alternatives(outcome.get("candidate_expression") or "")
    ][:MAXIMUM_REWRITE_MEASURES]
    if not candidates:
        return {}
    shadow = shadow_metric_view(metric_view, source_sql, join_views)
    trial_plans: list[dict[str, Any]] = []
    for position, outcome in enumerate(candidates):
        for index, expression in enumerate(rewrite_alternatives(outcome["candidate_expression"])):
            name = f"trial_{position}_{index}"
            shadow.setdefault("measures", []).append({"name": name, "expr": expression})
            trial_plans.append({**by_name[outcome["measure"]], "measure": name, "comparable": True,
                                "_original": outcome["measure"], "_expression": expression})
    view = shadow_view.replace("`", "") + "_try"
    try:
        spark.sql(create_metric_view_sql(view, shadow))
        quoted_view = ".".join(quote(part) for part in view.split("."))
        verified: dict[str, list[str]] = {}
        for dimension in [None, *dimensions]:
            results = run(trial_plans, dimension, view=quoted_view)
            for plan in trial_plans:
                if plan["measure"] in results:
                    verified.setdefault(plan["measure"], []).append(results[plan["measure"]]["status"])
        passing: dict[str, list[str]] = {}
        for plan in trial_plans:
            statuses = verified.get(plan["measure"], [])
            if statuses and all(status in {"EXACT", "WITHIN_TOLERANCE"} for status in statuses):
                passing.setdefault(plan["_original"], []).append(plan["_expression"])
        return {measure: preferred_rewrite(expressions) for measure, expressions in passing.items()}
    except Exception:
        return {}
    finally:
        spark.sql(f"DROP VIEW IF EXISTS {'.'.join(quote(part) for part in view.split('.'))}")


def _output_columns(spark: Any, source: str, parameters: list[dict[str, Any]] | None = None) -> list[tuple[str, str]]:
    def describe(text: str) -> list[tuple[str, str]]:
        text = text.strip()
        is_query = bool(text) and text.split(None, 1)[0].upper() in {"SELECT", "WITH"}
        rows = spark.sql(f"DESCRIBE QUERY {text}" if is_query else f"DESCRIBE TABLE {text}").collect()
        return [(row["col_name"], row["data_type"]) for row in rows if row["col_name"] and not row["col_name"].startswith("#")]

    try:
        return describe(source)
    except Exception:
        # The source may use the Metric View's parameters, which DESCRIBE QUERY does not know: try their defaults.
        substituted = with_parameter_defaults(source, parameters or [])
        if substituted == source:
            raise
        return describe(substituted)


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
    fixed_parameter_shifts: dict[str, int] | None = None,
    join_tables: bool = True,
) -> dict[str, Any]:
    """Compare one candidate definition with the extract. Never raises: problems become reasons.

    With search_rewrites, trusted mismatches get an alternative aggregate verified by the numbers
    (outcome suggested_expression), for repair to apply. join_tables joins a relationships extract's tables as
    the candidate joins its own; when that fails, the check runs again without it rather than compare nothing.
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
    # Records written before groups loaded every member's extract hold one extract at the top level.
    members = list(extract_record.get("members") or [extract_record])
    # Extracts are checked together only when the candidate stacks the datasources' rows (UNION ALL); for a
    # join, the first extract already holds Tableau's joined rows, so stacking would mix unrelated rows.
    source_text = str(metric_view.get("source") or "")
    # Tableau relationships keep each table apart in the extract: join those tables as the candidate joins its own.
    joined = (
        joined_members(metric_view, members, group_mapping)
        if join_tables and len(members) > 1 and not combines_members(source_text, members, group_mapping)
        else None
    )
    if joined:
        order = [joined["main"], *dict.fromkeys(item["member"] for item in joined["joins"].values())]
        join_aliases = {alias: order.index(item["member"]) for alias, item in joined["joins"].items()}
        join_tables = {alias: item["table"] for alias, item in joined["joins"].items()}
        members = [members[index] for index in order]
        result["combined_note"] = (
            f"Checked on {members[0].get('datasource_name')}'s extract tables "
            + ", ".join(str(member.get("relation")) for member in members)
            + ", joined as the Metric View joins them: Tableau relationships keep each table apart in the extract."
        )
    elif len(members) > 1 and not combines_members(source_text, members, group_mapping):
        # The first datasource's extract; of a multi-table extract, its largest table (as Tableau's main table).
        first = [member for member in members if member.get("datasource_id") == members[0].get("datasource_id")]
        chosen = max(first, key=lambda member: member.get("rows") or 0)
        result["combined_note"] = (
            f"Checked on {chosen.get('datasource_name')}'s extract"
            + (f" table {chosen['relation']}" if chosen.get("relation") else "")
            + " only: the candidate does not stack the datasources' or tables' rows with UNION ALL."
        )
        members = [chosen]
    for member in members:
        if not spark.catalog.tableExists(member["table"]):
            return finish("the cached extract table no longer exists; run the Datasource number check to reload it")
    primary_table = ".".join(quote(part) for part in members[0]["table"].split("."))
    for member in members:
        member["columns"] = list(member.get("columns") or spark.table(member["table"]).columns)
    # Every member's columns, once each by normalized name (tables of one datasource have different columns).
    extract_columns: list[str] = []
    seen_columns: set[str] = set()
    for member in members:
        for column in member["columns"]:
            if column_key(column) not in seen_columns:
                seen_columns.add(column_key(column))
                extract_columns.append(column)
    # A group that combines datasources (a UNION ALL candidate) is checked on all their extracts together; joined
    # tables are read by the shadow view's joins, so its source is the main table alone.
    extract_table = primary_table if len(members) == 1 or joined else member_relation_sql(members, extract_columns)
    suffix = f"_{label}" if label else ""
    shadow_view = (
        f"{quote(catalog)}.{quote(staging_schema)}."
        + quote(f"shadow_{manifest['group_id'].replace('-', '_')[:36]}_{members[0]['extract']['key'][:8]}{suffix}")
    )
    result.update(
        datasource=", ".join(str(member.get("datasource_name")) for member in members),
        extract=members[0].get("extract"),
        extract_table=members[0]["table"],
        members=[
            {"datasource": member.get("datasource_name"), "extract_table": member["table"], "extract": member.get("extract")}
            for member in members
        ],
        shadow_metric_view=shadow_view.replace("`", ""),
    )
    plans: list[dict[str, Any]] = []
    join_views: dict[str, str] = {}
    shadow_join_views: tuple[str, ...] = ()
    helper_views: list[str] = []
    try:
        output_columns = _output_columns(spark, str(metric_view.get("source") or ""), metric_view.get("parameters"))
        binding = bind_columns(
            output_columns, members[0]["columns"] if joined else extract_columns, metric_view=metric_view,
            column_mappings=column_mappings(group_mapping),
        )
        # Constants each UNION ALL branch sets (such as source_table) come from which member a row belongs to.
        labels = member_labels(str(metric_view.get("source") or ""), members, group_mapping, binding["unbound"])
        for name, expression in labels.items():
            binding["derived"][name] = expression
            binding["how"][name] = "label per datasource"
        binding["unbound"] = [name for name in binding["unbound"] if name not in labels]
        binding["computed"] = [name for name in binding.get("computed", []) if name not in labels]
        # Columns the source computes (a subquery's MAX, a window) that the extract cannot supply: when the source reads
        # only tables the main extract table fully covers, the candidate's own source runs on a view of that table.
        own_source = None
        if binding["unbound"] and (joined or not metric_view.get("joins")):
            tables = target_lineage({"source": metric_view.get("source")})
            if tables and all(member_for_table(table, members[:1], group_mapping) == 0 for table in tables):
                views = {}
                for position, table in enumerate(tables):
                    view_sql, lacking = join_view_sql(
                        members[0]["table"], members[0]["columns"], _output_columns(spark, table), column_mappings(group_mapping)
                    )
                    if lacking:
                        views = {}
                        break
                    views[table] = f"{shadow_view.replace('`', '')}_source_{position}"
                    spark.sql(f"CREATE OR REPLACE VIEW {_quoted(views[table])} AS {view_sql}")
                    helper_views.append(views[table])
                if views:
                    own_source = replace_tables(str(metric_view.get("source")), {table: _quoted(name) for table, name in views.items()})
                    for name in binding["unbound"]:
                        binding["how"][name] = "computed by the candidate's own source on the extract"
                    result["source_on_extract"] = {"tables": views, "computed_columns": binding["unbound"]}
                    binding["unbound"], binding["computed"] = [], []
        if joined:
            # Each join reads a view of its extract table that has the joined Databricks table's columns.
            unbound: dict[str, list[str]] = {}
            for alias, position in join_aliases.items():
                view_sql, unbound[alias] = join_view_sql(
                    members[position]["table"], members[position]["columns"],
                    _output_columns(spark, join_tables[alias]), column_mappings(group_mapping),
                )
                join_views[alias] = f"{shadow_view.replace('`', '')}_{re.sub(r'[^A-Za-z0-9_]', '_', alias)[:24]}"
                spark.sql(f"CREATE OR REPLACE VIEW {_quoted(join_views[alias])} AS {view_sql}")
            shadow_join_views = tuple(_quoted(name) for name in join_views.values())
            shadow_definition, join_missing = shadow_with_joins(
                metric_view, {alias: _quoted(name) for alias, name in join_views.items()}, unbound
            )
            joined_columns: dict[str, str] = {}
            result["join_views"] = {alias: {"view": name, "missing_columns": unbound[alias]} for alias, name in join_views.items()}
        else:
            # Joined tables' columns come from the extract too, which already holds the rows Tableau joined.
            shadow_definition, joined_columns, join_missing = rewrite_join_references(metric_view, extract_columns)
        binding["joined"] = joined_columns
        result["binding"] = binding
        if "filter" in join_missing:
            return finish(
                f"the Metric View filter uses joined column(s) {', '.join(join_missing['filter'])} that the extract does not have"
            )
        # Measures from every datasource in the group, the first member first; each is translated with its
        # own definition, over the extract columns (the datasources share the same fields).
        primary = members[0].get("datasource_id")
        ordered = sorted(manifest["datasources"], key=lambda item: item["datasource_id"] != primary)
        member_by_datasource = {member.get("datasource_id"): index for index, member in enumerate(members)}
        source_measures, translators, datasource_irs = [], [], []
        defined_by: dict[str, set[int]] = {}
        for position, item in enumerate(ordered):
            datasource_irs.append(_read(item["datasource_ir_path"]))
            translators.append(FormulaTranslator(datasource_irs[-1], extract_columns))
            for measure in _read(item["metric_ir_path"])["measures"]:
                source_measures.append(
                    {
                        **measure, "_definition": position, "_datasource_name": item.get("datasource_name"),
                        "_workbook": Path(str(item.get("source_path") or "")).stem,
                    }
                )
                if item["datasource_id"] in member_by_datasource:
                    defined_by.setdefault(normalized_name(measure.get("display_name")), set()).add(
                        member_by_datasource[item["datasource_id"]]
                    )
        import_result_path = Path(str(manifest.get("group_path") or "")) / "_internal" / "importbi-result.json"
        import_result = _read(import_result_path) if manifest.get("group_path") and import_result_path.is_file() else {}
        renamed = renamed_measures(metric_view, source_measures, import_result.get("renamed"))
        result["renamed"] = {name: item.get("display_name") for name, item in renamed.items()}
        relations_used: dict[tuple[int, str], set[str]] = {}
        lods_used: dict[tuple[int, str], dict[str, tuple[str, int]]] = {}
        parameters_used: dict[tuple[int, str], set[str]] = {}

        def reference_for(measure: dict[str, Any]) -> tuple[Any, ...]:
            translator = translators[measure["_definition"]]
            reference = translator.measure_reference(measure)
            key = (measure["_definition"], normalized_name(measure.get("display_name")))
            relations_used[key] = set(translator.usage.get("relations") or ())
            lods_used[key] = dict(translator.usage.get("lods") or {})
            parameters_used[key] = set(translator.usage.get("parameter_names") or ())
            return reference

        plans = plan_measures(
            metric_view=metric_view,
            source_measures=source_measures,
            output_columns=output_columns,
            binding=binding,
            reference_for=reference_for,
            renamed=renamed,
        )
        for plan in plans:
            if plan["comparable"] and plan["measure"] in join_missing:
                plan.update(
                    comparable=False, reason_code="JOINED_COLUMN_MISSING",
                    reason=(
                        f"Uses {', '.join(dict.fromkeys(join_missing[plan['measure']]))} of a joined table, which the "
                        "extract does not have."
                    ),
                )
        # Each reference covers the rows of the datasources that define the measure: a row count of one
        # datasource counts that datasource's rows; a measure every datasource defines covers all rows.
        everyone = tuple(range(len(members)))
        for plan in plans:
            plan["reference_members"] = sorted(
                defined_by.get(normalized_name(plan.get("source_measure") or plan["measure"])) or everyone
            )

        # LOD columns each reference reads, computed on the reference rows before comparing.
        for plan in plans:
            if plan["comparable"] and plan.get("source_definition") is not None:
                plan["lod_columns"] = lods_used.get((plan["source_definition"], normalized_name(plan.get("source_measure"))), {})

        # Members that are tables of one Tableau datasource: each reference covers the table its fields come from.
        for plan in plans:
            if not plan["comparable"] or plan.get("source_definition") is None:
                continue
            datasource_id = ordered[plan["source_definition"]]["datasource_id"]
            tables = [index for index, member in enumerate(members) if member.get("relation") and member.get("datasource_id") == datasource_id]
            if not tables:
                continue
            used = relations_used.get((plan["source_definition"], normalized_name(plan.get("source_measure"))), set())
            names = {relation_name(item) for item in used}
            matching = [index for index in tables if any(same_relation(members[index]["relation"], item) for item in used)]
            if len(names) > 1:
                plan.update(
                    comparable=False, reason_code="SEVERAL_TABLES",
                    reason=(
                        f"Uses fields of several related {members[tables[0]].get('datasource_name')} tables ({', '.join(sorted(names))}); "
                        "the check compares measures of one table."
                    ),
                )
            elif used and not matching:
                plan.update(comparable=False, reason_code="TABLE_NOT_IN_EXTRACT",
                            reason=f"Its table {', '.join(sorted(names))} is not in the extract.")
            else:
                plan["reference_members"] = matching or tables

        def reference_relation(member_indexes: tuple[int, ...]) -> str:
            if len(members) == 1 or member_indexes == everyone:
                return extract_table
            return member_relation_sql(members, extract_columns, include=set(member_indexes))

        source_sql = own_source or shadow_source_sql(extract_table, output_columns, binding)
        spark.sql(create_metric_view_sql(
            shadow_view.replace("`", ""), shadow_metric_view(shadow_definition, source_sql, shadow_join_views)
        ))
        dimensions = candidate_dimensions(shadow_definition, {**binding, "bound": {**binding["bound"], **joined_columns}})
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

        def run(subset: list[dict[str, Any]], dimension: dict[str, str] | None, view: str = shadow_view) -> dict[str, Any]:
            merged: dict[str, Any] = {}
            by_members: dict[tuple[int, ...], list[dict[str, Any]]] = {}
            if joined and dimension:
                # A joined table's measure is compared in total only: grouping it by the main table's columns follows
                # Tableau's relationship rules, which the reference on that table alone does not reproduce.
                subset = [plan for plan in subset if set(plan.get("reference_members") or everyone) in ({0}, set(everyone))]
            for plan in subset:
                by_members.setdefault(tuple(plan.get("reference_members") or everyone), []).append(plan)
            for member_indexes, group_plans in by_members.items():
                queries = comparison_queries(
                    shadow_view=view, extract_table=with_lod_columns(reference_relation(member_indexes), group_plans),
                    plans=group_plans, dimension=dimension,
                )
                candidate_rows = [item.asDict() for item in spark.sql(queries["candidate"]).collect()]
                reference_rows = [item.asDict() for item in spark.sql(queries["reference"]).collect()]
                merged.update(
                    compare_results(group_plans, candidate_rows, reference_rows, grouped_by=dimension["dimension"] if dimension else None)
                )
            return merged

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
                plan.update(
                    comparable=False, reason_code="QUERY_FAILED",
                    reason=f"Comparison query failed: {query_errors[plan['measure']]}",
                )
        result["plans"] = plans
        result["outcomes"] = measure_outcomes(plans, comparisons)
        try:
            _compare_with_data_parameter_values(
                spark, result=result, plans=plans, source_measures=source_measures, datasource_irs=datasource_irs,
                extract_columns=extract_columns, parameters_used=parameters_used, metric_view=shadow_definition,
                source_sql=source_sql, shadow_view=shadow_view, extract_table=extract_table, output_columns=output_columns,
                binding=binding, dimensions=chosen, run=run, fixed_shifts=fixed_parameter_shifts,
                join_views=shadow_join_views,
            )
        except Exception as error:  # noqa: BLE001 - the saved-value results stand
            result["parameter_search_error"] = str(error)[:500]
        if search_rewrites:
            suggestions = _search_rewrites(
                spark, metric_view=shadow_definition, source_sql=source_sql,
                plans=[plan for plan in plans if plan["comparable"]], outcomes=result["outcomes"],
                dimensions=chosen, shadow_view=shadow_view, run=run, join_views=shadow_join_views,
            )
            for outcome in result["outcomes"]:
                if outcome["measure"] in suggestions:
                    outcome["suggested_expression"] = suggestions[outcome["measure"]]
        return finish()
    except Exception as error:
        if joined:
            # Joining the extract's tables failed: check the way it worked before, and say why.
            fallback = run_number_check(
                spark, manifest=manifest, metric_view=metric_view, group_mapping=group_mapping,
                extract_record=extract_record, catalog=catalog, staging_schema=staging_schema, label=label,
                search_rewrites=search_rewrites, fixed_parameter_shifts=fixed_parameter_shifts, join_tables=False,
            )
            fallback["joined_check_error"] = str(error)[:1000]
            fallback["combined_note"] = (
                f"Joining the extract's tables as the Metric View joins them failed ({str(error)[:200]}), so only the "
                "main table was checked. " + str(fallback.get("combined_note") or "")
            ).strip()
            return fallback
        result["plans"] = plans
        result["error"] = str(error)[:2000]
        return finish(f"the shadow Metric View could not be created or queried: {str(error)[:300]}")
    finally:
        spark.sql(f"DROP VIEW IF EXISTS {shadow_view}")
        for name in [*join_views.values(), *helper_views]:
            spark.sql(f"DROP VIEW IF EXISTS {_quoted(name)}")
