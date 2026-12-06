"""Work out each Databricks table's grain and business key from its data, as information.

Nobody can change a table's grain or key, so nothing asks about them: the group build works them out, Genie Code
reads them, and people see them. A mapping that states grain, keys, or versioning still wins.

1. Business key: a declared primary key, if there is one. Otherwise the smallest unique set of columns: first single
   columns that look like identifiers (``*_id``, ``*_key``, ``id``), then those with a version column
   (``valid_from``, ``business_valid_from``, ``system_recorded_from``). Approximate distinct counts first, then an
   exact check for the best candidates only, so large tables stay cheap.
2. Versioning: ``valid_from``/``valid_to`` and similar pairs, or a flag such as ``is_current``, mark the table as
   versioned, with the rows that are current.
3. Grain: a sentence from the key, "one row per sales_line_id", or for a versioned table "one row per customer_id
   per version (current rows: valid_to is null)". When no key is unique, it says so.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .table_matching import CURRENT_FLAGS, VERSION_COLUMNS, _stem, column_words

IDENTIFIER = re.compile(r"(^id$|_id$|^key$|_key$)", re.IGNORECASE)
APPROXIMATE_SHARE = 0.97  # approximate distinct counts are within a few percent; check exactly above this share
MAX_CANDIDATES = 8
MAX_EXACT_CHECKS = 3
NO_UNIQUE_KEY = "No column is unique"


def versioning(columns: list[str]) -> dict[str, Any] | None:
    """How a table records versions, from its column names: its period columns and which rows are current."""
    names = {column.casefold(): column for column in columns}
    periods = [[names[start], names[end]] for start, end in VERSION_COLUMNS if start in names and end in names]
    if periods:
        return {"periods": periods, "current_rows": " and ".join(f"{end} is null" for _, end in periods)}
    flag = next((names[name] for name in CURRENT_FLAGS if name in names), None)
    return {"flag": flag, "current_rows": f"{flag} is true"} if flag else None


def key_candidates(
    columns: list[str],
    *,
    table_name: str,
    declared_key: list[str] | None = None,
    versioned: dict[str, Any] | None = None,
) -> list[list[str]]:
    """Column sets that may be the business key, most likely first."""
    candidates: list[list[str]] = []
    if declared_key:
        candidates.append(list(declared_key))
    table_words = {_stem(word) for word in column_words(table_name)}
    identifiers = sorted(
        (column for column in columns if IDENTIFIER.search(column)),
        key=lambda column: (-len({_stem(word) for word in column_words(column)} & table_words), columns.index(column)),
    )
    candidates.extend([column] for column in identifiers)
    starts = [start for start, _ in (versioned or {}).get("periods") or []]
    for column in identifiers[:3]:
        for size in range(1, len(starts) + 1):
            candidates.append([column, *starts[:size]])
    unique: list[list[str]] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique[:MAX_CANDIDATES]


def grain_sentence(key: list[str], versioned: dict[str, Any] | None) -> str:
    starts = {start for start, _ in (versioned or {}).get("periods") or []}
    entity = [column for column in key if column not in starts]
    sentence = f"one row per {', '.join(entity or key)}"
    if versioned and (len(entity) < len(key) or versioned.get("flag")):
        sentence += f" per version (current rows: {versioned['current_rows']})"
    return sentence


def work_out_grain(
    columns: list[str],
    *,
    table_name: str,
    row_count: int,
    distinct_counts: dict[tuple[str, ...], int],
    is_unique: Callable[[list[str]], bool],
    declared_key: list[str] | None = None,
) -> dict[str, Any]:
    """The table's business key, its evidence, versioning, and grain sentence.

    ``distinct_counts`` are approximate distinct counts of ``key_candidates`` (one aggregate query); ``is_unique``
    checks one candidate exactly and is called for at most a few of them.
    """
    versioned = versioning(columns)
    result: dict[str, Any] = {"row_count": row_count, "versioned": versioned}
    if declared_key:
        return {
            **result,
            "business_key": list(declared_key),
            "key_evidence": "declared primary key",
            "grain": grain_sentence(list(declared_key), versioned),
        }
    if row_count == 0:
        return {**result, "business_key": [], "key_evidence": "The table has no rows", "grain": None}
    checks = 0
    for key in key_candidates(columns, table_name=table_name, versioned=versioned):
        approximate = distinct_counts.get(tuple(key))
        if approximate is None or approximate < APPROXIMATE_SHARE * row_count:
            continue
        if checks >= MAX_EXACT_CHECKS:
            break
        checks += 1
        if is_unique(key):
            return {
                **result,
                "business_key": key,
                "key_evidence": f"{', '.join(key)} {'is' if len(key) == 1 else 'are'} unique across {row_count:,} rows",
                "grain": grain_sentence(key, versioned),
            }
    return {**result, "business_key": [], "key_evidence": NO_UNIQUE_KEY, "grain": None}


def apply_to_mapping(mapping: dict[str, Any], table: str, worked_out: dict[str, Any]) -> bool:
    """Write the worked-out grain, key, and versioning into a group mapping's rows for ``table`` where a person did
    not state them, marked ``grain_source: data`` (and refreshed on every build); returns whether anything changed."""
    changed = False
    for entry in mapping.get("table_mappings") or []:
        target = entry.get("target") or {}
        if target.get("table") != table:
            continue
        from_data = target.get("grain_source") == "data"
        if target.get("grain") and not from_data:
            continue  # A mapping that states the grain wins.
        before = dict(target)
        for field in ("grain", "grain_note"):
            target.pop(field, None)
        if worked_out.get("grain"):
            target["grain"] = worked_out["grain"]
        else:
            target["grain_note"] = NO_UNIQUE_KEY
        target["grain_source"] = "data"
        if worked_out.get("business_key") and (from_data or not target.get("business_keys")):
            target["business_keys"] = worked_out["business_key"]
        if worked_out.get("versioned") and (from_data or not target.get("temporal_model")):
            target["temporal_model"] = "versioned"
            target["current_rows"] = worked_out["versioned"]["current_rows"]
        entry["target"] = target
        changed = changed or target != before
    return changed
