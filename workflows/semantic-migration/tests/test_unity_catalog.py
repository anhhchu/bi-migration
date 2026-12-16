import pytest

from datasource_semantic_migration.unity_catalog import UnityCatalog


class NotFound(Exception):
    pass


class FakeApi:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def do(self, method, path, query=None):
        self.calls.append((method, path, dict(query or {})))
        answer = self.answers.get((path, (query or {}).get("page_token")))
        if answer is None:
            raise NotFound(f"TABLE_DOES_NOT_EXIST: {path}")
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeClient:
    def __init__(self, answers):
        self.api_client = FakeApi(answers)


def table(name, table_type="MANAGED", columns=("id",)):
    catalog, schema, short = name.split(".")
    return {"full_name": name, "name": short, "catalog_name": catalog, "schema_name": schema, "table_type": table_type,
            "columns": [{"name": column, "type_text": "string"} for column in columns]}


def test_a_metric_view_keeps_its_table_type_whatever_the_sdk_version():
    client = FakeClient({("/api/2.1/unity-catalog/tables/main.hr.workforce_metrics", None): table("main.hr.workforce_metrics", "METRIC_VIEW")})

    record = UnityCatalog(client).get_table("main.hr.workforce_metrics")

    assert record["table_type"] == "METRIC_VIEW"
    assert record["schema"] == "main.hr"


def test_listing_a_schema_reads_every_page_and_missing_names_are_not_found():
    tables = "/api/2.1/unity-catalog/tables"
    client = FakeClient({
        (tables, None): {"tables": [table("main.hr.employees")], "next_page_token": "p2"},
        (tables, "p2"): {"tables": [table("main.hr.stores", columns=("store_id", "city"))]},
        ("/api/2.1/unity-catalog/schemas/main.hr", None): {"full_name": "main.hr"},
    })
    catalog = UnityCatalog(client)

    assert [record["table"] for record in catalog.list_tables("main.hr")] == ["main.hr.employees", "main.hr.stores"]
    assert client.api_client.calls[0][2]["catalog_name"] == "main"
    assert catalog.schema_exists("main.hr") is True
    assert catalog.schema_exists("main.nope") is False
    assert catalog.get_table("main.hr.nope") is None
    assert catalog.table_exists("`main`.`hr`.nope") is False


def test_other_errors_are_not_taken_for_a_missing_table():
    client = FakeClient({("/api/2.1/unity-catalog/tables/main.hr.employees", None): RuntimeError("connection reset")})

    with pytest.raises(RuntimeError, match="connection reset"):
        UnityCatalog(client).get_table("main.hr.employees")


def test_a_column_check_reads_each_table_once():
    client = FakeClient({("/api/2.1/unity-catalog/tables/main.gold.ledger", None): table("main.gold.ledger", columns=("Net_Amount", "id"))})
    catalog = UnityCatalog(client)

    assert catalog.column_exists("main.gold.ledger", "net_amount") is True
    assert catalog.column_exists("main.gold.ledger", "margin") is False
    assert catalog.column_exists("main.gold.missing", "x") is False
    assert len([call for call in client.api_client.calls if call[1].endswith("main.gold.ledger")]) == 1
