# Table Matching Plan

Let people start a migration with only their Tableau files and a short file that lists the Databricks tables or schemas to use, in any wording. The Propose Job reads the Tableau metadata, finds which Databricks tables hold each datasource's data, and asks a person only when that is unclear. Unclear cases are settled in step 2, before the groups are approved and migrated. Columns, joins, grain, and filters are left to Genie Code when it builds the Metric View, and the number check verifies the result.

Status: plan only (branch `table-matching`). Nothing here is built yet.

## 1. Why

Today every Tableau table needs a row in a table mapping file, and a row matches only when its Tableau table name is exactly right (`semantic_groups._mapping_targets`). Writing that file is the slowest part of starting a migration, and its layout is easy to get wrong: a mapping in another layout can fail the whole Propose Job (run 2026-12-05: rows under `dataset_mappings:` were read as a simple map, and `domain: superstore` was taken as a table pair).

People often cannot write a correct mapping anyway. The new tables rarely have the Tableau table's grain: one Tableau table (Orders, one row per order line) may be split over several Databricks tables (order lines, customers, products), or kept in a versioned table with one row per recorded change. Matching columns one to one, by a person or by the Job, is the wrong question. The right one is: which Databricks tables hold this datasource's data? Genie Code already works out columns, joins, and grain when it builds the Metric View, and the number check compares the result with Tableau.

## 2. What people provide

Tableau files as today, plus at least one **table list**: a file in `mappings/` that names the Databricks schemas or tables to use. It is required and it is all that is needed. Any wording works, and any `.txt`, `.csv`, `.yaml`, `.yml`, or `.json` file is read the same way. For example:

```text
main.sales
Superstore uses main.sales.orders and main.sales.customers
Returns: main.sales.order_returns
```

- A line with only Databricks names says where to search (`main.sales`, `main.sales.orders`, `main.finance.*`).
- A line that also names a Tableau datasource or table says that it reads those tables. Any separator or wording works (`:`, `->`, `=`, "uses", "is in").
- A detailed table mapping (YAML, JSON, or CSV) is still welcome; any columns, grain, keys, or conversions it spells out are passed on exactly.

There is no text box in the App: the list is always a file, so both input methods (Upload files, Use existing Volume files) read it the same way, and it stays in the Volume with the migration for re-runs.

## 3. Reading the table list (no Genie Code needed)

The list is read deterministically, because only two kinds of names matter and both can be checked:

1. **Databricks names** have a fixed shape: `catalog.schema.table`, `catalog.schema`, or `catalog.schema.*`, with backticks allowed. Every such name in the file is kept only if it exists in Unity Catalog and the Job may read it. Look-alikes (`1.0.0`, `orders.csv`, a schema that does not exist) are ignored and listed as ignored.
2. **Tableau names** come from a known list: the datasources and tables in the uploaded Tableau files. A line that mentions one of them (normalized as `_relation_name` does: case, brackets, file suffixes) pairs it with the Databricks tables on the same line.
3. **Structured files** (YAML, JSON, CSV in a known layout) are read with the existing reader for their details; their names are read the same way as any other text, so a file in an unexpected layout still yields its names instead of failing the Job.
4. **Notes for Genie Code.** The file's text is passed to Genie Code as the user's notes when it builds the Metric View, so prose such as "use only current rows" or "amounts are in cents" is not lost. No separate Genie Code step interprets the file.

If real files later show wording that this misses (for example "don't use the old table"), an AI reading step can be added then.

The workflow's own schemas are never searched, even if listed: the candidate Metric View schema and the staging schema. The staging schema holds copies of the Tableau extracts, which would match every column and be wrong.

## 4. Matching in the Propose Job

A new task, `match_tables`, runs after `analyze_datasources` and before `prepare_semantic_grouping`. Grouping already depends on each datasource's Databricks tables (a datasource without target tables is not a business datasource), so matching has to come first.

### 4.1 Tableau side (already in the datasource IR)

For each datasource, all the physical tables it reads (`relations`):

- table name (`name`, `table`), normalized as today by `_relation_name` (brackets, schema prefix, file suffixes, Excel `$`);
- schema or database, where the connection records one (`relations[].attributes`, `connections[].attributes`);
- columns: `fields[]` with `kind = physical` (`remote_name`, `relation_name`), plus `relations[].columns` for text and Excel sources;
- where the data comes from (`extract_origin`): live, Tableau extract, or extract that is itself the source.

### 4.2 Databricks side (new)

The task lists the tables of each listed schema, and gets each listed table, through the Unity Catalog API (`tables.list` and `tables.get`). Each answer includes the table's columns, comment, and declared keys, so no SQL warehouse is needed. The API shows only what the Job's identity may read, so a table it cannot read is never proposed. The result is saved as `_internal/table-matching/candidates.json`.

### 4.3 Find each datasource's tables

The unit is the datasource, not the Tableau table, because the Databricks tables can be split or at another grain. The Job does not claim a Databricks table is equivalent to a Tableau table; it finds the tables that hold the datasource's data.

1. **Lines in the table list come first.** Tables a line pairs with a datasource or Tableau table are used for it.
2. **Columns as evidence.** For each candidate table, which of the datasource's columns it has, by normalized name (case, spaces, `_`, camelCase), or loosely when one name contains the other's words (`Order ID` and `sales_order_id` share `order_id`). Column names find tables; they are never written as a column mapping.
3. **Smallest covering set.** Add the table that covers the most columns not yet covered, then the next, until adding tables stops helping. A table counts only if it covers a fair share of the columns that are left (starting value: 3 columns or 10%), so a lookup table that merely shares an `id` is not added.
4. **Tie-breakers.** Table name close to a Tableau table name; Tableau schema or database equals the Databricks schema; a declared foreign key to a table already in the set (declared keys are often missing, so they only break ties).
5. **Rows for grouping.** One mapping row per (Tableau table, Databricks table) pair, pairing each Databricks table with the Tableau table whose columns it covers most. A split table gives several rows with the same Tableau table, which the mapping already allows. No `columns` are written.

### 4.4 Outcome for each datasource

| Outcome | Rule (starting values, tuned on the first real migrations) | What happens |
|---|---|---|
| **Given** | the table list pairs every Tableau table of the datasource | used |
| **Found** | no other table could replace one in the set about as well, and the set either covers at least 80% of the datasource's columns or is clearly ahead: at least twice the columns of the next best set, and at least 30% | used; shown in step 2 as found, no question |
| **Needs a choice** | another table covers the same columns about as well (a copy in another schema, an archive, a view over the same table), or no set is clearly ahead | proposed set used for grouping, marked provisional; question in step 2 |
| **Not found** | no listed table has 3 or more of the datasource's columns | proposed without tables; question in step 2 |

The rule is relative on purpose. Migrated columns are often renamed (`Row ID` → `sales_line_id`, `Quantity` → `units_sold`, `Order Date` → `business_valid_from`), so even the right table may match only 40–50% of the columns by name. The table list already narrows the search to a few schemas, so a set that is clearly ahead of every other listed table is strong evidence.

The rows become the normalized table mapping that grouping already reads (`table-mapping.normalized.yaml`), with one extra field per row: `match: {outcome, coverage, provisional}`. Grouping code does not change. The evidence is saved as `_internal/table-matching/matches.json` and summarized in the grouping review report.

### 4.5 What Genie Code gets

Genie Code builds the Metric View as today: it decides which columns to read, how to join the tables, and how to handle a different grain (for example, keeping only current rows of a versioned table). It gets the table set and, for each table, its columns, comment, and declared keys, plus:

- hints from matching: "Tableau column Order Date was found by name in `main.sales.order_lines`"; "`main.sales.customers` looks versioned (has `valid_from` and `valid_to`)";
- the table list's text, as the user's notes (section 3).

Hints are not a mapping; Genie Code may ignore them. The number check then compares the Metric View with the Tableau extract, and remaining differences become step 3 items, as today.

### 4.6 Hard cases

- **Extract that is itself the source** (its table is named `Extract`): the name says nothing, so only columns count.
- **Custom SQL**: its result columns count; table names inside the SQL are not parsed in the first version.
- **Published datasources** (`sqlproxy`): there are no columns to match. The review says to upload the datasource's `.tdsx`, as today.
- **Same tables in many datasources**: each datasource gets its own set; an answer for one does not change another.

## 5. Cost

- **Discovery:** Unity Catalog API calls, one per listed schema or table, about a second each. They use no compute beyond the Propose task that is already running, and no SQL warehouse.
- **Matching:** in-memory comparison of names; well under a second for hundreds of tables.
- **Phase 3 evidence, unclear cases only:** row counts (usually answered from Delta table metadata) and simple column profiles, which read data, so their cost grows with table size. Limited to the top 2–3 candidates, on a sample.
- **Genie Code:** no extra step. Hints and notes go into the requests Genie Code already handles; a phase 3 suggestion for unclear cases goes into the grouping request.
- **The expensive outcome is a wrong match:** a group built against the wrong table costs a group build (about 25 minutes for Superstore) plus the fix. That is why unclear cases become a step 2 question instead of a guess.

## 6. Step 2: check the tables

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

**Fixing a wrong suggestion:**

- **Untick** a proposed table to remove it.
- **Tick** another candidate the Job found; each shows its evidence ("has 15 of Orders' 21 columns").
- **Add a table…** opens the Catalog → Schema → Table dropdowns of the step 3 Table mapping editor (`MappingEditor`). They list only what the signed-in person can see, and mark views. Two changes for step 2:
  - Catalog and Schema open on the schema from the table list, so usually only the Table dropdown needs a choice.
  - The Table dropdown lists the datasource's best-covering tables first, each with its column count ("order_lines: 15 of 21 columns"), then the rest alphabetically.
- After approval, a table can still be changed in step 3's Table mapping editor with the same dropdowns, then **Rebuild this group**.

Datasources whose tables were found are listed in a folded "Found automatically · N" line; opening one shows the same controls, so a person can still change it. **Approve and migrate** stays disabled until every item is answered. Answers are saved in the run folder as `table-matching/decisions.json` (who, when, tables per datasource), the same way mapping edits are saved today (`mapping-changes.json`).

## 7. Migrate with the approved tables

The migration Job applies `decisions.json` when it writes each group's `mapping.yaml` (`build_semantic_groups` → `mapping_subset`). Before building, it re-checks the groups against the final tables with the existing proposal validation (`_validate_grouping_proposal`: target schemas compatible, every business datasource placed).

If a choice breaks a group, for example Superstore and Sales Pipeline were grouped because both read `main.sales`, and Superstore now reads `main.crm` tables, the migration stops before building anything. The App then asks first: "These choices change the groups. Propose again with these tables?" **Propose again** starts Propose with the decisions as table list lines; the person can instead go back and change the choice. It asks rather than proposing again on its own, because a new Propose run takes several minutes and changing the choice is sometimes the better fix. That case should be rare: most choices are between near-identical tables.

## 8. Table mapping reader fixes (do first, small)

These fix the failed run and are needed by everything above.

1. **Find mapping rows in any list.** Use any top-level list whose items have a source and a target (`table_mappings`, `mappings`, `tables`, `dataset_mappings`, or another name), including per-row `columns` and `relationship`. This reads the dashboard workflow's layout too.
2. **Never read metadata as table pairs.** A value counts as a Databricks table only if it is a name that exists in Unity Catalog (section 3), so lines like `domain: superstore` or `mapping_version: 1.0.0` are ignored and listed as ignored.
3. **Skip and report.** A file or row that cannot be read is left out, with its file, line, and reason, in the grouping review and the App. The Job fails only when nothing usable is left.
4. **Check early.** Read the table list and any mappings in `inventory_inputs`, the first task, so input that cannot be used fails within a minute instead of after the datasources are analyzed.

## 9. App changes

- **Upload files:** the file picker takes the table list with the Tableau files, as it takes mapping files today. Next to it, a short example of the file:

  > **Add a file that lists the Databricks tables to use**, for example `databricks-tables.txt`:
  > ```text
  > main.sales
  > Superstore uses main.sales.orders and main.sales.customers
  > Returns: main.sales.order_returns
  > ```
  > Schemas or tables, one per line. Add which Tableau datasource or table uses them if you know it; any wording works. [More examples](Mapping guide)

  The readiness check needs Tableau files and a table list (any of the accepted file types).
- **Use existing Volume files:** the mapping field becomes "Table list file or folder", with the same example under it.
- **Mapping guide:** rewritten around the table list; detailed mapping layouts move to a later section.
- **Approve step:** the "Check the tables each datasource reads" card (section 6), reusing the Unity Catalog table picker and save pattern of `MappingEditor`.
- **Run browser:** a proposal with open table questions says so in its status, so people know step 2 needs them.
- **Step 3:** unchanged. The Table mapping editor keeps column fixes, with Genie Code's choices from the built Metric View as suggestions.

## 10. Phases

| Phase | Scope | Proves |
|---|---|---|
| 0 | Reader fixes (section 8) | the failed run's files work; one bad file no longer fails the Job |
| 1 | Table list reading (section 3), `match_tables` (columns as evidence, smallest covering set), hints and notes for Genie Code, tables in the grouping review, Upload page example | a Superstore upload with only `main.superstore` listed finds every datasource's tables, including split tables |
| 2 | Step 2 card, `decisions.json`, migration applies decisions and re-checks groups | unclear tables are settled before migrating |
| 3 | Stronger evidence for unclear cases only: row counts and simple column profiles of the Tableau extract against each candidate; Genie Code suggests a choice with a reason. Its pick settles the case on its own only when the data evidence agrees (for example, the row count equals the extract's); otherwise the question stays, with its pick preselected | fewer questions for people |
| 4 | Propose again with these tables; table names inside custom SQL | the rare cases |

## 11. Tests

- Reader: each accepted layout, the dashboard layout, metadata lines ignored, a bad row skipped with its location, a bad file skipped, nothing usable → clear failure.
- Table list: schemas, tables, `*`, backticks, each separator and plain wording, several tables for one Tableau name, names that do not exist ignored and listed, the workflow's own schemas never searched.
- Matching: column name normalization; a split table found as a set; a lookup table sharing only an `id` left out; `Extract` tables matched on columns only; a copy in another schema → needs a choice; a table whose columns were renamed (as in the dashboard-style Superstore mapping) still found by being clearly ahead; each outcome's thresholds.
- End to end on the Superstore fixtures: only `main.superstore` listed → all found; the same tables copied to a second schema → needs a choice; a table removed → lower coverage or not found; a versioned table → hint passed to Genie Code.
- App: readiness with a table list and no detailed mapping; the step 2 dropdowns open on the listed schema and sort by column coverage; the example shown on both input methods; the step 2 card disables Approve until every item is answered; saved decisions reach the migration Job.

## 12. Decided and open questions

Decided (2026-12-05): a table list is required, and it is all that is needed; it is a file in any wording (no text box); step 2 settles tables only, columns stay with Genie Code and step 3; no Genie Code step reads the list.

Recommended (2026-12-05), to confirm:

1. **Genie Code and close calls (phase 3):** its pick settles a needs-a-choice case on its own only when the data evidence agrees, such as the candidate's row count equaling the extract's; otherwise the question stays, with its pick preselected (section 10).
2. **A step 2 choice that breaks a group:** the App asks first, "Propose again with these tables?", instead of proposing again on its own (section 7).
3. **Thresholds:** relative rather than fixed: found when clearly ahead of every other listed table (twice the columns of the next best, at least 30%) or at 80% coverage; loose name matching for renamed columns; a table joins a set only if it adds 3 columns or 10% of those missing; not found below 3 columns. Tuned on the first real migrations (section 4.4).
4. **Picking another table:** the step 2 Catalog → Schema → Table dropdowns open on the listed schema and list the best-covering tables first, with column counts (section 6).
