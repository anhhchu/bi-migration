"""A development Genie Agent for one semantic group: its Metric View, with the business questions its reports answer as
benchmark questions.

People create it from the App at any time while they review the group; a separate release process moves the Metric
View and the Agent to production. Each question whose SQL runs on the Metric View becomes benchmark questions, one per
wording (the question and its phrasings) with the same SQL answer; questions people dropped are left out. Creating it
again updates the same Agent, recorded in the group folder.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .business_questions import ANSWERED

# In the group folder, written by the Job that creates or updates the Agent; the App reads it for the link.
AGENT_FILE = "genie-agent.json"
# Workspace folder for the Agents, under the home folder of the user the Job runs as.
AGENT_FOLDER = "bi-migration-workbench/genie-agents"


def _hex_id(*parts: str) -> str:
    """A stable 32-hex id, so creating the Agent again keeps each benchmark question's id."""
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:32]


def benchmark_questions(document: dict[str, Any] | None, dropped: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Benchmark questions in Genie's format: every wording of each answerable question people kept, sorted by id."""
    dropped = dropped or {}
    items: list[dict[str, Any]] = []
    for question in (document or {}).get("questions") or []:
        if question.get("status") != ANSWERED or not question.get("sql") or question.get("id") in dropped:
            continue
        for index, wording in enumerate([question["question"], *(question.get("phrasings") or [])]):
            items.append({
                "id": _hex_id(str(question["id"]), str(index)),
                "question": [wording],
                "answer": [{"format": "SQL", "content": [question["sql"]]}],
            })
    return sorted(items, key=lambda item: item["id"])


def agent_title(manifest: dict[str, Any]) -> str:
    return f"{manifest.get('display_name') or manifest.get('group_id')} (development)"


def agent_description(manifest: dict[str, Any], source: str) -> str:
    """What the Agent answers and where it comes from: its purpose and scope, which Genie also uses for routing."""
    names = sorted({str(item.get("datasource_name")) for item in manifest.get("datasources") or [] if item.get("datasource_name")})
    return (
        f"Answers questions about {manifest.get('display_name') or manifest.get('group_id')} with the Metric View "
        f"{manifest['candidate_metric_view_fqn']}, migrated from the {source} datasource(s) {', '.join(names) or 'of this group'}. "
        f"Its benchmark questions come from the {source} reports built on them. In development: built by BI Migration "
        "Workbench from the candidate Metric View, not yet released to production."
    )


def serialized_space(metric_view_fqn: str, description: str, benchmarks: list[dict[str, Any]]) -> str:
    """The Agent's definition (serialized_space version 2): the Metric View as its only data, and the benchmarks."""
    space: dict[str, Any] = {
        "version": 2,
        "data_sources": {"tables": [{"identifier": metric_view_fqn, "description": [description]}]},
    }
    if benchmarks:
        space["benchmarks"] = {"questions": benchmarks}
    return json.dumps(space)


def load_agent(group_path: str | Path) -> dict[str, Any] | None:
    path = Path(group_path) / AGENT_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None


def agent_record(
    *,
    previous: dict[str, Any] | None,
    space_id: str,
    url: str,
    title: str,
    metric_view_fqn: str,
    benchmark_count: int,
    question_count: int,
    requested_by: str,
    owner: str,
    now: str,
    job_run_id: str,
) -> dict[str, Any]:
    """What the group folder keeps about its Agent; who created it and when stay when it is updated."""
    same_agent = bool(previous) and previous.get("space_id") == space_id
    return {
        "schema_version": "1.0",
        "space_id": space_id,
        "url": url,
        "title": title,
        "metric_view_fqn": metric_view_fqn,
        "benchmark_questions": benchmark_count,
        "business_questions": question_count,
        "owner": owner,
        "created_by": (previous or {}).get("created_by") if same_agent else requested_by or owner,
        "created_at": (previous or {}).get("created_at") if same_agent else now,
        "updated_by": requested_by or owner,
        "updated_at": now,
        "job_run_id": job_run_id,
    }
