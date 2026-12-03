"""What each Tableau report sheet shows, read from the workbooks of one semantic group, and, for a datasource
published on its own (no sheets), the KPIs it defines.

The digest lists every worksheet that shows numbers from the group's datasources: its title, the fields it shows and
how (aggregation, date part, table calculation), its filters, sorts, top-N, and parameters, and the dashboards it is
on. Genie Code reads it to write the business questions each sheet answers. Plain code reads the workbook XML, so the
same workbooks always give the same digest and every sheet is listed.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any
from xml.etree import ElementTree

from .discovery import DiscoveryLimits
from .workbooks import local_name, parse_workbook_xml, workbook_datasources

DIGEST_VERSION = "1.0"
# [datasource].[field] on shelves, in filters, and in titles; Tableau doubles a ] inside a name.
FIELD_REFERENCE = re.compile(r"\[((?:[^\]]|\]\])+)\]\.\[((?:[^\]]|\]\])+)\]")
# A bracketed field inside a formula, such as SUM([Sales]) in a top-N filter.
FORMULA_FIELD = re.compile(r"\[((?:[^\]]|\]\])+)\]")
TITLE_FIELD = re.compile(r"<(\[(?:[^\]]|\]\])+\]\.\[(?:[^\]]|\]\])+\])>")
# document_path of a datasource defined in a workbook: <workbook>.twb#<datasource name>.
WORKBOOK_DOCUMENT = re.compile(r"^(.*?\.twb)#(.+)$", re.IGNORECASE | re.DOTALL)
PARAMETERS_DATASOURCE = "Parameters"
# How a sheet aggregates a measure; User means the calculation aggregates itself (SUM([Profit])/SUM([Sales])).
AGGREGATIONS = {
    "Sum": "SUM", "Avg": "AVG", "Count": "COUNT", "CountD": "COUNTD", "Min": "MIN", "Max": "MAX",
    "Median": "MEDIAN", "Stdev": "STDEV", "Stdevp": "STDEVP", "Var": "VAR", "Varp": "VARP", "User": None,
}
# YEAR, MONTH, ... are date parts (MONTH puts every January together); TRUNC_* are dates cut to that level.
DATE_PARTS = {
    "Year": "YEAR", "Quarter": "QUARTER", "Month": "MONTH", "Week": "WEEK", "Weekday": "WEEKDAY", "Day": "DAY",
    "Hour": "HOUR", "Minute": "MINUTE", "Second": "SECOND",
    "Year-Trunc": "TRUNC_YEAR", "Quarter-Trunc": "TRUNC_QUARTER", "Month-Trunc": "TRUNC_MONTH", "MY": "TRUNC_MONTH",
    "Week-Trunc": "TRUNC_WEEK", "Day-Trunc": "TRUNC_DAY", "MDY": "TRUNC_DAY", "Hour-Trunc": "TRUNC_HOUR",
    "Minute-Trunc": "TRUNC_MINUTE", "Second-Trunc": "TRUNC_SECOND",
}
# The prefix of a field's name on a shelf ([sum:Sales:qk]), for a field the sheet does not describe.
DERIVATION_PREFIXES = {
    "none": "None", "sum": "Sum", "avg": "Avg", "cnt": "Count", "ctd": "CountD", "min": "Min", "max": "Max",
    "med": "Median", "usr": "User", "attr": "Attribute", "yr": "Year", "qr": "Quarter", "mn": "Month",
    "wk": "Week", "wd": "Weekday", "dy": "Day", "hr": "Hour", "mi": "Minute", "sc": "Second",
    "tyr": "Year-Trunc", "tqr": "Quarter-Trunc", "tmn": "Month-Trunc", "twk": "Week-Trunc", "tdy": "Day-Trunc",
    "thr": "Hour-Trunc", "tmi": "Minute-Trunc", "my": "MY", "mdy": "MDY",
}
TABLE_CALCULATIONS = {
    "PctTotal": "percent of total", "CumTotal": "running total", "Rank": "rank", "Diff": "difference",
    "PctDiff": "percent difference", "Percentile": "percentile", "MovingCalc": "moving calculation",
    "WindowTotal": "window total",
}
ROLE_TYPES = {"nk", "ok", "qk"}
# Where a field sits on the sheet, in the order the digest lists them.
SHELVES = ("rows", "columns", "measure values", "text", "label", "color", "size", "shape", "detail", "tooltip",
           "angle", "path", "map")
ENCODING_SHELVES = {"text": "text", "label": "label", "color": "color", "size": "size", "shape": "shape",
                    "lod": "detail", "tooltip": "tooltip", "wedge-size": "angle", "path": "path", "geometry": "map"}
# Dashboard zones that are not sheets.
NON_SHEET_ZONES = {"filter", "paramctrl", "color", "legend", "text", "title", "bitmap", "web", "empty",
                   "dashboard-object", "layout-basic", "layout-flow", "flipboard", "flipboard-nav", "extension"}
# A long list of filter values is cut; the digest says how many there were.
MAXIMUM_FILTER_VALUES = 50
MAXIMUM_TEXT = 300


def _unbracket(name: str | None) -> str:
    text = (name or "").strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return text.replace("]]", "]")


def _clean_text(text: str) -> str:
    # Tableau marks a line break in formatted text with Æ followed by a newline.
    return re.sub(r"\s+", " ", text.replace("Æ", " ")).strip()


def _formatted_text(element: ElementTree.Element | None) -> str:
    if element is None:
        return ""
    return "".join(run.text or "" for run in element.iter() if local_name(run.tag) == "run")


def _value(text: str | None) -> Any:
    """A filter member as written in the workbook: "East", %null%, #2023-01-01#, 2023, or true."""
    if text is None:
        return None
    value = text.strip()
    if value == "%null%":
        return None
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    if len(value) >= 2 and value[0] == value[-1] == "#":
        return value[1:-1]
    if value in {"true", "false"}:
        return value == "true"
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def workbook_groups(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """The group's workbooks: each source file with the workbook inside it and the group's datasources it defines.

    A datasource published on its own (.tds, .tdsx) has no sheets, so it is not listed."""
    workbooks: dict[tuple[str, str], dict[str, Any]] = {}
    for datasource in manifest.get("datasources") or []:
        match = WORKBOOK_DOCUMENT.match(str(datasource.get("document_path") or ""))
        source_path = str(datasource.get("source_path") or "")
        if not match or not source_path:
            continue
        member, name = match.group(1), match.group(2)
        entry = workbooks.setdefault(
            (source_path, member), {"source_path": source_path, "workbook_member": member, "datasource_names": []}
        )
        if name not in entry["datasource_names"]:
            entry["datasource_names"].append(name)
    return sorted(workbooks.values(), key=lambda item: (item["source_path"].casefold(), item["workbook_member"].casefold()))


def read_workbook(source_path: str | Path, workbook_member: str, limits: DiscoveryLimits | None = None) -> bytes:
    """The workbook XML: the .twb itself, or the .twb inside a .twbx package (read without unpacking anything else)."""
    limits = limits or DiscoveryLimits()
    path = Path(source_path)
    if path.suffix.casefold() == ".twb":
        if path.stat().st_size > limits.maximum_workbook_bytes:
            raise ValueError(f"Workbook {path.name} exceeds {limits.maximum_workbook_bytes} bytes")
        return path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        wanted = PurePosixPath(workbook_member.replace("\\", "/")).as_posix().casefold()
        members = [info for info in archive.infolist() if info.filename.casefold().endswith(".twb")]
        chosen = next((info for info in members if info.filename.replace("\\", "/").casefold() == wanted), None)
        if chosen is None and len(members) == 1:
            chosen = members[0]
        if chosen is None:
            raise ValueError(f"{path.name} has no workbook {workbook_member}")
        if chosen.file_size > limits.maximum_workbook_bytes:
            raise ValueError(f"Workbook {chosen.filename} exceeds {limits.maximum_workbook_bytes} bytes")
        with archive.open(chosen) as handle:
            document = handle.read(limits.maximum_workbook_bytes + 1)
        if len(document) > limits.maximum_workbook_bytes:
            raise ValueError(f"Workbook {chosen.filename} exceeds {limits.maximum_workbook_bytes} bytes")
        return document


class _Workbook:
    """The workbook's datasources by internal name (federated.0abc): display name, whether the group has it, and
    the caption of each of its columns."""

    def __init__(self, root: ElementTree.Element, group_datasources: list[str]):
        self.datasources: dict[str, dict[str, Any]] = {}
        embedded, _published = workbook_datasources(root)
        wanted = set(group_datasources)
        for name, element in embedded:
            internal = element.attrib.get("name") or name
            self.datasources[internal] = {"name": name, "in_group": name in wanted, "captions": _captions(element)}
        container = next((child for child in root if local_name(child.tag) == "datasources"), None)
        for element in container if container is not None else []:
            if local_name(element.tag) == "datasource" and element.attrib.get("name") == PARAMETERS_DATASOURCE:
                self.datasources[PARAMETERS_DATASOURCE] = {
                    "name": PARAMETERS_DATASOURCE, "in_group": False, "captions": _captions(element),
                    "values": {
                        column.attrib.get("name"): _value(column.attrib.get("value"))
                        for column in element if local_name(column.tag) == "column"
                    },
                }

    def group_internal_names(self) -> set[str]:
        return {internal for internal, item in self.datasources.items() if item["in_group"]}


def _caption(column: ElementTree.Element) -> str:
    # Captions sometimes end in a space (Profit Cy ); the name people read does not.
    return (column.attrib.get("caption") or "").strip() or _unbracket(column.attrib.get("name"))


def _captions(element: ElementTree.Element) -> dict[str, str]:
    return {
        column.attrib["name"]: _caption(column)
        for column in element
        if local_name(column.tag) == "column" and column.attrib.get("name")
    }


class _Sheet:
    """One worksheet's fields: how each [datasource].[field] on it is derived, with captions."""

    def __init__(self, workbook: _Workbook, worksheet: ElementTree.Element):
        self.workbook = workbook
        self.worksheet = worksheet
        self.instances: dict[tuple[str, str], dict[str, Any]] = {}
        self.captions: dict[tuple[str, str], str] = {}
        self.roles: dict[tuple[str, str], str] = {}
        self.parameters: list[dict[str, Any]] = []
        for dependencies in worksheet.iter():
            if local_name(dependencies.tag) != "datasource-dependencies":
                continue
            datasource = dependencies.attrib.get("datasource") or ""
            for child in dependencies:
                tag = local_name(child.tag)
                name = child.attrib.get("name") or ""
                if tag == "column" and name:
                    self.captions[(datasource, name)] = _caption(child)
                    self.roles[(datasource, name)] = child.attrib.get("role") or ""
                    if datasource == PARAMETERS_DATASOURCE:
                        self.parameters.append({
                            "name": _caption(child),
                            "value": _value(child.attrib.get("value")),
                        })
                elif tag == "column-instance" and name:
                    calculation = next((item for item in child if local_name(item.tag) == "table-calc"), None)
                    self.instances[(datasource, _unbracket(name))] = {
                        "column": child.attrib.get("column") or "",
                        "derivation": child.attrib.get("derivation") or "None",
                        "table_calculation": calculation.attrib.get("type") if calculation is not None else None,
                    }

    def caption(self, datasource: str, column: str) -> str:
        return (
            self.captions.get((datasource, column))
            or self.workbook.datasources.get(datasource, {}).get("captions", {}).get(column)
            or _unbracket(column)
        )

    def field(self, datasource: str, instance: str) -> dict[str, Any] | None:
        """A field on the sheet: its caption, datasource, and how the sheet shows it; None for Tableau's own
        fields (Measure Names, Multiple Values) and parameters."""
        instance = _unbracket(instance) if instance.startswith("[") else instance
        if datasource == PARAMETERS_DATASOURCE or datasource not in self.workbook.datasources:
            return None
        if instance.startswith(":") or instance == "Multiple Values":
            return None
        info = self.instances.get((datasource, instance)) or _parse_instance(instance)
        column = info["column"] if info["column"].startswith("[") else f"[{info['column']}]"
        derivation = info["derivation"]
        role = self.roles.get((datasource, column)) or ""
        result: dict[str, Any] = {
            "field": self.caption(datasource, column),
            "datasource": self.workbook.datasources[datasource]["name"],
        }
        if derivation in AGGREGATIONS:
            result["kind"] = "measure"
            if AGGREGATIONS[derivation]:
                result["aggregation"] = AGGREGATIONS[derivation]
        elif derivation in DATE_PARTS:
            result["kind"] = "dimension"
            result["date_part"] = DATE_PARTS[derivation]
        else:
            # ATTR() and plain fields; a measure shown row by row (a scatter plot) is still a measure.
            result["kind"] = "measure" if derivation == "None" and role == "measure" else "dimension"
        if info.get("table_calculation"):
            result["table_calculation"] = TABLE_CALCULATIONS.get(info["table_calculation"], info["table_calculation"])
        result["_in_group"] = self.workbook.datasources[datasource]["in_group"]
        return result

    def label(self, reference: str | None) -> str | None:
        """A field reference as people read it: SUM(Sales), or Profit Ratio when its formula aggregates."""
        match = FIELD_REFERENCE.search(reference or "")
        if not match:
            return None
        datasource, instance = (part.replace("]]", "]") for part in match.groups())
        if datasource == PARAMETERS_DATASOURCE:
            return self.caption(datasource, f"[{instance}]")
        field = self.field(datasource, instance)
        if field is None:
            return None
        return _label(field)

    def formula_text(self, datasource: str, formula: str | None) -> str | None:
        """A formula with each [field] written by its caption: SUM([Sales])."""
        if not formula:
            return None
        return FORMULA_FIELD.sub(lambda match: f"[{self.caption(datasource, match.group(0))}]", formula)


def _label(field: dict[str, Any]) -> str:
    name = field["field"]
    if field.get("aggregation"):
        name = f"{field['aggregation']}({name})"
    if field.get("date_part"):
        name = f"{field['date_part']}({name})"
    if field.get("table_calculation"):
        name = f"{name}, {field['table_calculation']}"
    return name


def _parse_instance(instance: str) -> dict[str, Any]:
    """[sum:Sales:qk] when the sheet does not describe the field: the derivation and the column name."""
    parts = instance.split(":")
    if len(parts) >= 3 and parts[-1] in ROLE_TYPES:
        parts = parts[:-1]
    derivation = "None"
    while len(parts) > 1 and parts[0] in DERIVATION_PREFIXES:
        derivation = DERIVATION_PREFIXES[parts.pop(0)]
    return {"column": ":".join(parts), "derivation": derivation, "table_calculation": None}


def _references(text: str | None) -> list[tuple[str, str]]:
    return [
        (datasource.replace("]]", "]"), instance.replace("]]", "]"))
        for datasource, instance in FIELD_REFERENCE.findall(text or "")
    ]


def _shelf_fields(sheet: _Sheet) -> list[tuple[str, tuple[str, str]]]:
    """(shelf, reference) for every field on rows, columns, and the marks."""
    worksheet = sheet.worksheet
    placed: list[tuple[str, tuple[str, str]]] = []
    table = next((child for child in worksheet if local_name(child.tag) == "table"), None)
    if table is None:
        return placed
    for tag, shelf in (("rows", "rows"), ("cols", "columns")):
        element = next((child for child in table if local_name(child.tag) == tag), None)
        placed.extend((shelf, reference) for reference in _references(element.text if element is not None else ""))
    for encodings in table.iter():
        if local_name(encodings.tag) != "encodings":
            continue
        for encoding in encodings:
            shelf = ENCODING_SHELVES.get(local_name(encoding.tag))
            if shelf:
                placed.extend((shelf, reference) for reference in _references(encoding.attrib.get("column")))
    return placed


def _view(worksheet: ElementTree.Element) -> ElementTree.Element | None:
    table = next((child for child in worksheet if local_name(child.tag) == "table"), None)
    return next((child for child in table if local_name(child.tag) == "view"), None) if table is not None else None


def _children(element: ElementTree.Element, tag: str) -> list[ElementTree.Element]:
    return [child for child in element if local_name(child.tag) == tag]


def _enumeration(node: ElementTree.Element) -> tuple[str, list[Any]] | None:
    """A groupfilter that lists values: ("keep", values), ("leave_out", values), ("all", []), or None."""
    function = node.attrib.get("function")
    if function == "member":
        return "keep", [_value(node.attrib.get("member"))]
    if function == "level-members":
        return "all", []
    if function == "union":
        values: list[Any] = []
        for child in _children(node, "groupfilter"):
            part = _enumeration(child)
            if part is None or part[0] != "keep":
                return None
            values.extend(part[1])
        return "keep", values
    if function == "except":
        parts = [_enumeration(child) for child in _children(node, "groupfilter")]
        if len(parts) == 2 and parts[0] == ("all", []) and parts[1] and parts[1][0] == "keep":
            return "leave_out", parts[1][1]
    return None


def _with_values(result: dict[str, Any], key: str, values: list[Any]) -> dict[str, Any]:
    """The filter with its kept or left-out values; a long list is cut, with how many values there were."""
    result[key] = values[:MAXIMUM_FILTER_VALUES]
    if len(values) > MAXIMUM_FILTER_VALUES:
        result["value_count"] = len(values)
    return result


def _filter(sheet: _Sheet, element: ElementTree.Element) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """One sheet filter as (filter, measures it lists); measures are the Measure Values a Measure Names filter keeps."""
    references = _references(element.attrib.get("column"))
    if not references:
        return None, []
    datasource, instance = references[0]
    groupfilter = next((child for child in element if local_name(child.tag) == "groupfilter"), None)
    if instance == ":Measure Names":
        part = _enumeration(groupfilter) if groupfilter is not None else None
        measures = []
        for value in (part[1] if part and part[0] == "keep" else []):
            measure_references = _references(str(value))
            if measure_references:
                field = sheet.field(*measure_references[0])
                if field:
                    measures.append(field)
        return None, measures
    field = sheet.field(datasource, instance)
    if field is None or not field.get("_in_group"):
        return None, []
    result = {key: value for key, value in field.items() if key in {"field", "datasource", "aggregation", "date_part"}}
    kind = element.attrib.get("class")
    if kind == "quantitative":
        included = element.attrib.get("included-values")
        minimum = next((child.text for child in element if local_name(child.tag) == "min"), None)
        maximum = next((child.text for child in element if local_name(child.tag) == "max"), None)
        if minimum is None and maximum is None:
            return (_with_values(result, "leave_out", [None]) if included == "non-null" else None), []
        if minimum is not None:
            result["from"] = _value(minimum)
        if maximum is not None:
            result["to"] = _value(maximum)
        return result, []
    if kind == "relative-date":
        result["relative_date"] = {
            key: element.attrib[attribute]
            for key, attribute in (("period", "period-type"), ("first", "first-period"), ("last", "last-period"),
                                   ("anchor", "anchor-date"))
            if element.attrib.get(attribute) is not None
        }
        return result, []
    if groupfilter is None:
        return None, []
    # A dashboard action filter changes with what a person clicks; it is not part of the question.
    if any(key.endswith("ui-action-filter") for key in groupfilter.attrib):
        return None, []
    if groupfilter.attrib.get("function") == "end":
        order = next(iter(_children(groupfilter, "groupfilter")), None)
        count = _value(groupfilter.attrib.get("count"))
        result["top" if groupfilter.attrib.get("end", "top") == "top" else "bottom"] = count
        if order is not None:
            result["by"] = sheet.formula_text(datasource, order.attrib.get("expression"))
            inner = next(iter(_children(order, "groupfilter")), None)
            part = _enumeration(inner) if inner is not None else None
            # Tableau often saves every value the person saw under a top-N; only a short list is a real choice.
            if part and part[0] in {"keep", "leave_out"} and len(part[1]) <= MAXIMUM_FILTER_VALUES:
                _with_values(result, part[0], part[1])
        return result, []
    part = _enumeration(groupfilter)
    if part is None or part[0] == "all":
        return None, []
    return _with_values(result, part[0], part[1]), []


def _sorts(sheet: _Sheet) -> list[dict[str, Any]]:
    sorts: list[dict[str, Any]] = []
    for element in sheet.worksheet.iter():
        tag = local_name(element.tag)
        if tag == "shelf-sort-v2":
            field, by = element.attrib.get("dimension-to-sort"), element.attrib.get("measure-to-sort-by")
        elif tag == "computed-sort":
            field, by = element.attrib.get("column"), element.attrib.get("using")
        elif tag == "natural-sort":
            field, by = element.attrib.get("column"), None
        else:
            continue
        name = sheet.label(field)
        if not name:
            continue
        entry = {"field": name, "order": "descending" if element.attrib.get("direction") == "DESC" else "ascending"}
        by_name = sheet.label(by)
        if by_name:
            entry["by"] = by_name
        if entry not in sorts:
            sorts.append(entry)
    return sorts


def _title(sheet: _Sheet, element: ElementTree.Element | None) -> str:
    # <[federated.0abc].[none:Region:nk]> in a title shows the field's value; it reads <Region>.
    text = TITLE_FIELD.sub(lambda match: f"<{sheet.label(match.group(1)) or match.group(1)}>", _formatted_text(element))
    text = text.replace("<Sheet Name>", sheet.worksheet.attrib.get("name", ""))
    return _clean_text(text)[:MAXIMUM_TEXT]


def _sheet_entry(sheet: _Sheet) -> dict[str, Any]:
    worksheet = sheet.worksheet
    fields: dict[tuple, dict[str, Any]] = {}

    def place(field: dict[str, Any], shelf: str) -> None:
        key = tuple(field.get(name) for name in ("datasource", "field", "kind", "aggregation", "date_part", "table_calculation"))
        entry = fields.setdefault(key, {**field, "on": []})
        if shelf not in entry["on"]:
            entry["on"].append(shelf)

    for shelf, reference in _shelf_fields(sheet):
        field = sheet.field(*reference)
        if field:
            place(field, shelf)
    filters: list[dict[str, Any]] = []
    view = _view(worksheet)
    for element in _children(view, "filter") if view is not None else []:
        result, measures = _filter(sheet, element)
        for measure in measures:
            place(measure, "measure values")
        if result and result not in filters:
            filters.append(result)
    group_fields: list[dict[str, Any]] = []
    other_fields: list[dict[str, Any]] = []
    for item in fields.values():
        item["on"].sort(key=lambda shelf: SHELVES.index(shelf) if shelf in SHELVES else len(SHELVES))
        (group_fields if item.pop("_in_group") else other_fields).append(item)
    layout = next((child for child in worksheet if local_name(child.tag) == "layout-options"), None)
    title = _title(sheet, next((child for child in layout if local_name(child.tag) == "title"), None)) if layout is not None else ""
    caption = _title(sheet, next((child for child in layout if local_name(child.tag) == "caption"), None)) if layout is not None else ""
    name = worksheet.attrib.get("name", "")
    entry: dict[str, Any] = {"name": name}
    if title and title != name:
        entry["title"] = title
    if caption:
        entry["caption"] = caption
    entry["measures"] = [{key: value for key, value in item.items() if key != "kind"} for item in group_fields if item["kind"] == "measure"]
    entry["dimensions"] = [{key: value for key, value in item.items() if key != "kind"} for item in group_fields if item["kind"] == "dimension"]
    if filters:
        entry["filters"] = filters
    sorts = _sorts(sheet)
    if sorts:
        entry["sorts"] = sorts
    if sheet.parameters:
        entry["parameters"] = sheet.parameters
    if other_fields:
        # Fields from a datasource outside the group (a blend): the Metric View cannot answer with them.
        entry["fields_from_other_datasources"] = sorted({f"{_label(item)} ({item['datasource']})" for item in other_fields})
    return entry


def _dashboards(root: ElementTree.Element, sheet_names: set[str]) -> list[dict[str, Any]]:
    dashboards = []
    container = next((child for child in root if local_name(child.tag) == "dashboards"), None)
    for dashboard in container if container is not None else []:
        if local_name(dashboard.tag) != "dashboard":
            continue
        sheets: list[str] = []
        texts: list[str] = []
        for zone in dashboard.iter():
            if local_name(zone.tag) != "zone":
                continue
            kind = zone.attrib.get("type-v2") or zone.attrib.get("type")
            if kind == "text":
                text = _clean_text(_formatted_text(next((child for child in zone if local_name(child.tag) == "formatted-text"), None)))
                if text and text not in texts:
                    texts.append(text[:MAXIMUM_TEXT])
            elif not kind and zone.attrib.get("name") in sheet_names and zone.attrib["name"] not in sheets:
                sheets.append(zone.attrib["name"])
        if sheets:
            entry: dict[str, Any] = {"name": dashboard.attrib.get("name", ""), "sheets": sheets}
            if texts:
                entry["text"] = texts[:3]
            dashboards.append(entry)
    return dashboards


def sheet_id(workbook: str, sheet_name: str) -> str:
    return hashlib.sha256(f"{workbook}\0{sheet_name}".encode("utf-8")).hexdigest()[:12]


def _signature(entry: dict[str, Any]) -> str:
    content = {key: entry.get(key) for key in ("measures", "dimensions", "filters", "sorts", "parameters", "fields_from_other_datasources")}
    for key in ("measures", "dimensions"):
        content[key] = sorted(json.dumps({k: v for k, v in item.items() if k != "on"}, sort_keys=True) for item in content[key] or [])
    return json.dumps(content, sort_keys=True, default=str)


def workbook_digest(document: bytes, *, workbook: str, source_path: str, datasource_names: list[str]) -> dict[str, Any]:
    """The sheets of one workbook that show numbers from the group's datasources, and the dashboards they are on."""
    root = parse_workbook_xml(document, name=workbook)
    model = _Workbook(root, datasource_names)
    group_names = model.group_internal_names()
    container = next((child for child in root if local_name(child.tag) == "worksheets"), None)
    worksheets = [item for item in (container if container is not None else []) if local_name(item.tag) == "worksheet"]
    sheets: list[dict[str, Any]] = []
    by_signature: dict[str, dict[str, Any]] = {}
    left_out = {"no_numbers": 0, "other_datasources": 0, "same_as_another_sheet": 0}
    for worksheet in worksheets:
        view = _view(worksheet)
        used = {
            item.attrib.get("name")
            for item in (view.iter() if view is not None else [])
            if local_name(item.tag) == "datasource" and item.attrib.get("name")
        }
        if not used & group_names:
            left_out["other_datasources"] += 1
            continue
        entry = _sheet_entry(_Sheet(model, worksheet))
        if not entry["measures"]:
            left_out["no_numbers"] += 1
            continue
        signature = _signature(entry)
        if signature in by_signature:
            by_signature[signature].setdefault("same_as", []).append(entry["name"])
            left_out["same_as_another_sheet"] += 1
            continue
        entry = {"sheet_id": sheet_id(workbook, entry["name"]), "workbook": workbook, **entry}
        by_signature[signature] = entry
        sheets.append(entry)
    names = {entry["name"] for entry in sheets} | {name for entry in sheets for name in entry.get("same_as", [])}
    dashboards = _dashboards(root, names)
    aliases = {name: entry["name"] for entry in sheets for name in [entry["name"], *entry.get("same_as", [])]}
    on_dashboards: dict[str, list[str]] = {}
    for dashboard in dashboards:
        for name in dashboard["sheets"]:
            listed = on_dashboards.setdefault(aliases[name], [])
            if dashboard["name"] not in listed:
                listed.append(dashboard["name"])
    for entry in sheets:
        if entry["name"] in on_dashboards:
            entry["dashboards"] = on_dashboards[entry["name"]]
    return {
        "workbook": workbook,
        "source_path": source_path,
        "datasources": sorted(model.datasources[name]["name"] for name in group_names),
        "sheets_read": len(worksheets),
        "sheets_listed": len(sheets),
        "left_out": {key: value for key, value in left_out.items() if value},
        "dashboards": dashboards,
        "sheets": sheets,
    }


# A datasource published on its own (.tds, .tdsx) has no sheets: its KPIs stand in for them, at most this many each.
MAXIMUM_KPIS = 100
MAXIMUM_DIMENSIONS = 100
MAXIMUM_FORMULA = 300
NUMERIC_TYPES = {"real", "integer"}
MEASURE_AGGREGATIONS = {"Sum", "Avg", "Count", "CountD", "Min", "Max", "Median"}


def kpi_id(datasource: str, name: str) -> str:
    return hashlib.sha256(f"{datasource}\0{name}".encode("utf-8")).hexdigest()[:12]


def _is_measure(field: dict[str, Any]) -> bool:
    """A field's role, or for a column Tableau did not describe, a number it adds up by default."""
    if field.get("role"):
        return field["role"] == "measure"
    return field.get("datatype") in NUMERIC_TYPES and field.get("default_aggregation") in MEASURE_AGGREGATIONS


def datasource_kpis(datasource_ir: dict[str, Any]) -> dict[str, Any]:
    """What a datasource without sheets offers to ask about: its measures (calculated ones with their formulas
    first), the dimensions and dates to break them down by, and its hierarchies. Hidden fields are left out."""
    name = str(datasource_ir.get("datasource_name") or "Datasource")
    visible = [
        item for item in [*(datasource_ir.get("calculations") or []), *(datasource_ir.get("fields") or [])]
        if item.get("name") and not item.get("hidden") and not str(item["name"]).startswith(":")
    ]
    # Formulas name other fields by Tableau's internal ids ([Calculation_0520…], [Parameter 1]); write their names.
    names = {
        str(item.get(key)): str(item.get("name"))
        for key, items in (("calculation_id", datasource_ir.get("calculations")), ("parameter_id", datasource_ir.get("parameters")))
        for item in items or [] if item.get(key) and item.get("name")
    }

    def readable(formula: str) -> str:
        return FORMULA_FIELD.sub(lambda match: f"[{names.get(match.group(0), match.group(1))}]", formula)

    kpis: list[dict[str, Any]] = []
    dimensions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in visible:
        key = str(item["name"]).strip().casefold()
        if key in seen:
            continue
        seen.add(key)
        if _is_measure(item):
            kpi = {"kpi_id": kpi_id(name, str(item["name"]).strip()), "name": str(item["name"]).strip(),
                   "calculated": "formula" in item}
            if item.get("formula"):
                kpi["formula"] = " ".join(readable(str(item["formula"])).split())[:MAXIMUM_FORMULA]
            for field in ("format", "datatype"):
                if item.get(field):
                    kpi[field] = item[field]
            kpis.append(kpi)
        else:
            dimensions.append({"name": str(item["name"]).strip(), **({"datatype": item["datatype"]} if item.get("datatype") else {})})
    kpis.sort(key=lambda kpi: (not kpi["calculated"], kpi["name"].casefold()))
    hierarchies = [
        {"name": path.get("name"), "fields": [_unbracket(field) for field in path.get("fields") or []]}
        for path in (datasource_ir.get("metadata") or {}).get("drill_paths") or [] if path.get("fields")
    ]
    entry: dict[str, Any] = {
        "datasource": name,
        "kpis": [{"datasource": name, **kpi} for kpi in kpis[:MAXIMUM_KPIS]],
        "dimensions": dimensions[:MAXIMUM_DIMENSIONS],
    }
    if hierarchies:
        entry["hierarchies"] = hierarchies
    return entry


def report_digest(manifest: dict[str, Any], limits: DiscoveryLimits | None = None) -> dict[str, Any]:
    """The digest of every workbook in the group, and the KPIs of each datasource published on its own (no sheets);
    a file that cannot be read is listed with the reason."""
    workbooks: list[dict[str, Any]] = []
    problems: list[dict[str, str]] = []
    standalone: list[dict[str, Any]] = []
    for datasource in manifest.get("datasources") or []:
        if WORKBOOK_DOCUMENT.match(str(datasource.get("document_path") or "")):
            continue
        try:
            datasource_ir = json.loads(Path(str(datasource.get("datasource_ir_path") or "")).read_text(encoding="utf-8"))
            standalone.append(datasource_kpis(datasource_ir))
        except (OSError, ValueError) as error:
            problems.append({"datasource": str(datasource.get("datasource_name")), "reason": str(error)})
    for item in workbook_groups(manifest):
        workbook = PurePosixPath(item["workbook_member"].replace("\\", "/")).stem
        try:
            document = read_workbook(item["source_path"], item["workbook_member"], limits)
            workbooks.append(workbook_digest(
                document, workbook=workbook, source_path=item["source_path"], datasource_names=item["datasource_names"],
            ))
        except (OSError, ValueError, zipfile.BadZipFile) as error:
            problems.append({"workbook": workbook, "source_path": item["source_path"], "reason": str(error)})
    sheets = [sheet for workbook in workbooks for sheet in workbook.pop("sheets")]
    return {
        "schema_version": DIGEST_VERSION,
        "group_id": manifest.get("group_id"),
        "metric_view_fqn": manifest.get("candidate_metric_view_fqn"),
        "workbooks": workbooks,
        "sheets": sheets,
        # Datasources published on their own: their KPIs, since no sheet shows them.
        "datasources": standalone,
        "kpis": [kpi for entry in standalone for kpi in entry["kpis"]],
        "problems": problems,
    }
