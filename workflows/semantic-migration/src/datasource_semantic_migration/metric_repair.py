from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import yaml

from .action_items import entry_names


# Any SQL aggregate satisfies a per-row formula's need for one. MEASURE() composes already-aggregated
# measures; *_AGG covers the rest (ST_UNION_AGG, ARRAY_AGG, ...).
AGGREGATE_PATTERN = re.compile(
    r"\b(MEASURE|SUM|TRY_SUM|AVG|TRY_AVG|MEAN|COUNT|COUNT_IF|APPROX_COUNT_DISTINCT|APPROX_PERCENTILE|MIN|MAX"
    r"|MEDIAN|MODE|PERCENTILE\w*|STDDEV\w*|VARIANCE|VAR_POP|VAR_SAMP|ANY_VALUE|FIRST|FIRST_VALUE|LAST|LAST_VALUE"
    r"|MIN_BY|MAX_BY|BOOL_AND|BOOL_OR|EVERY|SOME|BIT_AND|BIT_OR|BIT_XOR|CORR|COVAR_POP|COVAR_SAMP|KURTOSIS"
    r"|SKEWNESS|COLLECT_SET|COLLECT_LIST|LISTAGG|STRING_AGG|REGR_\w+|HLL_\w+|\w+_AGG)\s*\(",
    re.IGNORECASE,
)
# A bare column reference, the only expression the deterministic patch can wrap in SUM() safely.
BARE_COLUMN_PATTERN = re.compile(r"`[^`]+`|[A-Za-z_][A-Za-z0-9_]*")
# Aggregate families: a source field's default aggregation and the SQL functions that satisfy it.
# Only base fields are checked: calculations are often rewritten legitimately (LOD values taken with
# MAX, ratios built from MEASURE()), which this check cannot tell apart from mistakes.
SOURCE_AGGREGATE_FAMILIES = {
    "SUM": "SUM", "AVG": "AVG", "AVERAGE": "AVG", "COUNT": "COUNT", "COUNT_DISTINCT": "COUNT_DISTINCT",
    "COUNTD": "COUNT_DISTINCT", "MIN": "MIN", "MAX": "MAX", "MEDIAN": "MEDIAN", "STDEV": "STDDEV",
    "STDEVP": "STDDEV", "VAR": "VARIANCE", "VARP": "VARIANCE", "PERCENTILE": "PERCENTILE",
    "ROW_COUNT": "ROW_COUNT",
}
SATISFYING_FAMILIES = {
    # A row count may be written COUNT(1), COUNT(*), COUNT_IF, a SUM of 1s, or COUNT(DISTINCT key) across joins.
    "ROW_COUNT": {"COUNT", "COUNT_IF", "SUM", "COUNT_DISTINCT"},
    "SUM": {"SUM", "COUNT_IF"},
    "COUNT": {"COUNT", "COUNT_IF", "SUM"},
    "COUNT_DISTINCT": {"COUNT_DISTINCT"},
    "AVG": {"AVG"},
    "MIN": {"MIN"},
    "MAX": {"MAX"},
    "MEDIAN": {"MEDIAN", "PERCENTILE"},
    "STDDEV": {"STDDEV"},
    "VARIANCE": {"VARIANCE"},
    "PERCENTILE": {"PERCENTILE", "MEDIAN"},
}
# Totals written with higher-order functions (often to avoid double counting across joins), and window
# measures, cannot be read.
UNREADABLE_AGGREGATION_PATTERN = re.compile(
    r"\b(AGGREGATE|REDUCE|COLLECT_SET|COLLECT_LIST|ARRAY_AGG)\s*\(|\)\s*OVER\s*\(", re.IGNORECASE
)
# SQL aggregates the check does not map to a family: their presence means the check cannot judge the
# expression, so it is skipped rather than flagged (for example try_sum, ANY_VALUE, MAX_BY).
UNMAPPED_AGGREGATE_FUNCTIONS = {
    "ANY", "ANY_VALUE", "APPROX_COUNT_DISTINCT", "APPROX_PERCENTILE", "APPROX_TOP_K", "BIT_AND", "BIT_OR",
    "BIT_XOR", "BOOL_AND", "BOOL_OR", "CORR", "COUNT_MIN_SKETCH", "COVAR_POP", "COVAR_SAMP", "EVERY", "FIRST",
    "FIRST_VALUE", "KURTOSIS", "LAST", "LAST_VALUE", "LISTAGG", "MAX_BY", "MIN_BY", "MODE", "SKEWNESS", "SOME",
    "STRING_AGG", "TRY_AVG", "TRY_SUM",
}
UNMAPPED_AGGREGATE_PREFIXES = ("HLL_", "REGR_")
TARGET_FUNCTION_PATTERN = re.compile(r"\b([A-Za-z_]+)\s*\(\s*(DISTINCT\b)?", re.IGNORECASE)
TARGET_FUNCTION_FAMILIES = {
    "SUM": "SUM", "AVG": "AVG", "MEAN": "AVG", "COUNT": "COUNT", "COUNT_IF": "COUNT_IF", "MIN": "MIN",
    "MAX": "MAX", "MEDIAN": "MEDIAN", "VARIANCE": "VARIANCE", "VAR_POP": "VARIANCE", "VAR_SAMP": "VARIANCE",
}
SINGLE_AGGREGATE_PATTERN = re.compile(r"^\s*([A-Za-z_]+)\s*\(\s*(DISTINCT\s+)?(`[^`]+`|[A-Za-z_][A-Za-z0-9_]*)\s*\)\s*$", re.IGNORECASE)
# Dispositions that settle a measure without a target: they need a person, not a repair.
EXCLUSION_STATUSES = {"EXCLUDED_UNSUPPORTED", "EXCLUDED_BY_IMPORT", "EXCLUDED_BY_DECISION", "NOT_COMPARABLE"}
FQN_PATTERN = re.compile(r"(?<![A-Za-z0-9_])(?:`([^`]+)`|([A-Za-z_][\w-]*))\."
                         r"(?:`([^`]+)`|([A-Za-z_][\w-]*))\."
                         r"(?:`([^`]+)`|([A-Za-z_][\w-]*))")


DEFAULT_POLICY = {
    "critical_metric_translation_coverage": 1.0,
    "overall_metric_translation_coverage": 0.95,
    "governed_disposition_coverage": 1.0,
    "retained_metric_evidence_coverage": 1.0,
    "measure_queryability": 1.0,
    "unsafe_relationship_count": 0,
    "blocking_finding_count": 0,
    "critical_regression_count": 0,
}


def normalized_name(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").strip()).casefold()


def exact_name(value: str | None) -> str:
    """A name with its spaces tidied but its case kept: patients and Patients are different measures."""
    return re.sub(r"\s+", " ", (value or "").strip())


def pair_measures(source_names: Iterable[str], target_names: Iterable[str]) -> dict[str, str]:
    """Source measure name -> target measure name: the exact name first, then the one unpaired target whose
    name differs only in case (Discount Cy -> Discount CY). Two sources that differ only in case never share a
    target, so patients (a column sum) is not paired with Patients (a count) when Patients exists."""
    sources = [exact_name(name) for name in source_names]
    remaining = {exact_name(name): name for name in target_names}
    paired: dict[str, str] = {}
    for name in sources:
        if name in remaining:
            paired[name] = remaining.pop(name)
    for name in sources:
        if name in paired:
            continue
        same = [target for target in remaining if normalized_name(target) == normalized_name(name)]
        rivals = [other for other in sources if other not in paired and normalized_name(other) == normalized_name(name)]
        if len(same) == 1 and len(rivals) == 1:
            paired[name] = remaining.pop(same[0])
    return paired


def renamed_measures(
    metric_view: dict[str, Any],
    definitions: list[dict[str, Any]],
    renames: list[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Metric View measures whose name differs from their source measure, paired with that measure.

    definitions are the source measures, each with `_datasource_name` and `_workbook` (the file name).
    First the renames the import reported (source name, Metric View name, optionally the datasource); then,
    for older runs, only an exact name with a bracketed suffix naming one datasource or workbook of the group,
    as the import writes when two datasources define the same name differently. Nothing else is guessed.
    """
    by_name: dict[str, list[dict[str, Any]]] = {}
    for item in definitions:
        by_name.setdefault(normalized_name(item.get("display_name")), []).append(item)

    def owned_by(candidates: list[dict[str, Any]], tag: str | None) -> dict[str, Any] | None:
        if not tag:
            return candidates[0] if len(candidates) == 1 else None
        key = normalized_name(tag)
        owners = [
            item for item in candidates
            if key and (key in normalized_name(item.get("_datasource_name")) or key in normalized_name(item.get("_workbook")))
        ]
        return owners[0] if len(owners) == 1 else None

    paired: dict[str, dict[str, Any]] = {}
    names = [str(item.get("name")) for item in metric_view.get("measures", [])]
    for rename in renames or []:
        target, source = rename.get("metric_view_name"), rename.get("source_name")
        if target in names and source:
            match = owned_by(by_name.get(normalized_name(source), []), rename.get("datasource"))
            if match:
                paired[target] = match
    for name in names:
        if name in paired or normalized_name(name) in by_name:
            continue
        suffix = re.fullmatch(r"(?P<base>.*\S)\s*\((?P<tag>[^()]+)\)\s*", name)
        if suffix:
            match = owned_by(by_name.get(normalized_name(suffix.group("base")), []), suffix.group("tag"))
            if match:
                paired[name] = match
    return paired


def renamed_in(before: dict[str, Any], after: dict[str, Any]) -> dict[str, str]:
    """Measures a change renamed, old name -> new name: a measure ``before`` has and ``after`` does not, and one
    ``after`` has and ``before`` does not, with the same expression. Each pairs once; an expression shared by two
    measures that are gone, or by two new ones, pairs nothing, so a rename is never guessed."""
    def expression(measure: dict[str, Any]) -> str:
        # Without any whitespace: SUM( source.x ) and SUM(source.x) are one expression.
        return re.sub(r"\s+", "", str(measure.get("expr") or "")).casefold()

    old = {exact_name(measure.get("name")): measure for measure in before.get("measures") or []}
    new = {exact_name(measure.get("name")): measure for measure in after.get("measures") or []}
    gone: dict[str, list[str]] = {}
    for name in set(old) - set(new):
        gone.setdefault(expression(old[name]), []).append(name)
    added: dict[str, list[str]] = {}
    for name in set(new) - set(old):
        added.setdefault(expression(new[name]), []).append(name)
    return {
        names[0]: added[key][0]
        for key, names in gone.items()
        if key and len(names) == 1 and len(added.get(key) or []) == 1
    }


def document_hash(document: Any) -> str:
    payload = json.dumps(document, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def metric_view_yaml(document: dict[str, Any]) -> str:
    return yaml.safe_dump(document, sort_keys=False, width=120)


def query_measures(
    run_sql: Callable[[str], Any],
    metric_view_fqn: str,
    metric_view: dict[str, Any],
    *,
    reuse: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Query each measure of the deployed Metric View once; `run_sql` raises when a query fails.

    `reuse` is a record from `query_results_record`. Its results are returned without querying when
    it describes this exact Metric View definition, because then the queries would only repeat.
    Returns the results and whether they were reused.
    """
    if (
        reuse
        and reuse.get("metric_view_fqn") == metric_view_fqn
        and reuse.get("metric_view_hash") == document_hash(metric_view)
        and isinstance(reuse.get("results"), dict)
    ):
        return reuse["results"], True
    quoted_fqn = ".".join(f"`{part}`" for part in metric_view_fqn.split("."))
    results: dict[str, Any] = {}
    for measure in metric_view.get("measures", []):
        name = str(measure.get("name", ""))
        query_sql = f"SELECT MEASURE(`{name.replace('`', '``')}`) FROM {quoted_fqn}"
        try:
            run_sql(query_sql)
            results[normalized_name(name)] = {"status": "PASS", "sql": query_sql}
        except Exception as error:  # noqa: BLE001 - any query error is evidence for this measure
            results[normalized_name(name)] = {"status": "FAIL", "sql": query_sql, "error": str(error)[:1000]}
    return results, False


def query_results_record(metric_view_fqn: str, metric_view: dict[str, Any], results: dict[str, Any]) -> dict[str, Any]:
    """Query results tied to the Metric View definition they were measured on."""
    return {
        "schema_version": "1.0",
        "metric_view_fqn": metric_view_fqn,
        "metric_view_hash": document_hash(metric_view),
        "results": results,
    }


def _join_sources(document: dict[str, Any]) -> list[str]:
    sources = [str(document.get("source") or "")]
    for join in document.get("joins") or []:
        if isinstance(join, dict):
            sources.extend(_join_sources(join))
    return sources


def _is_query(source: str) -> bool:
    words = source.strip().lstrip("(").split(None, 1)
    return bool(words) and words[0].upper() in {"SELECT", "WITH"}


def _query_tables(source: str) -> list[str] | None:
    """The catalog.schema.table names a SQL source reads in FROM and JOIN, read with sqlglot: never a column (in
    ``p.pricing.default``, ``p`` is a table's alias and ``pricing.default`` a struct field) and never a CTE. None when
    the source is not a query sqlglot can read; the text is then searched for dotted names, as before."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    try:
        statements = [statement for statement in sqlglot.parse(source, read="databricks") if statement is not None]
    except (SqlglotError, RecursionError):
        return None
    tables = []
    for statement in statements:
        for table in statement.find_all(exp.Table):
            if table.catalog and table.db and table.name:
                tables.append(f"{table.catalog}.{table.db}.{table.name}")
    return tables


def target_lineage(document: dict[str, Any]) -> list[str]:
    """Every table the Metric View reads: its source and the source of every join, at any depth. A SQL source is
    read as SQL (its FROM and JOIN tables); a source that names a table, or SQL that cannot be read, by its dotted
    names."""
    matches = []
    for source in _join_sources(document):
        tables = _query_tables(source) if _is_query(source) else None
        if tables is not None:
            matches.extend(tables)
            continue
        for match in FQN_PATTERN.finditer(source):
            parts = [match.group(1) or match.group(2), match.group(3) or match.group(4), match.group(5) or match.group(6)]
            matches.append(".".join(parts))
    return sorted(set(matches))


def lineage_columns(document: dict[str, Any]) -> dict[str, list[str]]:
    """The columns a Metric View's SQL sources read from each table (custom_sql.read_query), for people: a table's
    columns are evidence of what it is used for. Empty for a source that names a table."""
    from .custom_sql import read_query

    columns: dict[str, list[str]] = {}
    for source in _join_sources(document):
        if not _is_query(source):
            continue
        for table, names in (read_query(source, "databricks").get("table_columns") or {}).items():
            columns.setdefault(table, [])
            columns[table].extend(name for name in names if name not in columns[table])
    return columns


def disallowed_tables(document: dict[str, Any], allowed_tables: Iterable[str]) -> list[str]:
    allowed = {table.casefold() for table in allowed_tables}
    return [table for table in target_lineage(document) if table.casefold() not in allowed]


def _definition(measure: dict[str, Any]) -> tuple[Any, Any]:
    expression = measure.get("expression") or {}
    return (measure.get("aggregation"), " ".join(str(expression.get("formula") or "").split()).casefold())


def _unsupported_dependencies(
    source_measures: dict[str, dict[str, Any]], excluded: set[str]
) -> dict[str, dict[str, str]]:
    """Measures built on something a Metric View cannot hold: per measure, the first such dependency and why.

    Roots are table calculations (INDEX, WINDOW_MAX, ...) and items the import left out on purpose; a measure that
    depends on one, directly or through other calculations, cannot be repaired by translating it.
    """
    def root_reason(measure: dict[str, Any]) -> str | None:
        classification = (measure.get("expression") or {}).get("classification") or {}
        if classification.get("semantic_type") == "TABLE_CALCULATION" or classification.get("table_calculation_functions"):
            functions = ", ".join(classification.get("table_calculation_functions") or []) or "table calculation"
            return f"a table calculation ({functions})"
        if normalized_name(measure.get("display_name")) in excluded:
            return "left out by the import"
        if measure.get("status") == "UNSUPPORTED":
            return "not supported in a Metric View"
        return None

    result: dict[str, dict[str, str]] = {}
    for name, measure in source_measures.items():
        seen, stack = {name}, [(measure, None)]
        while stack and name not in result:
            current, via = stack.pop()
            for dependency in current.get("dependencies", []):
                if dependency.get("kind") != "calculation":
                    continue
                dependency_name = exact_name(dependency.get("target_name"))
                target = source_measures.get(dependency_name)
                if not target or dependency_name in seen:
                    continue
                seen.add(dependency_name)
                reason = root_reason(target)
                if reason:
                    result[name] = {"dependency": dependency_name, "reason": reason, **({"via": via} if via else {})}
                    break
                stack.append((target, via or dependency_name))
    return result


def _source_measure_index(
    source_metric_irs: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[tuple[str, dict[str, Any]]]]:
    """Source measures by exact name, plus same-named measures (in another datasource) whose definitions differ;
    a Metric View holds one. Names that differ only in case are different measures."""
    result: dict[str, dict[str, Any]] = {}
    conflicts = []
    for metric_ir in source_metric_irs:
        for measure in metric_ir.get("measures", []):
            key = exact_name(measure.get("display_name"))
            if key not in result:
                result[key] = measure
            elif _definition(measure) != _definition(result[key]):
                conflicts.append((key, measure))
    return result, conflicts


def _pair_with_renamed_twins(
    pairing: dict[str, str],
    source_metric_irs: list[dict[str, Any]],
    source_measures: dict[str, dict[str, Any]],
    metric_view: dict[str, Any],
    targets: dict[str, dict[str, Any]],
    renames: list[dict[str, Any]] | None,
) -> dict[str, str]:
    """Add to a name pairing each unpaired source measure whose Metric View measure was renamed (renamed_measures)."""
    definitions, original = [], {}
    for metric_ir in source_metric_irs:
        owner = {"_datasource_name": metric_ir.get("datasource_name"), "_workbook": Path(str(metric_ir.get("source_path") or "")).stem}
        for measure in metric_ir.get("measures", []):
            definitions.append({**measure, **owner})
            original[id(definitions[-1])] = measure
    key_by_name = {str(item.get("name")): key for key, item in targets.items()}
    paired, taken = dict(pairing), set(pairing.values())
    for target_name, definition in renamed_measures(metric_view, definitions, renames).items():
        key, target_key = exact_name(definition.get("display_name")), key_by_name.get(target_name)
        # Only the definition that was evaluated under this name; a same-named conflict stays a decision.
        if key not in paired and target_key and target_key not in taken and source_measures.get(key) is original[id(definition)]:
            paired[key] = target_key
            taken.add(target_key)
    return paired


def _expected_families(source: dict[str, Any]) -> set[str]:
    """Aggregate families the source measure uses; empty when they cannot be known."""
    if (source.get("expression") or {}).get("kind") != "field_aggregate":
        return set()
    family = SOURCE_AGGREGATE_FAMILIES.get(str(source.get("aggregation") or "").upper())
    return {family} if family else set()


def _target_families(expression: str) -> set[str] | None:
    """Aggregate families used in a target expression, or None when they cannot be read reliably."""
    if UNREADABLE_AGGREGATION_PATTERN.search(expression):
        return None
    families = set()
    for match in TARGET_FUNCTION_PATTERN.finditer(expression):
        name = match.group(1).upper()
        if name == "MEASURE" or name in UNMAPPED_AGGREGATE_FUNCTIONS or name.startswith(UNMAPPED_AGGREGATE_PREFIXES):
            return None
        if name == "COUNT" and match.group(2):
            families.add("COUNT_DISTINCT")
        elif name in {"SUM", "AVG", "MEAN"} and match.group(2):
            # SUM(DISTINCT x) adds each value once; it is not the source's SUM or AVG.
            families.add(f"{TARGET_FUNCTION_FAMILIES[name]}_DISTINCT")
        elif name.startswith("PERCENTILE"):
            families.add("PERCENTILE")
        elif name.startswith("STDDEV"):
            families.add("STDDEV")
        elif name in TARGET_FUNCTION_FAMILIES:
            families.add(TARGET_FUNCTION_FAMILIES[name])
    return families


def _family_sql(family: str, column: str) -> str:
    return f"COUNT(DISTINCT {column})" if family == "COUNT_DISTINCT" else f"{family}({column})"


def _aggregation_difference(source: dict[str, Any], target_expression: str) -> dict[str, Any] | None:
    """How the target aggregates differently from the source, with a safe rewrite when there is one."""
    if source.get("status") == "NEEDS_AGGREGATION_COMPILATION":
        if AGGREGATE_PATTERN.search(target_expression):
            return None
        suggestion = f"SUM({target_expression.strip()})" if _is_bare_column(target_expression) else None
        return {"field": "aggregation", "source": "SOURCE_DEFAULT", "target": target_expression, "suggested": suggestion}
    expected = _expected_families(source)
    found = _target_families(target_expression)
    # Judge only expressions whose aggregates are all recognized; anything else is left to the query check.
    if not expected or not found:
        return None
    missing = sorted(family for family in expected if not (SATISFYING_FAMILIES.get(family, {family}) & found))
    if not missing:
        return None
    suggestion = None
    single = SINGLE_AGGREGATE_PATTERN.match(target_expression)
    if single and missing[0] != "ROW_COUNT" and _target_families(f"{single.group(1)}(x)"):
        suggestion = _family_sql(missing[0], single.group(3))
    return {"field": "aggregation", "source": ", ".join(missing), "target": target_expression, "suggested": suggestion}


def _external_dependency(measure: dict[str, Any]) -> bool:
    return any(item.get("kind") == "external_field" for item in measure.get("dependencies", []))


def _query_result(
    query_results: dict[str, Any],
    source_name: str,
    target: dict[str, Any] | None,
) -> dict[str, Any]:
    if target is None:
        return {
            "status": "NOT_APPLICABLE",
            "reason": "No target Metric View measure exists, so there is nothing to query.",
        }
    candidate_names = [target.get("name"), target.get("display_name"), source_name]
    for candidate_name in candidate_names:
        result = query_results.get(normalized_name(str(candidate_name or "")))
        if result:
            return result
    return {
        "status": "NOT_RUN",
        "reason": (
            "The query harness did not record a result for the matched target measure. "
            "Check the target measure name and generated query artifact."
        ),
    }


def _coverage_and_gates(
    scorecards: list[dict[str, Any]],
    relationship_blockers: list[dict[str, Any]],
    policy: dict[str, Any],
    parity: dict[str, Any] | None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, bool]]:
    """Coverage, blocking findings, and acceptance gates of a set of scorecards.

    Measures left out on purpose (by the import, a person, or as unsupported) count as governed and are not held
    against translation or evidence: a Metric View cannot or should not hold them.
    """
    passed = [item for item in scorecards if str(item.get("status") or "").startswith("PASS_")]
    excluded_scorecards = [item for item in scorecards if str(item.get("status") or "") in EXCLUSION_STATUSES]
    governed = [item for item in scorecards if str(item.get("status") or "").startswith("PASS_")] + excluded_scorecards
    translated = [item for item in scorecards if item.get("target_name") is not None]
    query_passed = [item for item in translated if item.get("queryability") == "PASS"]
    query_failed = [item for item in translated if item.get("queryability") == "FAIL"]
    query_not_run = [item for item in translated if item.get("queryability") == "NOT_RUN"]
    total = len(scorecards)
    # Settled exclusions cannot carry passing evidence, so they are not counted against it.
    evidence_candidates = total - len(excluded_scorecards)
    # Nor against translation: of the measures left out on purpose, none has a Metric View measure to count.
    translatable = total - sum(item.get("target_name") is None for item in excluded_scorecards)
    coverage = {
        "source_business_metric_count": total,
        "translated_metric_count": len(translated),
        "translatable_metric_count": translatable,
        "governed_metric_count": len(governed),
        "evidenced_metric_count": len(passed),
        "evidence_candidate_count": evidence_candidates,
        "excluded_metric_count": len(excluded_scorecards),
        "query_candidate_count": len(translated),
        "query_pass_count": len(query_passed),
        "query_fail_count": len(query_failed),
        "query_not_run_count": len(query_not_run),
        "translation_coverage": len(translated) / translatable if translatable else (1.0 if total else 0.0),
        "governed_disposition_coverage": len(governed) / total if total else 0.0,
        "evidence_coverage": len(passed) / evidence_candidates if evidence_candidates else (1.0 if total else 0.0),
        "measure_queryability": len(query_passed) / len(translated) if translated else 0.0,
    }
    coverage.update(number_coverage(parity))
    blocking = [
        item
        for item in scorecards
        if str(item.get("status") or "") in {"BLOCKED_UNRESOLVED_MAPPING", "FAILED_SEMANTICS", "FAILED_VALUE"}
    ]
    gates = {
        "overall_metric_translation_coverage": coverage["translation_coverage"]
        >= policy["overall_metric_translation_coverage"],
        "governed_disposition_coverage": coverage["governed_disposition_coverage"]
        >= policy["governed_disposition_coverage"],
        "retained_metric_evidence_coverage": coverage["evidence_coverage"]
        >= policy["retained_metric_evidence_coverage"],
        "measure_queryability": coverage["measure_queryability"] >= policy["measure_queryability"],
        "unsafe_relationship_count": len(relationship_blockers) <= policy["unsafe_relationship_count"],
        "blocking_finding_count": len(blocking) <= policy["blocking_finding_count"],
        # A different number blocks; measures that could not be compared are reported, not failed.
        "number_parity": coverage["number_mismatch_count"] == 0,
    }
    return coverage, blocking, gates


def _readiness(gates: dict[str, bool], blocking: list[dict[str, Any]], relationship_blockers: list[dict[str, Any]]) -> str:
    if all(gates.values()):
        return "READY"
    if relationship_blockers or any(item["status"] == "BLOCKED_UNRESOLVED_MAPPING" for item in blocking):
        return "BLOCKED_EVIDENCE"
    return "NEEDS_REPAIR"


def recount(
    evaluation: dict[str, Any], parity: dict[str, Any] | None, scorecards: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """The evaluation with coverage, blocking findings, gates, and readiness counted again from its scorecards (or
    the scorecards given), with today's rules."""
    scorecards = evaluation.get("scorecards") or [] if scorecards is None else scorecards
    relationship_blockers = evaluation.get("relationship_blockers") or []
    coverage, blocking, gates = _coverage_and_gates(
        scorecards, relationship_blockers, {**DEFAULT_POLICY, **(evaluation.get("policy") or {})}, parity
    )
    return {**evaluation, "scorecards": scorecards, "blocking_findings": blocking, "coverage": coverage, "gates": gates,
            "readiness": _readiness(gates, blocking, relationship_blockers)}


def with_number_check(evaluation: dict[str, Any] | None, parity: dict[str, Any] | None) -> dict[str, Any] | None:
    """The evaluation with the latest number check's verdict: a measure it marked as a value mismatch that the latest
    check matches passes, and coverage, blocking findings, gates, and readiness follow. The evaluation may predate
    the check, or today's comparison rule."""
    outcomes = {normalized_name(item.get("measure")): item for item in (parity or {}).get("outcomes") or []}
    if not evaluation or not evaluation.get("scorecards") or not outcomes:
        return evaluation
    scorecards, changed = [], False
    for card in evaluation["scorecards"]:
        outcome = outcomes.get(normalized_name(card.get("target_name") or card.get("source_name")))
        if (
            card.get("status") == "FAILED_VALUE" and "VALUE_MISMATCH" in (card.get("failure_codes") or [])
            and outcome and outcome.get("status") in {"PASS_EXACT", "PASS_WITH_TOLERANCE"}
        ):
            card = {
                **card, "status": outcome["status"], "repair_route": "NONE", "number_check": outcome,
                "failure_codes": [code for code in card.get("failure_codes") or [] if code != "VALUE_MISMATCH"],
            }
            changed = True
        scorecards.append(card)
    return recount(evaluation, parity, scorecards) if changed else evaluation


def with_removals(
    evaluation: dict[str, Any], removed: Iterable[str], parity: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The evaluation as if the measures people removed since it ran had been removed when it ran: they are left out
    on purpose (EXCLUDED_BY_DECISION), and coverage, blocking findings, gates, and readiness follow."""
    keys = {normalized_name(name) for name in removed}
    if not keys or not evaluation or not evaluation.get("scorecards"):
        return evaluation
    scorecards = [
        {**card, "status": "EXCLUDED_BY_DECISION", "failure_codes": ["REMOVED_BY_DECISION"], "repair_route": "NONE"}
        if card.get("target_name") is None and normalized_name(card.get("source_name")) in keys
        and "MISSING_TARGET_MEASURE" in (card.get("failure_codes") or [])
        else card
        for card in evaluation["scorecards"]
    ]
    return recount(evaluation, parity, scorecards)


def current_evaluation(
    evaluation: dict[str, Any] | None, parity: dict[str, Any] | None, removed: Iterable[str] = ()
) -> dict[str, Any] | None:
    """A saved evaluation as the reports count it now: with the latest number check's verdicts, the measures people
    removed since, and coverage, gates, and readiness recounted with today's rules (an evaluation keeps the rules of
    the run that wrote it, such as an older translation coverage)."""
    if not evaluation or not evaluation.get("scorecards"):
        return evaluation
    current = with_removals(with_number_check(evaluation, parity), removed, parity)
    return current if current is not evaluation else recount(evaluation, parity)


def evaluate_candidate(
    *,
    source_metric_irs: list[dict[str, Any]],
    metric_view: dict[str, Any],
    target_profile: dict[str, Any],
    query_results: dict[str, Any] | None = None,
    policy: dict[str, Any] | None = None,
    excluded_measures: Iterable[str] = (),
    allowed_tables: Iterable[str] | None = None,
    parity: dict[str, Any] | None = None,
    renames: list[dict[str, Any]] | None = None,
    removed_by_decision: Iterable[str] = (),
) -> dict[str, Any]:
    """Score each source measure against the candidate.

    removed_by_decision names measures a person removed from the Metric View (decisions.removed_by_decision): left
    out on purpose, so they are neither missing nor sent to Genie.

    renames are the import's reported renames (importbi-result.json `renamed`); with the datasource suffix the
    import writes (Profit Cy (Financial Insights)), they pair a measure with its renamed twin, as the number check
    does, so the twin is not reported missing and sent to Genie.

    excluded_measures names measures the import left out on purpose, with a reason; they need a
    person's decision, so repair does not try to translate them. allowed_tables, when given, are
    the approved mapping's tables; reading any other table blocks the candidate. parity is a number check
    result for this candidate (number_check.run_number_check): matching numbers are the strongest
    evidence, and a mismatch is routed by how far its reference can be trusted.
    """
    policy = {**DEFAULT_POLICY, **(policy or {})}
    # Match query results by normalized name, however the caller keyed them.
    query_results = {normalized_name(str(name)): result for name, result in (query_results or {}).items()}
    excluded = {normalized_name(name) for name in excluded_measures}
    removed = {normalized_name(name) for name in removed_by_decision}
    parity_by_measure = {normalized_name(item.get("measure")): item for item in (parity or {}).get("outcomes", [])}
    source_measures, conflicting_measures = _source_measure_index(source_metric_irs)
    targets = {
        exact_name(item.get("display_name") or item.get("name")): item for item in metric_view.get("measures", []) if isinstance(item, dict)
    }
    pairing = _pair_with_renamed_twins(
        pair_measures(source_measures, targets), source_metric_irs, source_measures, metric_view, targets, renames
    )
    blocked_by = _unsupported_dependencies(source_measures, excluded)
    scorecards = []
    for key, source in sorted(source_measures.items()):
        name = source.get("display_name") or source.get("measure_id")
        target = targets.get(pairing[key]) if key in pairing else None
        external = _external_dependency(source)
        query_result = _query_result(query_results, str(name), target)
        query_status = str(query_result.get("status", "NOT_RUN"))
        failure_codes = []
        repair_route = "NONE"
        differences = []
        if target is None and external:
            status = "BLOCKED_UNRESOLVED_MAPPING"
            failure_codes = ["EXTERNAL_DATASOURCE_UNMAPPED"]
            repair_route = "MAPPING_REVISION"
        elif target is None and normalized_name(key) in removed:
            status = "EXCLUDED_BY_DECISION"
            failure_codes = ["REMOVED_BY_DECISION"]
            repair_route = "NONE"
        elif target is None and normalized_name(key) in excluded:
            status = "EXCLUDED_BY_IMPORT"
            failure_codes = ["EXCLUDED_WITH_REASON"]
            repair_route = "HUMAN_DECISION"
        elif target is None and source.get("status") == "UNSUPPORTED":
            status = "EXCLUDED_UNSUPPORTED"
            failure_codes = ["UNSUPPORTED_METRIC_SHAPE"]
            repair_route = "GOVERNED_FUNCTION_OR_EXCLUSION"
        elif target is None and key in blocked_by:
            # Built on a table calculation or an item left out: translating it cannot work, so no Genie.
            status = "EXCLUDED_UNSUPPORTED"
            failure_codes = ["DEPENDS_ON_UNSUPPORTED"]
            repair_route = "GOVERNED_FUNCTION_OR_EXCLUSION"
            differences.append({"field": "dependency", **blocked_by[key]})
        elif target is None:
            status = "FAILED_SEMANTICS"
            failure_codes = ["MISSING_TARGET_MEASURE", "NEEDS_SEMANTIC_TRANSLATION"]
            repair_route = "GENIE_PATCH"
        else:
            target_expression = str(target.get("expr", ""))
            difference = _aggregation_difference(source, target_expression)
            if difference:
                status = "FAILED_SEMANTICS"
                failure_codes = ["AGGREGATION_MISMATCH"]
                # A safe rewrite exists only for a single aggregate of a bare column; otherwise Genie.
                repair_route = "DETERMINISTIC_METRIC_PATCH" if difference["suggested"] else "GENIE_PATCH"
                differences.append(difference)
            elif query_status == "FAIL":
                status = "FAILED_VALUE"
                failure_codes = ["MEASURE_QUERY_FAILED"]
                repair_route = "GENIE_PATCH"
            elif query_status != "PASS":
                # No query evidence means the measure is unverified, not passing.
                status = "FAILED_VALUE"
                failure_codes = ["QUERY_NOT_RUN"]
                repair_route = "EVALUATOR_CHECK"
            else:
                status = "PASS_SEMANTIC_ONLY"
        number_check = parity_by_measure.get(normalized_name((target or {}).get("name"))) if target else None
        if number_check and failure_codes != ["MEASURE_QUERY_FAILED"]:
            status, failure_codes, repair_route, differences = _apply_number_check(
                number_check, status, failure_codes, repair_route, differences, str(target.get("expr", ""))
            )
        scorecards.append(
            {
                "metric_id": source.get("measure_id"),
                "source_name": name,
                "target_name": (target or {}).get("name"),
                "criticality": "standard",
                "status": status,
                "evidence_level": {"PASS_EXACT": "EXACT", "PASS_WITH_TOLERANCE": "EXACT"}.get(status, "SEMANTIC_ONLY"),
                "translation": {"status": "PRESENT" if target else "MISSING", "differences": differences},
                "relationship_safety": {"status": "PASS"},
                "queryability": query_status,
                "query": query_result,
                "failure_codes": failure_codes,
                "repair_route": repair_route,
                "dependencies": source.get("dependencies", []),
                "source": source,
                "target": target,
                "number_check": _number_check_summary(number_check) if number_check else None,
            }
        )

    for key, source in conflicting_measures:
        scorecards.append(
            {
                "metric_id": source.get("measure_id"),
                "source_name": source.get("display_name"),
                "target_name": None,
                "criticality": "standard",
                "status": "FAILED_SEMANTICS",
                "evidence_level": "NONE",
                "translation": {"status": "CONFLICT", "differences": [{"field": "definition", "source": key}]},
                "relationship_safety": {"status": "PASS"},
                "queryability": "NOT_APPLICABLE",
                "query": {"status": "NOT_APPLICABLE", "reason": "Another measure with this name was evaluated instead."},
                "failure_codes": ["DUPLICATE_MEASURE_NAME"],
                "repair_route": "HUMAN_DECISION",
                "dependencies": source.get("dependencies", []),
                "source": source,
                "target": None,
            }
        )

    relationship_blockers = [
        item for item in target_profile.get("relationships", []) if item.get("status") == "BLOCKED"
    ]
    if allowed_tables is not None:
        # A table nobody approved: step 3 asks whether to use it (action_items), not whether a join is right.
        unapproved = disallowed_tables(metric_view, allowed_tables)
        columns = lineage_columns(metric_view) if unapproved else {}
        relationship_blockers.extend(
            {"name": f"Reads {table}", "status": "BLOCKED", "reason": f"{table} is not a table in the approved mapping.",
             "table": table, "columns": columns.get(table, [])}
            for table in unapproved
        )
    coverage, blocking, gates = _coverage_and_gates(scorecards, relationship_blockers, policy, parity)
    deterministic_repairs = any(item["repair_route"] == "DETERMINISTIC_METRIC_PATCH" for item in blocking)
    decision = genie_decision(scorecards, blocking, relationship_blockers)
    needs_genie = decision["use_genie"]
    readiness = _readiness(gates, blocking, relationship_blockers)
    signature_basis = [
        {"metric_id": item["metric_id"], "status": item["status"], "failure_codes": item["failure_codes"]}
        for item in scorecards
        if item["failure_codes"]
    ]
    return {
        "schema_version": "1.0",
        "readiness": readiness,
        "coverage": coverage,
        "gates": gates,
        "scorecards": scorecards,
        "blocking_findings": blocking,
        "relationship_blockers": relationship_blockers,
        "needs_genie": needs_genie,
        "genie_decision": decision,
        "has_deterministic_repairs": deterministic_repairs,
        "failure_signature": document_hash(signature_basis),
        "excluded_measures": sorted(excluded),
        "policy": policy,
    }


def number_coverage(parity: dict[str, Any] | None) -> dict[str, Any]:
    """Number parity counts: measures compared with the source's numbers on the extract, and how many matched."""
    outcomes = (parity or {}).get("outcomes", [])
    matched = sum(item.get("status") in {"PASS_EXACT", "PASS_WITH_TOLERANCE"} for item in outcomes)
    mismatched = sum(item.get("status") == "FAILED_VALUE" for item in outcomes)
    return {
        "number_check_run": bool(outcomes),
        "number_compared_count": matched + mismatched,
        "number_matched_count": matched,
        "number_mismatch_count": mismatched,
        "number_not_compared_count": len(outcomes) - matched - mismatched,
        "number_rounding_count": sum(item.get("status") == "PASS_WITH_TOLERANCE" for item in outcomes),
        "number_parity": matched / (matched + mismatched) if matched + mismatched else 0.0,
    }


def import_exclusions(import_result_path: str | Path) -> list[str]:
    """Field names the import left out on purpose (items_not_translated), read from importbi-result.json."""
    path = Path(import_result_path)
    if not path.is_file():
        return []
    document = json.loads(path.read_text(encoding="utf-8")) or {}
    return [name for entry in document.get("items_not_translated") or [] for name in entry_names(entry)]


def import_renames(import_result_path: str | Path) -> list[dict[str, Any]]:
    """Measures the import gave another Metric View name (`renamed`), read from importbi-result.json."""
    path = Path(import_result_path)
    if not path.is_file():
        return []
    return list((json.loads(path.read_text(encoding="utf-8")) or {}).get("renamed") or [])


def _number_check_summary(outcome: dict[str, Any]) -> dict[str, Any]:
    """What a scorecard keeps of a number check: the result, both expressions, and a few values."""
    return {
        "status": outcome.get("status"),
        "reason": outcome.get("reason"),
        "trusted_reference": outcome.get("trusted_reference", False),
        "candidate_expression": outcome.get("candidate_expression"),
        "reference_sql": outcome.get("reference_sql"),
        "suggested_expression": outcome.get("suggested_expression"),
        "checks": [
            {
                "grouped_by": check.get("grouped_by"),
                "status": check.get("status"),
                "differences": (check.get("differences") or [])[:3],
                "values": (check.get("values") or [])[:5],
            }
            for check in outcome.get("checks", [])
        ],
    }


def _apply_number_check(
    outcome: dict[str, Any],
    status: str,
    failure_codes: list[str],
    repair_route: str,
    differences: list[dict[str, Any]],
    expression: str,
) -> tuple[str, list[str], str, list[dict[str, Any]]]:
    """Numbers outrank the structural checks: a match passes, a mismatch fails, routed by trust.

    Guards: a mismatch is rewritten automatically only with a rewrite the numbers verified; it goes to
    Genie only when its reference is trusted (simple formula); otherwise a person decides which side is
    right, because the reference translation can be the wrong side.
    """
    if outcome.get("status") in {"PASS_EXACT", "PASS_WITH_TOLERANCE"}:
        return outcome["status"], [], "NONE", differences
    if outcome.get("status") != "FAILED_VALUE":
        return status, failure_codes, repair_route, differences
    codes = ["VALUE_MISMATCH", *[code for code in failure_codes if code != "VALUE_MISMATCH"]]
    if outcome.get("suggested_expression"):
        differences = [*differences, {"field": "value", "source": "numbers", "target": expression,
                                      "suggested": outcome["suggested_expression"]}]
        # Matching a reference that may itself be wrong (nested calculations, LODs, parameters) proves nothing on
        # its own: a person takes the suggestion or not.
        route = "DETERMINISTIC_METRIC_PATCH" if outcome.get("trusted_reference") else "HUMAN_DECISION"
        return "FAILED_VALUE", codes, route, differences
    if outcome.get("trusted_reference"):
        return "FAILED_VALUE", codes, "GENIE_PATCH", differences
    return "FAILED_VALUE", codes, "HUMAN_DECISION", differences


def _first_difference(scorecard: dict[str, Any]) -> str:
    for check in (scorecard.get("number_check") or {}).get("checks", []):
        for difference in check.get("differences", []):
            where = "in total" if not check.get("grouped_by") else f"for {check['grouped_by']} = {difference.get('group')}"
            return f"Metric View {difference.get('candidate')} vs extract {difference.get('reference')} {where}"
    return "numbers differ from the extract"


def _why_genie(scorecard: dict[str, Any]) -> str:
    codes = set(scorecard.get("failure_codes", []))
    if "VALUE_MISMATCH" in codes:
        return (
            f"Its numbers differ from the Tableau extract ({_first_difference(scorecard)}), no simple rewrite "
            "reproduces them, and its reference comes from a simple formula, so Genie gets both numbers as evidence."
        )
    if "MISSING_TARGET_MEASURE" in codes:
        return "The Metric View has no measure for it; writing a new definition needs Genie."
    if "MEASURE_QUERY_FAILED" in codes:
        error = str((scorecard.get("query") or {}).get("error") or "no error captured").splitlines()[0][:200]
        return f"Its test query fails ({error}); rewriting the expression needs Genie."
    if "AGGREGATION_MISMATCH" in codes:
        difference = next(
            (item for item in scorecard.get("translation", {}).get("differences", []) if item.get("field") == "aggregation"),
            {},
        )
        expression = difference.get("target") or (scorecard.get("target") or {}).get("expr")
        if difference.get("source") in (None, "SOURCE_DEFAULT"):
            return (
                f"Its formula is calculated per row, but `{expression}` has no aggregate, and it is not a single column "
                "the code can wrap in SUM() safely."
            )
        return (
            f"The source totals it with {difference['source']}, but `{expression}` uses a different aggregate. The code "
            "only rewrites one aggregate around one plain column, so Genie decides the correct expression."
        )
    return "Its failure has no deterministic fix."


def automatic_genie_findings(scorecards: list[dict[str, Any]], blocking: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the automatic repair asks Genie Code about: every open issue a Metric View change could settle, each
    with what to do (`ask`), so people only review what Genie Code could not settle, with its note as evidence.

    A failing measure with no safe rewrite: fix it. Numbers that differ from a complex reference (which the check may
    have misread): read the source formula, fix the Metric View only where it does not follow it, and say which side
    is right. A measure the import left out: build it if a Metric View can hold it without changing any number.
    Never: what a person decided (routed NONE), a shape no Metric View can hold, or a measure that needs a mapping.
    """
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for card in [*blocking, *scorecards]:
        key = str(card.get("metric_id") or card.get("source_name") or "")
        if not key or key in seen:
            continue
        route, status = card.get("repair_route"), card.get("status")
        if card.get("kept_by_person") or route == "NONE":
            continue  # A person decided on it.
        if route == "GENIE_PATCH":
            ask = f"Fix it. {_why_genie(card)}"
        elif route == "HUMAN_DECISION" and "VALUE_MISMATCH" in (card.get("failure_codes") or []):
            ask = (
                f"Its numbers differ from the Tableau extract ({_first_difference(card)}), and the reference comes from "
                "a complex formula that the check may have misread. Read the Tableau formula: fix the Metric View only "
                "where it does not follow it, and say in your note which side is right."
            )
        elif status == "EXCLUDED_BY_IMPORT" and route == "HUMAN_DECISION":
            ask = (
                "The import left it out with a reason. Build it only if a Metric View can hold it without changing "
                "any number; otherwise say why in your note."
            )
        else:
            continue
        seen.add(key)
        found.append({**card, "repair_route": "GENIE_PATCH", "ask": ask})
    return found


def genie_decision(
    scorecards: list[dict[str, Any]], blocking: list[dict[str, Any]], relationship_blockers: list[dict[str, Any]]
) -> dict[str, Any]:
    """Whether the automatic repair asks Genie Code, with the reason for every measure involved. Genie Code gets every
    open issue it could settle (automatic_genie_findings); a mapping problem holds back only the measures it is about."""
    def item(scorecard: dict[str, Any], why: str) -> dict[str, Any]:
        return {"measure": scorecard.get("source_name"), "failure_codes": scorecard.get("failure_codes", []), "why": why}

    deterministic = []
    for scorecard in blocking:
        if scorecard.get("repair_route") != "DETERMINISTIC_METRIC_PATCH":
            continue
        rewrite = next(
            (entry for entry in scorecard.get("translation", {}).get("differences", []) if entry.get("suggested")), {}
        )
        target = rewrite.get("target") or (scorecard.get("target") or {}).get("expr")
        deterministic.append(item(scorecard, f"Rewritten by the code: `{target}` → `{rewrite.get('suggested') or 'SUM(...)'}`."))
    candidates = [item(card, card["ask"]) for card in automatic_genie_findings(scorecards, blocking)]
    blocked_by = [str(entry.get("name") or "relationship") for entry in relationship_blockers] + [
        f"{scorecard.get('source_name')} (unmapped datasource)"
        for scorecard in blocking if scorecard.get("status") == "BLOCKED_UNRESOLVED_MAPPING"
    ]
    waiting = [
        item(card, "Needs the table mapping first.") for card in blocking if card.get("status") == "BLOCKED_UNRESOLVED_MAPPING"
    ]
    if candidates:
        names = ", ".join(str(entry["measure"]) for entry in candidates[:3]) + (", …" if len(candidates) > 3 else "")
        summary = f"Genie Code asked about {len(candidates)} measure(s): {names}." + (
            f" {', '.join(blocked_by[:3])}{' and more' if len(blocked_by) > 3 else ''} wait for the table mapping."
            if blocked_by else ""
        )
    elif deterministic:
        summary = f"Genie Code not needed: the code rewrites all {len(deterministic)} fixable measure(s) itself."
    else:
        summary = "Genie Code not needed: no measure has an issue a Metric View change could settle."
    return {
        "use_genie": bool(candidates),
        "summary": summary,
        "genie_items": candidates,
        "deterministic_items": deterministic,
        "waiting_for_people": waiting,
        "blocked_by": blocked_by,
    }


def _is_bare_column(expression: str) -> bool:
    return BARE_COLUMN_PATTERN.fullmatch(expression.strip()) is not None


def next_attempt_decision(
    before: dict[str, Any], after: dict[str, Any], *, genie_ran: bool
) -> dict[str, Any]:
    """Whether another repair attempt could do something this attempt did not.

    before and after are evaluations of one attempt. A retry repeats the same deterministic patch
    and, for findings Genie already saw, the same Genie request, so it only helps when the failures
    changed and some finding is new to both.
    """
    remaining = after.get("blocking_findings", [])
    if not remaining:
        return {"retry": False, "reason": "No failure is left that automatic repair can act on."}
    if after.get("failure_signature") == before.get("failure_signature"):
        return {"retry": False, "reason": "The same failures remain after this attempt, so another attempt would repeat it."}
    sent_to_genie = (
        {item.get("metric_id") for item in before.get("blocking_findings", []) if item.get("repair_route") == "GENIE_PATCH"}
        if genie_ran
        else set()
    )
    new_work = [
        item
        for item in remaining
        if item.get("repair_route") == "DETERMINISTIC_METRIC_PATCH"
        or (item.get("repair_route") == "GENIE_PATCH" and item.get("metric_id") not in sent_to_genie)
    ]
    if not new_work:
        return {
            "retry": False,
            "reason": "Genie already saw every remaining failure in this attempt and could not fix it.",
        }
    return {"retry": True, "reason": f"{len(new_work)} remaining failure(s) are new to automatic repair."}


def evaluate_progress(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    count_metrics = (
        "translated_metric_count",
        "governed_metric_count",
        "evidenced_metric_count",
        "query_pass_count",
        "number_matched_count",
    )
    before_coverage = before.get("coverage", {})
    after_coverage = after.get("coverage", {})
    count_deltas = {
        name: int(after_coverage.get(name, 0)) - int(before_coverage.get(name, 0))
        for name in count_metrics
    }
    blocking_before = len(before.get("blocking_findings", []))
    blocking_after = len(after.get("blocking_findings", []))
    relationship_before = len(before.get("relationship_blockers", []))
    relationship_after = len(after.get("relationship_blockers", []))
    measurable_improvement = (
        any(delta > 0 for delta in count_deltas.values())
        or blocking_after < blocking_before
        or relationship_after < relationship_before
        or after.get("readiness") == "READY"
    )
    return {
        "measurable_improvement": measurable_improvement,
        "count_deltas": count_deltas,
        "blocking_findings_before": blocking_before,
        "blocking_findings_after": blocking_after,
        "relationship_blockers_before": relationship_before,
        "relationship_blockers_after": relationship_after,
        "reason": (
            "At least one governed metric count increased or a blocker was removed."
            if measurable_improvement
            else "No translated, governed, evidenced, or query-passing metric was added and no blocker was removed."
        ),
    }


def build_deterministic_patch(evaluation: dict[str, Any], metric_view: dict[str, Any]) -> dict[str, Any]:
    operations = []
    for scorecard in evaluation.get("scorecards", []):
        codes = set(scorecard.get("failure_codes", []))
        if scorecard.get("repair_route") != "DETERMINISTIC_METRIC_PATCH" or not codes & {"AGGREGATION_MISMATCH", "VALUE_MISMATCH"}:
            continue
        target = scorecard.get("target") or {}
        expression = str(target.get("expr", "")).strip()
        # A rewrite the numbers verified wins over one inferred from aggregate names.
        suggestions = [
            item.get("suggested")
            for field in ("value", "aggregation")
            for item in scorecard.get("translation", {}).get("differences", [])
            if item.get("field") == field and item.get("suggested")
        ]
        # Older evaluations carry no suggestion; a bare column still gets the SUM default.
        after = suggestions[0] if suggestions else (f"SUM({expression})" if _is_bare_column(expression) else None)
        if after:
            operations.append(
                {
                    "op": "set_measure_expression",
                    "measure": target.get("name"),
                    "before": expression,
                    "after": after,
                    "failure_codes": sorted(codes & {"AGGREGATION_MISMATCH", "VALUE_MISMATCH"}),
                }
            )
    return {
        "schema_version": "1.0",
        "patch_id": document_hash({"candidate": document_hash(metric_view), "operations": operations})[:24],
        "target": "METRIC_VIEW",
        "operations": operations,
        "preconditions": [{"metric_view_hash": document_hash(metric_view)}],
        "expected_test_ids": [item.get("measure") for item in operations],
        "confidence": 1.0 if operations else 0.0,
        "provenance": {"generator": "datasource-semantic-migration"},
    }


def apply_metric_patch(metric_view: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Apply patch operations; any operation that does not match the Metric View as it is raises ValueError.

    set_measure_expression (measure, before, after) and, from people's decisions, remove_field (name, before
    optional: a measure or dimension), rename_measure (measure, after_name), add_measure (measure, after),
    add_dimension (name, after),
    set_filter (before, after), and restore_field (section, item, position: a removed field put back). before
    is the expression the patch expects to replace, so a patch written for an older Metric View is never applied.
    """
    updated = copy.deepcopy(metric_view)
    for operation in patch.get("operations", []):
        op = operation.get("op")
        measures = {item.get("name"): item for item in updated.get("measures", []) if isinstance(item, dict)}
        if op == "set_measure_expression":
            measure = measures.get(operation.get("measure"))
            if measure is None:
                raise ValueError(f"Patch measure does not exist: {operation.get('measure')}")
            if str(measure.get("expr", "")).strip() != str(operation.get("before") or "").strip():
                raise ValueError(f"Patch precondition failed for measure {operation.get('measure')}")
            if not str(operation.get("after") or "").strip():
                raise ValueError(f"Patch gives no expression for measure {operation.get('measure')}")
            measure["expr"] = str(operation["after"]).strip()
        elif op == "remove_field":
            name = operation.get("name")
            for key in ("measures", "dimensions"):
                fields = updated.get(key) or []
                found = [item for item in fields if isinstance(item, dict) and item.get("name") == name]
                if found:
                    if operation.get("before") is not None and str(found[0].get("expr", "")).strip() != str(operation["before"]).strip():
                        raise ValueError(f"Patch precondition failed for {name}")
                    updated[key] = [item for item in fields if item is not found[0]]
                    break
            else:
                raise ValueError(f"Patch field does not exist: {name}")
            if not updated.get("measures"):
                raise ValueError("Patch would leave the Metric View without measures")
        elif op == "rename_measure":
            measure = measures.get(operation.get("measure"))
            new_name = str(operation.get("after_name") or "").strip()
            if measure is None:
                raise ValueError(f"Patch measure does not exist: {operation.get('measure')}")
            taken = {str(item.get("name")) for key in ("measures", "dimensions") for item in updated.get(key) or []}
            if not new_name or new_name in taken:
                raise ValueError(f"Patch name is empty or already used: {new_name!r}")
            measure["name"] = new_name
        elif op == "add_measure":
            name = str(operation.get("measure") or "").strip()
            taken = {str(item.get("name")) for key in ("measures", "dimensions") for item in updated.get(key) or []}
            if not name or name in taken or not str(operation.get("after") or "").strip():
                raise ValueError(f"Patch cannot add measure {name!r}: no name or expression, or the name is used")
            updated.setdefault("measures", []).append({"name": name, "expr": str(operation["after"]).strip()})
        elif op == "add_dimension":
            name = str(operation.get("name") or "").strip()
            taken = {str(item.get("name")) for key in ("measures", "dimensions") for item in updated.get(key) or []}
            if not name or name in taken or not str(operation.get("after") or "").strip():
                raise ValueError(f"Patch cannot add dimension {name!r}: no name or expression, or the name is used")
            updated.setdefault("dimensions", []).append({"name": name, "expr": str(operation["after"]).strip()})
        elif op == "restore_field":
            section, item = operation.get("section"), operation.get("item") or {}
            name = str(item.get("name") or "").strip()
            taken = {str(field.get("name")) for key in ("measures", "dimensions") for field in updated.get(key) or []}
            if section not in {"measures", "dimensions"} or not name or name in taken:
                raise ValueError(f"Patch cannot put back {name!r}: it has no name, or the name is used")
            fields = updated.setdefault(section, [])
            fields.insert(min(int(operation.get("position", len(fields))), len(fields)), copy.deepcopy(item))
        elif op == "set_filter":
            if str(updated.get("filter") or "").strip() != str(operation.get("before") or "").strip():
                raise ValueError("Patch precondition failed for the Metric View filter")
            after = str(operation.get("after") or "").strip()
            if after:
                updated["filter"] = after
            else:
                updated.pop("filter", None)
        else:
            raise ValueError(f"Unsupported patch operation: {op}")
    return updated


def create_metric_view_sql(metric_view_fqn: str, document: dict[str, Any]) -> str:
    quoted = ".".join(f"`{part}`" for part in metric_view_fqn.split("."))
    return f"CREATE OR REPLACE VIEW {quoted} WITH METRICS LANGUAGE YAML AS $$\n{metric_view_yaml(document)}$$"
