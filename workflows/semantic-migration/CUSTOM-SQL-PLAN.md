# Custom SQL in Tableau datasources: grouping and table matching

Status: plan only (2026-12-09). It extends `TABLE-MATCHING-PLAN.md`, whose section 4.7 left the tables inside custom SQL unread, and partly reverses its section 5: grouping uses the Databricks tables as evidence where they are certain (section 3 below). Genie Code still writes the Metric View, including any translation of the SQL; this plan only makes sure grouping and table matching read custom SQL correctly and that Genie Code gets what it needs.

## The plan in simple steps

1. **Read the SQL** when the datasource is analyzed: undo Tableau's escaping, find the tables it reads, and trace each output column to the table columns it comes from (renamed columns to their real names, computed columns to their inputs).
2. **Group by the Databricks tables a datasource reads** where they are certain (named in the user's mapping or table list, or found with no question), and by the tables the SQL names otherwise; never by the name every custom SQL relation shares ("Custom SQL Query"). This applies to every datasource, not only custom SQL.
3. **Match tables by the columns the SQL reads** and by the table names written in the SQL. Databricks SQL (case A) names Unity Catalog tables directly; SQL for another warehouse (case B) names tables the table list pairs with Databricks tables.
4. **Step 2** asks the same question as today, showing the tables the SQL reads, with a toggle that shows the SQL as it reads in Tableau.
5. **Genie Code gets** the SQL, its dialect, the Databricks table chosen for each table it reads, and the column trace, and writes the Metric View.

## 1. Why

Every custom SQL relation is stored as `<relation name='Custom SQL Query' type='text'>SELECT …</relation>`. The parser keeps the text (`relations[].custom_sql`), but nothing reads it:

- **Grouping.** The relations feature (35% of the similarity score) is `custom sql query|text` for every custom SQL datasource, so unrelated custom SQL datasources look alike, and a custom SQL datasource shares nothing with a datasource reading the same tables directly.
- **Matching.** Only the SQL's output columns count, and those are aliases: `u.usage_date AS day` is looked for as `day`, and computed columns (`ROUND(SUM(qty * price), 2) AS usage_usd`) exist in no table. The table names written in the SQL are ignored, even when they are Unity Catalog names.
- **Mapping rows.** Rows are keyed by the Tableau table name, so a row for `Custom SQL Query` without a datasource would match every custom SQL datasource.
- **Escaping.** Tableau doubles `<` and `>` in stored custom SQL, to keep them apart from parameter markers (`<[Parameters].[Start Date]>`). A real workbook stores `usage_date >> date_add(now(), -365)`; read as written, `>>` is a bit shift in Databricks SQL.
- **Number check.** The extract holds the SQL's output. The check pairs extract columns with the candidate source's output columns by name (`parity.bind_columns`), so a source that does not return the SQL's columns under their names leaves measures not comparable.

## 2. Reading the SQL (in `analyze_datasources`)

**Tableau part** (`sources/tableau/`):

- Undo escaping: `<<` → `<`, `>>` → `>`, `\r\n` → `\n`. Record each parameter marker with its parameter; for parsing, a marker becomes a literal of the parameter's default value.
- The dialect, from the relation's connection class:

  | Connection class | Dialect | Case |
  |---|---|---|
  | Connection | Dialect | Case |
  |---|---|---|
  | `databricks`, `spark` on a Databricks host | `databricks` | A |
  | `snowflake` | `snowflake` | B |
  | `sqlserver` (SQL Server, Azure SQL), Azure Synapse (`azure_sql_dw`) | `tsql` | B |
  | Microsoft Fabric | `fabric` | B |
  | `oracle`, `redshift`, `teradata`, `bigquery`, `postgres`, `mysql` | the sqlglot dialect of the same name | B |
  | Trino, Presto, Starburst; Athena; Hive, Impala; ClickHouse; Exasol; Dremio | `trino`, `presto`, `athena`, `hive`, `clickhouse`, `exasol`, `dremio` | B |
  | Sybase | `tsql` (closest) | B |
  | Netezza, Vertica, Greenplum | `postgres` (closest) | B |
  | SAP HANA, DB2, generic ODBC or JDBC, anything else | generic | B |

  sqlglot 30.38.0 has every dialect named here. The class names Tableau writes for Synapse, Fabric, and the connectors in the last four rows are checked on real files before they are added. `CONNECTION_LABELS` (`extract_origin.py`) gets each new connector.

- Short table names are completed from the connection, differently per database. When the connection records no default, the name stays short and pairs by its bare name.

  | Database | Full name | From the connection |
  |---|---|---|
  | Databricks | `catalog.schema.table` | `dbname` is the catalog, `schema` |
  | Snowflake, SQL Server, Synapse, Fabric, Redshift | `database.schema.table` | `dbname`, `schema` |
  | Postgres and the databases read as Postgres | `schema.table` | `schema` |
  | Oracle | `schema.table` | `schema` (the user); `dbname` is the service name and never part of a name; a database link (`orders@prod_link`) is dropped from the name |
  | MySQL, Teradata | `database.table` | `dbname` |
  | BigQuery | `project.dataset.table` | the project and dataset |

  A SQL Server linked-server name has four parts (`server.database.schema.table`); the server part is dropped.
- Only queries are read: `SELECT`, `WITH`, and `UNION`. A procedure call, a temp table, or a table function makes the SQL unreadable, because sqlglot reads them without an error and would invent tables (checked with 30.38.0): `EXEC dbo.GetSales @Year = 2024` comes back with `dbo.GetSales` as a table, `#tmp_sales` as a table `tmp_sales`, and `TABLE(RESULT_SCAN(...))` with no table.
- Initial SQL (`one-time-sql`) is recorded for Genie Code and not parsed.

**Shared part** (`src/datasource_semantic_migration/custom_sql.py`, with `sqlglot`, pinned like `lark`; it comes from PyPI on serverless):

- **Tables read:** every physical table, without CTE names, completed with the connection defaults.
- **Column trace:** for each output column, its `kind` (`column`, `renamed`, `computed`, `aggregate`, `constant`), the table columns it reads, and its expression as text. Columns used only in joins, filters, and `GROUP BY` are recorded per table too: they must exist in the Databricks table, so they are evidence.
- **Struct fields** count as their top-level column: `u.usage_metadata.endpoint_name` reads `usage_metadata`. Without a schema, sqlglot reads `prices.pricing.effective_list.default` as table `effective_list`; so the first part that names a table or alias in `FROM` is the table and the next part is the column. (With Unity Catalog columns, `sqlglot.lineage` gets this right on its own: checked on a real workbook's SQL.)
- **Unqualified columns** in SQL over several tables: resolved in `match_tables` when the Unity Catalog columns are known (case A); otherwise they count for the SQL's tables as a set.
- **`SELECT *`:** the output columns come from the relation's column list, attributed to the table when the SQL reads one table.
- **Unreadable SQL** (vendor syntax sqlglot does not know, a stored procedure call, several statements): the reason is recorded, and that relation falls back to today's behavior (output columns as evidence) with a step 2 question.

The result is saved next to the raw text as `relations[].custom_sql_read`: `{dialect, case, sql, tables, columns, parameters, initial_sql, error}`. The raw text stays as it is.

## 3. Grouping

Grouping already runs after `match_tables` (`resources/jobs.yml`) and reads the normalized mapping that matching writes its rows into, but it ignores the Databricks tables on purpose (`TABLE-MATCHING-PLAN.md` section 5): `build_grouping_request` does not send them, the similarity score does not use them, and the prompt says they are not grouping evidence. With custom SQL over several source databases, the Databricks table is the one name the sources share: Snowflake `SALES.PUBLIC.ORDERS` and SQL Server `dbo.Orders`, both mapped to `main.sales.orders`, read the same data, and sales `orders` and purchasing `Orders`, mapped to different tables, do not. So, for every datasource:

1. **Tables read** (the relations feature, 35% of the score): each table a datasource reads (a Tableau table, or a table its custom SQL names) counts as its Databricks table when that is certain, otherwise as its normalized Tableau name.
   - Certain: named by the user's mapping or table list (`given`), or found with no question (`found`, which includes case A tables named in the SQL).
   - A table that `needs_choice` counts under its Tableau name, because step 2 may change it.
   - A custom SQL relation also adds `sql:<hash of the normalized SQL>`, so copies of one query look alike. It never adds `custom sql query|text`. Unreadable SQL adds only its hash.
2. **Tables that feed measures count more than lookups.** The feature becomes a weighted Jaccard (sum of the smaller weights ÷ sum of the larger): a table whose columns feed a measure (aggregated in the SQL, or read by a measure's field or formula) weighs 1, a table that only adds labels 0.5, and a table more than half of the migration's datasources read (a date or currency table) half of that again.
3. **The grouping request** lists each datasource's `databricks_tables`: `{table, how (mapping, table_list, found, needs_choice), feeds_measures}`. Its `relations` lists custom SQL tables marked as read through custom SQL.
4. **The prompt** replaces "Which Databricks tables hold a datasource's data is decided later and is not grouping evidence" with: *"Databricks tables named in the user's mapping or table list are strong evidence of shared data; tables found by matching support it; tables that only add labels, such as dates or currencies, say little. A datasource without tables is still a main member."*
5. **Still evidence, not a rule.** A datasource without tables is grouped from its Tableau definition, as today; datasources may share a subject on different tables (POS and web transactions); and a table changed in step 2 does not regroup: groups stay, and a person can still move a datasource.
6. Fields, calculations, connections, and metadata features are unchanged. The fields feature already holds the custom SQL's output names.

## 4. Finding the tables

**Tableau side** (`table_matching.datasource_columns`): a custom SQL relation becomes one Tableau table per table the SQL reads, holding the columns the SQL reads from it, under their names in that table and not under the output aliases. Output columns that read no table column (constants, `COUNT(*)`) add nothing. The datasource's physical fields from the custom SQL relation are not added, because their names are aliases.

**Case A: Databricks SQL.**

1. Each table name is looked up in Unity Catalog with the Job's identity (`unity_catalog.get_table`), without needing the table list. Found and readable: used, as "named in the custom SQL"; no step 2 question. Two-part names are completed with the connection's catalog. This holds when the Tableau connection points at another Databricks workspace too, with a warning: the connection's `server` is compared with the workspace the Job runs in (host only, case-insensitive), and a different host adds `other_workspace: <host>` to the match.
2. Unqualified columns are then resolved with the table's columns.
3. A name that is not found or not readable (another metastore, `hive_metastore`, a renamed catalog) is matched like case B.

**Case B: another warehouse.**

1. The SQL's table names become Tableau-side names for the table list (`table_list.tableau_names`): a line such as `ANALYTICS.PUBLIC.ORDERS: main.sales.orders` or `Orders: main.sales.orders` pairs that table.
2. Their database and schema join the schema evidence, and their names join the name tie-breaker.
3. Columns are the traced columns: `"Order ID" AS order_id` counts as `Order ID`, and both names find `sales_order_id` as today.
4. The smallest covering set and the outcome rules (given, found, needs a choice, not found) are unchanged.

**Mapping rows:** `source.table` is the table's full name in the SQL, always with `source.datasource`. The row's `match` block records `custom_sql: true`. `_mapping_targets` also matches rows against the tables the datasource's SQL reads. A hand-written detailed mapping may name the SQL's table or `Custom SQL Query`; both are accepted.

**Full names in the user's mapping:** today `_mapping_targets` compares only the bare table name, so a row for `SALES.PUBLIC.ORDERS` also matches any other datasource's `orders`. A row that gives `source.database` or `source.schema` now pairs only with a table of that database and schema (case-insensitive, with the connection filling the SQL's short names as in section 2); a row that gives only `source.table` pairs by bare name, as today. This holds for plain Tableau tables too, whose connection records the database and schema.

## 5. Step 2

Same item as today: *Which Databricks tables hold the data of X?* Each proposed table says which SQL table it stands for:

- ☑ `main.sales.orders`, for `ANALYTICS.PUBLIC.ORDERS` in the custom SQL: has 6 of the 7 columns the SQL reads from it

A **Show the custom SQL** toggle, closed by default, shows each custom SQL relation as it reads in Tableau's Custom SQL dialog: `<` and `>` single again, parameters as `<Parameters.Start Date>`, and the author's line breaks and comments kept. It is read-only. A datasource with several custom SQL relations has one toggle per relation, titled with the relation's name. The text reaches the App through `table_match_summary` (`custom_sql: [{relation, dialect, sql}]`). Case A tables found by name sit in "Found automatically", except when the custom SQL read them in another workspace: that datasource stays open, with no question, and the table says *"The custom SQL read this table in another workspace (`<host>`). The same name here may hold different data."* Unreadable SQL says why in one sentence and offers **Add a table…**, as for any datasource whose tables were not found.

## 6. What Genie Code gets

The target profile gets a `custom_sql` block per datasource: the dialect, the SQL, each table it reads with the Databricks table chosen for it, the column trace, the parameters, and the Initial SQL. One prompt sentence, in both the build and the repair prompts:

> This datasource is built on custom SQL. Write the Metric View source so it returns the same rows and columns as the SQL, under the same column names: for Databricks SQL, reuse it with the chosen table names; for another warehouse, translate it to Databricks SQL. Anything that cannot be translated without changing results goes in `items_not_translated`.

The same names are what let the number check pair the extract's columns. Code translates nothing. Friendlier names go on the Metric View's dimensions and measures, never on the source columns.

### 6.1 Examples

**Case A, Databricks.** Tableau measure `Total Cost = SUM(usage_usd)`; extract columns `day`, `sku_name`, `usage_usd`:

```sql
SELECT u.usage_date AS day, u.sku_name,
       ROUND(SUM(u.usage_quantity * p.pricing.effective_list.default), 2) AS usage_usd
FROM system.billing.usage u
JOIN system.billing.list_prices p ON p.sku_name = u.sku_name
GROUP BY ALL
```

- Keeps the names: the source is this SQL (table names swapped only if step 2 chose other tables); `Total Cost` is `SUM(usage_usd)`. Every column pairs with the extract, so Total Cost is compared.
- Does not keep them: a source over the raw tables (`usage_date`, `usage_quantity`, `list_price`) with `ROUND(SUM(usage_quantity * list_price), 2)`. The extract has neither input, so Total Cost is not comparable. It also differs by cents: Tableau adds amounts already rounded per day and SKU, and this rounds once.

**Case B, Snowflake.** Tableau measure `Net Sales = SUM(net_amount)`; step 2 chose `main.sales.orders` (`order_date`, `region_name`, `amount_usd`, `discount_pct`, `status`):

```sql
-- In Tableau
SELECT o."Order Date" AS order_day, o.region,
       IFF(o.discount_pct > 0, o.amount * (1 - o.discount_pct), o.amount) AS net_amount
FROM ANALYTICS.PUBLIC.ORDERS o
WHERE o.status <> 'CANCELLED'

-- Source written by Genie Code
SELECT o.order_date AS order_day, o.region_name AS region,
       IF(o.discount_pct > 0, o.amount_usd * (1 - o.discount_pct), o.amount_usd) AS net_amount
FROM main.sales.orders o
WHERE o.status <> 'CANCELLED'
```

**Case B, Azure Synapse or SQL Server.** The same datasource in T-SQL:

```sql
-- In Tableau
SELECT CAST(o.[Order Date] AS date) AS order_day, o.Region AS region,
       CASE WHEN ISNULL(o.DiscountPct, 0) > 0 THEN o.Amount * (1 - o.DiscountPct) ELSE o.Amount END AS net_amount
FROM [dbo].[Orders] o
WHERE o.Status <> 'Cancelled'

-- Source written by Genie Code
SELECT CAST(o.order_date AS DATE) AS order_day, o.region_name AS region,
       CASE WHEN COALESCE(o.discount_pct, 0) > 0 THEN o.amount_usd * (1 - o.discount_pct) ELSE o.amount_usd END AS net_amount
FROM main.sales.orders o
WHERE lower(o.status) <> 'cancelled'
```

In both, `order_day`, `region`, and `net_amount` pair with the extract, so a translation mistake shows up as a mismatch. The T-SQL one shows why that matters: SQL Server compares text without case by default, so `<> 'Cancelled'` also drops `CANCELLED` rows; translated as written, Databricks would keep them and Net Sales would be too high.

## 7. Hard cases

- **Parameters in the SQL:** parsed at their default value; Genie Code is told which parameter each marker is.
- **`UNION`:** the tables of every branch; an output column reads what it reads in each branch.
- **Several custom SQL relations, or custom SQL joined to tables:** each relation is read on its own; Tableau's joins and relationships between them stay as they are.
- **Same SQL in several datasources:** the hash is a grouping signal; each datasource still gets its own mapping rows.
- **Stored procedures, temp tables, and table functions** (`EXEC`, `#tmp`, Initial SQL that creates a temp table, `TABLE(...)`): unreadable; fallback as above.
- **Views:** a view the SQL names is used as named. In case A its Unity Catalog record holds its definition, whose tables are added to the grouping evidence, so a datasource reading the view and one reading its tables look alike. In case B a view is a table like any other.
- **Table names set by parameters** (`FROM <Parameters.Table>`): unreadable.

## 8. Tests

Synthetic fixtures only; no customer files:

- Databricks: CTE, struct fields, a renamed and a computed column, `>>` escaping, two-part names.
- Snowflake: quoted identifiers, `IFF`, `DB.SCHEMA.TABLE`.
- SQL Server and Azure Synapse: `[dbo].[Orders]`, `TOP`, `ISNULL`, a parameter marker, a four-part linked-server name.
- Oracle (`schema.table@link`), MySQL (`database.table`), BigQuery (`project.dataset.table`).
- Unreadable: `EXEC`, `#tmp`, `TABLE(RESULT_SCAN(...))`, a parameter as table name; and `SELECT *`.
- Grouping: two datasources on different source databases mapped to one Databricks table look alike; two tables with one bare name mapped to different tables do not; a `needs_choice` table counts under its Tableau name; a shared date table counts little.
- Full names: a mapping row with a database and schema pairs only with that table.

New `test_custom_sql.py` (reading); additions to `test_tableau_parser.py`, `test_semantic_groups.py` (features), `test_table_list.py` (names from SQL), and `test_table_matching.py` (case A lookup, case B pairing, renamed-column evidence, fallback).

## 9. Phases

1. Read the SQL and save it in the IR (`sqlglot` pin).
2. Grouping: Databricks tables as evidence for every datasource, weights, request, prompt; full names in the user's mapping.
3. Matching and mapping rows: case A, then case B.
4. Step 2 evidence, the other-workspace warning, and the SQL toggle; Genie Code hand-off.
5. Live check: a real Databricks-SQL workbook (not committed) and a synthetic case B workbook against copied tables.
6. Grouping score fixes (section 12), only after their test passes.

## 10. Cost

Parsing is in memory, well under a second per datasource. Case A adds one Unity Catalog lookup per table named in the SQL, about a second each, in the Propose task already running. No SQL warehouse.

## 11. Decided

1. Case A tables are used without asking, also when the Tableau connection points at another Databricks workspace, with the warning in sections 4 and 5.
2. Step 2 shows each custom SQL as it reads in Tableau, behind a toggle (section 5).
3. Genie Code keeps the SQL's column names (section 6).
4. Grouping uses the Databricks tables as evidence where they are certain, for every datasource (section 3). This partly reverses `TABLE-MATCHING-PLAN.md` section 5, which points here.

To check on real files: the connection class names Tableau writes for Synapse, Fabric, and the other new connectors (section 2).

## 12. Grouping score: proposed fixes, to test with more sample files

Status: proposed 2026-12-09, not decided. Release 0.1.0 ships the current score, which the Home page describes.

### 12.1 Two problems

Both were found by scoring all 120 pairs of the 16 datasources in 11 public Tableau sample workbooks with `semantic_groups.semantic_similarity`:

1. **Connection types add the same points to unrelated pairs.** Nearly every datasource has the `federated` wrapper and an extract (`hyper`), so the connections list (10%) gives every pair 0.05 to 0.10. As a result, 53 of the 120 pairs reach the 0.10 cutoff that sends a pair to Genie Code. Leaving out the wrapper and extract types is not enough: unrelated Excel datasources still share `excel-direct`, and a migration on one warehouse would share `snowflake`.
2. **A list empty in both datasources counts as a full match.** `_jaccard` returns 1.0 when both lists are empty, so two datasources without calculations get 0.30 for nothing. No sample pair has this, so the samples cannot show its effect.

### 12.2 What the samples show

Subjects were labeled by hand: the four Superstore business datasources are one subject, the in-store and online transactions another, and each other workbook its own. Helpers were left out.

| 120 sample pairs | Current score | Wrapper and extract types left out, empty lists left out |
|---|---|---|
| Same subject | 0.34 to 0.64 | 0.34 to 0.64 |
| Different subjects | at most 0.11, median 0.08 | at most 0.11, median 0.05 |
| Gap between the two | 0.22 | 0.22 |
| Pairs at 0.10 or more | 53 | 52 |

The samples already separate well, and the first version of the fixes changes almost nothing. So nothing is shipped until more varied files show a difference.

### 12.3 Proposed fixes

- **A. Drop the connection-types list.** The source system becomes part of each table's identity instead: its full name, with server, database, and schema, when the Databricks table is not certain (section 3). Starting value: the list's 10% is shared out over the other lists in proportion to their weights.
- **B. Leave out a list empty in both datasources,** and share its weight out over the lists either datasource has.
- **C. The 0.10 cutoff** is set again from the measurements once A is in.

### 12.4 How the fixes are tested before they are built

1. **More sample files**, with the cases the fixes target: datasources without calculations, many datasources on one warehouse (Snowflake, SQL Server), unrelated subjects on the same connection, copies of one workbook, and custom SQL. Real customer files are scored locally and never committed.
2. **Labels:** for each set of files, a person writes down which datasources share a subject, which are the groups expected.
3. **Scoring check** (`scripts/check_grouping_scores.py`, committed with the fixes): it scores every pair with the current and the proposed score, reading the labels from a file, and reports the range within subjects, the highest score across subjects, the gap, and the pairs at or above the cutoff. It runs locally, without Databricks.
4. **Genie Code check, only with the user's approval**, because it costs Job runs: Propose a few times on each set with each score, and compare the groups with the labels: datasource pairs put together that should be, and pairs put together that should not be.
5. **Ship when** the gap shrinks on no set, widens on a set with the targeted cases, and Genie Code's groups are no worse. The same commit updates the Home page ("How datasources are grouped") and the release notes.
