"""Group migration findings by the lever that fixes them, with a reason a person is needed.

Every finding lands in exactly one place:
* a lever: what to change (the table mapping, Databricks, the Metric View, the BI datasource), or a choice
  with its options; each item says what to do, and Metric View items show the edit when one is known;
* "dashboard only" (what a Metric View cannot hold), or
* "handled automatically" (shown for transparency, no action requested).

Each item also records the release-gate stage it belongs to (design, translation, or parity).

The rules are deterministic so the same run always produces the same list.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .decisions import GENIE_DRAFT, UNCHANGED, decided_names, decision_for, item_id, latest_decisions, resolves_item
from .plain_reasons import not_compared_reason
from .source_systems import fill_source

# Items are grouped by where the issue is: the input (datasource and table mapping) first, since rebuilding the
# group from a changed mapping builds the Metric View again, then the Metric View, then Databricks setup.
CATEGORIES: dict[str, dict[str, str]] = {
    "table_mapping": {
        "label": "Review the datasource and table mapping",
        "owner": "Data owner",
        "why_human": "The input is wrong or incomplete. Someone who knows the data answers; each answer says what happens next.",
    },
    "metric_view": {
        "label": "Review the Metric View",
        "owner": "Metric owner",
        "why_human": "Genie Code's translation needs a fix or a yes. Each answer says what happens next.",
    },
    "databricks": {
        "label": "Fix Databricks setup",
        "owner": "Workspace admin",
        "why_human": "Needs access or a warehouse the workflow can't change. Each item closes when the next run finds it fixed.",
    },
    "sign_off": {
        "label": "Sign-off",
        "owner": "Accountable owner",
        "why_human": "A named person approves it for production.",
    },
}

# What each kind of answer does, shown under it. Every answer is one of these.
EFFECTS = {
    "edit": "Repair and recheck changes the Metric View, then checks the numbers again.",
    "draft": "Repair and recheck asks Genie Code to do it, and keeps the change only if every number that matched still matches.",
    "map": "Opens Table mapping. After you save, Rebuild this group builds the Metric View again.",
    "accept": "Nothing changes. Your name and the date are recorded, and the item closes.",
}



def _column_key(name: Any) -> str:
    """Comparable form of a column name (as parity.column_key, which this module cannot import)."""
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").casefold()).strip("_")


def _mapping_target(
    group_mapping: dict[str, Any] | None, target_table: str | None, *, column: str = "", target_column: str = ""
) -> dict[str, Any] | None:
    """Where Table mapping opens for an item: the mapping entry reading target_table (its BI datasource and table),
    and the BI or Databricks column the item is about when known. None when no entry reads that table."""
    for entry in (group_mapping or {}).get("table_mappings") or []:
        if target_table and str((entry.get("target") or {}).get("table") or "").casefold() == str(target_table).casefold():
            return {
                "datasource": (entry.get("source") or {}).get("datasource"), "table": (entry.get("source") or {}).get("table"),
                "column": column, "target_table": entry["target"]["table"], "target_column": target_column,
            }
    return None


def _tables_named(text: str, group_mapping: dict[str, Any] | None) -> list[str]:
    """The mapped Databricks tables a reason names (daily_utilization, or main.ops.daily_utilization)."""
    names = []
    for entry in (group_mapping or {}).get("table_mappings") or []:
        table = str((entry.get("target") or {}).get("table") or "")
        short = table.split(".")[-1]
        if short and re.search(rf"(?<![\w.]){re.escape(short)}(?!\w)", text or "", flags=re.IGNORECASE):
            names.append(table)
    return names


def _column_mismatch(reason: str, column_reads: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """The BI column a left-out item's reason is about, when the reason names the Databricks column Genie Code
    paired it with under another name (State read from state_code, which holds codes, not names).

    Which column a BI column reads is set in the table mapping, so the item goes there, with the BI table, column,
    and Databricks table the App opens. Computed columns are not pairings, and a column read under its own name
    (date from date) says nothing about the pairing.
    """
    for read in column_reads or []:
        if read.get("expression"):
            continue
        for target in read.get("reads") or []:
            column = str(target.get("column") or "")
            if not column or _column_key(column) == _column_key(read.get("column")):
                continue
            if re.search(rf"(?<![\w`]){re.escape(column)}(?![\w`])", reason or "", flags=re.IGNORECASE):
                return {
                    "field": read.get("field"),
                    "datasource": read.get("datasource"),
                    "table": read.get("table"),
                    "column": read.get("column"),
                    "target_table": target.get("table"),
                    "target_column": column,
                }
    return None

# Earlier answers that promised work outside the workflow ("I will map a table or column for it, then propose again").
_LEGACY_OUTSIDE = re.compile(r"\bI will\b")

# The answers every item draws on.
FIX, KEEP, REMOVE = "Fix it", "Keep it as it is", "Remove it"
ACCEPT_UNCHECKED = "Accept it unchecked"

_ACCESS_ERRORS = re.compile(r"PERMISSION_DENIED|INSUFFICIENT_PERMISSIONS|does not have .*privilege|USE CATALOG|USE SCHEMA", re.IGNORECASE)
_PLATFORM_ERRORS = re.compile(r"WAREHOUSE|TIMEOUT|TIMED OUT|RESOURCE_EXHAUSTED|SERVICE_UNAVAILABLE", re.IGNORECASE)
_DATA_ERRORS = re.compile(r"TABLE_OR_VIEW_NOT_FOUND|UNRESOLVED_COLUMN|cannot be resolved|SCHEMA_NOT_FOUND", re.IGNORECASE)
_DASHBOARD_LAYER = re.compile(r"^action groups?\b|^action \(|dashboard action", re.IGNORECASE)
# Reasons Genie gives for leaving out visual helpers (map points, axis labels, paging controls).
_HELPER_REASON = re.compile(
    r"\b(helpers?|axis|labels?|layout|navigation|pagination|paging|tooltips?|map points?|visual|UI)\b", re.IGNORECASE
)
# Items left out because their Databricks table or column is not in the approved mapping.
_MAPPING_REASON = re.compile(
    r"approved (target )?(table|mapping)|no target tables?|not in the (approved )?(mapping|target)|unmapped|not mapped",
    re.IGNORECASE,
)
# Datasource filters the import could not read, also when it did not label them kind: filter.
_FILTER_ITEM = re.compile(r"^data ?source filter\b|\bmember selection\b", re.IGNORECASE)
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


def dashboard_only_detail(name: str, reason: str) -> str | None:
    """Why a field the import left out belongs to the dashboard (chart-only logic, layout helpers), or None."""
    if _DASHBOARD_LAYER.search(name) or "no semantic-layer equivalent" in reason.casefold():
        return f"Dashboard behavior, not part of the model: {reason}"
    if _ROW_NUMBERING.search(reason):
        return "Row numbers for a worksheet table; the dashboard makes them."
    if _DASHBOARD_ONLY.search(reason):
        return f"Chart-only logic a Metric View can't hold: {reason}"
    if _HELPER_REASON.search(reason):
        return f"Dashboard helper, not a business measure: {reason}"
    return None


def left_out_for_genie(entry: dict[str, Any], source: str = "Tableau") -> bool:
    """Whether Genie Code may try to build a field the import left out, in the automatic repair: not chart-only, not a
    datasource filter (its values are unknown), and not one that needs a table the mapping does not have."""
    names = entry_names(entry)
    name, reason = ", ".join(names), plain_language(str(entry.get("reason") or ""), source)
    if not names or dashboard_only_detail(name, reason):
        return False
    if str(entry.get("kind") or "") == "filter" or _FILTER_ITEM.search(name) or _FILTER_ITEM.search(reason):
        return False
    return not _MAPPING_REASON.search(reason)


def plain_language(text: str, source: str = "Tableau") -> str:
    """Replace internal terms (IR = intermediate representation) in text shown to users."""
    for pattern, replacement in _JARGON:
        text = pattern.sub(fill_source(replacement, source), text)
    return text


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")[:48] or "option"


def _option(
    label: str, operation: dict[str, Any] | None = None, needs: str | None = None, *, action: str | None = None
) -> dict[str, Any]:
    """One answer of an item. operation is the Metric View edit it makes, or the Genie Code draft it asks for (none:
    accepted as it is); needs is what the person types to complete it (a filter). action is what the answer does
    (EFFECTS): edit, draft, map (opens Table mapping), or accept; it follows from the operation unless given."""
    option: dict[str, Any] = {"id": _slug(label), "label": label}
    if operation:
        option["operation"] = operation
    if needs:
        option["needs"] = needs
    action = action or ("draft" if (operation or {}).get("op") == "genie_draft" else "edit" if operation else "accept")
    option["action"] = action
    option["effect"] = EFFECTS[action]
    return option


def _map(label: str) -> dict[str, Any]:
    """An answer that opens Table mapping: the change is the mapping the person saves, applied by a rebuild."""
    return _option(label, action="map")


def _draft(label: str, names: list[str], request: str) -> dict[str, Any]:
    """An answer that asks Genie Code to build or fix the named fields in Repair and recheck; request says what."""
    return _option(label, {"op": "genie_draft", "measures": names, "request": request})


def _tell_genie(option: dict[str, Any]) -> dict[str, Any]:
    """A Genie Code answer on an item Genie Code already tried: the same inputs would give the same answer, so
    asking again needs a note saying what to do differently."""
    label = f"{option['label']}: tell Genie Code how"
    return {**option, "id": _slug(label), "label": label, "needs": "note"}


def _differs(
    name: str, current: str | None, suggested: str | None, request: str
) -> list[dict[str, Any]]:
    """The answers to "Fix it, keep it, or remove it?": the suggested expression when one was found (an edit), else
    a Genie Code draft; keep; and remove, for a field in the Metric View."""
    if suggested and current is not None:
        fix = _option(FIX, {"op": "set_measure_expression", "measure": name, "before": current, "after": suggested})
    else:
        fix = _draft(FIX, [name], request)
    options = [fix, _option(KEEP)]
    if current is not None:
        options.append(_option(REMOVE, {"op": "remove_field", "name": name, "before": current}))
    return options


def _item(
    title: str,
    detail: str,
    what_to_do: str,
    *,
    blocking: bool,
    stage: str,
    kind: str,
    options: list[str | dict[str, Any]] | None = None,
    question: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """One action item.

    stage is the release-gate stage it belongs to; kind says what it is, so a person's decision on it can be found
    again in a later run. question is what the person answers, and options the answers: a plain string accepts the
    item as it is. Without a question (Databricks setup), what_to_do says what to fix.
    """
    item = {"title": title, "detail": detail, "what_to_do": question or what_to_do, "blocking": blocking, "stage": stage,
            "kind": kind, **({"question": question} if question else {}), **extra}
    if options:
        item["options"] = [option if isinstance(option, dict) else _option(option) for option in options]
    return item


def _suggested_edit(scorecard: dict[str, Any]) -> dict[str, str] | None:
    """The rewrite evaluation found for a measure (a safe aggregate change), as current and suggested expression."""
    for difference in (scorecard.get("translation") or {}).get("differences", []):
        if difference.get("suggested"):
            return {"current": str(difference.get("target") or (scorecard.get("target") or {}).get("expr") or ""),
                    "suggested": str(difference["suggested"])}
    return None


def _query_error(scorecard: dict[str, Any]) -> str:
    query = scorecard.get("query") or {}
    return str(query.get("error") or query.get("reason") or "")


def _scorecard_item(
    scorecard: dict[str, Any], repair_status: str | None, source: str, group_mapping: dict[str, Any] | None = None
) -> tuple[str, dict[str, Any]]:
    name = str(scorecard.get("source_name") or "Unnamed measure")
    codes = set(scorecard.get("failure_codes", []))
    expression = (scorecard.get("target") or {}).get("expr")
    formula = ((scorecard.get("source") or {}).get("expression") or {}).get("formula")
    tried = f" Automatic repair stopped with {repair_status}." if repair_status and repair_status != "READY" else ""
    extra = {"expression": expression, "source_formula": formula}
    target_name = scorecard.get("target_name")
    current = str(expression).strip() if expression is not None and target_name else None
    if "EXTERNAL_DATASOURCE_UNMAPPED" in codes:
        # F: the input is incomplete.
        return "table_mapping", _item(
            name, f"Uses a field from another {source} datasource that the table mapping does not map.", "",
            question="Which Databricks table holds that datasource's data?",
            blocking=True, stage="design", kind="unmapped_datasource",
            options=[_map("Map its tables in Table mapping"), _option("Nothing holds it: leave it out")], **extra,
        )
    if "MEASURE_QUERY_FAILED" in codes:
        error = _query_error(scorecard)
        if _ACCESS_ERRORS.search(error):
            return "databricks", _item(
                name, f"The query was refused: {error}",
                "Grant SELECT on the mapped tables to the Job's run-as identity, then run Repair and recheck.",
                blocking=True, stage="design", kind="query_refused", **extra,
            )
        if _PLATFORM_ERRORS.search(error):
            return "databricks", _item(
                name, f"The SQL warehouse could not run the query: {error}",
                "Check that the configured warehouse is running and sized, then run Repair and recheck.",
                blocking=True, stage="design", kind="warehouse_error", **extra,
            )
        if _DATA_ERRORS.search(error):
            # F: the query reads a table or column that is not there.
            return "table_mapping", _item(
                name, f"The query reads a table or column that does not exist: {error}", "",
                question="Which Databricks table or column holds it?",
                blocking=True, stage="design", kind="missing_table_or_column",
                **({"mapping_fix": target} if (target := next((
                    _mapping_target(group_mapping, table) for table in _tables_named(error, group_mapping)
                ), None)) else {}),
                options=[
                    _map("Pick it in Table mapping"),
                    *([_option(REMOVE, {"op": "remove_field", "name": target_name, "before": current})] if current is not None else []),
                ], **extra,
            )
        # B: the Metric View's expression is broken.
        return "metric_view", _item(
            name, f"The measure query fails: {error or 'no error captured'}.{tried}", "",
            question="Fix it or remove it?",
            blocking=True, stage="design", kind="query_failed",
            options=[option for option in _differs(target_name or name, current, None, f"Fix the query error: {error}")
                     if option["label"] != KEEP],
            **extra,
        )
    if "VALUE_MISMATCH" in codes:
        return _value_mismatch_item(
            name, scorecard.get("number_check") or {}, source, repair_status, expression, measure=target_name
        )
    if "DUPLICATE_MEASURE_NAME" in codes:
        # D: two datasources define the same name.
        return "metric_view", _item(
            name, f"Two {source} datasources in this group define a measure with this name differently; a Metric View holds one per name.",
            "", question="Which definition stays?",
            blocking=True, stage="translation", kind="duplicate_name",
            options=[
                _option("This one"),
                _draft("The other one", [target_name or name],
                       f"Replace {target_name or name} with the definition from the other {source} datasource."),
                _draft("Both", [target_name or name],
                       f"Keep {target_name or name}, and add the other {source} datasource's definition as a second "
                       "measure named with a datasource suffix, e.g. Profit (Financial Insights)."),
            ],
            **extra,
        )
    if "QUERY_NOT_RUN" in codes:
        return "databricks", _item(
            name, "The measure exists, but its test query has no recorded result, so it is unverified.",
            "Run Repair and recheck; if it stays unverified, report it as a workflow issue.",
            blocking=True, stage="design", kind="query_not_run", **extra,
        )
    if "UNSUPPORTED_METRIC_SHAPE" in codes:
        # C, for a shape a Metric View cannot hold: leaving it out is the only answer.
        return "metric_view", _item(
            name, f"Uses a {source} feature a Metric View can't hold; the dashboard can rebuild it.", "",
            question="Leave it out of the Metric View?",
            blocking=False, stage="translation", kind="unsupported_shape",
            options=[_option("Leave it out")], **extra,
        )
    # A: built differently from the source formula.
    edit = _suggested_edit(scorecard)
    return "metric_view", _item(
        name, f"Built differently from the {source} formula.{tried}", "",
        question="Fix it, keep it, or remove it?",
        blocking=True, stage="design", kind="formula_mismatch",
        options=_differs(target_name or name, current, (edit or {}).get("suggested"),
                         f"Rewrite it to follow the {source} formula: {formula or 'see the source formula'}"),
        **({"suggested_edit": edit} if edit else {}), **extra,
    )


def hidden_unused_fields(datasource_irs: list[dict[str, Any]]) -> set[str]:
    """Fields hidden in their datasource that no calculation of the group reads, by name key.

    A BI tool hides only fields no worksheet uses (Tableau's Hide), and its extracts leave them out, so such a field
    is a leftover source column with nothing to migrate (Hospital ER's hidden patients column).
    """
    formulas = " ".join(
        str(calculation.get("formula") or "") for ir in datasource_irs for calculation in ir.get("calculations") or []
    ).casefold()
    unused = set()
    for ir in datasource_irs:
        for field in ir.get("fields") or []:
            if not field.get("hidden"):
                continue
            references = {str(field.get("field_id") or ""), f"[{field.get('name')}]"} - {"", "[None]"}
            if not any(reference.casefold() in formulas for reference in references):
                unused.add(_name_key(field.get("name")))
    return unused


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
        if item.get("expression") or item.get("sql"):
            merged[(id(item),)] = {**item, "names": [item["title"]]}
            continue
        # Answers that edit a field are about that field: such items stay apart. A Genie Code draft covers every
        # field of the merged item.
        edits = tuple(
            json.dumps(option.get("operation"), sort_keys=True) for option in item.get("options") or ()
            if option.get("operation") and option["operation"].get("op") != "genie_draft"
        )
        key = (item["kind"], item["detail"], item["what_to_do"], item["blocking"],
               tuple(option["id"] for option in item.get("options") or ()), edits)
        if key in merged:
            merged[key]["names"].append(item["title"])
            for option in merged[key].get("options") or []:
                operation = option.get("operation") or {}
                if operation.get("op") == "genie_draft" and item["title"] not in operation.get("measures", []):
                    operation["measures"] = [*operation.get("measures", []), item["title"]]
        else:
            first = {**item, "names": [item["title"]]}
            if item.get("options"):
                # Own copies of the answers, so merging adds fields to this item's draft only.
                first["options"] = [
                    {**option, **({"operation": dict(option["operation"])} if option.get("operation") else {})}
                    for option in item["options"]
                ]
            merged[key] = first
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


def _value_mismatch_item(
    name: str,
    number_check: dict[str, Any],
    source: str,
    repair_status: str | None,
    expression: str | None = None,
    *,
    measure: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """A: a measure whose numbers differ from the extract, with the numbers and both SQL expressions. Fix it (the
    expression the number check found to match, when it found one, else a Genie Code draft), keep it, or remove it;
    the detail says which side is most likely wrong (a reference from a simple formula is trusted)."""
    check = next((item for item in number_check.get("checks", []) if item.get("status") == "MISMATCH"), {})
    numbers = _difference_text(check) if check else "numbers differ"
    current = number_check.get("candidate_expression") or expression
    measure = measure or name  # The Metric View measure; a number check outcome is named after it.
    detail = f"Numbers differ from the {source} extract: {numbers}."
    # Both sides' SQL, shown as code under the item (a reference writes out every calculation it uses, so it can run
    # to hundreds of lines).
    sql = [
        {"label": label, "sql": str(text)}
        for label, text in (
            ("Metric View expression", current),
            (f"Reference: the {source} formula as the number check runs it on the extract", number_check.get("reference_sql")),
        )
        if text
    ]
    tried = f" Automatic repair stopped with {repair_status}." if repair_status and repair_status != "READY" else ""
    suggested = number_check.get("suggested_expression")
    edit = {"current": str(current or ""), "suggested": str(suggested)} if suggested else None
    # A reference from a simple formula is trusted: the Metric View is most likely the side that is wrong.
    who = (
        " The Metric View is most likely wrong: the reference comes from a simple formula."
        if number_check.get("trusted_reference") else
        f" Either side may be wrong: the reference comes from a complex {source} formula."
    ) + (" The suggested fix gives the reference's numbers." if suggested else "")
    return "metric_view", _item(
        name, detail + who + tried, "",
        question="Fix it, keep it, or remove it?",
        blocking=True, stage="parity", kind="value_mismatch",
        options=_differs(measure, str(current) if current is not None else None, suggested,
                         f"Make it give the same numbers as the {source} extract: {numbers}."),
        sql=sql, **({"suggested_edit": edit} if edit else {}),
    )


_MISSING_COLUMNS = re.compile(r"^Column\(s\) (.+?) not found in the extract")
_PLAIN_COLUMN = re.compile(r"\s*`?([A-Za-z_]\w*)`?\s*")


def _mapped_columns(group_mapping: dict[str, Any] | None) -> dict[str, str]:
    """Databricks columns the mapping pairs with a BI field (by column key -> the BI field): its column mappings, and
    unit conversions that are just a column."""
    paired = {}
    for entry in (group_mapping or {}).get("table_mappings") or []:
        for conversion in entry.get("unit_conversions") or []:
            plain = _PLAIN_COLUMN.fullmatch(str(conversion.get("target_expression") or ""))
            if plain and conversion.get("source_field"):
                paired[_column_key(plain.group(1))] = str(conversion["source_field"])
        for field, column in (entry.get("columns") or {}).items():
            paired[_column_key(column)] = str(field)
    return paired


def _not_compared_item(
    outcome: dict[str, Any],
    source: str,
    parameters: list[dict[str, Any]] | None = None,
    *,
    group_mapping: dict[str, Any] | None = None,
    column_tables: dict[str, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """E: a measure the number check could not compare. Accepting it unchecked is the answer, except when the
    extract misses a column the table mapping can name (F)."""
    code = outcome.get("reason_code")
    name = outcome["measure"]
    detail = f"Not compared with {source}: {not_compared_reason(outcome, source, parameters)}"
    if outcome.get("table_row_count"):
        detail = f"{source}'s automatic row count for {name} (\"{name} (Count)\" in {source}). " + detail
    found = _MISSING_COLUMNS.match(str(outcome.get("reason") or ""))
    columns = [part.strip() for part in found.group(1).split(",")] if found else []
    paired = _mapped_columns(group_mapping)
    if code == "MISSING_COLUMN" and columns and all(_column_key(column) in paired for column in columns):
        # The mapping already pairs them (a check written before it used every pairing): nothing to map.
        fields = ", ".join(paired[_column_key(column)] for column in columns)
        return "metric_view", _item(
            name, f"{detail} The mapping already pairs it with {fields}, so the next number check compares it.", "",
            question="Accept it without a number check?", blocking=False, stage="parity", kind="not_compared",
            options=[_option(ACCEPT_UNCHECKED)],
        )
    if code == "MISSING_COLUMN":
        # The Databricks columns no BI column is paired with: Table mapping opens on the table that has them.
        target = next((
            fix for column in columns
            if (fix := _mapping_target(group_mapping, (column_tables or {}).get(_column_key(column)), target_column=column))
        ), None)
        return "table_mapping", _item(
            name, detail, "", question="Which extract column holds it?",
            blocking=False, stage="parity", kind="not_compared",
            options=[_map("Pick it in Table mapping"), _option(ACCEPT_UNCHECKED)],
            **({"mapping_fix": target} if target else {}),
        )
    return "metric_view", _item(
        name, detail, "", question="Accept it without a number check?",
        blocking=False, stage="parity", kind="not_compared",
        options=[_option(ACCEPT_UNCHECKED)],
    )


def _add_parity_items(
    buckets: dict[str, list[dict[str, Any]]],
    automatic: list[dict[str, str]],
    parity: dict[str, Any] | None,
    source: str,
    already_reported: set[str] = frozenset(),
    parameters: list[dict[str, Any]] | None = None,
    group_mapping: dict[str, Any] | None = None,
    column_tables: dict[str, str] | None = None,
) -> None:
    """Number-check results: mismatches need a fix, unverified measures need evidence, matches are done."""
    if not parity:
        buckets["metric_view"].append(
            _item(
                f"Compare numbers with {source}",
                f"No numbers were compared with {source}. To compare them, upload the TDSX or TWBX with its extract "
                "and run the number check.", "",
                question="Accept the Metric View without a number check?",
                blocking=False, stage="parity", kind="numbers_not_compared",
                options=[_option(ACCEPT_UNCHECKED)],
            )
        )
        return
    outcomes = parity.get("outcomes") or []
    for outcome in outcomes:
        # Reported once, from the number check (the Parity stage), not again from evaluation.
        if outcome["status"] == "FAILED_VALUE" and outcome["measure"].casefold() not in already_reported:
            category, item = _value_mismatch_item(outcome["measure"], outcome, source, None)
            buckets[category].append(item)
    for outcome in outcomes:
        if outcome["status"] == "NOT_COMPARABLE":
            category, item = _not_compared_item(
                outcome, source, parameters, group_mapping=group_mapping, column_tables=column_tables
            )
            buckets[category].append(item)
    if not outcomes:
        reason = (parity.get("summary") or {}).get("reason") or "no measure could be compared"
        buckets["metric_view"].append(
            _item(f"Compare numbers with {source}",
                  f"Not compared: {reason}. To compare them, upload the TDSX or TWBX with its extract and run the number check.",
                  "", question="Accept the Metric View without a number check?", blocking=False, stage="parity",
                  kind="numbers_not_compared", options=[_option(ACCEPT_UNCHECKED)])
        )
    for item in outcomes:
        # A match within rounding (a ratio computed in DECIMAL) is a match.
        if item["status"] in {"PASS_EXACT", "PASS_WITH_TOLERANCE"}:
            automatic.append({"title": item["measure"], "detail": f"Numbers match the {source} extract."})


def _name_key(value: Any) -> str:
    """Names compared as metric_repair.normalized_name does (that module imports this one)."""
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


EXACT_MATCH_DETAIL = (
    "Same values as {source}, shown differently. Recreate the display in the dashboard if needed."
)


DISPLAY_ONLY_DETAIL = (
    "Same values as {source}; only the display format (arrows, symbols, date style) isn't carried over. Recreate it "
    "in the dashboard if needed."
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


_RENAME_WORDS = re.compile(r"\b(renamed|is named|became metric view parameter|snake_case names)\b", re.IGNORECASE)
_UNCHANGED = re.compile(r"\bunchanged\b", re.IGNORECASE)
_SHOWN_WORDS = re.compile(r"\balias(es)?\b|\bmapped to (Yes|No)\b|\bshows?\b", re.IGNORECASE)
_NEW_NAME = [
    re.compile(r"became metric view parameter (\w+)", re.IGNORECASE),
    re.compile(r"\bis named '([^']+)'", re.IGNORECASE),
    re.compile(r"snake_case names \(([^)]+)\)", re.IGNORECASE),
]


# Text built from a value (not a parameter's STRING type), and logic built another way.
_TEXT_WORDS = re.compile(r"\bSTR\(|\bCAST\s*\(?.*\bAS\s+STRING\b|\btext\b|\bYes/No\b|\bboolean\b", re.IGNORECASE)
_BUILT_WORDS = re.compile(
    r"\bfalse cycle\b|\btranslated (inline )?as\b|\bwindow\b|\bFIXED\b|\bLOD\b|\bMIN=MAX\b|\brebuilt\b", re.IGNORECASE
)


def approximation_kind(approximation: dict[str, Any]) -> str:
    """How an import approximation differs from the source: `name` (only renamed), `display` (only how a value is
    shown, values identical), `shown` (the values look different, such as text or Yes/No), or `built` (the logic was
    built another way; results may differ).

    The import labels each one (kind name, display, or value, and when_different). Older imports label fewer or
    none: their description decides, and a rename the description says changed nothing else is a rename whatever
    its label.
    """
    kind = str(approximation.get("kind") or "").strip().casefold()
    detail = str(approximation.get("detail") or "")
    if kind == "name" or (_RENAME_WORDS.search(detail) and _UNCHANGED.search(detail) and not _TEXT_WORDS.search(detail)):
        return "name"
    if is_display_only(approximation):
        return "display"
    when = str(approximation.get("when_different") or "").strip().casefold()
    if when:
        return "shown" if when.startswith("never") else "built"
    if _BUILT_WORDS.search(detail):
        return "built"
    return "shown" if _TEXT_WORDS.search(detail) or _SHOWN_WORDS.search(detail) else "built"


def _new_name(detail: str) -> str | None:
    for pattern in _NEW_NAME:
        found = pattern.search(detail)
        if found:
            names = [name.strip() for name in found.group(1).split(",")]
            return ", ".join(names[:3]) + (", …" if len(names) > 3 else "")
    return None


def _sentence(text: Any) -> str:
    """One line ending in a period, as written (it may start with a column name)."""
    text = " ".join(str(text or "").split()).rstrip(".")
    return text + "." if text else ""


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
    metric_view: dict[str, Any] | None = None,
    decisions: dict[str, Any] | None = None,
    hidden_fields: set[str] | None = None,
    column_reads: list[dict[str, Any]] | None = None,
    column_tables: dict[str, str] | None = None,
) -> dict[str, Any]:
    """source is the display name of the BI tool the Metric View was migrated from.

    metric_view, when given, lets options edit its fields; decisions (decisions.json) mark the items people decided:
    settled ones move to `decided`, others carry their decision until "Repair and recheck" applies it. hidden_fields
    (hidden_unused_fields) are left-out fields hidden in the datasource and used nowhere: handled automatically.
    column_reads (which Databricks column each BI column reads) sends a left-out item whose reason is the column a
    BI column reads to the table mapping; column_tables (column_reads.column_tables) and the mapping say which
    table Table mapping opens on for the other mapping items (mapping_fix), when the workflow can tell.
    """
    field_expressions = {
        str(item.get("name")): str(item.get("expr", "")).strip()
        for key in ("measures", "dimensions") for item in (metric_view or {}).get(key) or [] if isinstance(item, dict)
    }
    metric_view_filter = str((metric_view or {}).get("filter") or "").strip()
    buckets: dict[str, list[dict[str, Any]]] = {key: [] for key in CATEGORIES}
    automatic: list[dict[str, str]] = []
    # What a Metric View cannot express: listed for the dashboard, not counted as review items.
    dashboard_only: list[dict[str, str]] = []
    repair_status = repair.get("status")

    if not has_candidate:
        buckets["metric_view"].append(
            _item(
                "No candidate Metric View", "The import step did not create a Metric View.",
                "See the full report for the import error, fix it, then rebuild the group.", blocking=True, stage="design",
                kind="no_candidate",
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
    # Measures people removed from the Metric View (an applied decision): left out on purpose, not missing.
    removed_on_purpose = {
        _name_key((decision.get("operation") or {}).get("name")) for decision in latest_decisions(decisions)
        if decision.get("status") == "APPLIED" and (decision.get("operation") or {}).get("op") == "remove_field"
    }
    for scorecard in (scorecard_evaluation or {}).get("blocking_findings", []):
        names = {_name_key(scorecard.get("target_name")), _name_key(scorecard.get("source_name"))} - {""}
        if names & removed_on_purpose and "MISSING_TARGET_MEASURE" in scorecard.get("failure_codes", []):
            continue
        if "DUPLICATE_MEASURE_NAME" in scorecard.get("failure_codes", []):
            # Resolved only when both definitions are in the Metric View and match: the name and its renamed twin.
            if names & matched_now and names & twins_matched:
                continue
        elif names & matched_now:
            continue
        category, item = _scorecard_item(scorecard, repair_status, source, group_mapping)
        buckets[category].append(item)

    for blocker in (scorecard_evaluation or {}).get("relationship_blockers", []):
        buckets["table_mapping"].append(
            _item(
                str(blocker.get("name") or "Join"),
                str(blocker.get("reason") or "This join could duplicate rows (fan-out) or has an unsafe cardinality.")
                + " Joins are the relationships in the group's mapping.yaml; Table mapping can't edit them yet.", "",
                question="Is the join right?",
                blocking=True, stage="design", kind="relationship",
                options=[_option("It's right: keep the join")],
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
            buckets["table_mapping"].append(
                _item(
                    str(finding.get("code")).replace("_", " ").capitalize(),
                    str(finding.get("message") or (f"Tables: {tables}." if tables else finding.get("code"))),
                    "", question="Which Databricks tables should it read?",
                    blocking=True, stage="design", kind="lineage",
                    options=[_map("Pick them in Table mapping")],
                )
            )

    if not scorecard_evaluation:
        for finding in evaluation_findings:
            if finding.get("severity") == "ERROR":
                code = str(finding.get("code", ""))
                category = "table_mapping" if "DATASOURCE" in code or "MAPPING" in code else "metric_view"
                # No question: the full report says what failed; fixing it and rebuilding the group clears it.
                buckets[category].append(
                    _item(
                        str(finding.get("calculation_name") or code or "Finding"),
                        str(finding.get("message") or code),
                        "See the full report for what failed, fix it, then rebuild the group.", blocking=True,
                        stage="design", kind="import_error",
                    )
                )

    for entry in (group_mapping or {}).get("table_mappings", []):
        target = entry.get("target", {})
        if not (target.get("grain") or entry.get("source", {}).get("grain")):
            buckets["table_mapping"].append(
                _item(
                    f"Grain for {target.get('table')}",
                    "The mapping does not say what one row of this table represents.", "",
                    question="What is one row of this table?", blocking=False, stage="design", kind="grain",
                    options=[_map("Add it in Table mapping")],
                    mapping_fix={
                        "datasource": entry.get("source", {}).get("datasource"), "table": entry.get("source", {}).get("table"),
                        "column": "", "target_table": target.get("table"), "target_column": "",
                    },
                )
            )

    already_reported = {
        str(item["title"]).casefold() for items in buckets.values() for item in items if item.get("blocking")
    }
    needs_people: list[dict[str, Any]] = []
    # Fields Genie Code built since the import left them out, now in the Metric View: by a person's request (an
    # applied decision's edits) or in the automatic repair (its note says built).
    by_request = {
        _name_key(edit.get("name")) for decision in latest_decisions(decisions) if decision.get("status") == "APPLIED"
        for edit in decision.get("genie_edits") or []
    }
    by_automatic = {
        _name_key(note.get("field")) for note in repair.get("genie_notes") or []
        if isinstance(note, dict) and note.get("result") == "built"
    }
    in_view = {_name_key(name) for name in field_expressions}
    for entry in business_untranslated:
        automatic_before = len(automatic)
        names = entry_names(entry) or ["Unnamed item"]
        built = [name for name in names if _name_key(name) in in_view and _name_key(name) in by_request | by_automatic]
        if built:
            # Its item lists only the names still missing; a built one shows where it was decided, or here.
            for name in built:
                if _name_key(name) not in by_request:
                    automatic.append({"title": name, "detail": "Genie Code built it in the Metric View."})
            names = [name for name in names if name not in built]
            if not names:
                continue
        if all(name.casefold() in already_reported for name in names):
            # Already a blocking item (e.g. an unmapped datasource): still left out, but not listed twice.
            needs_people.append(entry)
            continue
        if hidden_fields and all(_name_key(name) in hidden_fields for name in names):
            for name in names:
                automatic.append({"title": name, "detail": f"Hidden in {source} and not used anywhere: nothing to migrate."})
            continue
        name = ", ".join(names) if len(names) <= 3 else f"{', '.join(names[:3])} and {len(names) - 3} more"
        reason = plain_language(str(entry.get("reason") or ""), source)
        kind = str(entry.get("kind") or "")
        dashboard_before = len(dashboard_only)
        if dashboard := dashboard_only_detail(name, reason):
            dashboard_only.append({"title": name, "detail": dashboard})
        elif kind == "filter" or _FILTER_ITEM.search(name) or _FILTER_ITEM.search(reason):
            # I: the datasource keeps only some rows, and the workflow could not read which.
            buckets["table_mapping"].append(
                _item(
                    name,
                    f"{source} keeps only some rows of this datasource, and the workflow couldn't read which."
                    + (f" Note: {reason}." if reason else ""), "",
                    question=f"Should the Metric View keep only some rows, like {source}?",
                    blocking=False, stage="translation", kind="filter",
                    options=[
                        _option("Yes: write the filter", {"op": "set_filter", "before": metric_view_filter}, needs="filter"),
                        _option("No: the tables hold only those rows"),
                    ],
                )
            )
        elif mismatch := _column_mismatch(reason, column_reads):
            # F: the column the Metric View reads holds other values than the source had (codes, not names; cents,
            # not dollars). Another column may hold them, or the field must be adapted to this one.
            mismatch.pop("field", None)
            column, target_column = mismatch["column"], mismatch["target_column"]
            target = f"{str(mismatch['target_table']).split('.')[-1]}.{target_column}"
            buckets["table_mapping"].append(
                _item(
                    name, f"{reason.rstrip('.')}. The Metric View reads {column} from {target}.", "",
                    question=f"Which column holds the values {name} needs?",
                    blocking=False, stage="translation", kind="not_migrated", mapping_fix=mismatch,
                    options=[
                        _map("Pick it in Table mapping"),
                        _draft(f"{target_column} is right: adapt {name} to it", names,
                               f"Build {name} for the values {target} holds. It was left out because: {reason}"),
                        _option("Nothing holds it: leave it out"),
                    ],
                )
            )
        elif _MAPPING_REASON.search(reason):
            # F: the table or column it needs is not in the mapping.
            buckets["table_mapping"].append(
                _item(
                    name, reason, "", question="Which Databricks table or column holds it?",
                    blocking=False, stage="translation", kind="not_migrated",
                    options=[_map("Pick it in Table mapping"), _option("Nothing holds it: leave it out")],
                    **({"mapping_fix": target} if (target := next((
                        _mapping_target(group_mapping, table) for table in _tables_named(reason, group_mapping)
                    ), None)) else {}),
                )
            )
        else:
            # C: the import couldn't build it (also a formula that, as parsed, refers back to itself).
            why = (f"As parsed, the formula refers back to itself. {reason}" if _CYCLE_REASON.search(reason)
                   else reason or "The import left it out.")
            buckets["metric_view"].append(
                _item(
                    name, f"Couldn't be built: {why}", "", question="Do your reports need it?",
                    blocking=False, stage="translation", kind="not_migrated", names=names,
                    options=[
                        _draft("Yes, build it", names, f"Build {name} in the Metric View. It was left out because: {why}"),
                        _option("No, leave it out"),
                    ],
                )
            )

        if len(automatic) == automatic_before and len(dashboard_only) == dashboard_before:
            needs_people.append(entry)

    # Measures whose numbers the number check proves match.
    matched = {
        _name_key(item.get("measure")): item for item in (parity or {}).get("outcomes", [])
        if item.get("status") in {"PASS_EXACT", "PASS_WITH_TOLERANCE"}
    }
    for entry in approximations:
        name = str(entry.get("name") or "Approximation")
        outcome = matched.get(_name_key(name))
        if outcome:
            # The number check proves the values (even text such as '$2.08M') are the source's: nothing to decide.
            automatic.append({"title": name, "detail": EXACT_MATCH_DETAIL.format(source=source)})
            continue
        difference = approximation_kind(entry)
        if difference == "name":
            # Only its name changed (a parameter name must be an identifier, a caption collides): nothing to decide.
            new_name = _new_name(str(entry.get("detail") or ""))
            automatic.append({"title": name, "detail": (
                f"Renamed in the Metric View (now {new_name}). Nothing else changed." if new_name
                else "Renamed in the Metric View. Nothing else changed."
            )})
            continue
        if difference == "display":
            # How the value is shown (arrows, symbols, date styles), not the value: nothing for a person to decide.
            automatic.append({"title": name, "detail": DISPLAY_ONLY_DETAIL.format(source=source)})
            continue
        note = _sentence(entry.get("difference") or entry.get("detail") or "")
        if difference == "shown":
            detail = f"Shown differently in the Metric View: {note}" if note else "Shown differently in the Metric View."
        else:
            when = _sentence(entry.get("when_different"))
            detail = (
                f"Genie Code built this differently from {source}" + (f": {note}" if note else ".")
                + " The number check did not confirm the results are the same."
                + (f" They may differ when {when[:1].lower() + when[1:]}" if when else "")
            )
        # A: looks different from the source.
        buckets["metric_view"].append(
            _item(
                name, detail, "", question="Fix it, keep it, or remove it?",
                blocking=False, stage="translation", kind="approximation",
                options=_differs(name, field_expressions.get(name), None,
                                 f"Make it give the same values as {source}. The difference: {note}"),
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
                    "detail": "Totals with SUM, COUNT, or another explicit aggregate.",
                }
            )
        else:
            # Only AVG(x) and MEAN(x) become SUM(x) by renaming the function; a percentile or deviation does not.
            plain_average = re.match(r"^\s*(AVG|MEAN)\s*\(", expression, re.IGNORECASE)
            summed = re.sub(r"^\s*(AVG|MEAN)\s*\(", "SUM(", expression, count=1, flags=re.IGNORECASE) if plain_average else None
            # A: totals differently from the source (the suggested fix totals it with SUM).
            buckets["metric_view"].append(
                _item(
                    entry["name"],
                    f"Totals differently from {source}: {source} adds it up (SUM), the Metric View averages it.", "",
                    question="Fix it, keep it, or remove it?",
                    blocking=False, stage="translation", kind="average", expression=expression,
                    options=_differs(entry["name"], expression, summed,
                                     f"Make it add up with SUM like {source}: {expression}"),
                    **({"suggested_edit": {"current": expression, "suggested": summed}} if summed else {}),
                )
            )

    if repair.get("candidate_changed") and not repair.get("rolled_back"):
        automatic.append({"title": "Repair", "detail": (
            "Repair applied people's decisions." if repair_status == "DECISIONS_APPLIED" else "Repair changed the Metric View."
        )})

    value_mismatches = {
        str(item.get("target_name") or item.get("source_name") or "").casefold()
        for item in (scorecard_evaluation or {}).get("blocking_findings", [])
        if "VALUE_MISMATCH" in item.get("failure_codes", [])
        and not ({_name_key(item.get("target_name")), _name_key(item.get("source_name"))} - {""}) & matched_now
    }
    _add_parity_items(buckets, automatic, parity, source, value_mismatches, (metric_view or {}).get("parameters"),
                      group_mapping=group_mapping, column_tables=column_tables)
    buckets["sign_off"].append(
        _item(
            "Certify for production",
            "Not approved for production yet.",
            "Approve it once the numbers match.",
            blocking=False, stage="certify", kind="certify",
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
            dashboard_only.append({"title": name, "detail": f"A {source} table calculation; a Metric View can't hold it."})
        listed.add(name.casefold())
    merged_dashboard: dict[str, dict[str, Any]] = {}
    for entry in dashboard_only:
        merged_dashboard.setdefault(entry["detail"], {"detail": entry["detail"], "names": []})["names"].append(entry["title"])
    dashboard_only = [
        {"title": entry["names"][0] if len(entry["names"]) == 1 else f"{len(entry['names'])} items", **entry}
        for entry in merged_dashboard.values()
    ]

    # What Genie Code said about a field in the automatic repair, on the item still open for it: evidence for the person.
    genie_notes = {
        _name_key(note.get("field")): " ".join(str(note.get("note") or "").split())
        for note in repair.get("genie_notes") or [] if isinstance(note, dict) and note.get("note")
    }
    for key, items in buckets.items():
        for item in items if key != "sign_off" else []:
            said = list(dict.fromkeys(
                genie_notes[_name_key(name)] for name in item.get("names") or [item["title"]] if _name_key(name) in genie_notes
            ))
            if said:
                detail = item["detail"].rstrip()
                item["detail"] = f"{detail}{'' if detail.endswith(('.', '?', '!')) else '.'} Genie Code: {' '.join(said)}"

    # People's decisions: a settled item moves to `decided`; an edit not yet applied stays, with its decision.
    by_name = decided_names(decisions)
    # Fields Genie Code already tried: in the automatic repair (its notes), or for a request it changed nothing in.
    tried = set(genie_notes) | {
        name for (_kind, name), decision in by_name.items()
        if (decision.get("operation") or {}).get("op") == GENIE_DRAFT and decision.get("status") in {UNCHANGED, "ROLLED_BACK"}
    }
    decided: list[dict[str, Any]] = []
    groups = []
    for key, items in buckets.items():
        kept = []
        for item in _merge_items(items):
            item["id"] = item_id(item["kind"], item["names"])
            if item.get("options") and all(_name_key(name) in tried for name in item["names"]):
                item["options"] = [
                    _tell_genie(option) if (option.get("operation") or {}).get("op") == GENIE_DRAFT else option
                    for option in item["options"]
                ]
            decision = decision_for(item, by_name)
            # Answers that promised work outside the workflow ("I will map …", no longer offered) keep the item open
            # until a run no longer reports it, also when saved without the flag, as earlier App versions did.
            if decision and not decision.get("outside") and _LEGACY_OUTSIDE.search(str(decision.get("label") or "")):
                decision = {**decision, "outside": True}
            if decision and resolves_item(decision):
                # The whole item, so the App can show it under its group with the decision, to change or undo it.
                decided.append({**item, "category": key, "decision": decision})
                continue
            if decision:
                item["decision"] = decision
            kept.append(item)
        if kept:
            groups.append({"category": key, **fill_source(CATEGORIES[key], source), "items": kept,
                           "blocking": any(item["blocking"] for item in kept)})
    # Decisions whose item is gone: an applied edit (Count of Customers removed), work outside the workflow that is done,
    # or an accepted item no longer reported. Listed, so what people decided stays visible.
    reported = {(str(item["kind"]), _name_key(name)) for group in groups for item in group["items"] for name in item["names"]}
    reported |= {(str(item["kind"]), _name_key(name)) for item in decided for name in item["names"]}
    for decision in latest_decisions(decisions):
        names = [str(name) for name in decision.get("names") or []]
        if not names or any((str(decision.get("kind")), _name_key(name)) in reported for name in names):
            continue
        if decision.get("status") == "APPLIED":
            detail = "Applied by Repair and recheck; nothing is left to do."
        elif decision.get("outside"):
            detail = "Done: the latest run no longer reports it."
        elif decision.get("status") == "DECIDED" and not decision.get("operation"):
            detail = "The latest run no longer reports it."
        else:
            continue
        decided.append({"id": str(decision.get("item_id")), "category": None, "title": ", ".join(names), "names": names,
                        "kind": decision.get("kind"), "detail": detail, "decision": decision})
    return {
        "groups": groups,
        # Every group's label, owner, and why, in order: the App shows a group whose items are all decided too.
        "categories": [{"category": key, **fill_source(value, source)} for key, value in CATEGORIES.items()],
        "automatic": automatic,
        "dashboard_only": dashboard_only,
        "decided": decided,
        # Genie Code's note on the last Repair and recheck that asked it, shown once.
        "genie_note": repair.get("genie_note") if repair.get("mode") == "decisions" else None,
        "untranslated_needing_people": entry_field_count(needs_people),
        "_needs_people": needs_people,
        "blocking_count": sum(item["blocking"] for group in groups for item in group["items"]),
        "review_count": sum(not item["blocking"] for group in groups for item in group["items"]),
    }
