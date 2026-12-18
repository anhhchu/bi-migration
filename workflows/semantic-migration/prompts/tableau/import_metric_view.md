# Import Tableau Datasource Metric View — Genie Code Prompt

You are running unattended in a Lakeflow Job. Use `/importBI` in semantic-only mode.

- Group manifest: `{{group_manifest_path}}`
- Approved mapping: `{{mapping_path}}`
- Deterministic target profile: `{{target_profile_path}}`
- Metric View to create or replace: `{{metric_view_fqn}}`
- Required result artifact: `{{importbi_result_path}}`
- SQL warehouse: `{{warehouse_id}}`
- Report digest: `{{report_digest_path}}`
- Business questions output: `{{business_questions_path}}`

Read the group manifest, mapping, target profile, Datasource IR, and Metric IR paths declared in the manifest. Create or replace exactly the requested Unity Catalog Metric View. Do not create or modify dashboards or Genie Agents. Write only the two output files named above; save no other file, such as a copy of the Metric View YAML. Use only physical target tables declared in the approved mapping; never substitute compatibility views or unrelated tables.

A mapping entry's `columns` map columns of its Tableau table to columns of its Databricks table, and a person approved them: read each listed Tableau column from exactly that Databricks column, never another. A mapping entry's `unit_conversions` give the expression that computes a field from its table. Pair the remaining columns yourself.

Many mapping entries name only the tables, found from the user's table list: the Databricks tables may split a Tableau table (order lines, customers, products) or keep it at another grain, such as a versioned table with one row per recorded change. Decide the columns, the joins, and how to reach the Tableau grain yourself (for example, keep only current rows of a versioned table). The target profile's `matching_hints` say which Tableau columns were found by name in which table and which tables look versioned; they are hints, not a mapping, so check them against the columns. Its `user_notes` are the user's own words about the data (for example "amounts are in cents"): follow them.

A field's `caption` in the Datasource IR is the name a person gave it in Tableau, and the Metric IR's `display_name` uses it: name the dimension or measure after the `display_name`, and read the field from its column in the source (its `remote_name`, the original column name coming from the underlying database or data source).

Some datasources are built on custom SQL. The target profile's `custom_sql` lists each custom SQL relation: its SQL as Tableau runs it (`sql`), its `dialect`, its parameter markers (`<[Parameters].[Start Date]>`, with the parameter each stands for), the connection's `initial_sql` and the `temp_tables` it builds, each table the SQL reads with the Databricks tables chosen for it (`tables[].databricks_tables`), and where each output column comes from (`columns`). Write the Metric View source so it returns the same rows and columns as the SQL, under the SQL's own column names: the number check pairs the Tableau extract's columns with the source's columns by these names. For Databricks SQL (`dialect: databricks`), reuse the SQL with the chosen table names. For another database, translate it to Databricks SQL over the chosen tables, finding each table column by `columns` (an output column renamed in the SQL reads the table column named there), and keep that database's behavior: SQL Server and Azure Synapse compare text without case by default, so a filter such as `<> 'Cancelled'` also drops `CANCELLED`. When the SQL reads temp tables, write each one as a CTE from its definition in `temp_tables`; a variable the Initial SQL sets (`@AsOf`) becomes the expression that sets it. Translate a parameter marker as you translate that parameter elsewhere in the Metric View. When an entry has `other_workspace`, the SQL read its tables in another Databricks workspace and the same names here may hold other data: say so in `notes`. Anything that cannot be translated without changing results goes in `items_not_translated`. Put friendlier names on the dimensions and measures, never on the source's columns.

Preserve supported datasource calculations, relationships, filters, aggregations, LOD semantics, parameters, units, formats, comments, display names, and synonyms. Never approximate business logic: if a translation could change any number or which rows are counted, leave the item out and list it in `items_not_translated` with the reason. A translation may differ from the source only in form (for example a boolean shown as Yes/No, a display format, or a rounding display); list each such difference in `approximations`.

Write JSON to `{{importbi_result_path}}` matching `schemas/v1/importbi-result.schema.json`:

- `metric_view_fqn` — the Metric View created or replaced, or `null` if none was saved.
- `status` — `SUCCESS`, `PARTIAL`, or `FAILED`.
- `dimensions_created`, `measures_created` — lists of field names, not counts.
- `items_not_translated` — list of objects with `name` and `reason` for every Tableau field left out.
- `source_tables_used` — list of physical tables the Metric View reads.
- `notes` — list of strings.
- Optional: `parameters_created` (list of names) and `approximations` (objects with `name`, `kind`, `detail`, `difference`, and `when_different`) for translated items that differ from the source only in form, never in results. Set `kind` to `name` when only the name differs (a parameter name must be an identifier, a caption collides with a column); to `display` when only how the value is shown differs (number or date format, arrows or other symbols, colors) and the values are identical; to `value` when the values themselves look different (for example text built with STR(), or Yes/No instead of true/false). `detail` is the technical note. `difference` says what differs in one plain sentence a business reader understands, without code (for example "Returned shows Yes instead of true."). `when_different` says when results differ from the source, in plain words (for example "a dashboard filter removes every row of a year"), or "never: only how it is shown".
- Optional: `renamed` (objects with `source_name`, `datasource`, and `metric_view_name`) for every measure or dimension whose Metric View name differs from its Tableau caption, for example when two datasources define the same name differently and one gets a suffix.

If no Metric View is saved, write `FAILED` and fail the task.

## Business questions

After the Metric View is saved and the result is written, write the business questions the reports answer. The report digest `{{report_digest_path}}` lists each Tableau sheet built on these datasources: the fields it shows (aggregation, date part, table calculation), its filters, sorts, top-N, parameters, and the dashboards it is on. A datasource published on its own has no sheets: for it, the digest's `datasources` list its KPIs (its measures, calculated ones with their formulas), dimensions, dates, and hierarchies. Write its questions about the KPIs a business person tracks, skipping helpers that only draw a chart, each broken down by a dimension, hierarchy level, or period it is naturally analysed by, and spread across the KPIs. Write JSON to `{{business_questions_path}}` with `questions`: at most 15, the ones people read these reports for most. Cover every dashboard of every workbook in the digest once before writing a second question from any dashboard, starting with each dashboard's main numbers; sheets on no dashboard come last. Write one question for sheets that differ only in a filter value (sales for each region is one question by region), and write none for a sheet that only draws the dashboard (navigation arrows, labels, legends, spacers). Each question has:

- `sheet_ids` — the digest `sheet_id` of each sheet it comes from.
- `kpi_ids` — instead of `sheet_ids`, for a question from a datasource's KPIs: the digest `kpi_id` of each KPI it asks about.
- `question` — what a business person reads the sheet to answer, in plain words, with the sheet's fixed filters (for example "in 2023"), without Tableau or SQL terms.
- `phrasings` — two other ways a person would ask it.
- `sql` — one Databricks SQL query against `{{metric_view_fqn}}` that answers it: `MEASURE(<name>)` for each measure, the sheet's dimensions in `SELECT` with `GROUP BY ALL`, its filters in `WHERE`, its sort and top-N as `ORDER BY` and `LIMIT`, a parameter at the value the digest gives; name each column, never `SELECT *`. Code runs every query after the build, so run one yourself only when unsure of its syntax.
- `waiting_on` — when the question needs fields you left out of the Metric View, a list of their names as listed in `items_not_translated` (a list even for one field), and no `sql`.
- `note` — when this Metric View can never answer it (a field from another datasource, a table calculation SQL cannot express), one plain sentence why, and no `sql`.

Write `{"questions": []}` when the digest lists no sheets and no KPIs. These questions never change the Metric View or the import result, and a problem writing them must not fail the task.
