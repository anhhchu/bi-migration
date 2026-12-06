"""Preview, on your own machine, how a Propose run reads a table list and finds each datasource's tables.

It runs the workflow's own code: discovery, the table list check, datasource parsing, and table matching, against
your Unity Catalog metadata through the Databricks CLI (read-only: table and schema metadata, no data, no compute).
Nothing is written to the workspace. Grouping, the Metric View build, and the number check need a real Propose run.

    uv run python scripts/preview_table_matching.py --profile DEFAULT \\
        --datasources ~/tableau/datasources --mappings ~/tableau/mappings/databricks-tables.txt \\
        --exclude-schema main.bi_migration --exclude-schema main.bi_migration_staging
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from datasource_semantic_migration.sources.tableau.discovery import discover_inputs
from datasource_semantic_migration.sources.tableau.parser import write_asset_ir_result
from datasource_semantic_migration.table_mapping import TABLE_LIST_FILE, check_table_mappings, problem_text
from datasource_semantic_migration.table_matching import OUTCOME_LABELS, match_summary_text, run_table_matching
from datasource_semantic_migration.unity_catalog import _plain


class CliCatalog:
    """The ``UnityCatalog`` lookups, answered by the Databricks CLI."""

    def __init__(self, profile: str) -> None:
        self.profile = profile

    def _cli(self, *args: str) -> Any:
        done = subprocess.run(
            ["databricks", *args, "--profile", self.profile, "-o", "json"], capture_output=True, text=True, check=False
        )
        return json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else None

    @staticmethod
    def _record(info: dict[str, Any]) -> dict[str, Any]:
        constraints = info.get("table_constraints") or []
        primary = next(
            (item["primary_key_constraint"].get("child_columns") or [] for item in constraints if item.get("primary_key_constraint")),
            [],
        )
        return {
            "table": info["full_name"],
            "name": info["name"],
            "schema": f"{info['catalog_name']}.{info['schema_name']}",
            "table_type": info.get("table_type"),
            "comment": info.get("comment"),
            "columns": [{"name": column["name"], "type": column.get("type_text")} for column in info.get("columns") or []],
            "primary_key": primary,
            "foreign_keys": [],
        }

    def get_table(self, name: str) -> dict[str, Any] | None:
        info = self._cli("tables", "get", _plain(name))
        return self._record(info) if info else None

    def table_exists(self, name: str) -> bool:
        return self.get_table(name) is not None

    def schema_exists(self, name: str) -> bool:
        return self._cli("schemas", "get", _plain(name)) is not None

    def list_tables(self, schema: str) -> list[dict[str, Any]]:
        catalog_name, schema_name = _plain(schema).split(".", 1)
        return [self._record(info) for info in self._cli("tables", "list", catalog_name, schema_name) or []]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", required=True, help="Databricks CLI profile")
    parser.add_argument("--datasources", required=True, type=Path, help="Folder with .tds, .tdsx, .twb, .twbx files")
    parser.add_argument("--mappings", required=True, type=Path, help="Table list file, or a folder of them")
    parser.add_argument(
        "--exclude-schema", action="append", default=[],
        help="A schema never searched, as catalog.schema: the workflow's Metric View and staging schemas",
    )
    parser.add_argument("--work", type=Path, help="Folder for parsed files (default: a temporary folder)")
    args = parser.parse_args()

    work = args.work or Path(tempfile.mkdtemp(prefix="table-matching-preview-"))
    inventory = discover_inputs(
        datasources_path=args.datasources, mappings_path=args.mappings, extraction_root=work / "extracted",
        workflow_run_id="local-preview",
    )
    catalog = CliCatalog(args.profile)
    check = check_table_mappings(
        [item["path"] for item in inventory["mapping_files"]],
        mappings_path=str(args.mappings),
        internal_root=work,
        table_exists=catalog.table_exists,
        schema_exists=catalog.schema_exists,
        excluded_schemas=args.exclude_schema,
    )
    print(f"Table list: {len(check['listed_schemas'])} schemas and {len(check['listed_tables'])} tables to search; "
          f"{check['row_count']} detailed mapping rows")
    for problem in check["skipped"]:
        print(f"  Left out: {problem_text(problem)}")

    datasource_irs = []
    for index, _ in enumerate(inventory["assets"]):
        result = write_asset_ir_result(inventory=inventory, asset_index=index, ir_root=work / "ir")
        datasource_irs.extend(json.loads(Path(item["output_path"]).read_text(encoding="utf-8")) for item in result["datasources"])
    import yaml

    mapping = yaml.safe_load((work / "table-mapping.normalized.yaml").read_text(encoding="utf-8"))
    _, evidence = run_table_matching(
        datasource_irs=datasource_irs,
        table_list=json.loads((work / TABLE_LIST_FILE).read_text(encoding="utf-8")),
        mapping=mapping,
        catalog=catalog,
    )
    print(f"\n{match_summary_text(evidence)}; {evidence['candidate_count']} candidate tables\n")
    order = list(OUTCOME_LABELS)
    for match in sorted(evidence["datasources"], key=lambda item: (order.index(item["outcome"]), str(item["datasource_name"]))):
        print(f"{OUTCOME_LABELS[match['outcome']]}: {match['datasource_name']} "
              f"({match.get('covered_count', 0)} of {match['column_count']} columns found)")
        for table in match["tables"]:
            print(f"    {table['table']}  ({table['how']}; {', '.join(table['columns'][:6])}{' …' if len(table['columns']) > 6 else ''})")
        for alternative in match["alternatives"][:3]:
            print(f"    also possible instead of {alternative['instead_of']}: {alternative['table']}")
    (work / "matches.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(f"\nFull evidence: {work / 'matches.json'}")


if __name__ == "__main__":
    main()
