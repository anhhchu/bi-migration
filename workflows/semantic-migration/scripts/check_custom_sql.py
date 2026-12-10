"""Check, on your own machine, how a Propose run reads the custom SQL in a folder of Tableau files.

It runs the workflow's own discovery and parsing, which unzip only the .tds/.twb definitions of a package
(extracts are listed, never opened). It prints counts and reasons only, never table, column, or file names, so
it can run on a customer's files. Nothing is written outside a temporary folder.

    uv run python scripts/check_custom_sql.py ~/tableau/datasources
"""

from __future__ import annotations

import argparse
import json
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from datasource_semantic_migration.sources.tableau.discovery import discover_inputs
from datasource_semantic_migration.sources.tableau.parser import write_asset_ir_result


def summarize(datasource_irs: list[dict[str, Any]]) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    dialects: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    for ir in datasource_irs:
        reads = [relation["custom_sql_read"] for relation in ir["relations"] if relation.get("custom_sql_read")]
        counts["datasources"] += 1
        if not reads:
            continue
        counts["datasources with custom SQL"] += 1
        for read in reads:
            counts["custom SQL relations"] += 1
            dialects[f"{read.get('connection_class')} -> {read.get('dialect')} (case {read.get('case')})"] += 1
            counts["relations with tables found"] += bool(read.get("readable") and read.get("tables"))
            counts["relations reading temp tables"] += bool(read.get("temp_tables"))
            counts["temp tables read"] += len(read.get("temp_tables") or [])
            counts["temp tables built in the Initial SQL"] += sum(
                1 for item in read.get("temp_tables") or [] if item.get("built")
            )
            counts["relations with parameters"] += bool(read.get("parameters"))
            counts["Initial SQL statements not read"] += len(read.get("initial_sql_errors") or [])
            columns = read.get("columns") or []
            counts["output columns"] += len(columns)
            counts["output columns traced to a table column"] += sum(1 for column in columns if column.get("reads"))
            kinds.update(column.get("kind") or "unknown" for column in columns)
            if read.get("error"):
                reason = str(read["error"]).split(":")[0]
                reasons[reason if len(reason) < 90 else reason[:90] + "…"] += 1
    return {"counts": dict(counts), "dialects": dict(dialects), "column_kinds": dict(kinds), "reasons": dict(reasons)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("datasources", type=Path, help="Folder of .tds, .tdsx, .twb, or .twbx files")
    parser.add_argument("--json", action="store_true", help="Print the summary as JSON")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        inventory = discover_inputs(
            datasources_path=args.datasources, mappings_path=work / "no-mappings", extraction_root=work / "extracted",
            workflow_run_id="local-custom-sql-check",
        )
        datasource_irs = []
        for index, asset in enumerate(inventory["assets"]):
            if asset.get("duplicate_of") is not None:  # an exact copy of another file is read once
                continue
            result = write_asset_ir_result(inventory=inventory, asset_index=index, ir_root=work / "ir")
            datasource_irs.extend(
                json.loads(Path(item["output_path"]).read_text(encoding="utf-8")) for item in result["datasources"]
            )
    summary = summarize(datasource_irs)
    if args.json:
        print(json.dumps(summary, indent=2))
        return
    for title, values in summary.items():
        print(f"\n{title.replace('_', ' ').capitalize()}:")
        for key, value in values.items():
            print(f"  {value:6}  {key}")


if __name__ == "__main__":
    main()
