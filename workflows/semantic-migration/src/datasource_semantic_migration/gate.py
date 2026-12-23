"""Release-gate style evidence for a candidate Metric View.

Reports each group as a sequence of stages (Translation, Contract, Design, Parity,
Performance, Certify) with one status per stage, so a reader can see what was
proven, what is missing, and the single next step. Stages this workflow does not
run yet are reported as NOT_RUN rather than implied by an overall "pass".
"""

from __future__ import annotations

import re
from typing import Any

from .action_items import entry_field_count, entry_names

PASS, WARN, FAIL, NOT_RUN = "PASS", "WARN", "FAIL", "NOT_RUN"

# Division by another expression is a ratio; division by a numeric constant only rescales the value.
_DIVISION = re.compile(r"(?<![/*])/(?![/*])(?!\s*[\d.]+\b(?!\s*\())")
_DISTINCT = re.compile(r"\b(COUNT\s*\(\s*DISTINCT|APPROX_COUNT_DISTINCT)\b", re.IGNORECASE)
_AVERAGE_LIKE = re.compile(r"\b(AVG|MEAN|MEDIAN|MODE|PERCENTILE\w*|STDDEV\w*|VARIANCE|VAR_POP|VAR_SAMP)\s*\(", re.IGNORECASE)
_EXTREME = re.compile(r"\b(MIN|MAX|MIN_BY|MAX_BY)\s*\(", re.IGNORECASE)
_LATEST = re.compile(r"\b(LAST|FIRST|ANY_VALUE)\s*\(", re.IGNORECASE)
_ADDITIVE = re.compile(r"\b(SUM|COUNT|COUNT_IF)\s*\(", re.IGNORECASE)
_TEXT_RESULT = re.compile(
    r"\bTHEN\s+'[^']*'|\bCONCAT\s*\(|\bAS\s+STRING\s*\)|\bFORMAT_(NUMBER|STRING)\s*\(", re.IGNORECASE
)


def infer_additivity(expression: str) -> dict[str, str]:
    """Classify how a measure can be totalled across dimensions. Inferred from SQL; owners confirm."""
    expr = expression or ""
    # Drop string literals and quoted identifiers such as `Current Period T/F` before looking for division.
    without_strings = re.sub(r"`[^`]*`|'[^']*'|\"[^\"]*\"", "x", expr)
    if _TEXT_RESULT.search(expr):
        return {"additivity": "label", "basis": "Returns text for display, so it is not totalled."}
    if _DIVISION.search(without_strings) or re.search(r"\btry_divide\s*\(", expr, re.IGNORECASE):
        return {"additivity": "non_additive", "basis": "Ratio of aggregates: recompute it, never sum it across rows."}
    if _DISTINCT.search(expr):
        return {"additivity": "non_additive", "basis": "Distinct count: subtotals do not add up to the total."}
    if _AVERAGE_LIKE.search(expr):
        return {"additivity": "non_additive", "basis": "Average or distribution statistic: recompute it, never sum it."}
    if _LATEST.search(expr):
        return {"additivity": "semi_additive", "basis": "Point-in-time value: do not sum it over time."}
    if _EXTREME.search(expr):
        return {"additivity": "semi_additive", "basis": "Minimum or maximum: re-aggregate with MIN/MAX, not SUM."}
    if _ADDITIVE.search(expr):
        return {"additivity": "additive", "basis": "Sum or count: safe to total across any dimension."}
    if "MEASURE(" in expr.upper():
        return {"additivity": "derived", "basis": "Built from other measures; follows their additivity."}
    return {"additivity": "unknown", "basis": "No aggregate recognized; confirm how it should be totalled."}


def _short(text: str, limit: int = 40) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _stage(key: str, label: str, status: str, summary: str, next_step: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"key": key, "label": label, "status": status, "summary": summary, "next_step": next_step, **extra}


# What each stage asks, for the (i) next to its name.
STAGE_HELP = {
    "translation": "Did each {source} measure make it into the Metric View?",
    "contract": "Is each table's grain known, and how should each measure total?",
    "design": (
        "Are the measures in the Metric View built right: the right total, the right columns, a query that runs, "
        "no unsafe joins?"
    ),
    "parity": "Do the numbers match {source} on the extract's data?",
    "performance": "Is the Metric View fast enough for the dashboard?",
    "certify": "Has a named person approved it for production?",
}

# The repair gates in plain words, for the Design stage.
GATE_TEXT = {
    "overall_metric_translation_coverage": "measures in the Metric View",
    "governed_disposition_coverage": "measures with a decision or a reason",
    "retained_metric_evidence_coverage": "structure checks",
    "measure_queryability": "queries that run",
    "unsafe_relationship_count": "unsafe joins",
    "blocking_finding_count": "items that need a fix",
    "number_parity": "matching numbers",
}


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _translation_stage(
    *,
    has_candidate: bool,
    coverage: dict[str, Any],
    untranslated: list[dict[str, Any]],
    source: str,
    measure_names: set[str] | None = None,
) -> dict[str, Any]:
    """measure_names are the source measures' names (casefolded): the stage counts measures, and says how many other
    items (dimensions, parameters, filters) also wait for a decision."""
    if not has_candidate:
        return _stage(
            "translation", "Translation", FAIL, "No Metric View was created.",
            "Open the full report to see why, fix the mapping or inputs, and propose again.",
        )
    translated = coverage.get("translated_metric_count")
    total = coverage.get("source_business_metric_count")
    ratio = f"{translated} of {total} {source} measures are in the Metric View" if total else "Not recorded"
    if untranslated:
        all_names = [name for item in untranslated for name in (entry_names(item) or ["unnamed"])]

        def named(names: list[str]) -> str:
            return ", ".join(_short(name) for name in names[:3]) + (", …" if len(names) > 3 else "")

        if measure_names:
            measures = [name for name in all_names if " ".join(name.split()).casefold() in measure_names]
            others = len(all_names) - len(measures)
            if measures:
                summary = f"{ratio}; {len(measures)} left out {'needs' if len(measures) == 1 else 'need'} a decision ({named(measures)})"
                summary += f"; so {'does' if others == 1 else 'do'} {others} other {'item' if others == 1 else 'items'}." if others else "."
            else:
                summary = f"{ratio}; {_plural(others, 'other item')} left out {'needs' if others == 1 else 'need'} a decision ({named(all_names)})."
        else:
            count = entry_field_count(untranslated)
            summary = f"{ratio}; {count} left out {'needs' if count == 1 else 'need'} a decision ({named(all_names)})."
        return _stage("translation", "Translation", WARN, summary, "Decide on each item left out.")
    left_out = (total or 0) - (translated or 0)
    return _stage(
        "translation", "Translation", PASS,
        f"{ratio}" + (f"; {left_out} left out on purpose." if left_out > 0 else "."),
    )


def _contract_stage(*, metric_view: dict[str, Any] | None, group_mapping: dict[str, Any] | None) -> dict[str, Any]:
    # One entry per table: several datasources can map the same table, each with its own mapping entry.
    tables: list[dict[str, Any]] = []
    for entry in (group_mapping or {}).get("table_mappings", []):
        target = entry.get("target", {})
        grain = target.get("grain") or entry.get("source", {}).get("grain")
        same = next((item for item in tables if item["table"] == target.get("table")), None)
        if same is None:
            tables.append({"table": target.get("table"), "grain": grain})
        elif grain and not same["grain"]:
            same["grain"] = grain
    measures = [
        {"name": item.get("name"), "expression": str(item.get("expr", "")), **infer_additivity(str(item.get("expr", "")))}
        for item in (metric_view or {}).get("measures", [])
        if item.get("name")
    ]
    # Grain is information (worked out in the build when the mapping does not state it), never something to fix.
    missing_grain = [item["table"] for item in tables if not item["grain"]]
    unknown = [item["name"] for item in measures if item["additivity"] == "unknown"]
    summary = f"Grain known for {len(tables) - len(missing_grain)} of {_plural(len(tables), 'table')}."
    if not tables or unknown:
        problems = []
        if not tables:
            problems.append("map the group's tables")
        if unknown:
            problems.append(f"confirm how to total {', '.join(str(name) for name in unknown[:5])}")
        status, next_step = WARN, "; ".join(problems).capitalize() + "."
    else:
        status, next_step = PASS, None
    return _stage(
        "contract", "Contract", status, summary, next_step, tables=tables, measures=measures,
    )


def _in_metric_view(card: dict[str, Any]) -> bool:
    return card.get("target_name") is not None and not str(card.get("status") or "").startswith("EXCLUDED_")


def _design_summary(
    scorecards: list[dict[str, Any]], blocking: list[dict[str, Any]], relationship_blockers: list[dict[str, Any]]
) -> str:
    """How many measures in the Metric View pass the checks, and which need a fix. A measure whose numbers differ
    passed the structure checks: its numbers are Parity's."""
    in_view = [card for card in scorecards if _in_metric_view(card)]
    to_fix = [str(card.get("source_name") or card.get("target_name")) for card in blocking if _in_metric_view(card)]
    missing = [str(card.get("source_name") or "unnamed") for card in blocking if not _in_metric_view(card)]

    def named(names: list[str]) -> str:
        return ", ".join(_short(name) for name in names[:3]) + (", …" if len(names) > 3 else "")

    if to_fix:
        summary = f"{len(to_fix)} of {len(in_view)} measures in the Metric View need a fix ({named(to_fix)})."
    else:
        summary = f"All {len(in_view)} measures in the Metric View pass the checks."
    if missing:
        summary += f" {len(missing)} missing from it ({named(missing)})."
    if relationship_blockers:
        summary += f" {len(relationship_blockers)} unsafe join(s)."
    return summary


def _design_stage(*, scorecard_evaluation: dict[str, Any] | None, repair: dict[str, Any], review_actions: list[dict[str, Any]]) -> dict[str, Any]:
    blocking_actions = [action for action in review_actions if action.get("priority") == "BLOCKING"]
    if blocking_actions:
        names = [str(name) for action in blocking_actions for name in action.get("blocking_names") or []]
        if names:
            listed = ", ".join(_short(name) for name in names[:3]) + (", …" if len(names) > 3 else "")
            summary = f"Blocked by {_plural(len(names), 'item')}: {listed}."
        else:
            summary = f"Blocked: {'; '.join(str(action.get('title')) for action in blocking_actions)}."
        return _stage("design", "Design", FAIL, summary, "Fix the blocking items below.")
    if not scorecard_evaluation:
        return _stage(
            "design", "Design", NOT_RUN, "The measure checks have not run yet.",
            "Wait for evaluation and repair to finish.",
        )
    scorecards = scorecard_evaluation.get("scorecards", [])
    blocking = scorecard_evaluation.get("blocking_findings", [])
    relationship_blockers = scorecard_evaluation.get("relationship_blockers", [])
    query_failed = [item for item in scorecards if item.get("status") == "FAILED_VALUE"]
    # Design is about the measures in the Metric View; what was left out or is missing is Translation's.
    summary = _design_summary(scorecards, blocking, relationship_blockers)
    if blocking or relationship_blockers:
        names = ", ".join(str(item.get("source_name", "unnamed")) for item in blocking[:5])
        repair_status = repair.get("status")
        repair_note = (
            " People's decisions were applied." if repair_status == "DECISIONS_APPLIED"
            else " Automatic repair could not fix them." if repair_status and repair_status != "READY" else ""
        )
        return _stage(
            "design", "Design", FAIL, summary + repair_note,
            f"Fix {names or 'the unsafe joins'} (see the repair report), then run Repair and recheck.",
            query_failures=len(query_failed),
        )
    unmet = [GATE_TEXT.get(name, name.replace("_", " ")) for name, met in (scorecard_evaluation.get("gates") or {}).items() if not met]
    if unmet:
        # Repair's own acceptance gates decide readiness; the gate must not report a pass they do not.
        return _stage(
            "design", "Design", WARN, summary + f" Below target: {', '.join(unmet)}.",
            "See the repair report's gates.",
            query_failures=0,
        )
    if review_actions:
        titles = "; ".join(str(action.get("title")) for action in review_actions)
        # Group labels say what to do (Review the Metric View).
        return _stage("design", "Design", WARN, summary, f"{titles}.", query_failures=0)
    return _stage("design", "Design", PASS, summary, query_failures=0)


def missing_extracts(source_summary: dict[str, Any] | None) -> dict[str, list[str]]:
    """The group's datasources without an extract to compare with, from its source summary: `live` ones have none
    (a live connection), `not_uploaded` ones have one in Tableau that this upload does not include."""
    gaps: dict[str, list[str]] = {"live": [], "not_uploaded": []}
    for datasource in (source_summary or {}).get("datasources") or []:
        origin = datasource.get("extract_origin") or {}
        name = str(datasource.get("datasource_name") or datasource.get("datasource_id") or "")
        if origin.get("kind") == "LIVE":
            gaps["live"].append(name)
        elif origin.get("kind") and not origin.get("extract_in_upload"):
            gaps["not_uploaded"].append(name)
    return gaps


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _no_numbers_stage(source: str, gaps: dict[str, list[str]] | None) -> dict[str, Any]:
    """Parity when no number check ran: what to upload, or why there is nothing to compare with."""
    live, not_uploaded = (gaps or {}).get("live") or [], (gaps or {}).get("not_uploaded") or []
    if not_uploaded:
        also = f" {_listed(live)} {'uses' if len(live) == 1 else 'use'} a live connection, so has no extract." if live else ""
        return _stage(
            "parity", "Parity", NOT_RUN,
            f"Numbers have not been compared with {source}: this upload does not include the extract of "
            f"{_listed(not_uploaded)}.{also}",
            "Upload the TDSX or TWBX with its extract.",
        )
    if live:
        return _stage(
            "parity", "Parity", NOT_RUN,
            f"Numbers can't be compared with {source}: {_listed(live)} {'uses' if len(live) == 1 else 'use'} a live "
            "connection, so there is no extract to compare with.",
            "Sign off to accept the numbers unchecked.",
            live_connection=True,
        )
    return _stage(
        "parity", "Parity", NOT_RUN,
        f"Numbers have not been compared with {source}.",
        "Run the number check; it needs the TDSX or TWBX with its extract.",
    )


def _parity_stage(
    parity: dict[str, Any] | None, source: str, gaps: dict[str, list[str]] | None = None
) -> dict[str, Any]:
    """The Parity stage from a number check against the extract, or not run without one."""
    if not parity:
        return _no_numbers_stage(source, gaps)
    summary = parity.get("summary") or {}
    compared, total = summary.get("compared_count", 0), summary.get("measure_count", 0)
    outcomes = parity.get("outcomes") or []
    failed = [item["measure"] for item in outcomes if item["status"] == "FAILED_VALUE"]
    skipped = summary.get("NOT_COMPARABLE", 0)
    status = summary.get("status")
    if status == "NOT_COMPARABLE":
        return _stage(
            "parity", "Parity", NOT_RUN,
            f"No numbers could be compared with {source}: {summary.get('reason') or 'no measure could be compared'}.",
            "Upload the TDSX or TWBX with its extract, or map the missing columns.",
            compared=0, measures=total,
        )
    if failed:
        names = ", ".join(_short(name) for name in failed[:3]) + (", …" if len(failed) > 3 else "")
        return _stage(
            "parity", "Parity", FAIL,
            f"{len(failed)} of {compared} measures differ from {source} ({names}).",
            "Fix each one, then run Repair and recheck.",
            compared=compared, measures=total,
        )
    if skipped:
        # Every compared measure matches, but some could not be compared: the stage stays Review (unchecked is not
        # proven), though no person's answer is asked; sign-off accepts them unchecked.
        return _stage(
            "parity", "Parity", WARN,
            f"{compared} measures match {source}; {skipped} could not be compared.",
            "See why in the Measures tab; signing off accepts them unchecked.",
            compared=compared, measures=total,
        )
    return _stage(
        "parity", "Parity", PASS, f"All {compared} measures match {source}.",
        compared=compared, measures=total,
    )


def build_gate(
    *,
    has_candidate: bool,
    repair: dict[str, Any],
    scorecard_evaluation: dict[str, Any] | None,
    metric_view: dict[str, Any] | None,
    group_mapping: dict[str, Any] | None,
    untranslated: list[dict[str, Any]],
    review_actions: list[dict[str, Any]],
    source: str = "Tableau",
    parity: dict[str, Any] | None = None,
    extract_gaps: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """source is the display name of the BI tool; parity is the number check result, when it ran; extract_gaps
    (missing_extracts) says why no numbers could be compared, when none were."""
    coverage = repair.get("coverage_after") or {}
    stages = [
        _translation_stage(
            has_candidate=has_candidate, coverage=coverage, untranslated=untranslated, source=source,
            measure_names={
                " ".join(str(card["source_name"]).split()).casefold()
                for card in (scorecard_evaluation or {}).get("scorecards") or []
                if card.get("source_name")
            } or None,
        ),
        _contract_stage(metric_view=metric_view, group_mapping=group_mapping),
        _design_stage(scorecard_evaluation=scorecard_evaluation, repair=repair, review_actions=review_actions),
        _parity_stage(parity, source, extract_gaps),
        _stage(
            "performance", "Performance", NOT_RUN, "Not measured yet.",
            "Time the Metric View with the dashboard's real queries.",
        ),
        _stage(
            "certify", "Certify", NOT_RUN, "Not approved for production yet.",
            "Approve it once the numbers match.",
        ),
    ]
    for stage in stages:
        stage["help"] = STAGE_HELP[stage["key"]].format(source=source)
    first_fail = next((stage for stage in stages if stage["status"] == FAIL), None)
    first_warn = next((stage for stage in stages if stage["status"] == WARN), None)
    design = next(stage for stage in stages if stage["key"] == "design")
    if first_fail:
        status, headline, next_stage = "BLOCKED", f"Blocked at {first_fail['label']}.", first_fail
    elif design["status"] == NOT_RUN:
        status, headline, next_stage = "CHECKS_PENDING", "The measure checks are still running.", design
    elif first_warn:
        status, headline, next_stage = "NEEDS_REVIEW", f"Needs review at {first_warn['label']}.", first_warn
    else:
        parity_stage = next(stage for stage in stages if stage["key"] == "parity")
        if parity_stage["status"] == PASS:
            status = "READY_FOR_SIGN_OFF"
            headline = f"Checks pass and numbers match {source}. Next: measure performance and approve."
            next_stage = next(stage for stage in stages if stage["key"] == "performance")
        else:
            status = "READY_FOR_PARITY"
            headline = (
                f"Checks pass. Numbers can't be compared with {source} (live connection). Next: sign-off."
                if parity_stage.get("live_connection")
                else f"Checks pass. Next: compare numbers with {source}."
            )
            next_stage = parity_stage
    return {
        "schema_version": "1.0",
        "status": status,
        "headline": headline,
        "next_step": next_stage["next_step"],
        "stages": stages,
    }
