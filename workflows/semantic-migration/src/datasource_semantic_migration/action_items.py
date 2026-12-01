"""Group migration findings into action categories with a reason a person is needed.

Every finding lands in exactly one place:
* an action category (who acts, why a person is needed, what to do), or
* "handled automatically" (shown for transparency, no action requested).

The rules are deterministic so the same run always produces the same list.
"""

from __future__ import annotations

import re
from typing import Any

from .source_systems import fill_source

CATEGORIES: dict[str, dict[str, str]] = {
    "data_mapping": {
        "label": "Data and mapping",
        "owner": "Data or pipeline owner",
        "why_human": (
            "Only someone who knows the data can say which governed table, join, or grain is correct. "
            "The workflow never guesses a table."
        ),
    },
    "business_definition": {
        "label": "Business definition",
        "owner": "Metric owner",
        "why_human": (
            "These are decisions about business meaning: whether a loss is acceptable, which definition is "
            "authoritative, or whether a data restriction applies."
        ),
    },
    "calculation": {
        "label": "Calculation",
        "owner": "Metric View author",
        "why_human": "Automatic repair tried and could not fix these expressions.",
    },
    "access_platform": {
        "label": "Access and platform",
        "owner": "Workspace admin",
        "why_human": "The fix is a permission grant or a platform setting, which the workflow cannot change.",
    },
    "number_checks": {
        "label": "Number checks",
        "owner": "Metric owner",
        "why_human": (
            "{source}'s report numbers are not stored in its semantic model files, so someone must supply trusted values "
            "or decide which number is right."
        ),
    },
    "sign_off": {
        "label": "Sign-off",
        "owner": "Accountable owner",
        "why_human": "Production use needs a named person to approve it.",
    },
}

_ACCESS_ERRORS = re.compile(r"PERMISSION_DENIED|INSUFFICIENT_PERMISSIONS|does not have .*privilege|USE CATALOG|USE SCHEMA", re.IGNORECASE)
_PLATFORM_ERRORS = re.compile(r"WAREHOUSE|TIMEOUT|TIMED OUT|RESOURCE_EXHAUSTED|SERVICE_UNAVAILABLE", re.IGNORECASE)
_DATA_ERRORS = re.compile(r"TABLE_OR_VIEW_NOT_FOUND|UNRESOLVED_COLUMN|cannot be resolved|SCHEMA_NOT_FOUND", re.IGNORECASE)
_DASHBOARD_LAYER = re.compile(r"^action groups?\b|^action \(|dashboard action", re.IGNORECASE)
# Reasons Genie gives for leaving out visual helpers (map points, axis labels, paging controls).
_HELPER_REASON = re.compile(
    r"\b(helpers?|axis|labels?|layout|navigation|pagination|paging|tooltips?|map points?|visual|UI)\b", re.IGNORECASE
)
# Items left out because their formula (or one they depend on) forms a dependency cycle.
_CYCLE_REASON = re.compile(r"BLOCKED_CYCLE|\bcycle\b|circular|\bblocked\b", re.IGNORECASE)
# A person is needed only when the Metric View averages a field the BI tool would sum.
_AVERAGED = re.compile(r"^\s*(AVG|MEAN|MEDIAN|PERCENTILE\w*|STDDEV\w*|VARIANCE|VAR_POP|VAR_SAMP)\s*\(", re.IGNORECASE)
# INDEX() numbers rows in a worksheet table; it is layout, not a business measure.
_ROW_NUMBERING = re.compile(r"\bINDEX\(\)", re.IGNORECASE)
# What only a dashboard can do: table calculations over a chart's marks, map drawing, worksheet layout.
_DASHBOARD_ONLY = re.compile(
    r"table calculations?|\bINDEX\(|\bWINDOW_\w+|\bRUNNING_\w+|\bRANK\w*\(|\bLOOKUP\(|\bPREVIOUS_VALUE\b|"
    r"\bMAKEPOINT\b|\bMAKELINE\b|\bspatial\b|\bscaffold\b|\bworksheet\b|\bmarks?\b|no semantic-layer equivalent|dashboard action",
    re.IGNORECASE,
)


_JARGON = (
    (re.compile(r"\bDatasource IR\b", re.IGNORECASE), "the parsed {source} datasource"),
    (re.compile(r"\bMetric IR\b", re.IGNORECASE), "the parsed {source} measures"),
    (re.compile(r"\bIR\b"), "parsed {source} definition"),
)


def plain_language(text: str, source: str = "Tableau") -> str:
    """Replace internal terms (IR = intermediate representation) in text shown to users."""
    for pattern, replacement in _JARGON:
        text = pattern.sub(fill_source(replacement, source), text)
    return text


def _item(title: str, detail: str, what_to_do: str, *, blocking: bool, **extra: Any) -> dict[str, Any]:
    return {"title": title, "detail": detail, "what_to_do": what_to_do, "blocking": blocking, **extra}


def _query_error(scorecard: dict[str, Any]) -> str:
    query = scorecard.get("query") or {}
    return str(query.get("error") or query.get("reason") or "")


def _scorecard_item(
    scorecard: dict[str, Any], repair_status: str | None, source: str
) -> tuple[str, dict[str, Any]]:
    name = str(scorecard.get("source_name") or "Unnamed measure")
    codes = set(scorecard.get("failure_codes", []))
    expression = (scorecard.get("target") or {}).get("expr")
    formula = ((scorecard.get("source") or {}).get("expression") or {}).get("formula")
    tried = f" Automatic repair stopped with {repair_status}." if repair_status and repair_status != "READY" else ""
    extra = {"expression": expression, "source_formula": formula}
    if "EXTERNAL_DATASOURCE_UNMAPPED" in codes:
        return "data_mapping", _item(
            name, f"Uses a field from another {source} datasource that table-mapping.yaml does not map.",
            "Add that datasource's tables to table-mapping.yaml, then propose again.", blocking=True, **extra,
        )
    if "MEASURE_QUERY_FAILED" in codes:
        error = _query_error(scorecard)
        if _ACCESS_ERRORS.search(error):
            return "access_platform", _item(
                name, f"The query was refused: {error}",
                "Grant SELECT on the mapped tables to the Job's run-as identity, then rerun repair.",
                blocking=True, **extra,
            )
        if _PLATFORM_ERRORS.search(error):
            return "access_platform", _item(
                name, f"The SQL warehouse could not run the query: {error}",
                "Check that the configured warehouse is running and sized, then rerun repair.", blocking=True, **extra,
            )
        if _DATA_ERRORS.search(error):
            return "data_mapping", _item(
                name, f"The query references a table or column that does not exist: {error}",
                "Fix the target table or column in table-mapping.yaml (or the table itself), then propose again.",
                blocking=True, **extra,
            )
        return "calculation", _item(
            name, f"The measure query failed: {error or 'no error captured'}.{tried}",
            "Correct the expression in groups/<group>/metric-view.yaml, then run the Datasource semantic repair Job.",
            blocking=True, **extra,
        )
    if "VALUE_MISMATCH" in codes:
        return "number_checks", _value_mismatch_item(name, scorecard.get("number_check") or {}, source, repair_status)
    if "DUPLICATE_MEASURE_NAME" in codes:
        return "business_definition", _item(
            name, f"Two {source} datasources in this group define a measure with this name differently; a Metric View can hold only one.",
            "Decide which definition is authoritative, or rename one in metric-view.yaml, then run the Datasource semantic repair Job.",
            blocking=True, **extra,
        )
    if "QUERY_NOT_RUN" in codes:
        return "access_platform", _item(
            name, "The measure exists, but its test query has no recorded result, so it is unverified.",
            "Run the Datasource semantic repair Job again; if it stays unverified, report it as a workflow issue.",
            blocking=True, **extra,
        )
    if "UNSUPPORTED_METRIC_SHAPE" in codes:
        return "business_definition", _item(
            name, f"Uses a {source} feature with no Metric View equivalent.",
            "Decide: drop it, rebuild it in the dashboard, or build it as a SQL view.", blocking=False, **extra,
        )
    return "calculation", _item(
        name, f"The generated definition does not match the {source} formula.{tried}",
        "Correct the expression in groups/<group>/metric-view.yaml, then run the Datasource semantic repair Job.",
        blocking=True, **extra,
    )


def entry_names(entry: dict[str, Any]) -> list[str]:
    """Names in a not-migrated entry; Genie writes either `name` or a comma-separated `items`."""
    raw = entry.get("name") or entry.get("items") or entry.get("item") or ""
    if isinstance(raw, list):
        return [str(name).strip() for name in raw if str(name).strip()]
    return [name.strip() for name in str(raw).split(",") if name.strip()]


def entry_field_count(entries: list[dict[str, Any]]) -> int:
    """Number of fields in not-migrated entries; one entry may list several fields."""
    return sum(len(entry_names(entry)) or 1 for entry in entries)


def reconcile_import_exclusions(
    scorecard_evaluation: dict[str, Any] | None, untranslated: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Drop "missing measure" failures for measures the import deliberately left out with a reason."""
    if not scorecard_evaluation:
        return scorecard_evaluation
    excluded = {name.casefold() for entry in untranslated for name in entry_names(entry)}
    kept = [
        finding
        for finding in scorecard_evaluation.get("blocking_findings", [])
        if not (
            "MISSING_TARGET_MEASURE" in finding.get("failure_codes", [])
            and str(finding.get("source_name", "")).casefold() in excluded
        )
    ]
    return {**scorecard_evaluation, "blocking_findings": kept}


def _merge_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse items that share the same explanation and fix into one item listing every name."""
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in items:
        if item.get("expression"):
            merged[(id(item),)] = {**item, "names": [item["title"]]}
            continue
        key = (item["detail"], item["what_to_do"], item["blocking"])
        if key in merged:
            merged[key]["names"].append(item["title"])
        else:
            merged[key] = {**item, "names": [item["title"]]}
    result = []
    for item in merged.values():
        if len(item["names"]) > 1:
            item["title"] = f"{len(item['names'])} items"
        result.append(item)
    return result


def _difference_text(check: dict[str, Any]) -> str:
    first = (check.get("differences") or [{}])[0]
    where = "in total" if not check.get("grouped_by") else f"for {check['grouped_by']} = {first.get('group')}"
    more = check.get("difference_count", 1) - 1
    return f"Metric View {first.get('candidate')} vs extract {first.get('reference')} {where}" + (f" (and {more} more)" if more > 0 else "")


def _value_mismatch_item(name: str, number_check: dict[str, Any], source: str, repair_status: str | None) -> dict[str, Any]:
    """A measure whose numbers differ from the extract: the numbers, both SQL expressions, who acts."""
    check = next((item for item in number_check.get("checks", []) if item.get("status") == "MISMATCH"), {})
    numbers = _difference_text(check) if check else "numbers differ"
    trusted = number_check.get("trusted_reference")
    detail = (
        f"Numbers differ from the {source} extract: {numbers}. Metric View: {number_check.get('candidate_expression') or '—'}. "
        f"Reference from the {source} formula: {number_check.get('reference_sql') or '—'}."
    )
    if trusted:
        what_to_do = (
            "The reference comes from a simple formula, so the Metric View is most likely wrong: correct its expression in "
            "metric-view.yaml, then run the Datasource semantic repair Job."
            + (f" Automatic repair stopped with {repair_status}." if repair_status and repair_status != "READY" else "")
        )
    else:
        what_to_do = (
            f"The reference comes from a complex {source} formula (nested calculations, parameters, or dates), so either "
            "side may be wrong. Compare the two expressions: if the Metric View is wrong, correct it in metric-view.yaml "
            "and run repair; if the reference is wrong, report it so the translation can be fixed."
        )
    return _item(name, detail, what_to_do, blocking=True)


def _add_parity_items(
    buckets: dict[str, list[dict[str, Any]]],
    automatic: list[dict[str, str]],
    parity: dict[str, Any] | None,
    source: str,
    already_reported: set[str] = frozenset(),
) -> None:
    """Number-check results: mismatches need a fix, unverified measures need evidence, matches are done."""
    if not parity:
        buckets["number_checks"].append(
            _item(
                f"Compare numbers with {source}",
                f"Definitions were checked, but no values were compared with {source}.",
                "Run the Datasource number check Job for this group; it compares every measure with the extract.",
                blocking=False,
            )
        )
        return
    outcomes = parity.get("outcomes") or []
    for outcome in outcomes:
        # Reported under Number checks (the Parity stage), not Calculation, so Design does not block twice.
        if outcome["status"] == "FAILED_VALUE" and outcome["measure"].casefold() not in already_reported:
            buckets["number_checks"].append(_value_mismatch_item(outcome["measure"], outcome, source, None))
    unverified = [item for item in outcomes if item["status"] == "NOT_COMPARABLE"]
    for outcome in unverified:
        code = outcome.get("reason_code")
        if code is None and "empty for every group" in str(outcome.get("reason") or ""):
            code = "EMPTY_EVERYWHERE"  # Results written before reasons had codes.
        buckets["number_checks"].append(
            _item(
                outcome["measure"],
                f"Not compared with the {source} extract: {outcome.get('reason') or 'no reason recorded'}",
                NOT_COMPARED_ADVICE.get(code, NOT_COMPARED_ADVICE[None]).format(source=source),
                blocking=False,
            )
        )
    if not outcomes:
        reason = (parity.get("summary") or {}).get("reason") or "no measure could be compared"
        buckets["number_checks"].append(
            _item(f"Compare numbers with {source}", f"Not compared: {reason}.",
                  "Upload the TDSX or TWBX with its extract, then run the number check again.", blocking=False)
        )
    for item in outcomes:
        if item["status"] == "PASS_EXACT":
            automatic.append({"title": item["measure"], "detail": f"Numbers match the {source} extract."})
        elif item["status"] == "PASS_WITH_TOLERANCE":
            # A match that is not exact: named, so a small precision loss is seen rather than hidden.
            automatic.append({"title": item["measure"], "detail": (
                f"Numbers match the {source} extract except for small rounding differences (for example a ratio "
                "computed in DECIMAL, rounded to 6 decimal places). Cast to DOUBLE before dividing for full precision."
            )})


def _name_key(value: Any) -> str:
    """Names compared as metric_repair.normalized_name does (that module imports this one)."""
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


# What to do about a measure the number check could not compare, by reason.
NOT_COMPARED_ADVICE = {
    "EMPTY_EVERYWHERE": (
        "Nothing to fix if the measure is expected to be empty in this data. Check its formula only if you expected "
        "values here."
    ),
    "MISSING_COLUMN": (
        "Add the missing column to that table's columns in table-mapping.yaml ({source} field: Databricks column), "
        "then run the Datasource number check again."
    ),
    None: "Check this measure against a trusted {source} report, or accept it as not verified by numbers.",
}
EXACT_MATCH_DETAIL = (
    "Shown differently from {source}, but its values match {source} exactly on the extract. Recreate the display in "
    "the dashboard if you need it."
)


DISPLAY_ONLY_DETAIL = (
    "Display format not carried over (arrows, symbols, or a date style); the values are the same as in {source}. "
    "A Metric View format cannot show it: recreate it in the dashboard that shows the measure if you need it."
)


_DISPLAY_WORDS = re.compile(r"\b(format|formats|glyphs?|arrows?|symbols?|display)\b", re.IGNORECASE)
_VALUE_WORDS = re.compile(r"\bSTR\(|\bCAST\s+AS\s+STRING\b|\btext\b|\bstrings?\b|\bYes/No\b|\bboolean\b", re.IGNORECASE)


def is_display_only(approximation: dict[str, Any]) -> bool:
    """Whether an import approximation changes only how a value is shown.

    The import labels each one (kind display or value). Unlabelled ones, from imports before the label existed,
    are display-only only when the import's own description is about a format, glyph, arrow, symbol, or display
    and never about text, strings, STR(), or Yes/No; anything else counts as a value change.
    """
    kind = str(approximation.get("kind") or "").strip().casefold()
    if kind:
        return kind == "display"
    detail = str(approximation.get("detail") or "")
    return bool(_DISPLAY_WORDS.search(detail)) and not _VALUE_WORDS.search(detail)


def build_action_groups(
    *,
    scorecard_evaluation: dict[str, Any] | None,
    evaluation_findings: list[dict[str, Any]],
    business_untranslated: list[dict[str, Any]],
    approximations: list[dict[str, Any]],
    aggregation_items: list[dict[str, str]],
    group_mapping: dict[str, Any] | None,
    repair: dict[str, Any],
    has_candidate: bool,
    source: str = "Tableau",
    parity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """source is the display name of the BI tool the Metric View was migrated from."""
    buckets: dict[str, list[dict[str, Any]]] = {key: [] for key in CATEGORIES}
    automatic: list[dict[str, str]] = []
    # What a Metric View cannot express: listed for the dashboard, not counted as review items.
    dashboard_only: list[dict[str, str]] = []
    repair_status = repair.get("status")

    if not has_candidate:
        buckets["calculation"].append(
            _item(
                "No candidate Metric View", "The import step did not create a Metric View.",
                "Open the full report for the import error, fix the inputs, and propose again.", blocking=True,
            )
        )

    # The latest number check outranks findings of an earlier repair run, as numbers outrank the structural
    # checks in evaluation: a measure whose numbers now match has nothing left to fix.
    matched_now = {
        _name_key(item.get("measure")) for item in (parity or {}).get("outcomes", [])
        if item.get("status") in {"PASS_EXACT", "PASS_WITH_TOLERANCE"}
    }
    # Renamed twins (Profit Cy (Financial Insights)) matched, by the source measure they came from.
    renamed = (parity or {}).get("renamed") or {}
    twins_matched = {_name_key(source) for target, source in renamed.items() if _name_key(target) in matched_now}
    for scorecard in (scorecard_evaluation or {}).get("blocking_findings", []):
        names = {_name_key(scorecard.get("target_name")), _name_key(scorecard.get("source_name"))} - {""}
        if "DUPLICATE_MEASURE_NAME" in scorecard.get("failure_codes", []):
            # Resolved only when both definitions are in the Metric View and match: the name and its renamed twin.
            if names & matched_now and names & twins_matched:
                continue
        elif names & matched_now:
            continue
        category, item = _scorecard_item(scorecard, repair_status, source)
        buckets[category].append(item)

    for blocker in (scorecard_evaluation or {}).get("relationship_blockers", []):
        buckets["data_mapping"].append(
            _item(
                str(blocker.get("name") or "Join"),
                str(blocker.get("reason") or "This join could duplicate rows (fan-out) or has an unsafe cardinality."),
                "Confirm the join keys and cardinality in table-mapping.yaml relationships, then propose again.",
                blocking=True,
            )
        )

    # Per-measure checks replace most import errors, but not these: repair cannot change them.
    lasting_codes = {"DISALLOWED_LINEAGE", "APPROVED_LINEAGE_NOT_FOUND", "METRIC_YAML_INVALID"}
    for finding in evaluation_findings:
        if (
            scorecard_evaluation
            and finding.get("severity") == "ERROR"
            and finding.get("code") in lasting_codes
        ):
            tables = ", ".join(str(table) for table in finding.get("tables") or finding.get("allowed_tables") or [])
            buckets["data_mapping"].append(
                _item(
                    str(finding.get("code")).replace("_", " ").capitalize(),
                    str(finding.get("message") or (f"Tables: {tables}." if tables else finding.get("code"))),
                    "Fix the tables the Metric View reads so they match table-mapping.yaml, then propose again.",
                    blocking=True,
                )
            )

    if not scorecard_evaluation:
        for finding in evaluation_findings:
            if finding.get("severity") == "ERROR":
                code = str(finding.get("code", ""))
                category = "data_mapping" if "DATASOURCE" in code or "MAPPING" in code else "calculation"
                buckets[category].append(
                    _item(
                        str(finding.get("calculation_name") or code or "Finding"),
                        str(finding.get("message") or code),
                        "Follow the full report's guidance for this finding.", blocking=True,
                    )
                )

    for entry in (group_mapping or {}).get("table_mappings", []):
        target = entry.get("target", {})
        if not (target.get("grain") or entry.get("source", {}).get("grain")):
            buckets["data_mapping"].append(
                _item(
                    f"Grain for {target.get('table')}",
                    "The mapping does not say what one row of this table represents.",
                    "Add grain (and business_keys) for this table in table-mapping.yaml.", blocking=False,
                )
            )

    already_reported = {
        str(item["title"]).casefold() for items in buckets.values() for item in items if item.get("blocking")
    }
    needs_people: list[dict[str, Any]] = []
    for entry in business_untranslated:
        automatic_before = len(automatic)
        names = entry_names(entry) or ["Unnamed item"]
        if all(name.casefold() in already_reported for name in names):
            # Already a blocking item (e.g. an unmapped datasource): still left out, but not listed twice.
            needs_people.append(entry)
            continue
        name = ", ".join(names) if len(names) <= 3 else f"{', '.join(names[:3])} and {len(names) - 3} more"
        reason = plain_language(str(entry.get("reason") or ""), source)
        kind = str(entry.get("kind") or "")
        dashboard_before = len(dashboard_only)
        if _DASHBOARD_LAYER.search(name) or "no semantic-layer equivalent" in reason.casefold():
            dashboard_only.append({"title": name, "detail": f"Dashboard behaviour, not part of the model: {reason}"})
        elif _ROW_NUMBERING.search(reason):
            dashboard_only.append({"title": name, "detail": "Row numbering for a worksheet table; rebuilt by the dashboard."})
        elif _DASHBOARD_ONLY.search(reason):
            dashboard_only.append({"title": name, "detail": f"Works on a chart's marks or layout, which a Metric View cannot hold: {reason}"})
        elif _HELPER_REASON.search(reason):
            dashboard_only.append({"title": name, "detail": f"Visual helper for the dashboard, not a business measure: {reason}"})
        elif _CYCLE_REASON.search(reason):
            buckets["calculation"].append(
                _item(
                    name,
                    f"Not migrated because the formula, or one it depends on, forms a dependency loop as parsed: {reason}",
                    "Rebuild this logic in SQL or the dashboard. Loops in date-shift calculations are often a parser "
                    "limitation; report the datasource so the parser can be improved.",
                    blocking=False,
                    names=names,
                )
            )
        elif kind == "filter":
            buckets["business_definition"].append(
                _item(
                    name,
                    f"{source} restricts this datasource to selected values, and the workflow could not read which ones.",
                    "Confirm whether the Metric View needs the same restriction; if so, add it as the Metric View filter.",
                    blocking=False,
                )
            )
        else:
            buckets["business_definition"].append(
                _item(
                    name, reason or "Not migrated.",
                    "Decide: accept it as not migrated, rebuild it in the dashboard, or build it as a SQL view.",
                    blocking=False,
                )
            )

        if len(automatic) == automatic_before and len(dashboard_only) == dashboard_before:
            needs_people.append(entry)

    exact_matches = {
        _name_key(item.get("measure")) for item in (parity or {}).get("outcomes", []) if item.get("status") == "PASS_EXACT"
    }
    for entry in approximations:
        name = str(entry.get("name") or "Approximation")
        if _name_key(name) in exact_matches:
            # The number check proves the values (even text such as '$2.08M') are the same as the source's.
            automatic.append({"title": name, "detail": EXACT_MATCH_DETAIL.format(source=source)})
            continue
        if is_display_only(entry):
            # How the value is shown (arrows, symbols, date styles), not the value: nothing for a person to decide.
            automatic.append({"title": name, "detail": DISPLAY_ONLY_DETAIL.format(source=source)})
            continue
        buckets["business_definition"].append(
            _item(
                name, str(entry.get("detail") or "Translated approximately."),
                f"The values look different from {source} (for example a number shown as text, or Yes/No for a boolean). "
                "Keep it if reports can use the values this way, or remove it from metric-view.yaml and let the "
                "dashboard format the value.",
                blocking=False,
            )
        )

    for entry in aggregation_items:
        expression = entry.get("expression", "")
        if not expression:
            continue  # Not in the Metric View; reported with the import's reason instead.
        if not _AVERAGED.match(expression):
            automatic.append(
                {
                    "title": entry["name"],
                    "detail": "Aggregated explicitly in the Metric View (SUM, COUNT, or built from aggregates).",
                }
            )
        else:
            buckets["business_definition"].append(
                _item(
                    entry["name"],
                    f"{source} would total this with SUM by default, but the Metric View averages it.",
                    "Confirm the aggregation matches how reports total this field, or change it in metric-view.yaml.",
                    blocking=False, expression=expression,
                )
            )

    if repair.get("candidate_changed") and not repair.get("rolled_back"):
        automatic.append({"title": "Automatic repair", "detail": f"Repair changed the Metric View ({repair_status})."})

    value_mismatches = {
        str(item.get("target_name") or item.get("source_name") or "").casefold()
        for item in (scorecard_evaluation or {}).get("blocking_findings", [])
        if "VALUE_MISMATCH" in item.get("failure_codes", [])
        and not ({_name_key(item.get("target_name")), _name_key(item.get("source_name"))} - {""}) & matched_now
    }
    _add_parity_items(buckets, automatic, parity, source, value_mismatches)
    buckets["sign_off"].append(
        _item(
            "Certify for production",
            "This is a candidate Metric View.",
            "After the number checks pass, an accountable owner certifies it.",
            blocking=False,
        )
    )

    merged_automatic: dict[str, dict[str, Any]] = {}
    for entry in automatic:
        bucket = merged_automatic.setdefault(entry["detail"], {"detail": entry["detail"], "names": []})
        bucket["names"].append(entry["title"])
    automatic = [
        {
            "title": entry["names"][0] if len(entry["names"]) == 1 else f"{len(entry['names'])} items",
            "detail": entry["detail"],
            "names": entry["names"],
        }
        for entry in merged_automatic.values()
    ]

    # Measures evaluation found built on, or being, table calculations (not in the Metric View, never sent to Genie).
    listed = {name.casefold() for item in dashboard_only for name in [item["title"]]}
    for card in (scorecard_evaluation or {}).get("scorecards", []):
        name = str(card.get("source_name") or "")
        if card.get("status") != "EXCLUDED_UNSUPPORTED" or not name or name.casefold() in listed:
            continue
        if "DEPENDS_ON_UNSUPPORTED" in card.get("failure_codes", []):
            found = next((item for item in (card.get("translation") or {}).get("differences", []) if item.get("field") == "dependency"), {})
            via = f", through {found['via']}" if found.get("via") else ""
            dashboard_only.append({"title": name, "detail": f"Built on {found.get('dependency')} ({found.get('reason')}{via})."})
        else:
            dashboard_only.append({"title": name, "detail": f"A {source} table calculation or another shape a Metric View cannot hold."})
        listed.add(name.casefold())
    merged_dashboard: dict[str, dict[str, Any]] = {}
    for entry in dashboard_only:
        merged_dashboard.setdefault(entry["detail"], {"detail": entry["detail"], "names": []})["names"].append(entry["title"])
    dashboard_only = [
        {"title": entry["names"][0] if len(entry["names"]) == 1 else f"{len(entry['names'])} items", **entry}
        for entry in merged_dashboard.values()
    ]

    groups = [
        {"category": key, **fill_source(CATEGORIES[key], source), "items": _merge_items(items), "blocking": any(item["blocking"] for item in items)}
        for key, items in buckets.items()
        if items
    ]
    return {
        "groups": groups,
        "automatic": automatic,
        "dashboard_only": dashboard_only,
        "untranslated_needing_people": entry_field_count(needs_people),
        "_needs_people": needs_people,
        "blocking_count": sum(item["blocking"] for group in groups for item in group["items"]),
        "review_count": sum(not item["blocking"] for group in groups for item in group["items"]),
    }
