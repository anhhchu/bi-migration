"""Business questions from the reports: what each sheet answers, with SQL against the group's Metric View. A
datasource published on its own has no sheets; its questions come from the KPIs it defines.

The import's Genie Code session writes them from the report digest (for Tableau, sources/tableau/report_digest.py).
A question that needs a field the import left out waits for it, and the repair Genie Code session that builds the
field writes its SQL. After every build and every Repair and recheck, code runs each SQL read-only against the
deployed Metric View: a question is answerable when its SQL runs and returns rows. People can drop a question in the
App; the dropped questions are kept in the group folder.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .artifacts import write_json_artifact
from .sql_format import tokens

QUESTIONS_DIR = "business-questions"
DIGEST_FILE = "report-digest.json"
# Written by the import's Genie Code session.
FROM_IMPORT_FILE = "from-import.json"
# Every question with its latest SQL and check result; written by code after each build and recheck.
QUESTIONS_FILE = "questions.json"
# In the group folder, written by the App when a person drops a question.
DROPPED_FILE = "business-questions-dropped.json"
ROW_LIMIT = 20
MAXIMUM_PHRASINGS = 3
# Enough for a Genie Agent's benchmarks (each question with its phrasings), few enough to review.
MAXIMUM_QUESTIONS = 15

ANSWERED = "ANSWERED"
NO_ROWS = "NO_ROWS"
FAILED = "FAILED"
WAITING = "WAITING"
NOT_ANSWERABLE = "NOT_ANSWERABLE"

# Words that change data or settings; a question's SQL may only read.
WRITE_WORDS = {
    "insert", "update", "delete", "merge", "create", "drop", "alter", "truncate", "grant", "revoke", "copy",
    "optimize", "vacuum", "call", "set", "use", "refresh", "cache", "uncache", "msck", "load", "reset", "restore",
    "execute", "declare",
}


def questions_dir(internal_path: str | Path) -> Path:
    return Path(internal_path) / QUESTIONS_DIR


def _plain(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _key(value: Any) -> str:
    return _plain(value).casefold()


def _names(value: Any) -> list[str]:
    """Field names as a list: Genie Code may write one name as a plain string. A name is never split, since field
    names can hold commas ("Profit CM, Diff $ +")."""
    values = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [_plain(name) for name in values if isinstance(name, str) and _plain(name)]


def question_id(sheet_ids: list[str], question: str) -> str:
    basis = "\0".join([*sorted(sheet_ids), _key(question)])
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:12]


def _json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None


def _sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def normalize(from_import: dict[str, Any], digest: dict[str, Any]) -> list[dict[str, Any]]:
    """The import's questions as the workflow keeps them: an id, the sheets they come from, and no empty parts; at
    most MAXIMUM_QUESTIONS, in the order Genie Code wrote them."""
    sheets = {sheet["sheet_id"]: sheet for sheet in digest.get("sheets") or [] if sheet.get("sheet_id")}
    # A datasource published on its own has no sheets; its questions come from its KPIs.
    kpis = {kpi["kpi_id"]: kpi for kpi in digest.get("kpis") or [] if kpi.get("kpi_id")}
    questions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in from_import.get("questions") or []:
        if not isinstance(item, dict):
            continue
        question = _plain(item.get("question"))
        sheet_ids = [str(value) for value in item.get("sheet_ids") or [] if str(value) in sheets]
        kpi_ids = [str(value) for value in item.get("kpi_ids") or [] if str(value) in kpis]
        if not question or not (sheet_ids or kpi_ids):
            continue
        identifier = question_id(sheet_ids + kpi_ids, question)
        if identifier in seen:
            continue
        if len(questions) == MAXIMUM_QUESTIONS:
            break
        seen.add(identifier)
        phrasings: list[str] = []
        for phrasing in item.get("phrasings") or []:
            text = _plain(phrasing)
            if text and _key(text) != _key(question) and _key(text) not in {_key(value) for value in phrasings}:
                phrasings.append(text)
        sql = str(item.get("sql") or "").strip() or None
        waiting_on = _names(item.get("waiting_on"))
        entry: dict[str, Any] = {
            "id": identifier,
            "question": question,
            "phrasings": phrasings[:MAXIMUM_PHRASINGS],
            "sheets": [
                {key: sheets[value][key] for key in ("sheet_id", "workbook", "name", "dashboards") if sheets[value].get(key)}
                for value in sheet_ids
            ],
            "sql": sql,
        }
        if kpi_ids:
            entry["kpis"] = [{key: kpis[value][key] for key in ("kpi_id", "datasource", "name")} for value in kpi_ids]
        if waiting_on and not sql:
            entry["waiting_on"] = waiting_on
        if _plain(item.get("note")):
            entry["note"] = _plain(item.get("note"))
        questions.append(entry)
    return questions


def current_questions(internal_path: str | Path) -> dict[str, Any] | None:
    """The group's questions now: questions.json when it was built from the current import output, else the import
    output itself; None when the import wrote no questions (no reports, or an older import)."""
    folder = questions_dir(internal_path)
    from_import_path = folder / FROM_IMPORT_FILE
    source_sha256 = _sha256(from_import_path)
    if source_sha256 is None:
        return None
    saved = _json(folder / QUESTIONS_FILE)
    from_import = _json(from_import_path) or {}
    digest = _json(folder / DIGEST_FILE) or {}
    if saved and saved.get("source_sha256") == source_sha256:
        return _with_imported_waiting_on(saved, normalize(from_import, digest))
    return {"schema_version": "1.0", "source_sha256": source_sha256, "questions": normalize(from_import, digest)}


def _with_imported_waiting_on(saved: dict[str, Any], imported: list[dict[str, Any]]) -> dict[str, Any]:
    """Saved questions with the fields they wait on as the import wrote them, the only source of waiting_on. A
    question saved with other names (a name once split into letters) loses its saved result, so the next check
    states it again."""
    waiting_on = {item["id"]: item.get("waiting_on") for item in imported}
    questions = []
    for item in saved.get("questions") or []:
        if not item.get("sql") and item.get("id") in waiting_on and item.get("waiting_on") != waiting_on[item["id"]]:
            item = {key: value for key, value in item.items() if key not in {"waiting_on", "status", "reason", "row_count"}}
            if waiting_on[item["id"]]:
                item["waiting_on"] = waiting_on[item["id"]]
        questions.append(item)
    return {**saved, "questions": questions}


def waiting_questions(questions: list[dict[str, Any]], field_names: list[str]) -> list[dict[str, Any]]:
    """Questions without SQL that wait on any of these fields (a field Genie Code is asked to build, or one the
    Metric View has now): what the repair Genie Code session reads to write their SQL."""
    names = {_key(name) for name in field_names if name}
    return [
        {key: item[key] for key in ("id", "question", "sheets", "kpis", "waiting_on") if key in item}
        for item in questions
        if not item.get("sql") and {_key(name) for name in item.get("waiting_on") or []} & names
    ]


def apply_answers(questions: list[dict[str, Any]], answers: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The repair Genie Code session's SQL for waiting questions ({"answers": [{"id", "sql"}]})."""
    by_id = {
        str(item.get("id")): str(item.get("sql") or "").strip()
        for item in (answers or {}).get("answers") or []
        if isinstance(item, dict) and str(item.get("sql") or "").strip()
    }
    updated = []
    for item in questions:
        if item["id"] in by_id and not item.get("sql"):
            item = {key: value for key, value in item.items() if key != "waiting_on"}
            item["sql"] = by_id[item["id"]]
            item["sql_by"] = "repair"
        updated.append(item)
    return updated


def _without_literals(sql: str) -> list[str]:
    return [
        token for token in tokens(sql)
        if not token.startswith(("'", '"', "--", "/*"))
    ]


def sql_problem(sql: str | None, metric_view_fqn: str) -> str | None:
    """Why a question's SQL is not run, or None: it must be one query that only reads the Metric View."""
    if not sql:
        return "No SQL was written."
    words = _without_literals(sql)
    while words and words[-1] == ";":
        words.pop()
    if not words or words[0].casefold() not in {"select", "with"}:
        return "It is not a query."
    if ";" in words:
        return "It is more than one statement."
    found = sorted({word.casefold() for word in words} & WRITE_WORDS)
    if found:
        return f"It contains {found[0].upper()}, and a question may only read."
    # The full name: a bare view name could read another object of the same name in the current schema.
    flat = "".join(word.strip("`") for word in words).casefold()
    if metric_view_fqn.casefold() not in flat:
        return "It does not read the Metric View."
    return None


def plain_error(error: Exception | str) -> str:
    """The first line of a query error, without Spark's internals: what a person reads on the question."""
    text = str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
    name = re.search(r"name `([^`]+)`", text) or re.search(r"`([^`]+)` cannot be resolved", text)
    if "UNRESOLVED_COLUMN" in text or "UNRESOLVED_FIELD" in text:
        return f"It uses {name.group(1) if name else 'a field'}, which the Metric View doesn't have."
    if "UNRESOLVED_ROUTINE" in text:
        return f"It calls {name.group(1) if name else 'a function'}, which Databricks SQL doesn't have."
    if "TABLE_OR_VIEW_NOT_FOUND" in text:
        return "The Metric View it reads doesn't exist."
    if "PARSE_SYNTAX_ERROR" in text:
        return "Its SQL has a syntax error."
    text = re.sub(r"^\[[A-Z0-9_.]+\]\s*", "", text)
    text = re.sub(r"\s*SQLSTATE: \w+.*$", "", text)
    return text[:200]


def _field_names(metric_view: dict[str, Any] | None) -> set[str]:
    return {
        _key(item.get("name"))
        for key in ("dimensions", "measures")
        for item in (metric_view or {}).get(key) or []
        if isinstance(item, dict) and item.get("name")
    }


def _checked(item: dict[str, Any], metric_view_fqn: str, metric_view: dict[str, Any] | None,
             run_query: Callable[[str], list[Any]]) -> dict[str, Any]:
    result = {key: value for key, value in item.items() if key not in {"status", "reason", "row_count"}}
    if not item.get("sql"):
        waiting = item.get("waiting_on") or []
        if waiting:
            present = _field_names(metric_view)
            missing = [name for name in waiting if _key(name) not in present]
            result["status"] = WAITING
            result["reason"] = (
                f"Needs {', '.join(missing)}, which the Metric View doesn't have." if missing
                else "Its SQL is written the next time Genie Code repairs this Metric View."
            )
        else:
            result["status"] = NOT_ANSWERABLE
            result["reason"] = item.get("note") or "No SQL was written."
        return result
    problem = sql_problem(item["sql"], metric_view_fqn)
    if problem:
        return {**result, "status": FAILED, "reason": f"Its SQL was not run: {problem}"}
    try:
        rows = run_query(item["sql"])
    except Exception as error:  # noqa: BLE001 - any query error is the question's result
        return {**result, "status": FAILED, "reason": plain_error(error)}
    if not rows:
        return {**result, "status": NO_ROWS, "reason": "Its SQL runs but returns no rows.", "row_count": 0}
    return {**result, "status": ANSWERED, "row_count": len(rows)}


def check_questions(
    questions: list[dict[str, Any]],
    *,
    metric_view_fqn: str,
    metric_view: dict[str, Any] | None,
    run_query: Callable[[str], list[Any]],
    definition_hash: str,
    previous: dict[str, Any] | None = None,
    workers: int = 8,
) -> list[dict[str, Any]]:
    """Run each question's SQL (at most ROW_LIMIT rows) against the deployed Metric View, several at a time.

    A question whose SQL and Metric View definition are unchanged since the last check keeps that result."""
    earlier = {
        item["id"]: item for item in (previous or {}).get("questions") or []
        if (previous or {}).get("definition_hash") == definition_hash and item.get("status")
    }

    def check(item: dict[str, Any]) -> dict[str, Any]:
        before = earlier.get(item["id"])
        # A failed query runs again: the warehouse may have been busy.
        if (before and before.get("status") != FAILED and before.get("sql") == item.get("sql")
                and before.get("waiting_on") == item.get("waiting_on")):
            return {**item, **{key: before[key] for key in ("status", "reason", "row_count") if key in before}}
        return _checked(item, metric_view_fqn, metric_view, run_query)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(check, questions))


def restated(
    document: dict[str, Any] | None,
    from_import: dict[str, Any] | None,
    digest: dict[str, Any] | None,
    metric_view: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Saved questions with each one that has no SQL stated again: the fields it waits on as the import wrote them,
    and why it waits, against the Metric View as it is now. No SQL runs, so a report rebuilt without a check (the
    report refresh) still says rightly what each question waits for, also for questions saved with a field name split
    into letters."""
    if not document or not from_import:
        return document
    waiting_on = {item["id"]: item.get("waiting_on") for item in normalize(from_import, digest or {})}
    questions = []
    for item in document.get("questions") or []:
        if not item.get("sql") and item.get("id") in waiting_on:
            item = {key: value for key, value in item.items() if key != "waiting_on"}
            if waiting_on[item["id"]]:
                item["waiting_on"] = waiting_on[item["id"]]
            # A question without SQL is never run: the check only reads the Metric View's fields.
            item = _checked(item, "", metric_view, run_query=lambda _sql: [])
        questions.append(item)
    return {**document, "questions": questions}


def save_questions(internal_path: str | Path, document: dict[str, Any]) -> Path:
    return write_json_artifact(document, questions_dir(internal_path) / QUESTIONS_FILE)


def dropped_by_id(document: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """The questions in a business-questions-dropped.json, by id."""
    return {
        str(item["id"]): item
        for item in (document or {}).get("dropped") or []
        if isinstance(item, dict) and item.get("id")
    }


def dropped_questions(group_path: str | Path) -> dict[str, dict[str, Any]]:
    """Questions people dropped in the App, by id."""
    return dropped_by_id(_json(Path(group_path) / DROPPED_FILE))


def report_part(document: dict[str, Any] | None, dropped: dict[str, dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """The report's Business questions: how many are answerable, and each question with its result.

    Dropped questions are listed, marked, and not counted."""
    if not document or not document.get("checked_at"):
        return None
    dropped = dropped or {}
    questions = []
    for item in document.get("questions") or []:
        entry = {
            key: item[key]
            for key in ("id", "question", "phrasings", "sheets", "kpis", "sql", "status", "reason", "row_count", "waiting_on")
            if item.get(key) not in (None, [], "")
        }
        if item["id"] in dropped:
            entry["dropped"] = {key: dropped[item["id"]].get(key) for key in ("by", "at") if dropped[item["id"]].get(key)}
        questions.append(entry)
    counted = [item for item in questions if "dropped" not in item]
    return {
        "answerable": sum(item.get("status") == ANSWERED for item in counted),
        "total": len(counted),
        "dropped": len(questions) - len(counted),
        "checked_at": document.get("checked_at"),
        "questions": questions,
    }
