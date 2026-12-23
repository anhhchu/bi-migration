# Table List Guide

A migration needs your Tableau files and one short **table list**: a file that names the Databricks schemas or tables that hold the data. That is all that is needed. The workflow finds which tables hold each Tableau datasource's data, and Genie Code decides the columns, joins, and grain when it builds each Metric View; the number check then compares the results with Tableau.

## The table list

Put a `.txt`, `.csv`, `.yaml`, `.yml`, or `.json` file in the migration's `mappings/` folder (the Upload page does this for you). The file name does not matter, and several files are read together.

A table list has up to three parts. Only the first is needed, and the headings are optional:

```text
# 1. Where to search: Databricks schemas or tables
main.sales
main.finance.general_ledger

# 2. Optional: the tables a Tableau datasource or table reads
Superstore: main.sales.orders, main.sales.customers
Returns: main.sales.order_returns

# 3. Optional: renamed columns, the source column, then its Databricks column
Sales: main.sales.orders.net_amount_usd
Orders.OrderDate: main.sales.orders.order_dt
```

Each line is read on its own, by what is on it; the headings and the order of the lines do not matter:

| A line with | Means | Example |
|---|---|---|
| Only Databricks schemas or tables | Search these for each datasource's tables | `main.sales` |
| A Tableau datasource or table, and Databricks tables | It reads these tables | `Superstore: main.sales.orders` |
| A source column, and one Databricks column | The source column is this column, under another name | `Sales: main.sales.orders.net_amount_usd` |
| `#` at the start | A heading or a comment: never read for names | `# 1. Where to search` |
| No Databricks name | A note for Genie Code | `amounts are in cents` |

- **Databricks names** are full names: `catalog.schema` (or `catalog.schema.*`) for a schema, `catalog.schema.table` for a table, and `catalog.schema.table.column` for a column. Backticks are fine (`` `main`.`sales-eu`.orders ``).
- **Tableau names** are a datasource's name, its file's name, or a table's name, with any separator or wording: `:`, `->`, `=`, "uses", "is in". A datasource and one of its tables on a line pair that table only: `Superstore Returns: main.sales.order_returns`.
- **Notes** are passed to Genie Code as your own words, for example "use only current rows" or "amounts are in cents".

A name is used only if it exists in Unity Catalog and the Job may read it. Names that do not (a typo, `orders.csv`) are left out and listed, with their file and line, in step 2 and in the grouping review. The workflow's own schemas (the candidate Metric Views and the staging copies of Tableau extracts) are never searched. A schema search proposes tables only, never views or Metric Views: copies of Tableau extracts are often kept as views. To use a view, name it on its own line.

The same table list in YAML; JSON works the same way. The section names are for people, like the headings above: each entry under a section is read as one line.

```yaml
search:
  - main.sales
  - main.finance.general_ledger
datasources:
  Superstore: [main.sales.orders, main.sales.customers]
  Returns: main.sales.order_returns
renamed_columns:
  Sales: main.sales.orders.net_amount_usd
  Orders.OrderDate: main.sales.orders.order_dt
```

## Renamed columns (optional)

Part 3 of the table list. Add a line when a Databricks column's name does not say which source column it holds (`Sales` kept as `net_amount_usd`), so that table matching would not find it by name. Write the source column first, then the Databricks column's full name, `catalog.schema.table.column`; any separator works.

**Source column** means the remote field name: the original column name coming from the underlying database or data source. It is the name before anything renames it: a person's name for the field in Tableau, Tableau's "(table)" suffix, or `AS` in custom SQL. Step 2 lists columns by this name, with the name people gave the field in Tableau beside it in brackets.

| Tableau shows | Why it differs | Source column to write |
|---|---|---|
| `PIO End Date` | someone renamed the field in Tableau | `PIOEndDate` |
| `OrderDate (Orders)` | two tables have an `OrderDate` | `OrderDate` |
| `net`, from custom SQL `SELECT o.NetAmountUSD AS net FROM sales.OrderLine o` | the SQL renames it | `NetAmountUSD` |

A line holds for every datasource with that source column. When the column name is common, put the table or the datasource in front of it: `Orders.OrderDate` or `OrderLine / NetAmountUSD` (the table), `Superstore / Ship Mode` (the datasource Superstore). The name in front says which table's column you mean, so the line also holds for any other datasource that reads that same table (same server and database). A line for that other datasource itself still wins. A CSV row works the same way (`Sales,main.sales.orders.net_amount_usd`). The Databricks column must exist in that table; a line naming one that does not is left out and listed, like any other name. A line that names no source column of the datasources (for example the name after `AS`) pairs nothing.

A pair does three things: its table is searched like a listed table, table matching counts the source column as found in it, and when that table is used, the pair goes on the datasource's mapping row. Genie Code then reads that source column from exactly that Databricks column, and the number check pairs the extract's column with it. Step 2 shows the pair next to the table, as `Sales (as net_amount_usd, from your list)`.

## How tables are found

For each datasource, the tables a line pairs with it come first. Otherwise the workflow compares the datasource's columns with the columns of the listed tables, by name: case, spaces, `_`, and camelCase do not matter, and renamed columns are often still found (`Order ID` and `sales_order_id`, `City` and `city_name`, `Sub-Category` and `product_subcategory`). A renamed column your table list pairs counts as found in its table. It picks the smallest set of tables that holds the columns, so a Tableau table split over several Databricks tables (order lines, customers, products) is found as a set. Column names found this way are only evidence for finding tables; only the pairs your table list gives are written as a column mapping.

**Custom SQL:** a datasource built on custom SQL is matched by the tables its SQL reads, with the columns it reads from each (also in joins and filters, and through temp tables its Initial SQL builds), under their names in those tables, not the SQL's output names. When the SQL is Databricks SQL, the tables it names are used as named, with no question in step 2, also when the Tableau connection pointed at another Databricks workspace (the match records that workspace). SQL for another database (SQL Server, Synapse, Snowflake, Postgres) names its own tables: pair them on a line by their full name, `schema.table`, or bare name (`sales.OrderLine: main.gold.fact_sales`), or list the schemas to search. A renamed-column line names the column of the table the SQL reads (`NetAmountUSD`), not the name after `AS`.

In step 2, each table of such a datasource says which table of the SQL it stands for (`fact_sales`, for `sales.OrderLine` in the custom SQL), and **Show the custom SQL** shows the SQL as it reads in Tableau's Custom SQL dialog, with the Initial SQL when the SQL reads temp tables it builds. When Databricks SQL read its tables in another workspace, step 2 says so next to the datasource: the same name here may hold different data. Genie Code gets the SQL, its dialect and parameters, the Initial SQL and its temp tables, the Databricks tables chosen for each table the SQL reads, and where each output column comes from. It writes the Metric View's source to return the same columns as the SQL, under the SQL's names, which the number check pairs with the extract.

Each datasource gets one of these outcomes, shown in the grouping review:

- **Named in the table list:** a line names its tables.
- **Found:** its columns were found in a set of tables that no other listed table could replace about as well.
- **Needs a choice:** another listed table has the same columns, such as a copy in an archive schema or a view over the same table. The best set is used for now; to choose another, name the right tables on a line and propose again.
- **Not found:** no listed table has its columns. List the schema that holds them, or pair the datasource with its tables on a line.

When no datasource's tables are found at all, Propose still groups the datasources, from their Tableau files, and step 2 asks for each one's tables.

Each table's grain and business key are worked out from its data when the build runs (a declared key, or a column that is unique; versioned tables with `valid_from`/`valid_to` and similar columns are recognized, with their current rows). They are information for Genie Code and for you, never a question.

## Detailed table mappings (optional)

If you already have a table mapping, put it in `mappings/` too. Anything it spells out is passed on exactly: the Databricks table for each Tableau table, column pairs, conversions, grain, and keys. Any of these works:

```yaml
Orders: main.sales.orders
Returns: main.sales.returns
```

```csv
source_table,target_table,grain
Orders,main.sales.orders,one row per order line
```

```yaml
table_mappings:
  - source: { table: Orders, datasource: Superstore }
    target: { table: main.sales.orders, grain: one row per order line, business_keys: [order_id] }
```

Column and key names are flexible (`source_table`, `tableau_table`, `from`; `target_table`, `databricks_table`, `to`), and extra columns are ignored. Rows can sit under any list name (`table_mappings`, `mappings`, `dataset_mappings`, …); other top-level keys such as `domain` or `owner` are ignored. A row's columns can be a map (`{Order ID: order_id}`) or a list (`[{source_column: Order ID, target_column: order_id}]`), and a CSV can have one row per column; a column given as an expression (`net_amount_cents / 100.0`) is read as a conversion. Optional details such as `datasource`, `grain`, `business_keys` (or `keys`), and relationships improve the result. A Tableau table a detailed mapping maps is not searched again. A row whose source gives a schema or database, in the name (`SALES.PUBLIC.ORDERS`) or as `schema` and `database`, pairs only with a table of that schema and database; a row with only a table name pairs with every table of that name, as before.

The table list and any mapping are read in the first step of **Propose semantic groups**. A row or name that cannot be used (a missing table, a name that is not `catalog.schema.table`, or a table the Job cannot find or read) or a file that cannot be read is left out and listed, with its file and line, in step 2 and in the grouping review; the rest is used. The run stops only when nothing names a usable Databricks schema or table.

**Extracts built outside Tableau (for example Alteryx):** their table is always named `Extract`, so a mapping row `source: { table: Extract }` would apply to every such datasource. Give each its own row with `datasource`, for example `source: { table: Extract, datasource: Sales Output }`. If one row without `datasource` matches datasources that read different extracts, the run stops before grouping and names the datasources. Without a mapping, such datasources are matched on their columns only.

## Review rules

- Use physical governed tables, not compatibility views, unless explicitly approved.
- Treat a table that needs a choice as a review item: name the right tables in the table list.
- Record unsupported Tableau calculations with a governed disposition.
- Revise the table list or mapping when repair evidence identifies a datasource, relationship, or conversion defect.
