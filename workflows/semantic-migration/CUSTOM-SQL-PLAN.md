# Custom SQL in Tableau datasources: grouping and table matching

Status: updated 2026-12-09 after reading a real set of files (section 2); phases 1 and 2 are built (section 11), the rest is plan. It extends `TABLE-MATCHING-PLAN.md`, whose section 4.7 left the tables inside custom SQL unread, and partly reverses its section 5: grouping uses the Databricks tables as evidence where they are certain (section 4 below). Genie Code still writes the Metric View, including any translation of the SQL; this plan only makes sure grouping and table matching read custom SQL correctly and that Genie Code gets what it needs.

## The plan in simple steps

1. **Read the SQL** when the datasource is analyzed: undo Tableau's escaping, read the connection's Initial SQL statement by statement, follow the temp tables it builds back to the tables they read, find the tables the custom SQL reads, and trace each output column to the table columns it comes from (renamed columns to their real names, computed columns to their inputs).
2. **Group by the tables a datasource reads**, also through custom SQL and temp tables: by the Databricks table where it is certain (named in the user's mapping or table list, or found with no question), and by the table's own name otherwise. Never by the name of the custom SQL relation, which is either the shared default "Custom SQL Query" or a label the author typed. This applies to every datasource, not only custom SQL.
3. **Match tables by the columns the SQL reads** and by the table names written in the SQL. Databricks SQL (case A) names Unity Catalog tables directly; SQL for another warehouse (case B) names tables the table list pairs with Databricks tables.
4. **Step 2** asks the same question as today, showing the tables the SQL reads, with a toggle that shows the SQL as it reads in Tableau. This needs an App release and comes after the workflow changes.
5. **Genie Code gets** the SQL, its dialect, the Initial SQL's temp table definitions, the Databricks table chosen for each table it reads, and the column trace, and writes the Metric View.

## 1. Why

Every custom SQL relation is stored as `<relation name='…' type='text'>SELECT …</relation>`. The name is `Custom SQL Query` unless the author renamed it. The parser keeps the text (`relations[].custom_sql`), but nothing reads it:

- **Grouping.** The relations feature (35% of the similarity score) is `<relation name>|text` for a custom SQL relation, so unrelated datasources whose custom SQL kept the default name look alike, and a custom SQL datasource shares nothing with a datasource reading the same tables directly.
- **Matching.** Only the SQL's output columns count, and those are aliases: `u.usage_date AS day` is looked for as `day`, and computed columns (`ROUND(SUM(qty * price), 2) AS usage_usd`) exist in no table. The table names written in the SQL are ignored, even when they are Unity Catalog names.
- **Mapping rows.** Rows are keyed by the Tableau table name, so a row for `Custom SQL Query` without a datasource would match every custom SQL datasource.
- **Escaping.** Tableau doubles `<` and `>` in stored custom SQL, to keep them apart from parameter markers (`<[Parameters].[Start Date]>`). A real workbook stores `usage_date >> date_add(now(), -365)`; read as written, `>>` is a bit shift in Databricks SQL.
- **Initial SQL.** A connection's Initial SQL runs before every query. On SQL Server and Azure Synapse it often builds temp tables that the custom SQL then reads (`SELECT * FROM #orders`). Read alone, that custom SQL names no real table at all.
- **Number check.** The extract holds the SQL's output. The check pairs extract columns with the candidate source's output columns by name (`parity.bind_columns`), so a source that does not return the SQL's columns under their names leaves measures not comparable.

## 2. What real files show

Read on 2026-12-09: 30 Tableau files (`.tdsx`, `.twbx`, `.twb`) from a customer's workspace Volume, in 10 team folders. Only the `.tds`/`.twb` XML was read; extracts were not opened. The files are customer data: nothing from them is committed, and the examples in this plan are made up in the same shapes.

**Where custom SQL appears.** 16 of the 33 datasources, in 11 files, have custom SQL: 41 relations. One datasource has 23. 26 of the 41 sit in a Tableau join with plain tables, 3 in a relationship model, and 3 stand alone.

| Connection class | Relations | Dialect | Case |
|---|---|---|---|
| `azure_sql_dw` (Azure Synapse) | 25 | `tsql` | B |
| `sqlserver` | 13 | `tsql` | B |
| `postgres` | 3 | `postgres` | B |

None is on Databricks, so this set tests case B only. `azure_sql_dw` is confirmed as Synapse's class name; `azure_sqldb` (Azure SQL Database) also appears, on a datasource without custom SQL.

**Names.** 15 relations keep `Custom SQL Query`; 26 carry a label the author typed (in the style of `Monthly Orders` or `Store Details`). Custom SQL is known by `type='text'`, never by its name.

**Initial SQL builds temp tables.** 31 of the 41 relations sit on a connection with Initial SQL: five T-SQL scripts of up to about 350 lines, and one Postgres `SET` statement. The scripts:

- create temp tables in two ways: `CREATE TABLE #x WITH (DISTRIBUTION = ROUND_ROBIN, CLUSTERED COLUMNSTORE INDEX) AS SELECT …` (Synapse) and `SELECT … INTO #x FROM …`, each statement on its own lines and mostly without semicolons;
- set variables (`DECLARE @AsOf AS DATE = (SELECT …)`) that later statements filter by;
- drop old temp tables first (`IF OBJECT_ID('tempdb..#x') IS NOT NULL DROP TABLE #x`, with or without `BEGIN … END`);
- end queries with hints (`OPTION (FORCE ORDER)`), and carry commented-out procedure calls (`--EXEC …`).

19 of the 41 custom SQL relations read such temp tables, and every temp table they read is created in their connection's Initial SQL; 4 are only `SELECT * FROM #x`. Temp tables also read other temp tables.

**The SQL itself.** Table names have two parts (`schema.table`, the database comes from the connection) and are often bracketed (`[schema].[table]`); there are no three- or four-part names. 8 relations use the doubled `<<>>` and `>>=`; 3 filter by Tableau parameters (`= <[Parameters].[Parameter 1]>`); 5 use `UNION`, 2 window functions, 1 a CTE, many subqueries and `GETDATE`, `DATEADD`, `CONVERT`, `ISNULL`. The Initial SQL is not escaped.

**What sqlglot 30.38.0 reads**, counted by `scripts/check_custom_sql.py` with the workflow's own discovery and parser (an exact copy of one file is read once, as in a Propose run):

| Step | Result |
|---|---|
| Custom SQL, after undoing the escaping and replacing parameter markers | 41 of 41 parse; every table found |
| Initial SQL as whole scripts | 2 of 5 parse |
| Initial SQL split into statements, after the clean-up in section 3.2 | 34 of 35 statements parse; the other holds only a comment |
| Temp tables followed back to the tables they read | 25 of 25, in the 19 relations that read them |
| Output columns traced to a table column | 322 of 347 (93%); 33 of 41 relations fully |

The 8 relations without a full column trace still give their tables: 7 have a column without a table prefix in a join of several tables, which needs the tables' columns to place, and 1 very long `UNION` query reaches Python's recursion limit.

**What grouping sees.** Scored with `semantic_groups.semantic_similarity` on the 32 datasources a Propose run reads (one file is an exact copy): before this change, `custom sql query|text` is in the relations of 14, and 253 of the 496 pairs reach the 0.10 cutoff that sends a pair to Genie Code. With each custom SQL relation counted as the tables it reads (section 4), no datasource has that value and 229 pairs reach the cutoff. (A first prototype counted 75 pairs of custom SQL datasources that lose a relations match they had only through the shared name, and 1 pair that gains one: the two read 5 of the same tables through their temp tables.) Most pairs stay above it because of the connection types and lists empty in both datasources: the problems of section 14, which this set shows clearly (section 14.2).

## 3. Reading the SQL (in `analyze_datasources`)

### 3.1 Custom SQL

**Tableau part** (`sources/tableau/`):

- Custom SQL is every relation with `type='text'` and text. Its name is kept as a label for step 2 and Genie Code only.
- Undo escaping: `<<` → `<`, `>>` → `>`, `\r\n` → `\n`. Record each parameter marker with its parameter; for parsing, a marker becomes a literal of the parameter's default value.
- The dialect, from the relation's connection class:

  | Connection class | Dialect | Case |
  |---|---|---|
  | `databricks`, `spark` on a Databricks host | `databricks` | A |
  | `snowflake` | `snowflake` | B |
  | `sqlserver` (SQL Server), `azure_sqldb` (Azure SQL Database), `azure_sql_dw` (Azure Synapse) | `tsql` | B |
  | Microsoft Fabric | `fabric` | B |
  | `oracle`, `redshift`, `teradata`, `bigquery`, `postgres`, `mysql` | the sqlglot dialect of the same name | B |
  | Trino, Presto, Starburst; Athena; Hive, Impala; ClickHouse; Exasol; Dremio | `trino`, `presto`, `athena`, `hive`, `clickhouse`, `exasol`, `dremio` | B |
  | Sybase | `tsql` (closest) | B |
  | Netezza, Vertica, Greenplum | `postgres` (closest) | B |
  | SAP HANA, DB2, generic ODBC or JDBC, anything else | generic | B |

  sqlglot 30.38.0 has every dialect named here. `sqlserver`, `azure_sqldb`, `azure_sql_dw`, and `postgres` are confirmed on real files; the other class names are checked on real files before they are added. `CONNECTION_LABELS` (`extract_origin.py`) gets each new connector (`azure_sql_dw` → Azure Synapse, `azure_sqldb` → Azure SQL Database).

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
- Brackets and quotes are not part of a name: `[ref].[Product]` and `ref.Product` are one table, compared without case as SQL Server does.

### 3.2 Initial SQL and temp tables

The Initial SQL (`one-time-sql` on the connection, already kept in the IR's connection attributes) is read when a custom SQL on that connection names a temp table (`#x` or `##x`). sqlglot reads `#x` as a table named `x` and keeps the `#` only when it writes SQL back, so temp tables are told apart by that token, never by name.

1. **Clean up** what sqlglot does not read, without changing which rows a query returns: Synapse table options between `CREATE TABLE #x` and `AS` (`WITH (DISTRIBUTION = …, CLUSTERED COLUMNSTORE INDEX)`), query hints (`OPTION (…)`), and the `IF OBJECT_ID(…) IS NOT NULL [BEGIN] DROP TABLE … [END]` guards.
2. **Split into statements** with sqlglot's tokenizer, so text in quotes and comments is never split: outside parentheses, a semicolon or a word that starts a statement (`CREATE`, `DECLARE`, `DROP`, `INSERT`, `UPDATE`, `DELETE`, `EXEC`, `IF`, `TRUNCATE`, `MERGE`, `SET` outside an `UPDATE`, `WITH` not after `AS`) ends the one before. A `SELECT` starts a new statement unless it follows `UNION`, `EXCEPT`, `INTERSECT`, or `AS`, or is the body of a `WITH` or `INSERT` that has none yet.
3. **Parse each statement on its own.** One that fails is recorded with its reason and skipped; the others still count.
4. **Temp table definitions:** `CREATE TABLE #x AS <query>` and `SELECT … INTO #x …` define `#x` by their query (without the `INTO`). `DECLARE`, `SET`, and `DROP` define nothing; a variable such as `@AsOf` stays a value the query filters by, which changes neither its tables nor its columns.
5. **Follow temp tables:** `sqlglot.exp.expand` swaps each temp table the custom SQL reads for its definition, and the definitions for the temp tables they read in turn. The custom SQL then reads the real tables, with every column trace intact.
6. **Unreadable:** a temp table that the Initial SQL does not create (built by a stored procedure: `EXEC dbo.LoadOrders`), dynamic SQL (`EXEC(@sql)`, `sp_executesql`), or a temp table built by `INSERT INTO #x` from several statements. The reason is recorded, the temp table counts under its own name, and the fallback of section 3.3 applies.

Initial SQL on other databases (the Postgres `SET` seen here) sets session options and defines no tables; it is recorded for Genie Code only.

### 3.3 Column trace

**Shared part** (`src/datasource_semantic_migration/custom_sql.py`, with `sqlglot`, pinned like `lark`; it comes from PyPI on serverless):

- **Tables read:** every physical table, after temp tables are followed, without CTE names, completed with the connection defaults.
- **Column trace:** for each output column, its `kind` (`column`, `renamed`, `computed`, `aggregate`, `constant`), the table columns it reads, and its expression as text, with `sqlglot.lineage` after `qualify`. `qualify` needs to know which table holds a column; without Unity Catalog columns it gets a schema built from the SQL itself: every `alias.column` reference names a column of that alias's table, and a column without a prefix in a query over one table belongs to that table. Columns used only in joins, filters, and `GROUP BY` are recorded per table too: they must exist in the Databricks table, so they are evidence.
- **Struct fields** count as their top-level column: `u.usage_metadata.endpoint_name` reads `usage_metadata`. Without a schema, sqlglot reads `prices.pricing.effective_list.default` as table `effective_list`; so the first part that names a table or alias in `FROM` is the table and the next part is the column. (With Unity Catalog columns, `sqlglot.lineage` gets this right on its own: checked on a real workbook's SQL.)
- **Columns without a prefix** in a query over several tables: placed in `match_tables` when the Unity Catalog columns are known (case A); otherwise they count for the query's tables as a set. The relation's tables are still known.
- **`SELECT *`** over a temp table expands to the temp table's columns. Over a real table, the output columns come from the relation's column list in Tableau, attributed to the table when the SQL reads one table.
- **Limits:** a query deeper than Python's recursion limit keeps its tables and skips the column trace, with the reason.
- **Unreadable SQL** (vendor syntax sqlglot does not know, a stored procedure call as the query, a temp table not built in the Initial SQL): the reason is recorded, and that relation falls back to today's behavior (output columns as evidence) with a step 2 question.

### 3.4 What is saved

The result is saved next to the raw text as `relations[].custom_sql_read`: `{dialect, case, sql, tables, temp_tables, columns, parameters, initial_sql, error}`. `temp_tables` lists each temp table the SQL reads with the tables its definition reads and the statement that builds it. `sql` is the unescaped text; the raw text stays as it is.

### 3.5 Column renames

Between the table and the Tableau field, a column's name can change in four places. Counted on the real files of section 2:

| Where | Example | Real files | Handled by |
|---|---|---|---|
| In the SQL, also inside a temp table's definition | `o.NetAmountUSD AS net` | of 323 output columns: 155 keep the table column's name, 76 are renamed, 67 computed or aggregated, 8 constants, 17 not traced | the column trace (section 3.3): each output column records the table columns it reads |
| In Tableau, by Tableau | two relations return `OrderDate`, so the field is named `OrderDate (Orders)`; its remote name stays `OrderDate` | 83 of 519 custom SQL fields | the remote name (`fields[].remote_name`) finds the SQL column, never the field name |
| In Tableau, by a person | the field's caption, `Net Sales` | 40 of 519 | kept as the display name |
| Between the source and Databricks | `NetAmountUSD` in Synapse, `net_amount_usd` in Databricks | not in these files (no Databricks copies of their tables) | table matching's word comparison (`column_words`: case, spaces, underscores, and camelCase do not matter) |

So one field reads as a chain: caption `Net Sales` → field `net (Orders)` → SQL output `net` → temp column `#orders.net` → table column `sales.OrderLine.NetAmountUSD` → Databricks column `net_amount_usd`. Each step uses the name that fits it:

- **Matching** (section 5) looks for the table column, `NetAmountUSD`: the only name a Databricks table can share. Never the alias or the caption.
- **Grouping** (section 4) compares tables. Its fields feature uses each physical field's remote name with its type, not the field name, so Tableau's duplicate suffix no longer makes one column look different in two datasources. This holds for every physical field, not only custom SQL; it changes the score, so it is measured on the public samples and these files with the check of section 14.4 before it ships.
- **The IR** keeps the caption. Today a physical field's `name` is its field name, and its caption is dropped (`parser.py`, physical fields from metadata records); it is added as `caption`.
- **Genie Code** (section 7) keeps the SQL's output names on the Metric View source (`net`), so the number check can pair the extract's columns, and puts the caption on the dimension or measure (`Net Sales`). The column trace tells it which Databricks column each output comes from (`net` from `net_amount_usd`).
- **Not traced** (a column without a table prefix in a join, a relation over the recursion limit): the output name is the evidence, compared by words as today, and step 2 asks when the tables are not found.

## 4. Grouping

Grouping already runs after `match_tables` (`resources/jobs.yml`) and reads the normalized mapping that matching writes its rows into, but it ignores the Databricks tables on purpose (`TABLE-MATCHING-PLAN.md` section 5): `build_grouping_request` does not send them, the similarity score does not use them, and the prompt says they are not grouping evidence. With custom SQL over several source databases, the Databricks table is the one name the sources share: Snowflake `SALES.PUBLIC.ORDERS` and SQL Server `dbo.Orders`, both mapped to `main.sales.orders`, read the same data, and sales `orders` and purchasing `Orders`, mapped to different tables, do not. So, for every datasource:

1. **Tables read** (the relations feature, 35% of the score): each table a datasource reads (a Tableau table, a table its custom SQL names, or a table a temp table reads) counts as its Databricks table when that is certain, otherwise under the same normalized name a plain Tableau table gets (`_relation_name`), so a datasource that reads `[ref].[Product]` directly and one that reads `ref.Product` in custom SQL meet.
   - Certain: named by the user's mapping or table list (`given`), or found with no question (`found`, which includes case A tables named in the SQL).
   - A table that `needs_choice` counts under its own name, because step 2 may change it.
   - A custom SQL relation also adds `sql:<hash of the normalized SQL>`, so copies of one query look alike. It never adds its own name (`custom sql query|text`, or the author's label). Unreadable SQL adds only its hash, plus the temp tables it names under their own names.
2. **Tables that feed measures count more than lookups** (not built yet: it changes the score for every datasource, so it is measured with section 14.4 first). The feature becomes a weighted Jaccard (sum of the smaller weights ÷ sum of the larger): a table whose columns feed a measure (aggregated in the SQL, or read by a measure's field or formula) weighs 1, a table that only adds labels 0.5, and a table more than half of the migration's datasources read (a date or currency table) half of that again.
3. **The grouping request** lists for each datasource:
   - `relations`: the plain tables, and each custom SQL as `custom SQL "<label>"` so Genie Code can name it.
   - `tables_read`: `{table, through (table, custom_sql, temp_table), databricks_table, how (mapping, table_list, found, needs_choice), feeds_measures}`, one per table, after temp tables are followed.
   - `custom_sql`: one entry per relation, `{relation, dialect, tables, temp_tables, parameters, readable}`, with the reason when it is not readable. The SQL text stays in the Datasource IR, which the prompt already tells Genie Code to read when the evidence is not clear.
4. **The prompt** (`prompts/tableau/group_semantic_datasources.md`):
   - The sentence "Which Databricks tables hold a datasource's data is decided later and is not grouping evidence: a datasource whose tables were not found is still a business datasource and a primary member." becomes: *"Tables named in the user's mapping or table list are strong evidence of shared data; tables found by matching support it; tables that only add labels, such as dates or currencies, say little. A datasource without tables is still a business datasource and a primary member."*
   - A new paragraph: *"Some datasources are built on custom SQL. A custom SQL relation is named `Custom SQL Query` or with a label its author typed; the name says nothing about the data, and two datasources sharing it share nothing. `tables_read` lists the tables each datasource reads, including the tables its custom SQL reads directly or through temp tables that the connection's Initial SQL builds. Datasources that read the same tables share data. Copies of one query (the same `sql:` hash) are strong evidence. When a custom SQL could not be read, judge from its fields and the SQL text in the Datasource IR."*
5. **Still evidence, not a rule.** A datasource without tables is grouped from its Tableau definition, as today; datasources may share a subject on different tables (POS and web transactions); and a table changed in step 2 does not regroup: groups stay, and a person can still move a datasource.
6. Fields, calculations, connections, and metadata features are unchanged here; section 14 proposes changes to the connections and the empty lists. The fields feature already holds the custom SQL's output names.

## 5. Finding the tables

**Tableau side** (`table_matching.datasource_columns`): a custom SQL relation becomes one Tableau table per table the SQL reads, after temp tables are followed, holding the columns the SQL reads from it, under their names in that table and not under the output aliases. Output columns that read no table column (constants, `COUNT(*)`) add nothing. The datasource's physical fields from the custom SQL relation are not added, because their names are aliases.

**Case A: Databricks SQL.**

1. Each table name is looked up in Unity Catalog with the Job's identity (`unity_catalog.get_table`), without needing the table list. Found and readable: used, as "named in the custom SQL"; no step 2 question. Two-part names are completed with the connection's catalog. This holds when the Tableau connection points at another Databricks workspace too, with a warning: the connection's `server` is compared with the workspace the Job runs in (host only, case-insensitive), and a different host adds `other_workspace: <host>` to the match.
2. Columns without a prefix are then placed with the table's columns.
3. A name that is not found or not readable (another metastore, `hive_metastore`, a renamed catalog) is matched like case B.

**Case B: another warehouse.**

1. The SQL's table names become Tableau-side names for the table list (`table_list.tableau_names`): a line such as `ANALYTICS.PUBLIC.ORDERS: main.sales.orders` or `Orders: main.sales.orders` pairs that table.
2. Their database and schema join the schema evidence, and their names join the name tie-breaker.
3. Columns are the traced columns: `"Order ID" AS order_id` counts as `Order ID`, and both names find `sales_order_id` as today.
4. The smallest covering set and the outcome rules (given, found, needs a choice, not found) are unchanged.

**Mapping rows:** `source.table` is the table's full name in the SQL, always with `source.datasource`. The row's `match` block records `custom_sql: true`, and `through_temp_table: "#x"` for a table reached through a temp table. `_mapping_targets` also matches rows against the tables the datasource's SQL reads. A hand-written detailed mapping may name the SQL's table or the relation's name; both are accepted.

**Full names in the user's mapping:** today `_mapping_targets` compares only the bare table name, so a row for `SALES.PUBLIC.ORDERS` also matches any other datasource's `orders`. A row that gives `source.database` or `source.schema` now pairs only with a table of that database and schema (case-insensitive, with the connection filling the SQL's short names as in section 3.1); a row that gives only `source.table` pairs by bare name, as today. This holds for plain Tableau tables too, whose connection records the database and schema.

## 6. Step 2

This part needs an App release; the workflow changes before it work with today's App, which ignores the new fields.

Same item as today: *Which Databricks tables hold the data of X?* Each proposed table says which SQL table it stands for:

- ☑ `main.sales.orders`, for `ANALYTICS.PUBLIC.ORDERS` in the custom SQL: has 6 of the 7 columns the SQL reads from it

A **Show the custom SQL** toggle, closed by default, shows each custom SQL relation as it reads in Tableau's Custom SQL dialog: `<` and `>` single again, parameters as `<Parameters.Start Date>`, and the author's line breaks and comments kept. It is read-only. A datasource with several custom SQL relations has one toggle per relation, titled with the relation's name. When the SQL reads temp tables, the connection's Initial SQL is shown below it, under its own heading. The text reaches the App through `table_match_summary` (`custom_sql: [{relation, dialect, sql, initial_sql}]`). Case A tables found by name sit in "Found automatically", except when the custom SQL read them in another workspace: that datasource stays open, with no question, and the table says *"The custom SQL read this table in another workspace (`<host>`). The same name here may hold different data."* Unreadable SQL says why in one sentence and offers **Add a table…**, as for any datasource whose tables were not found.

## 7. What Genie Code gets

The target profile gets a `custom_sql` block per datasource: the dialect, the SQL, the Initial SQL with each temp table's definition, each table it reads with the Databricks table chosen for it, the column trace, and the parameters. One prompt paragraph, in both the build and the repair prompts:

> This datasource is built on custom SQL. Write the Metric View source so it returns the same rows and columns as the SQL, under the same column names: for Databricks SQL, reuse it with the chosen table names; for another warehouse, translate it to Databricks SQL. When the SQL reads temp tables that the Initial SQL builds, write each one as a CTE from its definition; a variable the Initial SQL sets (`@AsOf`) becomes the expression that sets it. Anything that cannot be translated without changing results goes in `items_not_translated`.

The same names are what let the number check pair the extract's columns. Code translates nothing. Friendlier names go on the Metric View's dimensions and measures, never on the source columns.

### 7.1 Examples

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

**Case B, Synapse with a temp table.** Tableau measure `Net Sales = SUM(net)`; step 2 chose `main.sales.order_lines` and `main.sales.products`:

```sql
-- Initial SQL in Tableau
DECLARE @AsOf AS DATE = (SELECT MAX(CalendarDate) FROM ref.FiscalCalendar)
IF OBJECT_ID('tempdb..#orders') IS NOT NULL DROP TABLE #orders
CREATE TABLE #orders WITH (DISTRIBUTION = ROUND_ROBIN) AS
SELECT o.StoreID AS store_id, o.NetAmountUSD AS net, pr.Category AS category
FROM sales.OrderLine o JOIN ref.Product pr ON o.ProductID = pr.ProductID
WHERE o.OrderDate <= @AsOf
OPTION (FORCE ORDER)

-- Custom SQL in Tableau
SELECT * FROM #orders WHERE category <<>> 'Gift Card'

-- Source written by Genie Code
WITH orders AS (
  SELECT o.store_id, o.net_amount_usd AS net, pr.category
  FROM main.sales.order_lines o JOIN main.sales.products pr ON o.product_id = pr.product_id
  WHERE o.order_date <= (SELECT MAX(calendar_date) FROM main.sales.fiscal_calendar)
)
SELECT * FROM orders WHERE category <> 'Gift Card'
```

Code finds `sales.OrderLine` and `ref.Product` as the tables read and traces `net` to `NetAmountUSD`; `ref.FiscalCalendar`, read only by the variable, is recorded as a filter table. Genie Code writes the CTE.

## 8. Hard cases

- **Parameters in the SQL:** parsed at their default value; Genie Code is told which parameter each marker is.
- **`UNION`:** the tables of every branch; an output column reads what it reads in each branch.
- **Several custom SQL relations, or custom SQL joined to tables:** each relation is read on its own; Tableau's joins and relationships between them stay as they are.
- **Same SQL in several datasources:** the hash is a grouping signal; each datasource still gets its own mapping rows.
- **Temp tables:** followed through the Initial SQL (section 3.2). Unreadable when a stored procedure or dynamic SQL builds them, or when several statements fill one.
- **Variables** (`@AsOf`): kept as values; the tables a variable's query reads are recorded as filter tables, not as tables the output comes from.
- **Stored procedures and table functions** as the query (`EXEC dbo.GetSales @Year = 2024`, `TABLE(RESULT_SCAN(...))`): unreadable; sqlglot reads them without an error and would invent tables (`dbo.GetSales`), so they are caught by statement type first.
- **Views:** a view the SQL names is used as named. In case A its Unity Catalog record holds its definition, whose tables are added to the grouping evidence, so a datasource reading the view and one reading its tables look alike. In case B a view is a table like any other.
- **Table names set by parameters** (`FROM <Parameters.Table>`): unreadable.

## 9. Tests

Synthetic fixtures only; no customer files. The T-SQL fixtures copy the shapes in section 2:

- Databricks: CTE, struct fields, a renamed and a computed column, `>>` escaping, two-part names.
- Snowflake: quoted identifiers, `IFF`, `DB.SCHEMA.TABLE`.
- SQL Server and Azure Synapse: `[schema].[table]`, `TOP`, `ISNULL`, `<<>>` and `>>=`, a parameter marker, a four-part linked-server name, a custom SQL relation with an author's label, and a custom SQL field with Tableau's duplicate suffix and a caption (the parser keeps the caption; matching uses the traced table column).
- Initial SQL: Synapse `CREATE TABLE #x WITH (DISTRIBUTION = …, CLUSTERED COLUMNSTORE INDEX) AS SELECT … OPTION (FORCE ORDER)`, `SELECT … INTO #x`, a temp table read by another temp table, `DECLARE @d = (SELECT …)`, `IF OBJECT_ID(…) IS NOT NULL BEGIN DROP TABLE #x END`, a commented `--EXEC`, statements without semicolons, `CASE … END` inside a select list (not a statement end), and `SELECT * FROM #x` as the custom SQL.
- Postgres: a `SET` Initial SQL and custom SQL in a relationship model.
- Oracle (`schema.table@link`), MySQL (`database.table`), BigQuery (`project.dataset.table`).
- Unreadable: `EXEC` as the query, a temp table built by a procedure, dynamic SQL, `TABLE(RESULT_SCAN(...))`, a parameter as table name; and `SELECT *` over a real table.
- Grouping: two datasources whose custom SQL keeps the default name but reads different tables do not look alike; a datasource reading a table directly and one reading it through a temp table do; two datasources on different source databases mapped to one Databricks table look alike; two tables with one bare name mapped to different tables do not; a `needs_choice` table counts under its own name; a shared date table counts little; one column under a Tableau duplicate suffix in one datasource and without it in another counts as one field.
- Full names: a mapping row with a database and schema pairs only with that table.
- Prompt: the grouping prompt test checks the new sentences and that `tables_read` and `custom_sql` are in the request.

New `test_custom_sql.py` (reading, Initial SQL, temp tables); additions to `test_tableau_parser.py`, `test_semantic_groups.py` (features, request), `test_table_list.py` (names from SQL), and `test_table_matching.py` (case A lookup, case B pairing, renamed-column evidence, fallback).

`scripts/check_custom_sql.py <folder>` reads a folder of `.tds`/`.twb`/`.tdsx`/`.twbx` files locally, opening only the XML in packages, and prints counts and reasons only (relations, dialects, tables found, temp tables followed, columns traced, unreadable reasons), never names, so it can run on customer files.

## 10. Testing in Databricks

The Propose job is where these changes run: `inventory_inputs`, `analyze_datasources` (reading, section 3), `match_tables` (section 5), `prepare_semantic_grouping` (the score and request, section 4), and the Genie Code task with the new prompt. `inventory_inputs` unzips only the `.tds`/`.twb` definitions of a package; extracts are listed and never copied or read, so a Propose run reads no extract data.

1. **Locally first:** the tests, and `scripts/check_custom_sql.py` on the real files, whose counts must match section 2.
2. **A separate deployment:** `deploy.py` with the tester's own profile and the `dev` target deploys the workflow's Jobs and Genie Code tasks under the tester's name (`[dev <user>] …`), next to any other user's deployment of the same workflow and without touching it. The App is not redeployed: the new IR and request fields are additions that today's App ignores.
3. **One Propose run**, started once with `--no-wait`, on the real files' folder (`datasources_path`), with a mappings folder that holds no table list (`mappings_path`), and its URL reported.
4. **What to look at** when it finishes, only when asked: the Datasource IR's `custom_sql_read` for each relation (tables, temp tables, columns traced) against the local counts; the grouping request (no `custom sql query|text`, `tables_read` and `custom_sql` present, the pairs at the cutoff); and Genie Code's proposal (whether its rationales name shared tables rather than shared relation names, and which datasources it leaves for a person).
5. **A comparison**, only with the user's approval because it is a second run: the same Propose on `main`, or an earlier run on the same files if one exists, to compare the grouping requests and proposals.

### 10.1 First run (2026-12-09)

The real files' Databricks tables do not exist yet, so the table list named one existing schema that holds none of them. Three changes were needed in the test deployment only, none of them in the repo:

- `match_tables` stops a run when no datasource's tables are found; it was made to print a warning instead.
- `table_mapping.load_table_mapping` stops on a mapping without rows, and grouping calls it twice; it was made to return the empty mapping.
- The workspace installs packages from its own PyPI mirror, so every job environment got one more dependency line, `--index-url=<the mirror>`.

Result, all 32 datasources "not found":

- All 41 custom SQL relations were read, with tables, as in the local check; 19 read temp tables. No pair shared a value through the name `Custom SQL Query`; 229 pairs went to Genie Code.
- Genie Code placed every datasource in 16 groups. 12 were kept; 4 at confidence below 0.65 (two pairs that share a subject but no tables, and two datasources on generically named tables) wait for a person in step 2. Its reasons name the tables read through custom SQL.
- Two datasources were grouped because they read 5 of the same tables, all reached through Initial SQL temp tables in one of them. Their score stayed under 0.10: one reads 28 tables through 23 custom SQL relations, so 5 shared tables move its Jaccard little. Comparing a pair by the share of the smaller datasource's tables is a candidate for section 14, measured first.
- Datasources of a `.tds` without a caption are named after their connection's server, not their file name; step 2 shows those names.

## 11. Phases

1. Read the SQL, the Initial SQL, and temp tables; save it in the IR (`sqlglot` pin); `scripts/check_custom_sql.py`. Built.
2. Grouping: tables read as evidence for every datasource (also through custom SQL and temp tables), certain Databricks tables in place of names, the request's `tables_read` and `custom_sql`, the prompt, the Home page. Built.
3. Test phases 1 and 2 in Databricks (section 10). Done 2026-12-10 on a real set of files (section 10.1), with the test-only changes listed there; table matching was not tested, because the files' Databricks tables do not exist yet.
4. Matching and mapping rows: case A, then case B; full names in the user's mapping. Built 2026-12-15 and tested on made-up custom SQL; a live test needs Databricks tables that hold the files' data (section 10). The step 2 note for another workspace comes with phase 5.
5. Genie Code hand-off (target profile, build and repair prompts); then Step 2 evidence, the other-workspace warning, and the SQL toggle in an App release. Built 2026-12-16: the target profile's `custom_sql` (`table_matching.custom_sql_context`, one entry per relation, with the Databricks tables the group mapping chose for each table the SQL reads), one paragraph in each prompt, and in step 2 "for `<SQL table>` in the custom SQL" next to each table, the other-workspace note, and Show the custom SQL (`dialog_sql`, the Initial SQL once per datasource).
6. Live check of the migration: a real Databricks-SQL workbook (not committed) and a synthetic case B workbook against copied tables.
7. Grouping score changes, only after their test passes (section 14.4): fixes A to C, tables that feed measures counting more (section 4.2), and fields by their remote name (section 3.5).
8. One Metric View per group (built 2026-12-17, to measure live): a group is one Metric View with one source, so a custom SQL that aggregates or filters its rows is grouped apart from datasources reading the same tables as they are. `custom_sql.row_shape` records how a query's rows differ from its tables' rows (`groups_by`, `filters` also inside temp tables and against Initial SQL variables, `distinct`, `limit`); the grouping request carries it as `custom_sql[].rows` and the prompt has the rule; step 2 (`server/table-choices.ts` `rowsCheck`) marks a group that still mixes them orange, with the datasources to move, and clears it once they are apart. Found in the live check: Genie Code grouped DBU Cost by SKU (one week, priced, per day and SKU) with two row-level datasources on `system.billing.usage` at 0.9, and the build could not serve the row-level fields. The public samples have no custom SQL; measure on the phase 6 files, then the real files of section 2. First live run on the real files (2026-12-18): 40 of their 41 custom SQL relations aggregate or filter, and the first prompt wording ("put datasources in one group only when one source can return the rows each of them reads") made Genie Code put each of the 32 datasources in a group of its own (before: 12 groups and 6 unplaced), also seven plain-table reports reading different tables. The rule now applies only to datasources that read one of the same tables, restates that datasources on different tables still belong together, and a prompt test keeps the old wording out; step 2's check also compares the source tables (`source_tables`, by schema.table) when no Databricks table is found, and `groups_by` names grouped columns by their output names.
9. One Metric View at the finest grain (not built; needs both parts): for a group that keeps such datasources together, Genie Code builds the source at the finest grain and moves the custom SQL's grouping and filters into its measures (`SUM(...) FILTER (WHERE ...)`), and the number check gets a mode that queries the Metric View grouped and filtered like the SQL and compares it row by row with the extract (live data against a snapshot: say when a difference may come from data that changed since the extract). Rounding the SQL does per group can only happen once at query time, so such measures may differ by cents and are listed as approximations. Step 2 would then offer "Build them as separate Metric Views" or "Build one Metric View at the finest grain" on a flagged group.

## 12. Cost

Parsing is in memory, well under a second per datasource; the longest Initial SQL seen (about 350 lines) parses in a fraction of a second. Case A adds one Unity Catalog lookup per table named in the SQL, about a second each, in the Propose task already running. No SQL warehouse. The test in section 10 is one deployment (about 2 minutes) and one Propose run (serverless tasks and one Genie Code grouping).

## 13. Decided

1. Case A tables are used without asking, also when the Tableau connection points at another Databricks workspace, with the warning in sections 5 and 6.
2. Step 2 shows each custom SQL as it reads in Tableau, behind a toggle (section 6).
3. Genie Code keeps the SQL's column names (section 7).
4. Grouping uses the Databricks tables as evidence where they are certain, for every datasource (section 4). This partly reverses `TABLE-MATCHING-PLAN.md` section 5, which points here.
5. Initial SQL is read, and temp tables are followed to the tables they read (section 3.2), because most custom SQL on SQL Server and Synapse in real files reads them.
6. The workflow is tested in Databricks with a separate deployment of its Jobs, without redeploying the App (section 10).

To check on real files: the connection class names Tableau writes for Fabric and the other connectors not yet seen (section 3.1).

## 14. Grouping score: proposed fixes, to test with more sample files

Status: proposed 2026-12-09, not decided. Release 0.1.0 ships the current score, which the Home page describes.

### 14.1 Two problems

Both were found by scoring all 120 pairs of the 16 datasources in 11 public Tableau sample workbooks with `semantic_groups.semantic_similarity`:

1. **Connection types add the same points to unrelated pairs.** Nearly every datasource has the `federated` wrapper and an extract (`hyper`), so the connections list (10%) gives every pair 0.05 to 0.10. As a result, 53 of the 120 pairs reach the 0.10 cutoff that sends a pair to Genie Code. Leaving out the wrapper and extract types is not enough: unrelated Excel datasources still share `excel-direct`, and a migration on one warehouse would share `snowflake`.
2. **A list empty in both datasources counts as a full match.** `_jaccard` returns 1.0 when both lists are empty, so two datasources without calculations get 0.30 for nothing. No sample pair has this, so the samples cannot show its effect.

### 14.2 What the samples show

Subjects were labeled by hand: the four Superstore business datasources are one subject, the in-store and online transactions another, and each other workbook its own. Helpers were left out.

| 120 sample pairs | Current score | Wrapper and extract types left out, empty lists left out |
|---|---|---|
| Same subject | 0.34 to 0.64 | 0.34 to 0.64 |
| Different subjects | at most 0.11, median 0.08 | at most 0.11, median 0.05 |
| Gap between the two | 0.22 | 0.22 |
| Pairs at 0.10 or more | 53 | 52 |

The samples already separate well, and the first version of the fixes changes almost nothing. So nothing is shipped until more varied files show a difference.

**The real files of section 2** are the case the samples lacked: 32 datasources, most on SQL Server, nearly all with an extract, 6 without calculations. Fixes A and B, on top of the custom SQL tables of section 4, bring the pairs at the 0.10 cutoff from 253 of 496 to 20. Their folders are teams, not subjects, so these counts cannot yet tell whether the pairs that drop are the right ones: that needs labels (section 14.4, step 2).

| 496 real pairs | Pairs at 0.10 or more | Pairs across team folders at 0.10 or more |
|---|---|---|
| Score before custom SQL | 253 | 201 |
| Custom SQL tables (section 4) | 229 | 178 |
| Custom SQL tables, fixes A and B | 20 | 7 |

### 14.3 Proposed fixes

- **A. Drop the connection-types list.** The source system becomes part of each table's identity instead: its full name, with server, database, and schema, when the Databricks table is not certain (section 4). Starting value: the list's 10% is shared out over the other lists in proportion to their weights.
- **B. Leave out a list empty in both datasources,** and share its weight out over the lists either datasource has.
- **C. The 0.10 cutoff** is set again from the measurements once A is in.

### 14.4 How the fixes are tested before they are built

1. **More sample files**, with the cases the fixes target: datasources without calculations, many datasources on one warehouse (Snowflake, SQL Server), unrelated subjects on the same connection, copies of one workbook, and custom SQL. Real customer files are scored locally and never committed.
2. **Labels:** for each set of files, a person writes down which datasources share a subject, which are the groups expected.
3. **Scoring check** (`scripts/check_grouping_scores.py`, committed with the fixes): it scores every pair with the current and the proposed score, reading the labels from a file, and reports the range within subjects, the highest score across subjects, the gap, and the pairs at or above the cutoff. It runs locally, without Databricks.
4. **Genie Code check, only with the user's approval**, because it costs Job runs: Propose a few times on each set with each score, and compare the groups with the labels: datasource pairs put together that should be, and pairs put together that should not be.
5. **Ship when** the gap shrinks on no set, widens on a set with the targeted cases, and Genie Code's groups are no worse. The same commit updates the Home page ("How datasources are grouped") and the release notes.

### 14.5 First measurement (2026-12-16)

`scripts/check_grouping_scores.py` on the 11 public sample files (17 datasources, 5 of them helpers, which are left out; 66 pairs), with the labels of section 14.2 and today's score, which already counts custom SQL by its tables. Fix A here only drops the connection-types list; the source system is not yet part of each table's identity. "Smaller share" compares tables read by the share of the smaller datasource's tables the other reads (the candidate from section 10.1).

| Score | Same subject, lowest | Different subjects, highest | Gap | Pairs at 0.10 (different subjects) |
|---|---|---|---|---|
| Current | 0.335 | 0.112 | 0.224 | 27 (19) |
| A | 0.261 | 0.016 | 0.246 | 8 (0) |
| B | 0.335 | 0.112 | 0.224 | 27 (19) |
| A and B | 0.261 | 0.016 | 0.246 | 8 (0) |
| A, B, smaller share | 0.493 | 0.016 | 0.477 | 8 (0) |
| A and B, fields by remote name | 0.262 | 0.016 | 0.246 | 8 (0) |

On these files A removes every different-subject pair from the cutoff; B and fields by remote name change nothing, because no pair has a list empty in both and no field carries Tableau's duplicate suffix. Nothing ships until the real files of section 2 are labelled and scored, and Genie Code's groups are compared (section 14.4, steps 2 and 4). Tables that feed measures (section 4.2) are not in the check yet.
