"""Which measures stand behind each count in the reports, so every aggregate opens into its measures.

Each source measure goes into exactly one bucket (numbers match, different numbers,
not compared, left out of the Metric View, failed a structure check, query failed, missing), each with what a person
needs to see: the reason, the expression, or the numbers. Left out holds every measure not in the Metric View on
purpose (the import's reason, a shape a Metric View cannot hold, or a person's removal), each with its reason.

A coverage gate or release-gate stage then names the buckets it counts (`counted`), the ones it is short by
(`gap`), and the ones it leaves out on purpose (`not_counted`): 157/207 translated opens into the 157 measures in
the Metric View and the 50 left out, each with why.
"""

from __future__ import annotations

from html import escape
from typing import Any

from .plain_reasons import not_compared_reason
from .source_systems import fill_source
from .source_formulas import formula_of
from .sql_format import sql_html

BUCKETS: dict[str, str] = {
    "numbers_match": "Numbers match {source}",
    "numbers_different": "Numbers differ from {source}",
    "numbers_not_compared": "Numbers could not be compared",
    "numbers_not_checked": "In the Metric View, not in the number check",
    "structure_failed": "In the Metric View, failed a structure check",
    "query_failed": "In the Metric View, its query failed",
    "left_out": "Left out of the Metric View",
    "missing": "Missing from the Metric View",
}
# The buckets of measures that are in the Metric View.
IN_METRIC_VIEW = [
    "numbers_match", "numbers_different", "numbers_not_compared", "numbers_not_checked",
    "structure_failed", "query_failed",
]
LEFT_OUT = ["left_out"]
EXCLUDED_STATUSES = {"EXCLUDED_BY_IMPORT", "EXCLUDED_UNSUPPORTED", "EXCLUDED_BY_DECISION"}

# What each coverage number counts, by bucket: counted, short by, and left out on purpose.
GATE_BUCKETS: dict[str, dict[str, list[str]]] = {
    "translation_coverage": {"counted": IN_METRIC_VIEW, "gap": ["missing"], "not_counted": LEFT_OUT},
    "governed_disposition_coverage": {
        "counted": ["numbers_match", "numbers_not_compared", "numbers_not_checked", *LEFT_OUT],
        "gap": ["numbers_different", "structure_failed", "query_failed", "missing"],
        "not_counted": [],
    },
    "evidence_coverage": {
        "counted": ["numbers_match", "numbers_different", "numbers_not_compared", "numbers_not_checked", "query_failed"],
        "gap": ["structure_failed", "missing"],
        "not_counted": LEFT_OUT,
    },
    "measure_queryability": {
        "counted": ["numbers_match", "numbers_different", "numbers_not_compared", "numbers_not_checked", "structure_failed"],
        "gap": ["query_failed"],
        "not_counted": [],
    },
    "number_parity": {
        "counted": ["numbers_match"],
        "gap": ["numbers_different"],
        "not_counted": ["numbers_not_compared", "numbers_not_checked"],
    },
}
# The release gate's stages count the same measures.
STAGE_BUCKETS: dict[str, dict[str, list[str]]] = {
    "translation": GATE_BUCKETS["translation_coverage"],
    "design": {
        "counted": ["numbers_match", "numbers_different", "numbers_not_compared", "numbers_not_checked"],
        "gap": ["structure_failed", "query_failed", "missing"],
        "not_counted": [],
    },
    "parity": GATE_BUCKETS["number_parity"],
}


def _key(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _values(outcome: dict[str, Any], limit: int = 3) -> list[dict[str, Any]]:
    """A few compared values: the totals first, then the groups that differ."""
    values: list[dict[str, Any]] = []
    for check in outcome.get("checks") or []:
        for value in [*(check.get("differences") or []), *(check.get("values") or [])]:
            entry = {
                "group": value.get("group"),
                "grouped_by": check.get("grouped_by"),
                "metric_view": value.get("candidate"),
                "reference": value.get("reference"),
            }
            if entry not in values:
                values.append(entry)
            if len(values) >= limit:
                return values
    return values


def _largest_rounding(outcome: dict[str, Any]) -> float | None:
    found = [float(check["largest_rounding"]) for check in outcome.get("checks") or [] if check.get("largest_rounding") is not None]
    return max(found) if found else None


def _failure_text(card: dict[str, Any]) -> str:
    details = card.get("failure_details") or []
    meanings = [str(item.get("meaning")) for item in details if isinstance(item, dict) and item.get("meaning")]
    return " ".join(meanings) or ", ".join(str(code) for code in card.get("failure_codes") or []) or str(card.get("status") or "")


def _dependency_text(card: dict[str, Any], source: str) -> str:
    """Why a Metric View cannot hold it: the table calculation it is, or the one it is built on."""
    for difference in (card.get("translation") or {}).get("differences") or []:
        if difference.get("field") == "dependency" and difference.get("dependency"):
            via = f", through {difference['via']}" if difference.get("via") else ""
            return f"Built on {difference['dependency']} ({difference.get('reason') or 'unsupported'}{via})."
    return f"A {source} table calculation or another shape a Metric View cannot hold."


def measure_breakdown(
    scorecards: list[dict[str, Any]],
    *,
    parity: dict[str, Any] | None = None,
    reasons: dict[str, str] | None = None,
    source: str = "Tableau",
    parameters: list[dict[str, Any]] | None = None,
    formulas: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The measures of each bucket, in BUCKETS order; empty buckets are left out.

    scorecards are the evaluation's (one per source measure); parity is the latest number check; reasons are the
    import's stated reasons for what it left out, by measure name; parameters are the Metric View's (a measure
    empty because it needs another parameter choice says which). formulas are each source measure's formula as people
    read it and its datasource, by measure_id (source_formulas.source_formulas); without them a measure's formula is
    read from its scorecard, with the references the scorecards name.
    """
    outcomes = {_key(item.get("measure")): item for item in (parity or {}).get("outcomes") or []}
    formulas = formulas or {}
    # Without the datasources' names, the source measures' own names still make most references readable.
    sources = [card.get("source") for card in scorecards or []]
    card_names = {
        str(measure["source_id"]): str(measure["display_name"])
        for measure in sources
        if isinstance(measure, dict) and measure.get("source_id") and measure.get("display_name")
    }
    reasons = {_key(name): reason for name, reason in (reasons or {}).items()}
    found: dict[str, list[dict[str, Any]]] = {key: [] for key in BUCKETS}
    for card in scorecards or []:
        name = str(card.get("source_name") or card.get("target_name") or "")
        if not name:
            continue
        status = str(card.get("status") or "")
        target = card.get("target") or {}
        item: dict[str, Any] = {"name": name}
        if target.get("name") and _key(target["name"]) != _key(name):
            item["metric_view_name"] = target["name"]
        if target.get("expr"):
            item["expression"] = str(target["expr"])
        known = formulas.get(str(card.get("metric_id") or ""))
        formula = known["formula"] if known else formula_of(card.get("source") or {}, card_names)
        if formula:
            item["source_formula"] = formula
        if known and known.get("datasource"):
            item["source_datasource"] = known["datasource"]
        if card.get("target_name") is None and status in EXCLUDED_STATUSES:
            bucket = "left_out"
            if status == "EXCLUDED_BY_DECISION":
                item["detail"] = "A person removed it from the Metric View."
            elif status == "EXCLUDED_UNSUPPORTED":
                item["detail"] = _dependency_text(card, source)
            else:
                item["detail"] = reasons.get(_key(name)) or _failure_text(card)
        elif card.get("target_name") is None:
            bucket, item["detail"] = "missing", _failure_text(card)
        elif card.get("queryability") == "FAIL":
            bucket = "query_failed"
            item["detail"] = str((card.get("query_detail") or card.get("query") or {}).get("reason")
                                 or (card.get("query") or {}).get("error") or "The query failed.")
        elif status.startswith(("FAILED", "BLOCKED")) and status != "FAILED_VALUE":
            bucket, item["detail"] = "structure_failed", _failure_text(card)
        else:
            outcome = outcomes.get(_key(name)) or outcomes.get(_key(card.get("target_name")))
            number_status = str((outcome or {}).get("status") or "")
            # A match within rounding is a match: the report does not tell them apart.
            if number_status in {"PASS_EXACT", "PASS_WITH_TOLERANCE"}:
                bucket = "numbers_match"
            elif number_status == "FAILED_VALUE":
                bucket = "numbers_different"
                item["detail"] = str(outcome.get("reason") or "The numbers differ.")
                item["values"] = _values(outcome)
            elif number_status == "NOT_COMPARABLE":
                bucket, item["detail"] = "numbers_not_compared", not_compared_reason(outcome, source, parameters)
            else:
                bucket = "numbers_not_checked"
                item["detail"] = "The number check has not compared it." if parity else "No number check has run."
        found[bucket].append(item)
    labels = fill_source(BUCKETS, source)
    return [
        {"key": key, "label": labels[key], "count": len(items), "items": sorted(items, key=lambda item: item["name"].casefold())}
        for key, items in found.items()
        if items
    ]


def bucket_refs(roles: dict[str, list[str]], breakdown: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The buckets a count is made of, with their role, for the ones that hold measures."""
    present = {bucket["key"]: bucket for bucket in breakdown}
    return [
        {"bucket": key, "role": role, "label": present[key]["label"], "count": present[key]["count"]}
        for role in ("gap", "counted", "not_counted")
        for key in roles.get(role, [])
        if key in present
    ]


ROLE_TEXT = {"gap": "short by", "counted": "counted", "not_counted": "not counted"}


def _number(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.9g}"
    return "—" if value is None else str(value)


def render_measure_details(refs: list[dict[str, Any]] | None, breakdown: list[dict[str, Any]] | None) -> str:
    """HTML: one collapsible list per bucket a count is made of, each measure with its reason, expression, or
    numbers. Empty when there is nothing to show."""
    buckets = {bucket["key"]: bucket for bucket in breakdown or []}
    parts = []
    for ref in refs or []:
        bucket = buckets.get(ref["bucket"])
        if not bucket:
            continue
        rows = []
        for item in bucket["items"]:
            text = f"<strong>{escape(item['name'])}</strong>"
            if item.get("metric_view_name"):
                text += f" (as {escape(item['metric_view_name'])})"
            if item.get("detail"):
                text += f": {escape(item['detail'])}"
            if item.get("values"):
                text += "<br><small>" + "; ".join(
                    (f"{escape(str(value['grouped_by']))} {escape(str(value.get('group') or ''))}: " if value.get("grouped_by") else "Total: ")
                    + f"Metric View {escape(_number(value.get('metric_view')))}, source {escape(_number(value.get('reference')))}"
                    for value in item["values"]
                ) + "</small>"
            if item.get("expression") and ref["bucket"] != "numbers_match":
                text += sql_html(item["expression"])
            rows.append(f"<li>{text}</li>")
        parts.append(
            f"<details><summary>{escape(bucket['label'])} · {bucket['count']} "
            f"<small>({ROLE_TEXT.get(ref['role'], ref['role'])})</small></summary><ul>{''.join(rows)}</ul></details>"
        )
    return f"<div class='measure-details'>{''.join(parts)}</div>" if parts else ""
