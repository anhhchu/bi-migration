# Table Matching Plan

Let people start a migration with only their Tableau files and a rough list of the Databricks tables or schemas that replace them. The Propose Job reads the Tableau metadata, finds which Databricks tables hold each datasource's data, and asks a person only when that is unclear. Unclear cases are settled in step 2, before the groups are approved and migrated. Columns, joins, grain, and filters are left to Genie Code when it builds the Metric View, and the number check verifies the result.

Status: plan only (branch `table-matching`). Nothing here is built yet.

## 1. Why

Today every Tableau table needs a row in a table mapping file, and a row matches only when its Tableau table name is exactly right (`semantic_groups._mapping_targets`). Writing that file is the slowest part of starting a migration, and its layout is easy to get wrong: a mapping in another layout can fail the whole Propose Job (run 2026-12-05: rows under `dataset_mappings:` were read as a simple map, and `domain: superstore` was taken as a table pair).

People often cannot write a correct mapping anyway. The new tables rarely have the Tableau table's grain: one Tableau table (Orders, one row per order line) may be split over several Databricks tables (order lines, customers, products), or kept in a versioned table with one row per recorded change. Matching columns one to one, by a person or by the Job, is the wrong question. The right one is: which Databricks tables hold this datasource's data? Genie Code already works out columns, joins, and grain when it builds the Metric View, and the number check compares the result with Tableau.

## 2. What people provide

Tableau files as today, plus one of:

- **A table mapping** (YAML, JSON, or CSV), as today. Every row it gives is used as-is, including any columns, grain, keys, and conversions it states.
- **A list of Databricks tables** in free form, typed into the App or saved as a `.txt` file in `mappings/`. One entry per line:

  ```text
  main.sales                         # search every table in this schema
  main.sales.orders                  # consider this table
  main.finance.*                     # same as main.finance
  Orders -> main.sales.orders        # Tableau table Orders reads main.sales.orders
  Orders -> main.sales.customers     # ... and main.sales.customers (a split table)
  Returns = main.sales.order_returns # "=", "->", ",", or ":" all mean "reads"
  ```

- **Both.** Rows with a Tableau table are exact; everything else is searched.

At least one schema or table is required. The Job does not search a whole catalog or metastore: it would be slow, and similar tables in unrelated schemas would make most matches unclear.

## 3. Matching in the Propose Job

A new task, `match_tables`, runs after `analyze_datasources` and before `prepare_semantic_grouping`. Grouping already depends on each datasource's Databricks tables (a datasource without target tables is not a business datasource), so matching has to come first.

### 3.1 Tableau side (already in the datasource IR)

For each datasource, all the physical tables it reads (`relations`):

- table name (`name`, `table`), normalized as today by `_relation_name` (brackets, schema prefix, file suffixes, Excel `$`);
- schema or database, where the connection records one (`relations[].attributes`, `connections[].attributes`);
- columns: `fields[]` with `kind = physical` (`remote_name`, `relation_name`), plus `relations[].columns` for text and Excel sources;
- where the data comes from (`extract_origin`): live, Tableau extract, or extract that is itself the source.

### 3.2 Databricks side (new)

The task reads the listed schemas and tables with one query per catalog on the SQL warehouse, from `information_schema`:

- `columns`: table, column name, data type;
- `tables`: table type and comment;
- `table_constraints` and `key_column_usage`: declared primary and foreign keys, where people declared them.

`information_schema` shows only what the Job's identity may read, so a table it cannot read is never proposed. The result is saved as `_internal/table-matching/candidates.json`.

### 3.3 Find each datasource's tables

The unit is the datasource, not the Tableau table, because the Databricks tables can be split or at another grain. The Job does not claim a Databricks table is equivalent to a Tableau table; it finds the tables that hold the datasource's data.

1. **Columns as evidence.** For each candidate table, which of the datasource's columns it has, by normalized name (case, spaces, `_`, camelCase). Column names find tables; they are never written as a column mapping.
2. **Smallest covering set.** Add the table that covers the most columns not yet covered, then the next, until adding tables stops helping. A table counts only if it covers a fair share of the columns that are left (starting value: 3 columns or 10%), so a lookup table that merely shares an `id` is not added.
3. **Tie-breakers.** Table name close to a Tableau table name; Tableau schema or database equals the Databricks schema; a declared foreign key to a table already in the set.
4. **Rows for grouping.** One mapping row per (Tableau table, Databricks table) pair, pairing each Databricks table with the Tableau table whose columns it covers most. A split table gives several rows with the same Tableau table, which the mapping already allows. No `columns` are written.

### 3.4 Outcome for each datasource

| Outcome | Rule (starting values, tuned on real files) | What happens |
|---|---|---|
| **Given** | every Tableau table has exact rows | used |
| **Found** | the set covers at least 80% of the datasource's columns, and no other table could replace one in the set equally well | used; shown in step 2 as found, no question |
| **Needs a choice** | another table covers the same columns about as well (a copy in another schema, an archive, a view over the same table), or the set covers 50–80% | proposed set used for grouping, marked provisional; question in step 2 |
| **Not found** | the best set covers less than 50% | proposed without tables; question in step 2 |

The rows become the normalized table mapping that grouping already reads (`table-mapping.normalized.yaml`), with one extra field per row: `match: {outcome, coverage, provisional}`. Grouping code does not change. The evidence is saved as `_internal/table-matching/matches.json` and summarized in the grouping review report.

### 3.5 What Genie Code gets

Genie Code builds the Metric View as today: it decides which columns to read, how to join the tables, and how to handle a different grain (for example, keeping only current rows of a versioned table). It gets the table set and, for each table, its columns, comment, and declared keys, plus hints from matching:

- "Tableau column Order Date was found by name in `main.sales.order_lines`";
- "`main.sales.customers` looks versioned (has `valid_from` and `valid_to`)".

Hints are not a mapping; Genie Code may ignore them. The number check then compares the Metric View with the Tableau extract, and remaining differences become step 3 items, as today. A table mapping that states columns, grain, or conversions is still passed on exactly.

### 3.6 Hard cases

- **Extract that is itself the source** (its table is named `Extract`): the name says nothing, so only columns count.
- **Custom SQL**: its result columns count; table names inside the SQL are not parsed in the first version.
- **Published datasources** (`sqlproxy`): there are no columns to match. The review says to upload the datasource's `.tdsx`, as today.
- **Same tables in many datasources**: each datasource gets its own set; an answer for one does not change another.

## 4. Step 2: check the tables

The Approve step gets a new card above the groups, shown only when something needs a person:

**Check the tables each datasource reads**: one item per datasource that needs a choice or whose tables were not found. Each item asks one question and each answer says what it changes:

- *Which Databricks tables hold the data of Superstore?* The proposed set is checked:
  - ☑ `main.sales.order_lines`: has 15 of Orders' 21 columns
  - ☑ `main.sales.customers`: has 5 of Orders' 21 columns
  - ☐ `main.sales_archive.order_lines`: has the same columns as `main.sales.order_lines`
  - **Add a table…**: opens the existing Unity Catalog table picker (no typing).
  - **Leave this datasource out**: it is not migrated.

  Saving says: "Genie Code builds the Metric View from these tables. It decides the columns, joins, and grain, and the number check compares the results with Tableau."
- *No listed table has Returns' columns.* Answers: **Add a table…**, **Leave this datasource out**.

Each table shows which Tableau columns it has, as evidence for the choice, read-only. Columns are not mapped in step 2. Fixing a column stays in step 3 (Table mapping), after the build and the number check show which columns are actually wrong.

Datasources whose tables were found are listed in a folded "Found automatically · N" line so a person can still change one. **Approve and migrate** stays disabled until every item is answered. Answers are saved in the run folder as `table-matching/decisions.json` (who, when, tables per datasource), the same way mapping edits are saved today (`mapping-changes.json`).

## 5. Migrate with the approved tables

The migration Job applies `decisions.json` when it writes each group's `mapping.yaml` (`build_semantic_groups` → `mapping_subset`). Before building, it re-checks the groups against the final tables with the existing proposal validation (`_validate_grouping_proposal`: target schemas compatible, every business datasource placed).

If a choice breaks a group, for example a datasource now reads a table in a schema that no longer fits its group, the migration stops before building anything. The App then offers **Propose again with these tables**, which starts Propose with the decisions as exact rows. That case should be rare: most choices are between near-identical tables.

## 6. Table mapping reader fixes (do first, small)

These fix the failed run and are needed by everything above.

1. **Find mapping rows in any list.** Use any top-level list whose items have a source and a target (`table_mappings`, `mappings`, `tables`, `dataset_mappings`, or another name), including per-row `columns` and `relationship`. This reads the dashboard workflow's layout too.
2. **Never read metadata as table pairs.** The simple map (`Orders: main.sales.orders`) is used only when there is no list of rows, and a key counts only if its value is a table name with three valid parts. Lines like `domain: superstore` or `mapping_version: 1.0.0` are ignored and listed as ignored.
3. **Skip and report.** A file or row that cannot be read is left out, with its file, line, and reason, in the grouping review and the App. The Job fails only when nothing usable is left (no rows and no list of tables to search).
4. **Check early.** Read the mapping and the table list in `inventory_inputs`, the first task, so a mapping that cannot be used fails within a minute instead of after the datasources are analyzed.

## 7. App changes

- **Upload files:** a "Databricks tables" box beside the file picker (saved as `mappings/databricks-tables.txt`). The readiness check needs Tableau files and either a table mapping or at least one listed table.
- **Use existing Volume files:** the mapping path also accepts a `.txt` table list.
- **Approve step:** the "Check the tables each datasource reads" card (section 4), reusing the Unity Catalog table picker and save pattern of `MappingEditor`.
- **Run browser:** a proposal with open table questions says so in its status, so people know step 2 needs them.
- **Step 3:** unchanged. The Table mapping editor keeps column fixes, with Genie Code's choices from the built Metric View as suggestions.

## 8. Phases

| Phase | Scope | Proves |
|---|---|---|
| 0 | Reader fixes (section 6) | the failed run's files work; one bad file no longer fails the Job |
| 1 | Table list input, `match_tables` (columns as evidence, smallest covering set), hints for Genie Code, tables in the grouping review | a Superstore upload with only `main.superstore` listed finds every datasource's tables, including split tables |
| 2 | Step 2 card, `decisions.json`, migration applies decisions and re-checks groups | unclear tables are settled before migrating |
| 3 | Stronger evidence for unclear cases only: row counts and simple column profiles of the Tableau extract against each candidate; Genie Code suggests a choice with a reason | fewer questions for people |
| 4 | Propose again with these tables; table names inside custom SQL | the rare cases |

## 9. Tests

- Reader: each accepted layout, the dashboard layout, metadata lines ignored, a bad row skipped with its location, a bad file skipped, nothing usable → clear failure.
- Table list parser: schemas, tables, `*`, each pair separator, several rows for one Tableau table, comments, blank lines, invalid names reported.
- Matching: column name normalization; a split table found as a set; a lookup table sharing only an `id` left out; `Extract` tables matched on columns only; a copy in another schema → needs a choice; each outcome's thresholds.
- End to end on the Superstore fixtures: tables in one schema → all found; the same tables copied to a second schema → needs a choice; a table removed → lower coverage or not found; a versioned table → hint passed to Genie Code.
- App: readiness with a table list and no mapping; the step 2 card disables Approve until every item is answered; saved decisions reach the migration Job.

## 10. Open questions

1. Should Genie Code be allowed to settle a needs-a-choice case on its own when its reason is strong (phase 3), or always leave the final pick to a person with its suggestion preselected?
2. If neither a table mapping nor a table list is given, should the Job refuse to start (proposed), or search a default schema chosen at install?
3. When a step 2 choice breaks a group, should the App propose again automatically, or ask first?
4. Are the starting thresholds (80% of columns to count as found, 50% minimum, 3 columns or 10% for a table to join the set) acceptable to start, tuned on the first real migrations?
