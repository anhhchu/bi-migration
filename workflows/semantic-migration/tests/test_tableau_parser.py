from __future__ import annotations

import json
import shutil
from pathlib import Path

from datasource_semantic_migration.artifacts import sha256_file
from datasource_semantic_migration.sources.tableau.discovery import discover_inputs
from datasource_semantic_migration.ir_index import consolidate_datasource_ir_index
from datasource_semantic_migration.sources.tableau.parser import parse_tableau_datasource, write_asset_ir_result
from sample_files import sample_file


def _root() -> Path:
    return Path(__file__).resolve().parents[1]


def _parse(path: Path):
    content_hash = sha256_file(path)
    return parse_tableau_datasource(
        tds_path=path,
        source_path=f"/Volumes/main/bi_migration/tableau_datasources/datasources/{path.name}",
        document_path=path.name,
        workflow_run_id="run-123",
        package_hash=content_hash,
        datasource_id="datasource-123",
        created_at="2026-11-22T00:00:00Z",
        inventory_hash="0" * 64,
    )


def test_superstore_parser_preserves_datasource_semantics():
    ir = _parse(sample_file("Superstore.tds"))

    assert ir["datasource_name"] == "Sample - Superstore"
    assert ir["source_system"] == "tableau"
    assert ir["source_version"]
    assert len(ir["connections"]) == 2
    assert [relation["name"] for relation in ir["relations"]] == ["Orders", "People", "Returns"]
    assert len(ir["relationships"]) == 2
    assert len(ir["fields"]) == 26
    assert len(ir["calculations"]) == 10
    assert len(ir["parameters"]) == 2
    assert ir["warnings"] == []

    profit_ratio = next(item for item in ir["calculations"] if item["name"] == "Profit Ratio")
    assert profit_ratio["formula"] == "sum([Profit])/sum([Sales])"
    order_people = ir["relationships"][0]
    assert order_people["expression"]["children"] == [
        {"operator": "[Region]"},
        {"operator": "[Region (People)]"},
    ]


def test_parser_handles_physical_relation_without_object_graph():
    ir = _parse(_root() / "tests" / "fixtures" / "minimal" / "input" / "datasources" / "orders.tds")

    assert ir["datasource_name"] == "Orders"
    assert len(ir["relations"]) == 1
    assert ir["relations"][0]["table"] == "[LEGACY_DW].[SALES].[ORDERS]"
    assert [field["remote_name"] for field in ir["fields"]] == ["ORDER_ID", "SALES"]
    assert ir["calculations"][0]["name"] == "Profit Ratio"


def test_parser_preserves_join_tree(tmp_path):
    source = tmp_path / "joined.tds"
    source.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<datasource caption="Joined Orders">
  <connection class="snowflake">
    <relation type="join" join="left">
      <clause type="join"><expression op="="><expression op="[Orders].[Customer ID]"/><expression op="[Customers].[Customer ID]"/></expression></clause>
      <relation type="table" name="Orders" table="[ORDERS]"/>
      <relation type="table" name="Customers" table="[CUSTOMERS]"/>
    </relation>
  </connection>
</datasource>
""",
        encoding="utf-8",
    )

    ir = _parse(source)

    assert len(ir["relations"]) == 3
    assert ir["relations"][0]["relation_type"] == "join"
    assert ir["relations"][0]["join_type"] == "left"
    assert len(ir["relations"][0]["children"]) == 2
    assert ir["relations"][0]["clauses"][0]["expression"]["operator"] == "="


def test_parser_keeps_the_datasource_week_start(tmp_path):
    source = tmp_path / "weeks.tds"
    source.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<datasource caption="Visits">
  <connection class="textscan"><relation type="table" name="Visits.csv" table="[Visits#csv]"/></connection>
  <date-options start-of-week="monday" />
</datasource>
""",
        encoding="utf-8",
    )
    assert _parse(source)["metadata"]["start_of_week"] == "monday"
    (tmp_path / "plain.tds").write_text(source.read_text().replace('<date-options start-of-week="monday" />', ""), encoding="utf-8")
    assert _parse(tmp_path / "plain.tds")["metadata"]["start_of_week"] is None


def test_asset_parse_and_index_are_deterministic(tmp_path):
    datasources = tmp_path / "datasources"
    datasources.mkdir()
    shutil.copy2(sample_file("Superstore.tds"), datasources / "Superstore.tds")
    inventory = discover_inputs(
        datasources_path=datasources,
        mappings_path=tmp_path / "mappings",
        extraction_root=tmp_path / "extracted",
        workflow_run_id="run-123",
        created_at="2026-11-22T00:00:00Z",
    )
    inventory["assets"][0]["source_path"] = (
        "/Volumes/main/bi_migration/tableau_datasources/datasources/Superstore.tds"
    )
    ir_root = tmp_path / "ir"

    first = write_asset_ir_result(inventory=inventory, asset_index=0, ir_root=ir_root)
    second = write_asset_ir_result(inventory=inventory, asset_index=0, ir_root=ir_root)
    assert first == second

    inventory_path = "/Volumes/main/bi_migration/semantic_workflows/runs/run-123/_internal/inventory/input-inventory.json"
    index = consolidate_datasource_ir_index(
        inventory=inventory,
        inventory_path=inventory_path,
        ir_root=ir_root,
    )
    assert index["summary"]["datasource_count"] == 1
    assert index["summary"]["relationship_count"] == 2
    assert json.loads(Path(index["datasources"][0]["output_path"]).read_text())["datasource_name"] == (
        "Sample - Superstore"
    )


CUSTOM_SQL_TDS = """<?xml version="1.0" encoding="utf-8"?>
<datasource caption="Store Sales">
  <connection class="federated">
    <named-connections>
      <named-connection caption="warehouse" name="sqlserver.1">
        <connection class="azure_sql_dw" dbname="SalesDW" server="dw.example.net"
          one-time-sql="SELECT o.StoreID AS store_id, o.NetAmountUSD AS net INTO #orders FROM sales.OrderLine o" />
      </named-connection>
    </named-connections>
    <relation type="join" join="inner">
      <clause type="join"><expression op="="><expression op="[Net Orders].[store_id]"/><expression op="[Stores].[StoreID]"/></expression></clause>
      <relation connection="sqlserver.1" name="Net Orders" type="text">SELECT * FROM #orders WHERE net &gt;&gt; 0 AND store_id &lt;&lt;&gt;&gt; &lt;[Parameters].[Store]&gt;</relation>
      <relation connection="sqlserver.1" name="Stores" table="[ref].[Store]" type="table" />
    </relation>
  </connection>
</datasource>
"""


def test_parser_reads_custom_sql_through_its_initial_sql(tmp_path):
    source = tmp_path / "custom-sql.tds"
    source.write_text(CUSTOM_SQL_TDS, encoding="utf-8")

    ir = _parse(source)

    custom = next(relation for relation in ir["relations"] if relation["relation_type"] == "text")
    read = custom["custom_sql_read"]
    assert read["dialect"] == "tsql" and read["case"] == "B"
    assert read["sql"] == "SELECT * FROM #orders WHERE net > 0 AND store_id <> <[Parameters].[Store]>"
    assert read["tables"] == ["SalesDW.sales.OrderLine"]
    assert read["temp_tables"][0]["name"] == "#orders"
    assert read["parameters"][0]["parameter"] == "Store"
    assert {column["name"]: column["kind"] for column in read["columns"]} == {"store_id": "renamed", "net": "renamed"}
    plain = next(relation for relation in ir["relations"] if relation["relation_type"] == "table")
    assert "custom_sql_read" not in plain


def test_a_datasource_without_a_caption_is_named_after_its_file_not_its_database_server(tmp_path):
    source = tmp_path / "Portfolio Holdings.tds"
    source.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<datasource formatted-name="federated.0abc" inline="true" version="18.1">
  <connection class="federated">
    <named-connections>
      <named-connection caption="dw-prod.database.windows.net" name="sqlserver.1">
        <connection class="sqlserver" dbname="SalesDW" server="dw-prod.database.windows.net" />
      </named-connection>
    </named-connections>
    <relation connection="sqlserver.1" name="Orders" table="[dbo].[Orders]" type="table" />
  </connection>
</datasource>
""",
        encoding="utf-8",
    )
    packaged = parse_tableau_datasource(
        tds_path=source, source_path="/Volumes/main/bi/uploads/demo/datasources/Holdings Extract.tdsx",
        document_path="Portfolio Holdings.tds", workflow_run_id="run-1", package_hash="h", datasource_id="ds-1",
        created_at="2026-12-16T00:00:00Z", inventory_hash="0" * 64,
    )

    assert _parse(source)["datasource_name"] == "Portfolio Holdings"
    assert packaged["datasource_name"] == "Holdings Extract"


def test_a_server_alias_or_host_and_port_is_not_a_name_but_a_chosen_connection_name_is():
    from datasource_semantic_migration.sources.tableau.parser import _is_server_caption

    server = "dw-eastus2-prd.database.windows.net"
    assert _is_server_caption(server, server)
    assert _is_server_caption("dw-prd", server)
    assert _is_server_caption("sqldb-prd-im,17001", server)
    assert not _is_server_caption("Sales DW", server)
    assert not _is_server_caption("SalesDW", server)
    assert not _is_server_caption("Sample - Superstore", "")


def _record(name: str, parent: str) -> str:
    return (f"<metadata-record class='column'><remote-name>{name}</remote-name><local-name>[{name}]</local-name>"
            f"<parent-name>[{parent}]</parent-name><local-type>real</local-type><aggregation>Sum</aggregation>"
            "</metadata-record>")


def test_one_field_per_tableau_field_with_its_caption_and_the_extracts_copy_left_out(tmp_path):
    from datasource_semantic_migration.sources.tableau.metric_compiler import compile_metric_ir

    path = tmp_path / "Usage.tds"
    path.write_text(
        f"""<?xml version='1.0' encoding='utf-8' ?>
<datasource caption='Usage'>
  <connection class='federated'>
    <named-connections><named-connection name='c1'><connection class='databricks' dbname='system' /></named-connection></named-connections>
    <relation connection='c1' name='Custom SQL Query' type='text'>SELECT u.usage_usd, u.dbus FROM system.billing.usage u</relation>
    <metadata-records>{_record('usage_usd', 'Custom SQL Query')}{_record('dbus', 'Custom SQL Query')}</metadata-records>
  </connection>
  <extract enabled='true'><connection class='hyper' dbname='Data/x.hyper'>
    <relation name='Extract' table='[Extract].[Extract]' type='table' />
    <metadata-records>{_record('usage_usd', 'Extract')}{_record('dbus', 'Extract')}{_record('extract_only', 'Extract')}</metadata-records>
  </connection></extract>
  <column caption='Usage USD' datatype='real' name='[usage_usd]' role='measure' type='quantitative' />
  <column datatype='real' name='[dbus]' role='measure' type='quantitative' />
</datasource>
""",
        encoding="utf-8",
    )

    ir = _parse(path)
    fields = {field["name"]: field for field in ir["fields"] if field["kind"] == "physical"}

    # The extract repeats usage_usd and dbus: each is one field, from the custom SQL; a field only the extract has stays.
    assert sorted(fields) == ["dbus", "extract_only", "usage_usd"]
    assert fields["usage_usd"]["relation_name"] == "Custom SQL Query"
    assert fields["extract_only"]["relation_name"] == "Extract"
    # The caption is the name people see; the remote name stays the column's name in the source.
    assert (fields["usage_usd"]["caption"], fields["usage_usd"]["remote_name"]) == ("Usage USD", "usage_usd")
    assert fields["dbus"]["caption"] is None
    measures = {item["field_name"]: item["display_name"] for item in compile_metric_ir(ir)["measures"]}
    assert measures["usage_usd"] == "Usage USD" and measures["dbus"] == "dbus"


def test_a_field_filed_under_its_objects_id_belongs_to_that_objects_custom_sql(tmp_path):
    path = tmp_path / "Interactions.tds"
    path.write_text(
        f"""<?xml version='1.0' encoding='utf-8' ?>
<datasource caption='Interactions'>
  <connection class='federated'>
    <named-connections><named-connection name='c1'><connection class='postgres' dbname='crm' /></named-connection></named-connections>
    <metadata-records>{_record('country_code', 'CustomSQL_3217ABC')}{_record('region', 'region')}</metadata-records>
  </connection>
  <object-graph><objects>
    <object caption='Custom SQL Query' id='CustomSQL_3217ABC'><properties context=''>
      <relation connection='c1' name='Custom SQL Query' type='text'>SELECT c.country_code FROM public.country c</relation>
    </properties></object>
    <object caption='region' id='region_9F1'><properties context=''>
      <relation connection='c1' name='region' table='[public].[region]' type='table' />
    </properties></object>
  </objects></object-graph>
</datasource>
""",
        encoding="utf-8",
    )

    fields = {field["name"]: field for field in _parse(path)["fields"] if field["kind"] == "physical"}

    assert fields["country_code"]["relation_name"] == "Custom SQL Query"
    assert fields["region"]["relation_name"] == "region"
