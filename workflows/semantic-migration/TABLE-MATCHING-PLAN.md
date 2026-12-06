# Table Matching Plan

Let people start a migration with only their Tableau files and a rough list of the Databricks tables or schemas that replace them. The Propose Job reads the Tableau metadata, finds the matching Databricks tables itself, and asks a person only when the match is unclear. Unclear matches are settled in step 2, before the groups are approved and migrated.

Status: plan only (branch `table-matching`). Nothing here is built yet.

## 1. Why

Today every Tableau table needs a row in a table mapping file, and a row matches only when its Tableau table name is exactly right (`semantic_groups._mapping_targets`). Writing that file is the slowest part of starting a migration, and its layout is easy to get wrong: a mapping in another layout can fail the whole Propose Job (run 2026-12-05: rows under `dataset_mappings:` were read as a simple map, and `domain: superstore` was taken as a table pair). Most of the information the file carries is already available: Tableau knows each table's name and columns, and Unity Catalog knows every candidate table's name and columns.

## 2. What people provide

Tableau files as today, plus one of:

- **A table mapping** (YAML, JSON, or CSV), as today. Every row it gives is used as-is.
- **A list of Databricks tables** in free form, typed into the App or saved as a `.txt` file in `mappings/`. One entry per line:

  ```text
  main.sales                         # search every table in this schema
  main.sales.orders                  # consider this table
  main.finance.*                     # same as main.finance
  Orders -> main.sales.orders        # Tableau table Orders is main.sales.orders
  Returns = main.sales.order_returns # "=", "->", ",", or ":" all mean "is"
  ```

- **Both.** Rows with a Tableau table are exact matches; everything else is searched.

At least one schema or table is required. The Job does not search a whole catalog or metastore: it would be slow, and similar tables in unrelated schemas would make most matches ambiguous.

## 3. Matching in the Propose Job

A new task, `match_tables`, runs after `analyze_datasources` and before `prepare_semantic_grouping`. Grouping already depends on each datasource's Databricks tables (a datasource without target tables is not a business datasource), so matching has to come first.

### 3.1 Tableau side (already in the datasource IR)

For each physical table a datasource reads (`relations`):

- table name (`name`, `table`), normalized as today by `_relation_name` (brackets, schema prefix, file suffixes, Excel `$`);
- schema or database, where the connection records one (`relations[].attributes`, `connections[].attributes`);
- columns: `fields[]` with `kind = physical` (`remote_name`, `remote_type`, `relation_name`), plus `relations[].columns` for text and Excel sources;
- where the data comes from (`extract_origin`): live, Tableau extract, or extract that is itself the source.

### 3.2 Databricks side (new)

The task reads the listed schemas and tables with one query per catalog on the SQL warehouse:

```sql
SELECT table_schema, table_name, column_name, data_type, ordinal_position
FROM <catalog>.information_schema.columns
WHERE table_schema IN (...)            -- listed schemas
   OR (table_schema, table_name) IN (...) -- listed tables
```

plus `information_schema.tables` for table type and comment. `information_schema` shows only what the Job's identity may read, so a table it cannot read is never proposed. The result is saved as `_internal/table-matching/candidates.json`.

### 3.3 Score each candidate

Deterministic and explainable; every number is shown to the reviewer.

| Signal | How | Weight |
|---|---|---|
| Columns found | share of the Tableau table's columns found in the candidate, by normalized name (case, spaces, `_`, camelCase) | high |
| Column types | share of found columns whose types are compatible (string, number, date, boolean) | medium |
| Table name | normalized token match, ignoring common prefixes and suffixes (`dim_`, `fact_`, `tbl_`, `vw_`, plural `s`) | medium |
| Schema name | Tableau schema or database equals the Databricks schema | low |

An exact row from the table mapping skips scoring.

### 3.4 Outcome for each Tableau table

| Outcome | Rule (starting values, tuned on real files) | What happens |
|---|---|---|
| **Given** | an exact row in the table mapping | used |
| **Matched** | best score ≥ 0.8 and at least 0.15 ahead of the next | used; shown in step 2 as matched, no question |
| **Needs a choice** | two or more candidates within 0.15 of the best, best ≥ 0.5 | best candidate used for grouping, marked provisional; question in step 2 |
| **Not found** | no candidate ≥ 0.5 | the datasource is proposed without that table; question in step 2 |

The matched tables become the normalized table mapping that grouping already reads (`table-mapping.normalized.yaml`), with one extra field per row: `match: {outcome, score, provisional}`. Grouping code does not change. The full evidence is saved as `_internal/table-matching/matches.json` and summarized in the grouping review report.

Column matches found while scoring are written into each row's `columns` (BI column to Databricks column), the same field the Table mapping editor saves. Genie Code then starts from them.

### 3.5 Hard cases

- **Extract that is itself the source** (its table is named `Extract`): the name says nothing, so only columns count.
- **Custom SQL**: the result columns count; table names inside the SQL are not parsed in the first version.
- **Published datasources** (`sqlproxy`): there is no table to match. The review says to upload the datasource's `.tdsx`, as today.
- **Same table in many datasources**: matched once and reused, so one answer settles every datasource that reads it.

## 4. Step 2: check the table matches

The Approve step gets a new card above the groups, shown only when something needs a person:

**Check the table matches**: one item per Tableau table that needs a choice or was not found. Each item asks one question and each answer says what it changes:

- *Which Databricks table replaces Orders?*
  - `main.sales.orders`: 21 of 21 columns, types match, same name. "Groups that use Orders will read this table."
  - `main.sales_archive.orders`: 21 of 21 columns, 2 types differ, same name.
  - **Another table…**: opens the existing Unity Catalog table picker (no typing).
  - **Leave it out**: "Datasources that read Orders are migrated without it; their measures on Orders become blocking findings."
- *No listed table looks like Returns (3 columns).* Answers: **Pick a table…**, **Leave it out**.

Matched tables are listed in a folded "Matched automatically · N" line so a person can still change one. **Approve and migrate** stays disabled until every item is answered. Answers are saved in the run folder as `table-matching/decisions.json` (who, when, choice), the same way mapping edits are saved today (`mapping-changes.json`).

## 5. Migrate with the approved matches

The migration Job applies `decisions.json` when it writes each group's `mapping.yaml` (`build_semantic_groups` → `mapping_subset`). Before building, it re-checks the groups against the final matches with the existing proposal validation (`_validate_grouping_proposal`: target schemas compatible, every business datasource placed).

If a choice breaks a group, for example a datasource now reads a table in a schema that no longer fits its group, the migration stops before building anything. The App then offers **Propose again with these matches**, which starts Propose with the decisions as exact rows. That case should be rare: most choices are between near-identical tables.

## 6. Table mapping reader fixes (do first, small)

These fix the failed run and are needed by everything above.

1. **Find mapping rows in any list.** Use any top-level list whose items have a source and a target (`table_mappings`, `mappings`, `tables`, `dataset_mappings`, or another name), including per-row `columns` and `relationship`. This reads the dashboard workflow's layout too.
2. **Never read metadata as table pairs.** The simple map (`Orders: main.sales.orders`) is used only when there is no list of rows, and a key counts only if its value is a table name with three valid parts. Lines like `domain: superstore` or `mapping_version: 1.0.0` are ignored and listed as ignored.
3. **Skip and report.** A file or row that cannot be read is left out, with its file, line, and reason, in the grouping review and the App. The Job fails only when nothing usable is left (no rows and no list of tables to search).
4. **Check early.** Read the mapping and the table list in `inventory_inputs`, the first task, so a mapping that cannot be used fails within a minute instead of after the datasources are analyzed.

## 7. App changes

- **Upload files:** a "Databricks tables" box beside the file picker (saved as `mappings/databricks-tables.txt`). The readiness check needs Tableau files and either a table mapping or at least one listed table.
- **Use existing Volume files:** the mapping path also accepts a `.txt` table list.
- **Approve step:** the "Check the table matches" card (section 4), reusing the Unity Catalog table picker and save pattern of `MappingEditor`.
- **Run browser:** a proposal with open table questions says so in its status, so people know step 2 needs them.

## 8. Phases

| Phase | Scope | Proves |
|---|---|---|
| 0 | Reader fixes (section 6) | the failed run's files work; one bad file no longer fails the Job |
| 1 | Table list input, `match_tables` with names, columns, and types, matches in the grouping review | a Superstore upload with only `main.superstore` listed finds every table |
| 2 | Step 2 card, `decisions.json`, migration applies decisions and re-checks groups | ambiguous matches are settled before migrating |
| 3 | Stronger evidence for ambiguous matches only: row counts and simple column profiles of the Tableau extract against each candidate; Genie Code suggests a choice with a reason | fewer questions for people |
| 4 | Propose again with these matches; table names inside custom SQL | the rare cases |

## 9. Tests

- Reader: each accepted layout, the dashboard layout, metadata lines ignored, a bad row skipped with its location, a bad file skipped, nothing usable → clear failure.
- Table list parser: schemas, tables, `*`, each pair separator, comments, blank lines, invalid names reported.
- Scoring: column normalization, type families, name prefixes, `Extract` tables scored on columns only, thresholds producing each outcome.
- End to end on the Superstore fixtures: tables in one schema → all matched; the same tables copied to a second schema → needs a choice; a table removed → not found.
- App: readiness with a table list and no mapping; the step 2 card disables Approve until every item is answered; saved decisions reach the migration Job.

## 10. Open questions

1. Should Genie Code be allowed to settle a needs-a-choice match on its own when its reason is strong (phase 3), or always leave the final pick to a person with its suggestion preselected?
2. If neither a table mapping nor a table list is given, should the Job refuse to start (proposed), or search a default schema chosen at install?
3. When a step 2 choice breaks a group, should the App propose again automatically, or ask first?
4. Are the starting thresholds (0.8 to match, 0.15 margin, 0.5 minimum) acceptable to start, tuned on the first real migrations?
