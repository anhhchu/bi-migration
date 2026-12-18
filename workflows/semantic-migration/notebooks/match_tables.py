# Databricks notebook source
import json
from pathlib import Path

import yaml
from databricks.sdk import WorkspaceClient

from datasource_semantic_migration.artifacts import write_json_artifact
from datasource_semantic_migration.ir_index import consolidate_datasource_ir_index
from datasource_semantic_migration.notebook_results import format_notebook_result, render_volume_links_html
from datasource_semantic_migration.table_mapping import TABLE_LIST_FILE, normalized_mapping_path
from datasource_semantic_migration.table_matching import match_summary_text, run_table_matching
from datasource_semantic_migration.unity_catalog import UnityCatalog


for widget_name in ("manifest_path", "inventory_path"):
    dbutils.widgets.text(widget_name, "")

inventory_path = Path(dbutils.widgets.get("inventory_path"))
inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
internal_root = inventory_path.parent.parent
datasource_ir_index = consolidate_datasource_ir_index(
    inventory=inventory,
    inventory_path=inventory_path.as_posix(),
    ir_root=internal_root / "ir",
)
datasource_irs = [
    json.loads(Path(item["output_path"]).read_text(encoding="utf-8")) for item in datasource_ir_index["datasources"]
]
# The detailed rows the first task read; the tables found here are added to the same file, which later steps read.
mapping_path = normalized_mapping_path(internal_root, [item["path"] for item in inventory["mapping_files"]])
mapping = yaml.safe_load(mapping_path.read_text(encoding="utf-8")) or {}
mapping.setdefault("version", "1.0")
mapping.setdefault("table_mappings", [])
mapping.setdefault("relationships", [])
table_list_path = internal_root / TABLE_LIST_FILE
table_list = (
    json.loads(table_list_path.read_text(encoding="utf-8"))
    if table_list_path.is_file()
    else {"lines": [], "schemas": [], "tables": [], "ignored": [], "notes": []}
)
mapping, evidence = run_table_matching(
    datasource_irs=datasource_irs,
    table_list=table_list,
    mapping=mapping,
    catalog=UnityCatalog(client := WorkspaceClient()),
    # Custom SQL that read Databricks tables in another workspace is flagged: the same name here may hold other data.
    workspace_host=client.config.host,
)
matches_path = write_json_artifact(evidence, internal_root / "table-matching" / "matches.json")
# No datasource's tables found: grouping goes on (it reads the Tableau files), and step 2 asks for each
# datasource's tables. A table list that names nothing usable stopped the run already, in the first task.
no_tables_found = not mapping["table_mappings"]
if no_tables_found:
    print(
        f"Notice: no datasource's tables were found ({match_summary_text(evidence)}). Searched "
        f"{', '.join(evidence['searched_schemas'] + evidence['listed_tables']) or 'nothing'}. Grouping continues; "
        "step 2 asks for each datasource's tables. To find them here, list the schemas or tables that hold the data, "
        "or pair a datasource with its tables on one line, and propose again."
    )
mapping_path.write_text(yaml.safe_dump(mapping, sort_keys=False), encoding="utf-8")
for match in evidence["datasources"]:
    tables = ", ".join(table["table"] for table in match["tables"]) or "no tables"
    print(f"{match['datasource_name']}: {match['outcome']} ({tables}). {match['reason']}")

result = {
    "summary": match_summary_text(evidence),
    "candidate_table_count": evidence["candidate_count"],
    "matches_path": str(matches_path),
    "mapping_path": mapping_path.as_posix(),
    "no_tables_found": no_tables_found,
}
print("\n=== Match Tables ===")
print(format_notebook_result(result))
displayHTML(render_volume_links_html(result))
dbutils.notebook.exit(format_notebook_result(result))
