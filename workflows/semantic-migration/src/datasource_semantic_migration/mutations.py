"""Planted errors for testing the number check: break measures on purpose and see whether it notices.

Every change here gives a measure a different meaning (another aggregate, constant, filter, or column).
A measure whose values do not change is not counted; one whose values change must be reported as
different, or the check missed a real error. Pure functions; notebooks/planted_errors.py runs them.
"""

from __future__ import annotations

import copy
import re
from typing import Any

KINDS = ("aggregate", "constant", "filter", "column")
AGGREGATE_SWAPS = (
    (r"\bCOUNT\s*\(\s*DISTINCT\s+", "COUNT("),
    (r"\bSUM\s*\(", "AVG("),
    (r"\bAVG\s*\(", "SUM("),
    (r"\bMAX\s*\(", "MIN("),
    (r"\bMIN\s*\(", "MAX("),
    (r"\bCOUNT\s*\((?!\s*(?:\*|1\s*\)|DISTINCT))", "COUNT(DISTINCT "),
)


def _outside_quotes(expression: str) -> list[tuple[int, int]]:
    """Spans of the expression outside quoted text and backtick names."""
    spans, start, index, quote = [], 0, 0, None
    while index < len(expression):
        character = expression[index]
        if quote:
            if character == quote:
                quote = None
                start = index + 1
        elif character in "'`\"":
            spans.append((start, index))
            quote = character
        index += 1
    if not quote:
        spans.append((start, len(expression)))
    return spans


def _first_match(expression: str, pattern: str) -> re.Match | None:
    for start, end in _outside_quotes(expression):
        match = re.compile(pattern, re.IGNORECASE).search(expression, start, end)
        if match:
            return match
    return None


def _closing(expression: str, opening: int) -> int | None:
    depth = 0
    for index in range(opening, len(expression)):
        if expression[index] == "(":
            depth += 1
        elif expression[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    return None


def mutate_expression(expression: str, kind: str, numeric_columns: list[str]) -> str | None:
    """The expression with one planted error of this kind, or None when it has nothing to break."""
    if kind == "aggregate":
        for pattern, replacement in AGGREGATE_SWAPS:
            match = _first_match(expression, pattern)
            if match:
                return expression[: match.start()] + replacement + expression[match.end():]
        return None
    if kind == "constant":
        match = _first_match(expression, r"(?<![\w.`$])(\d+(?:\.\d+)?)(?![\w.])")
        if not match:
            return None
        text = match.group(1)
        changed = str(int(text) + 1) if "." not in text else f"{float(text) * 1.1:.6g}"
        return expression[: match.start()] + changed + expression[match.end():]
    if kind == "filter":
        match = _first_match(expression, r"\s*\bFILTER\s*\(\s*WHERE\b")
        if not match:
            return None
        closing = _closing(expression, expression.index("(", match.start()))
        return None if closing is None else expression[: match.start()] + expression[closing + 1:]
    if kind == "column":
        names = {name.casefold(): name for name in numeric_columns}
        for start, end in _outside_quotes(expression):
            for match in re.finditer(r"(?<![\w.`])(?:source\.)?([A-Za-z_]\w*)(?![\w(`])", expression[start:end]):
                column = match.group(1)
                if column.casefold() in names and len(numeric_columns) > 1:
                    others = [name for name in numeric_columns if name.casefold() != column.casefold()]
                    position = start + match.start(1)
                    return expression[:position] + others[0] + expression[position + len(column):]
        return None
    raise ValueError(f"unknown kind {kind}")


def mutate_view(metric_view: dict[str, Any], kind: str, numeric_columns: list[str]) -> tuple[dict[str, Any], dict[str, str]]:
    """A copy of the Metric View with every breakable measure broken one way; returns it and the new expressions."""
    view = copy.deepcopy(metric_view)
    changed = {}
    for measure in view.get("measures", []):
        mutated = mutate_expression(str(measure.get("expr", "")), kind, numeric_columns)
        if mutated and mutated != measure.get("expr"):
            changed[str(measure["name"])] = mutated
            measure["expr"] = mutated
    return view, changed


def _candidate_values(outcome: dict[str, Any]) -> dict[tuple[Any, str], Any]:
    return {
        (check.get("grouped_by"), str(pair.get("group"))): pair.get("candidate")
        for check in outcome.get("checks", [])
        for pair in check.get("values", [])
    }


def _values_differ(before: dict[tuple[Any, str], Any], after: dict[tuple[Any, str], Any]) -> bool:
    """Whether a measure's values changed; a missing group and an empty value count as 0, as the check does."""
    for key in set(before) | set(after):
        left, right = before.get(key), after.get(key)
        if isinstance(left, (int, float)) or isinstance(right, (int, float)) or left is None or right is None:
            try:
                if abs(float(left or 0) - float(right or 0)) > 1e-9 * max(1.0, abs(float(left or 0))):
                    return True
            except (TypeError, ValueError):
                if left != right:
                    return True
        elif left != right:
            return True
    return False


def score(baseline: dict[str, Any], mutated: dict[str, Any], changed: dict[str, str]) -> list[dict[str, Any]]:
    """Per measure that matched the source before: CAUGHT, MISSED, NO_EFFECT, or NOT_COMPARED after the change.

    A measure counts when its own expression changed or its values changed (a measure built on a broken one).
    """
    before = {item["measure"]: item for item in baseline.get("outcomes", [])}
    results = []
    for outcome in mutated.get("outcomes", []):
        name = outcome["measure"]
        original = before.get(name)
        if not original or original.get("status") not in {"PASS_EXACT", "PASS_WITH_TOLERANCE"}:
            continue
        values_changed = _values_differ(_candidate_values(original), _candidate_values(outcome)) if outcome.get("checks") else None
        if name not in changed and not values_changed:
            continue
        if outcome["status"] == "FAILED_VALUE":
            verdict = "CAUGHT"
        elif outcome["status"] == "NOT_COMPARABLE":
            verdict = "NOT_COMPARED"
        elif values_changed:
            verdict = "MISSED"
        else:
            verdict = "NO_EFFECT"
        results.append(
            {"measure": name, "verdict": verdict, "status": outcome["status"], "expression": changed.get(name),
             "reason": outcome.get("reason")}
        )
    return results
