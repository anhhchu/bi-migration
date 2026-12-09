"""Each source measure's formula as people read it in the BI tool.

Tableau writes a calculation's references with internal names ([Calculation_1602437060509417484],
[Parameters].[Parameter 3]); the datasource's metric IR knows the name people see for each. A plain field measure has
no formula: it is the field with its default aggregation (SUM([Sales])).
"""

from __future__ import annotations

import re
from typing import Any

# A bracketed reference, with the parameters' [Parameters].[Name] form first.
_REFERENCE = re.compile(r"\[Parameters\]\.\[[^\[\]]+\]|\[[^\[\]]+\]")


def reference_names(metric_ir: dict[str, Any]) -> dict[str, str]:
    """Internal reference → the name people see, for the datasource's measures, dimensions, and parameters."""
    names: dict[str, str] = {}
    for kind in ("measures", "dimensions"):
        for item in metric_ir.get(kind) or []:
            if isinstance(item, dict) and item.get("source_id") and item.get("display_name"):
                names[str(item["source_id"])] = str(item["display_name"])
    for parameter in metric_ir.get("parameters") or []:
        if isinstance(parameter, dict) and parameter.get("parameter_id") and parameter.get("name"):
            names[f"[Parameters].{parameter['parameter_id']}"] = str(parameter["name"])
    return names


def readable(formula: str, names: dict[str, str]) -> str:
    """The formula with each internal reference replaced by its name; unknown references stay as written."""
    text = str(formula or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return _REFERENCE.sub(lambda match: f"[{names[match.group(0)]}]" if match.group(0) in names else match.group(0), text)


def formula_of(measure: dict[str, Any], names: dict[str, str]) -> str | None:
    """A source measure's formula as people read it, or None when it has none the report can show."""
    expression = measure.get("expression") or {}
    if expression.get("kind") == "field_aggregate" and expression.get("field_id"):
        field = str(expression["field_id"])
        aggregation = str(measure.get("aggregation") or "").upper()
        shown = f"[{names[field]}]" if field in names else field
        return f"{aggregation}({shown})" if aggregation and aggregation not in {"NONE", "FORMULA"} else shown
    if expression.get("formula"):
        return readable(str(expression["formula"]), names)
    return None


def source_formulas(metric_irs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each source measure's formula and datasource, by measure_id (a scorecard's metric_id)."""
    found: dict[str, dict[str, Any]] = {}
    for metric_ir in metric_irs or []:
        names = reference_names(metric_ir)
        for measure in metric_ir.get("measures") or []:
            if not isinstance(measure, dict) or not measure.get("measure_id"):
                continue
            formula = formula_of(measure, names)
            if formula:
                found[str(measure["measure_id"])] = {
                    "formula": formula,
                    "kind": "field" if (measure.get("expression") or {}).get("kind") == "field_aggregate" else "calculation",
                    "datasource": metric_ir.get("datasource_name"),
                }
    return found
