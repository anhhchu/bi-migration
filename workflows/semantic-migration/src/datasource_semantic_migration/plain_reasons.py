"""Why a measure was not compared, in plain words, for the reports.

The number check records its reasons as it runs; older results keep older wording. The reports show them through
this function, so every run reads the same short way.
"""

from __future__ import annotations

import re
from typing import Any

# A measure that only has a value for one parameter choice: CASE WHEN measure_select = 'Orders' THEN ... END.
_PARAMETER_BRANCH = re.compile(r"^\s*CASE\s+WHEN\s+`?(\w+)`?\s*=\s*'([^']*)'\s+THEN\b", re.IGNORECASE)

_EMPTY = "Empty in both {source} and the Metric View, so there was nothing to compare."

_REWRITES = [
    (re.compile(r"^Column\(s\) (.+?) not found in the extract; add a column mapping\.?$"), r"The extract has no column \1."),
    (re.compile(r"^Uses fields of several related .+? tables \((.+?)\); the check compares measures of one table\.?$"),
     r"It reads several tables (\1); the check compares one table at a time."),
    (re.compile(r"^No reference value: field '(.+?)' is not in the extract\.?$"), r"The extract has no field '\1'."),
    (re.compile(r"^No reference value: function (\w+) is not supported yet\.?$"), r"The check can't run \1 yet."),
    (re.compile(r"^No reference value: parameter .+? default '(.*?)' is not supported\.?$"),
     r"The check can't use a parameter's default ('\1')."),
    (re.compile(r"^No reference value: uses a field from another datasource.*$"), "It uses a field from another datasource."),
    (re.compile(r"^No reference value: (.+)$"), r"\1"),
]


def not_compared_reason(outcome: dict[str, Any], source: str, parameters: list[dict[str, Any]] | None = None) -> str:
    """The reason a measure was not compared, short; for a measure empty on both sides because it only has a value
    for one parameter choice, which choice and the default the check used."""
    reason = " ".join(str(outcome.get("reason") or "No reason recorded.").split())
    empty = outcome.get("reason_code") == "EMPTY_EVERYWHERE" or (
        outcome.get("reason_code") is None and "empty for every group" in reason  # Results written before codes.
    )
    if empty:
        reason = _EMPTY.format(source=source)
    for pattern, replacement in [] if empty else _REWRITES:
        if pattern.match(reason):
            reason = pattern.sub(replacement, reason)
            break
    if empty:
        branch = _PARAMETER_BRANCH.match(str(outcome.get("candidate_expression") or ""))
        defaults = {str(item.get("name")): item.get("default") for item in parameters or [] if item.get("name")}
        if branch and branch.group(1) in defaults:
            default = str(defaults[branch.group(1)]).strip("'")
            if default != branch.group(2):
                reason += (
                    f" It only has a value when the parameter {branch.group(1)} is '{branch.group(2)}'; "
                    f"the check used its default, '{default}'."
                )
    return reason
