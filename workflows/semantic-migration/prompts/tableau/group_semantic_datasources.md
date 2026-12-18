# Group Tableau Datasources — Genie Code Prompt

You are running unattended in a Lakeflow Job. Group Tableau TDS/TDSX datasources into coherent
business semantic domains. Do not create or modify dashboards, Metric Views, Genie Agents,
tables, mappings, or source files.

- Deterministic grouping request: `{{grouping_request_path}}`
- Required grouping proposal: `{{grouping_result_path}}`

Read the request, every referenced Datasource IR and Metric IR document, and the source TDS/TDSX
packages when the parsed evidence is ambiguous. Deterministic similarity scores are supporting
evidence only; do not treat them as the grouping decision.

Group by shared business subject, entities, measures, relationships, and source lineage. Each
datasource's `tables_read` lists the tables it reads, each with the Databricks tables found for it
and how they are known. Tables named in the user's mapping or table list (`mapping`, `given`), or in
the datasource's own Databricks custom SQL (`named_in_sql`), are strong evidence of shared data;
tables found by matching (`found`) support it; tables still waiting for a choice (`needs_choice`)
and tables that only add labels, such as dates or currencies, say little. A datasource without tables is still a business datasource and a primary member.
Datasources may belong together when they read different tables, such as POS and web transactions
or several Superstore workbooks sharing the same business domain.

Some datasources are built on custom SQL. A custom SQL relation is named `Custom SQL Query` or with
a label its author typed; the name says nothing about the data, and two datasources sharing it
share nothing. `tables_read` includes the tables a custom SQL reads directly (`custom_sql`) or
through temp tables that the connection's Initial SQL builds (`temp_table`), and `custom_sql` lists
each query's tables, temp tables, and parameters. Datasources that read the same tables share data.
Copies of one query, which share a `query_id`, are strong evidence. When a custom SQL could not be
read (`readable` is false), judge from its fields and the SQL text in the Datasource IR.

Datasources that read different tables still belong together when they share a subject: one Metric
View can join or combine their tables. Only one case keeps datasources of one subject apart, because
one Metric View could not return both sets of rows from one table: a custom SQL whose `rows` show
that it aggregates (`groups_by`), filters (`filters`, also through temp tables), or keeps `distinct`
or `limit` rows, and another datasource that reads one of the same tables, either as it is or
through a query with other `rows`. Put those two in separate groups, unless they read the same query
(the same `query_id`), and say so in the rationale's first sentence, for example "Daily cost per SKU
for one week is kept apart from the usage records it is summed from." A custom SQL's `rows` say
nothing against grouping it with datasources that read none of its tables.

Never use internal Tableau identifiers such as `federated.*`, `Clipboard_*`, `DATA`, or `Menu`
as group names.
Treat approved `business_domains` and `mapping_display_names` as authoritative business context.
Tableau datasource captions are technical identifiers and may be misleading; preserve them for
matching, but do not infer a business domain from the caption when approved context contradicts it.

For each business group provide a concise `display_name`, `domain`, primary
`member_datasource_ids`, optional `helper_datasource_ids`, a specific `rationale`, and confidence
from 0 to 1. Begin the `rationale` with one plain sentence a business reader understands, without
table or column names, because step 2 shows it to the person who places the datasource; then give
the evidence. Navigation, annotation, clipboard, menu, scaffold, and display-only datasources must
be attached as helpers when clearly associated with a business group or listed under
`ungrouped_datasources` with classification `UI_HELPER`. Never make a helper a primary member.

Write JSON atomically to `{{grouping_result_path}}` with exactly this top-level structure:

```json
{
  "schema_version": "1.0",
  "status": "COMPLETE",
  "groups": [
    {
      "display_name": "Readable business domain",
      "domain": "Business domain",
      "member_datasource_ids": ["..."],
      "helper_datasource_ids": ["..."],
      "rationale": "Why these sources belong together",
      "confidence": 0.95
    }
  ],
  "ungrouped_datasources": [
    {
      "datasource_id": "...",
      "classification": "UI_HELPER",
      "reason": "Why this source should not create a semantic asset"
    }
  ]
}
```

Every datasource ID in the request must appear at most once, as a primary member, attached helper,
or ungrouped UI helper. Every business datasource must be a primary member. When you cannot tell
which group a datasource belongs to, leave it out of the proposal rather than inventing a group:
a person places it in the review. Write the proposal even when some datasources are left out.
