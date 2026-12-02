"""A group's repair history: one entry per run of the repair Job, Repair and recheck or the automatic repair after a
build, kept in _internal/repair/history.json (newest last) and shown in the App under Repair and recheck.

Each entry says when the run finished, who asked, what it changed, how many measures matched before and after, and
whether it was undone, with a link to its Job run. The App adds a Repair and recheck when it starts it (status
STARTED), so a run that stops before its last step is still listed; the last step replaces that entry with the
outcome. Each recorded run also lists the runs saved in repair/runs/<run>/attempt-NN/ that the history lacks.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HISTORY_FILE = "history.json"
MATCHED = {"PASS_EXACT", "PASS_WITH_TOLERANCE"}

# The automatic repair's outcome in a few words.
_AUTOMATIC_OUTCOME = {
    "READY": "nothing is left for people",
    "NO_PROGRESS": "no change was kept",
    "REGRESSION_REJECTED": "its change was undone because a number that matched stopped matching",
    "UNRESOLVABLE_AUTOMATICALLY": "the rest is left for people",
    "EXHAUSTED": "the rest is left for people",
    "GENIE_OUTPUT_MISSING": "Genie Code gave no answer",
    "BLOCKED_EVIDENCE": "it needs evidence the workflow does not have",
}


def matched_count(number_check: dict[str, Any] | None) -> int | None:
    """How many measures match the source in a number check, or None without one."""
    if not number_check:
        return None
    return sum(item.get("status") in MATCHED for item in number_check.get("outcomes") or [])


def history_entry(
    summary: dict[str, Any],
    *,
    attempt_dir: str,
    job_run_id: str,
    job_url: str | None,
    finished_at: str,
    matched_before: int | None,
    matched_after: int | None,
) -> dict[str, Any]:
    """One run of the repair Job, from its summary (summary.json)."""
    entry = {
        "attempt_dir": str(attempt_dir),
        "job_run_id": str(job_run_id),
        "job_url": job_url,
        "finished_at": finished_at,
        "mode": "decisions" if summary.get("mode") == "decisions" else "automatic",
        "requested_by": summary.get("requested_by") or None,
        "status": summary.get("status"),
        "rolled_back": bool(summary.get("rolled_back")),
        "rollback_reason": summary.get("rollback_reason"),
        "stopped_matching": [str(item.get("measure")) for item in summary.get("regressions") or []][:5],
        "edits_applied": len(summary.get("decisions_applied") or []),
        "genie_asked": summary.get("genie_asked"),
        "genie_built": len(summary.get("genie_built") or []),
        # Earlier versions saved Genie Code's fixes as suggestions for a person, not applied.
        "genie_suggested": len(summary.get("genie_drafts") or []),
        "matched_before": matched_before,
        "matched_after": matched_after,
        "genie_note": summary.get("genie_note"),
    }
    entry["summary"] = describe(entry)
    return entry


def describe(entry: dict[str, Any]) -> str:
    """The run in one plain sentence."""
    if entry.get("status") == "STARTED":
        return "No result recorded: the run is still going, or it stopped before finishing. Open the Job run to see."
    if entry.get("rolled_back"):
        broke = ", ".join(entry.get("stopped_matching") or [])
        what = (f"{broke} stopped matching" if broke and entry.get("rollback_reason") == "NUMBER_REGRESSION"
                else f"{broke} stopped working" if broke else "a measure that worked before broke")
        return f"Undone: {what}, so the Metric View was put back."
    if entry.get("mode") == "automatic":
        outcome = _AUTOMATIC_OUTCOME.get(str(entry.get("status")), str(entry.get("status") or "").replace("_", " ").lower())
        text = f"{outcome[:1].upper()}{outcome[1:]}."
    else:
        parts = []
        if entry.get("edits_applied"):
            parts.append(f"applied {entry['edits_applied']} edit(s)")
        if entry.get("genie_asked"):
            parts.append(f"Genie Code changed fields for {entry.get('genie_built') or 0} of {entry['genie_asked']} request(s)")
        elif entry.get("genie_suggested"):
            parts.append(f"Genie Code suggested fixes for {entry['genie_suggested']} request(s); suggestions were not applied")
        joined = ", ".join(parts)
        text = (joined[:1].upper() + joined[1:] if parts else "Nothing to apply") + "."
    before, after = entry.get("matched_before"), entry.get("matched_after")
    if after is not None:
        text += f" {after} measures match" + (f" (was {before})." if before is not None and before != after else ".")
    return text


def load_history(internal_path: str | Path) -> dict[str, Any] | None:
    path = Path(internal_path) / "repair" / HISTORY_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _json(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def requesters(decisions: dict[str, Any] | None) -> dict[str, str]:
    """Who asked for each Repair and recheck, by its attempt folder, from the runs people's decisions record."""
    found = {}
    for decision in (decisions or {}).get("decisions") or []:
        for key in ("applied_by_run", "reverted_by_run"):
            run = decision.get(key) or {}
            if run.get("attempt_dir") and run.get("requested_by"):
                found[str(run["attempt_dir"])] = str(run["requested_by"])
    return found


def saved_runs(internal_path: str | Path, job_url_for: Any, requested_by: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """The runs the group has, from their saved summaries, oldest first. job_url_for(run id) is its link (or None);
    requested_by (requesters) says who asked for a run whose summary does not."""
    runs = []
    for summary_path in sorted((Path(internal_path) / "repair" / "runs").glob("*/attempt-*/summary.json")):
        summary = _json(summary_path) or {}
        attempt = summary_path.parent
        finished = datetime.fromtimestamp(summary_path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
        before = _json(attempt / "parity-before.json")
        # A run that was undone, or changed nothing, leaves the numbers as they were before it.
        after = None if summary.get("rolled_back") else _json(attempt / "parity-after.json")
        if not summary.get("requested_by") and (requested_by or {}).get(str(attempt)):
            summary = {**summary, "requested_by": requested_by[str(attempt)]}
        runs.append(history_entry(
            summary, attempt_dir=str(attempt), job_run_id=attempt.parent.name, job_url=job_url_for(attempt.parent.name),
            finished_at=summary.get("finished_at") or finished,
            matched_before=matched_count(before), matched_after=matched_count(after or before),
        ))
    return sorted(runs, key=lambda entry: entry["finished_at"])


def _when(run: dict[str, Any]) -> str:
    return str(run.get("finished_at") or run.get("started_at") or "")


def record_run(
    internal_path: str | Path, entry: dict[str, Any], job_url_for: Any, requested_by: dict[str, str] | None = None
) -> dict[str, Any]:
    """Add this run to the group's history, with any saved run it lacks; it replaces the entry the App wrote when it
    started the run. Returns the history."""
    history = load_history(internal_path) or {"schema_version": "1.0", "runs": []}
    runs = list(history.get("runs") or [])
    known = {run.get("attempt_dir") for run in runs}
    runs += [run for run in saved_runs(internal_path, job_url_for, requested_by) if run["attempt_dir"] not in known]
    replaced = [
        run for run in runs if run.get("attempt_dir") == entry["attempt_dir"]
        or (run.get("status") == "STARTED" and run.get("job_run_id") == entry["job_run_id"])
    ]
    started = next((run["started_at"] for run in replaced if run.get("started_at")), None)
    runs = [run for run in runs if run not in replaced] + [{**entry, **({"started_at": started} if started else {})}]
    history = {**history, "runs": sorted(runs, key=_when)}
    path = Path(internal_path) / "repair" / HISTORY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(history, indent=2) + "\n", encoding="utf-8")
    return history


def history_for_report(history: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The runs as the report shows them: newest first, each with its sentence."""
    return [{**run, "summary": describe(run)} for run in reversed((history or {}).get("runs") or [])]
