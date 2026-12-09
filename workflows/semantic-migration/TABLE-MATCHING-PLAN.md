# Table Matching and Grouping Plan

Let people start a migration with only their Tableau files and a short file that lists the Databricks tables or schemas to use, in any wording. The Propose Job groups the datasources from their Tableau definitions, finds which Databricks tables hold each datasource's data, and asks a person only what it cannot settle. Columns, joins, grain, and filters are left to Genie Code when it builds the Metric View, and the number check verifies the result.

Status: phases 1, 2, and 3 and readable run names (section 16) are built and deployed to dev from branch `table-matching`. Phase 4 is built on the branch, not deployed yet: grouping from Tableau only (a datasource without tables stays a main member; step 2 asks for its tables, and the build stops when it has none), a broken proposal reported instead of failing (its datasources wait in step 2: "Which group does X belong to?"), and step 2 group editing (Move to another group, a new group, Rename; Undo), applied by the migration Job before it builds (`group_decisions.py`: changed groups get their folder, mapping, and Metric View name again; built groups never change). After a first approval, groups not built are built through the migration Job (`build_groups`), so their changes are applied first. Not in step 2 yet: the batched answers for the same question and the search box. Phases 5–7 are plan only. **Step 3 is decide later** (section 9): until then it stays as it is today, release gate included.

## The plan in simple steps

**What the user does**

1. Upload the Tableau files and a short table list file, in any wording.
2. Click **Propose semantic groups**.
3. In step 2, answer only what the Job could not settle, then approve.
4. In step 3, check the results against Tableau, decide what automation could not settle, and sign off.

**What the Job does in Propose**

1. Reads the table list: keeps the Databricks names that exist, and notes which Tableau datasource or table each line names.
2. Groups the datasources from Tableau only: tables read, fields, formulas, and Genie Code's judgment of the business subject. No Databricks table rules.
3. Finds each datasource's Databricks tables: the smallest set of listed tables that has its columns. Close calls become questions.
4. Reports problems instead of failing: a bad mapping line or a group that breaks a rule is listed for step 2; the rest carries on.

**Step 2: check the groups and tables** (only what is unclear)

- Groups: move a datasource to another group, make it its own group, leave it out, or rename a group.
- Tables: untick a wrong table, tick another candidate, or **Add a table…** with Catalog → Schema → Table dropdowns that open on the listed schema.
- **Approve** is enabled once every datasource has tables or is left out.

**Migrate**

- Before the build, the Job works out each table's grain and business key from the data: declared keys, columns that are unique, and versioned columns such as `valid_from`/`valid_to`. This is information for Genie Code and for people, never a question: nobody can change a table's grain.
- Genie Code builds each group's Metric View from its tables, with that grain and key, and decides columns and joins.
- The number check compares the results with Tableau.

**Step 3: check results and sign off** (decide later: step 3 stays as it is today until then)

- Per Metric View: its release gate, as today (Translation, Contract, Design, Parity, Performance, Certify, each with Pass, Review, Fix, or Not run), how many measures match Tableau, and only the differences automation could not settle, as choice cards.
- **Repair and recheck** applies the answers and runs the gate again; **Sign off** completes the gate's Certify stage.
- The tables each Metric View reads, with their grain and key, as read-only information. The Table mapping editor is removed.

**Build order**

1. Fix today's failures: read any mapping layout, ignore metadata lines, skip and report bad files, check inputs in the first task, drop the shared-schema rule.
2. Table list and automatic table matching, plus the example on the Upload page; grain and business keys worked out in the build.
3. Step 2 table questions, applied by the migration.
4. Grouping from Tableau only, group editing in step 2, and reporting a broken proposal instead of failing.
5. Decide later: step 3 cleaned up: release gate, results, decisions, sign-off, read-only tables; the Table mapping editor removed.
6. Extras: row-count checks and a Genie Code suggestion for close calls; table names inside custom SQL.

Also built: readable run names, "upload-test · Dec 5, 23:10" instead of the run ID (section 16).

The sections below are the details.

## 1. Why

Today every Tableau table needs a row in a table mapping file, and a row matches only when its Tableau table name is exactly right (`semantic_groups._mapping_targets`). Writing that file is the slowest part of starting a migration, and its layout is easy to get wrong: a mapping in another layout can fail the whole Propose Job (run 2026-12-05: rows under `dataset_mappings:` were read as a simple map, and `domain: superstore` was taken as a table pair).

People often cannot write a correct mapping anyway. The new tables rarely have the Tableau table's grain: one Tableau table (Orders, one row per order line) may be split over several Databricks tables (order lines, customers, products), or kept in a versioned table with one row per recorded change. Matching columns one to one, by a person or by the Job, is the wrong question. The right one is: which Databricks tables hold this datasource's data? Genie Code already works out columns, joins, and grain when it builds the Metric View, and the number check compares the result with Tableau.

Grouping also depends on the mapping today, more than it should (section 5), and a wrong group cannot be fixed in the App: step 2 approves the whole proposal or nothing.

## 2. What people provide

Tableau files as today, plus at least one **table list**: a file in `mappings/` that names the Databricks schemas or tables to use. It is required and it is all that is needed. Any wording works, and any `.txt`, `.csv`, `.yaml`, `.yml`, or `.json` file is read the same way. For example:

```text
main.sales
Superstore: main.sales.orders, main.sales.customers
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

## 4. Finding each datasource's tables

A new task, `match_tables`, runs after `analyze_datasources`. Grouping no longer depends on it (section 5); the group build and step 2 do.

### 4.1 Tableau side (already in the datasource IR)

For each datasource, all the physical tables it reads (`relations`):

- table name (`name`, `table`), normalized as today by `_relation_name` (brackets, schema prefix, file suffixes, Excel `$`);
- schema or database, where the connection records one (`relations[].attributes`, `connections[].attributes`);
- columns: `fields[]` with `kind = physical` (`remote_name`, `relation_name`), plus `relations[].columns` for text and Excel sources;
- where the data comes from (`extract_origin`): live, Tableau extract, or extract that is itself the source.

### 4.2 Databricks side (new)

The task lists the tables of each listed schema, and gets each listed table, through the Unity Catalog API (`tables.list` and `tables.get`). Each answer includes the table's columns, comment, and declared keys, so no SQL warehouse is needed. The API shows only what the Job's identity may read, so a table it cannot read is never proposed. The result is saved as `_internal/table-matching/candidates.json`.

### 4.3 Find the tables

The unit is the datasource, not the Tableau table, because the Databricks tables can be split or at another grain. The Job does not claim a Databricks table is equivalent to a Tableau table; it finds the tables that hold the datasource's data.

1. **Lines in the table list come first.** Tables a line pairs with a datasource or Tableau table are used for it.
2. **Columns as evidence.** For each candidate table, which of the datasource's columns it has, by normalized name (case, spaces, `_`, camelCase), or loosely when one name contains the other's words (`Order ID` and `sales_order_id` share `order_id`). Column names find tables; they are never written as a column mapping.
3. **Smallest covering set.** Add the table that covers the most columns not yet covered, then the next, until adding tables stops helping. A table counts only if it covers a fair share of the columns that are left (starting value: 3 columns or 10%), so a lookup table that merely shares an `id` is not added.
4. **Tie-breakers.** Table name close to a Tableau table name; Tableau schema or database equals the Databricks schema; a declared foreign key to a table already in the set (declared keys are often missing, so they only break ties).

As built (phase 2), tuned on a Superstore migration whose columns were renamed (`City` → `city_name`, `Returned` → `returned_flag`, `Sub-Category` → `product_subcategory`), where it finds all five tables of the hand-written mapping:

- Names also match after dropping words Databricks names often add (`name`, `code`, `flag`, `amount`, `cents`, …) and when words are joined differently (`sub category`, `subcategory`). A one-word name matches only as the last word (`Region` and `sales_region`, never `Sales` and `sales_order_id`). A bare `id` or `key` matches only another bare one.
- After the first table, a table also counts when it has half of what is left of one Tableau table, so the tables of small Tableau tables (Returns: Order ID, Returned) are found. Bare `id` columns never count toward that.
- "The next best set" uses none of the chosen tables, so a copy in an archive schema is the competitor it should be.
- Checked locally on 17 real datasources against a real workspace's schemas (table list of 6 schemas and 5 tables), which first showed tables leaking across subjects. Now:
  - A one-word generic Databricks name (`date`, `region`, `category`) matches only a Tableau column of exactly that name, never `Order Date`.
  - After the first table, a table joins the set only when it shares a column with it (a shared generic column such as `date` counts only within one schema), has a declared foreign key to it, or holds every column of one of the datasource's Tableau tables (a map shape or scaffold table joins nothing).
  - A close call needs a table the names cannot tell apart: `pos_transactions` and `web_transactions` have the same columns, but the datasource is named for one of them.
  - A schema search never proposes Metric Views or views (copies of Tableau extracts are often kept as views); a view named on its own line is used.
  - Result: every datasource got the tables of its hand-written mapping, and the five display helpers (clipboard, menu, annotations) got none. A table whose columns were all renamed (People: `Person` → `manager_name`) is found only when a line pairs it.
5. **Rows for the build.** One mapping row per (Tableau table, Databricks table) pair, pairing each Databricks table with the Tableau table whose columns it covers most. A split table gives several rows with the same Tableau table, which the mapping already allows. No `columns` are written.

### 4.4 Outcome for each datasource

| Outcome | Rule (starting values, tuned on the first real migrations) | What happens |
|---|---|---|
| **Given** | the table list pairs every Tableau table of the datasource | used |
| **Found** | no other table could replace one in the set about as well, and the set either covers at least 80% of the datasource's columns or is clearly ahead: at least twice the columns of the next best set, and at least 30% | used; shown in step 2 as found, no question |
| **Needs a choice** | another table covers the same columns about as well (a copy in another schema, an archive, a view over the same table), or no set is clearly ahead | proposed set kept, marked provisional; question in step 2 |
| **Not found** | no listed table has 3 or more of the datasource's columns | no tables; question in step 2 |

The rule is relative on purpose. Migrated columns are often renamed (`Row ID` → `sales_line_id`, `Quantity` → `units_sold`, `Order Date` → `business_valid_from`), so even the right table may match only 40–50% of the columns by name. The table list already narrows the search to a few schemas, so a set that is clearly ahead of every other listed table is strong evidence.

The rows become the normalized table mapping (`table-mapping.normalized.yaml`) that the group build reads, with one extra field per row: `match: {outcome, coverage, provisional}`. The evidence is saved as `_internal/table-matching/matches.json` and summarized in the grouping review report.

### 4.5 What Genie Code gets

Genie Code builds the Metric View as today: it decides which columns to read, how to join the tables, and how to handle a different grain (for example, keeping only current rows of a versioned table). It gets the table set and, for each table, its columns, comment, and declared keys, plus:

- hints from matching: "Tableau column Order Date was found by name in `main.sales.order_lines`"; "`main.sales.customers` looks versioned (has `valid_from` and `valid_to`)";
- the table list's text, as the user's notes (section 3).

Hints are not a mapping; Genie Code may ignore them. The number check then compares the Metric View with the Tableau extract, and remaining differences become step 3 items, as today.

### 4.6 Grain and business keys (worked out in the build)

Today grain, business keys, and versioning come only from the mapping (`prepare_candidate_context.py` reads `business_keys` and `temporal_model`), and every table without a grain becomes a step 3 question, "What is one row of this table?" (`action_items.py`, kind `grain`). With only a table list, every table would get that question, and people often cannot answer it.

So the group build works them out for each table, in the pass that already counts its rows (`prepare_candidate_context.py`), and writes them into the target profile Genie Code reads:

1. **Business key.** A declared primary key, if there is one. Otherwise the smallest set of columns whose values are unique: first single columns that look like identifiers (`*_id`, `*_key`, `id`), then those with a version column (`valid_from`, `effective_date`, `system_recorded_from`). Checked with approximate distinct counts first, then exactly for the best candidate.
2. **Versioning.** Columns such as `valid_from`/`valid_to`, `effective_from`/`effective_to`, `is_current`, or `system_recorded_from`/`system_recorded_to` mark the table as versioned, with the column that selects current rows.
3. **Grain.** A sentence from the key: "one row per `sales_line_id`", or for a versioned table "one row per `customer_id` per version (current rows: `valid_to` is null)".

A mapping that states grain, keys, or versioning still wins.

Grain and keys are information, for Genie Code and for people, never a question: nobody can change a table's grain or key, so nothing asks about them. The "Grain for …" step 3 item (kind `grain`) and the Contract stage warning to add a grain are removed; the Contract stage itself stays in the release gate and counts the grain worked out in the build as known. Where they are shown:

- **Step 2:** only what table metadata already says, at no cost during Propose: a table that looks versioned (and which rows are current), and a declared key when the table has one. Shown on the table chip.
- **Step 3:** the full information, in "Tables this Metric View reads" (section 9): grain sentence, key with its evidence ("`sales_line_id` is unique across 9,994 rows"), versioning, row count. When no unique key is found, it says so ("No column is unique"), and Genie Code is told the same.

### 4.7 Hard cases

- **Extract that is itself the source** (its table is named `Extract`): the name says nothing, so only columns count.
- **Custom SQL**: its result columns count; table names inside the SQL are not parsed in the first version.
- **Published datasources** (`sqlproxy`): there are no columns to match. The review says to upload the datasource's `.tdsx`, as today.
- **Same tables in many datasources**: each datasource gets its own set; an answer for one does not change another.

## 5. Grouping from Tableau only

> Planned change (`CUSTOM-SQL-PLAN.md` section 3): grouping will use the Databricks tables as evidence where they are certain (named in the mapping or table list, or found with no question). Point 2 below stays true otherwise: a datasource without tables is still a main member, and a step 2 table change does not regroup.

Today (`semantic_groups.py`): code gathers evidence and a similarity score from the Tableau definitions (tables read 35%, formulas 30%, fields 20%, connection types 10%, metadata 5%); Genie Code proposes groups by business subject; code then checks the proposal with hard rules, and any broken rule fails the whole Job. Two of those rules depend on the Databricks tables:

- **Rule 1:** a datasource with no mapped table cannot be a main member of a group, so it quietly becomes a helper and is not migrated.
- **Rule 2:** a group's main members must share one Databricks schema.

Rule 2 is too strict and protects nothing technically: schemas organized by layer (`gold`) make it say nothing, schemas organized by business area block valid groups (`sales.orders` with `crm.customers`), it needs one schema common to all members rather than a link between them, it contradicts the grouping prompt ("datasources may belong together when their target table sets differ"), and a Metric View can read tables from several schemas by full name.

Changes:

1. **Drop rule 2.** A shared schema is at most a hint for Genie Code, and only when the table list pairs the datasources with their tables.
2. **Group from Tableau only.** Grouping decides which datasources describe the same business subject; it does not need their Databricks tables. Rule 1 moves from grouping to the build: a datasource without tables can be a main member, and step 2 asks for its tables. So a table choice in step 2 can never break a group.
3. **Report instead of failing.** If Genie Code's proposal breaks a rule (a datasource in two groups, a missing datasource, low confidence), the valid groups are kept and the problem is listed in step 2, where a person places the datasource. The Job fails only when no valid group is left.

## 6. Cost

- **Discovery:** Unity Catalog API calls, one per listed schema or table, about a second each. They use no compute beyond the Propose task that is already running, and no SQL warehouse.
- **Matching:** in-memory comparison of names; well under a second for hundreds of tables.
- **Grain and keys:** one aggregate query per table in the group build, in the pass that already counts rows; approximate distinct counts keep it cheap on large tables, and only the best candidate key is checked exactly.
- **Phase 7 evidence, unclear cases only:** row counts (usually answered from Delta table metadata) and simple column profiles, which read data, so their cost grows with table size. Limited to the top 2–3 candidates, on a sample.
- **Genie Code:** no extra step. Hints and notes go into the requests Genie Code already handles; a phase 7 suggestion for unclear cases goes into the grouping request.
- **The expensive outcome is a wrong match:** a group built against the wrong table costs a group build (about 25 minutes for Superstore) plus the fix. That is why unclear cases become a step 2 question instead of a guess.

## 7. Step 2: check the groups and tables

The Approve step is redesigned for someone with no migration background: they should see at a glance what is ready, what needs them, and what approving will do. It asks only what the Job could not settle; each item asks one question and each answer says what it changes.

Mockup: `table-matching-step-2-mockup.html` (open in a browser), screenshot `table-matching-step-2-mockup.png`.

![Step 2 mockup](table-matching-step-2-mockup.png)

### 7.0 Look and feel

- **One screen, top to bottom, plain words.** Title "Check and approve" and one sentence: how many datasources, how many groups, how many items need the person, and "Each group becomes one Metric View". No run IDs, folder paths, or full three-part table names on the page: tables show as `schema.table`, with the full name on hover.
- **Three summary tiles at the top:** datasources ready (green ✓), tables to confirm (amber !), datasources without a table (red ✕). The same three colors and icons mark every group and row, and color is never used alone (always with an icon and a word).
- **A card per group, a row per datasource:** the Tableau datasource with its workbook → its Databricks tables as chips → a status icon → a `⋯` menu (Change its tables · Move to another group · Leave it out). A group card shows its name with **Rename**, its status, and "N datasources · N tables"; "Why these belong together" is folded.
- **Only what needs the person is open.** Rows that need an answer are highlighted with a colored left edge and show their question; every other row is one line.
- **Questions are big choice cards,** not small dropdowns: the suggested answer is preselected with a "Suggested" tag; each table shows a bar for how many of the datasource's columns it has ("19 of 21 Shipments columns"); one line says what happens next; one **Confirm** button. A changed row shows "Changed by you" with **Undo** until approval.
- **An approve bar that stays on screen:** one segment per group filling in as groups become ready, what is left in plain words ("Confirm 1 table and fix 1 missing table to continue"), and a button that says what it does ("Approve and build 3 Metric Views"), disabled until nothing is left.
- **When nothing needs the person,** all tiles are green and the sentence says "Everything was matched. Approve to build 3 Metric Views."
- **Technical details last:** run, start time, input and output folders, and choosing another run are folded under "Run details" at the bottom (the run picker at the top of today's step 2 moves there; the newest proposal waiting for approval opens by default).
- **Keyboard and narrow screens:** choices, menus, and buttons are reachable by keyboard; on a narrow screen a row stacks the datasource above its tables.

**Busy migrations and reports.** Real runs are large: the Superstore group of the Nov 30 run has 19 open items (15 of them "Do your reports need it?"), 6 decided, 9 chart-only field groups, 207 Tableau fields, and 81 dimensions, in a run of 5 groups. The mockups are drawn at that scale (step 2 with 45 datasources in 8 groups; step 3 with Superstore's real volume). The same rules apply in both steps:

1. **Show only what needs a person.** Everything else folds into one counted line: "8 more datasources ready", "6 already decided", "9 chart-only fields: not needed in a Metric View". "Only what needs me" is on by default.
2. **One card for the same question.** Items with the same question and answers become one table, a row per item with its own answer, plus one answer for all ("Leave all out", "Build all with Genie Code", "Use sales for all 3"). In step 2, table choices batch when the same pair of schemas repeats (`sales` and `sales_archive`).
3. **Most important first.** Step 2: batches, datasources without a group, groups with questions, then ready groups as one line each. Step 3: formulas or numbers that differ, then left-out fields, then fields that are close but not exact.
4. **Long lists stay short.** 6 rows, then "Show 9 more"; filter chips by kind ("Left out 15"); a search box in step 2 ("Find a datasource, workbook, or table").
5. **One number per group up front,** "156 of 158 compared measures match Tableau", with one stacked bar and a legend. The field-by-field list stays in the full report.
6. **Many groups.** Step 3 lists the Metric Views on the side, each with its status and "N to decide", and shows one at a time. Step 2 opens groups with questions and shows ready groups as one line.
7. **Many tables.** A datasource shows up to 3 table chips, then "+2 more". A question shows the top 3 candidates, then "Show all 11 tables in logistics".
8. **Suggested answers are preselected** and count as answered, marked "check them", so a person can accept a whole batch in one click.

### 7.1 Groups

For each datasource in a group:

- **Move to group…**: a dropdown of the proposed groups.
- **Make it its own group.**
- **Leave it out**: it is not migrated (also the answer for a navigation or display-only datasource).

A group can be renamed. A datasource the proposal could not place (section 5) appears as *Which group does Returns belong to?* with the same answers. Approve builds exactly the groups shown; no new Propose run is needed.

### 7.2 Tables

One item per datasource that needs a choice or whose tables were not found:

- *Which Databricks tables hold the data of Superstore?* The proposed set is checked:
  - ☑ `main.sales.order_lines`: has 15 of Orders' 21 columns
  - ☑ `main.sales.customers`: has 5 of Orders' 21 columns
  - ☐ `main.sales_archive.order_lines`: has the same columns as `main.sales.order_lines`
  - **Add a table…**
  - **Leave this datasource out**

  Saving says: "Genie Code builds the Metric View from these tables. It decides the columns, joins, and grain, and the number check compares the results with Tableau."
- *No listed table has Returns' columns.* Answers: **Add a table…**, **Leave this datasource out**.

Fixing a wrong suggestion:

- **Untick** a proposed table to remove it; **tick** another candidate the Job found, each with its evidence.
- **Add a table…** opens the Catalog → Schema → Table dropdowns of the step 3 Table mapping editor (`MappingEditor`). They list only what the signed-in person can see, and mark views. In step 2, Catalog and Schema open on the schema from the table list, and the Table dropdown lists the datasource's best-covering tables first, with their column counts ("order_lines: 15 of 21 columns"), then the rest alphabetically.
- After approval, a table can still be changed in step 3's Table mapping editor with the same dropdowns, then **Rebuild this group**.

Each table shows which Tableau columns it has, as evidence for the choice, read-only; its chip also shows what table metadata says about it ("versioned · current rows: `valid_to` is null", "key: `order_id`"), as good to know. Columns are not mapped in step 2; fixing a column stays in step 3, after the build and the number check show which columns are actually wrong.

Datasources whose tables were found are listed in a folded "Found automatically · N" line; opening one shows the same controls.

### 7.3 Approve

**Approve and migrate** stays disabled until every datasource in a group has tables or is left out. Answers are saved in the run folder as `decisions/grouping-and-tables.json` (who, when, group membership and tables per datasource), the same way mapping edits are saved today (`mapping-changes.json`).

## 8. Migrate with the approved groups and tables

The migration Job builds the groups and tables in the saved decisions: it writes each group's `mapping.yaml` from them (`build_semantic_groups` → `mapping_subset`) and builds as today. Because grouping no longer depends on tables, there is nothing to re-propose: a table choice cannot break a group.

## 9. Step 3: check results and sign off (decide later)

**Decide later.** This section and its mockup are a draft to come back to after step 2 table mapping (phases 2 and 3). Until then step 3 stays as it is today: the release gate for each Metric View, the decisions, **Repair and recheck**, and the Table mapping editor. When it is decided, the release gate stays for each Metric View, with all six stages.

Step 3 stays, smaller. Some things are only known after the build: whether the Metric View passes the release gate, whether the numbers match Tableau, which differences automation could not settle, and who vouches for the result. Step 3 keeps those and stops asking about inputs, which step 2 now settles.

Mockup: `table-matching-step-3-mockup.html` (open in a browser and click the tabs, or add `?tab=questions`, `?tab=measures`, or `?tab=tables`). Screenshots: the Needs you tab with the other situations below it, `table-matching-step-3-mockup.png`; the Business questions tab, `table-matching-step-3-mockup-questions.png`; the Measures tab as it opens, `table-matching-step-3-mockup-measures.png`, and with Match opened, `table-matching-step-3-mockup-measures-open.png`; the Tables tab, `table-matching-step-3-mockup-tables.png`.

![Step 3 mockup: Needs you tab](table-matching-step-3-mockup.png)

![Step 3 mockup: Business questions tab](table-matching-step-3-mockup-questions.png)

![Step 3 mockup: Measures tab](table-matching-step-3-mockup-measures.png)

![Step 3 mockup: Measures tab, Match opened](table-matching-step-3-mockup-measures-open.png)

![Step 3 mockup: Tables tab](table-matching-step-3-mockup-tables.png)

**Layout** (same look and feel and the same rules for busy reports as step 2, section 7.0):

- Title "Check results and sign off" and one sentence. The Metric Views are listed on the side, each with its release gate status ("✕ Blocked at Design", "! Needs review at Parity", "✓ Ready for sign-off", "✓ Signed off") and how many items it has to decide; one is open at a time.
- The open Metric View: its **release gate**, kept from today's App: the gate's status and next step ("Blocked at Design. Next: answer the items below, then Repair and recheck.") and its six stages in order, each with its status word (Pass, Review, Fix, Not run), a one-line summary ("158 of 207 Tableau measures built; 12 not built need a decision"), and its next step. Instead of today's "Show measures" fold on each stage and the "Contract details" fold, each stage card links to the tab that lists what it counts: Translation, Design, and Parity say **Show measures** (the Measures tab, filtered to that stage's lists), Contract says **Show tables**. A Design stage blocked by one item names it ("Blocked: Page − works differently from Tableau"), not "Review the Metric View".
- **The numbers:** "156 of 158 measures match Tableau", with one stacked bar over every Tableau measure: 156 match, 2 couldn't be compared, 12 not built and need an answer, 37 left out on purpose (207). Every count on the stage cards and the bar counts measures; the Needs you items count fields ("20 Tableau fields were left out"), since a left-out field can be a dimension or a parameter. Today's Translation stage mixes them: "158 of 207 Tableau measures …; 21 left out need a decision" counts 20 fields (9 of them not measures) and the rows filter.
- **Four tabs** under the numbers, so the page stays short: **Needs you · 16**, **Business questions · ✓ 14 of 14**, **Measures · 207**, **Tables · 5**. Each tab label carries its count and turns amber when something there needs the person ("! 3 waiting"), so nothing that needs a person is hidden behind a tab. Needs you opens first while it has items; with nothing to decide, Business questions opens first.
  - *Needs you:* filter chips by kind and how many are answered, the open decisions (batched as in section 7.0), and folded lines for "N already decided" (only when there are some) and "46 chart-only fields".
  - *Business questions:* the Try it in Genie box and the questions (below).
  - *Measures:* every Tableau measure with its Tableau formula, its Metric View SQL, and what the number check found (below).
  - *Tables:* the tables this Metric View reads (below).
- **The action bar** stays under whichever tab is open: **Repair and recheck** and **Sign off**. The card head has Open in Catalog Explorer, Full report, and Open Genie Agent once it exists. Links between tabs: "None of the 14 business questions" in Needs you opens the Business questions tab; "see Needs you" on a waiting question opens the field's row.
- A group with nothing to decide shows its release gate, "All 42 measures match Tableau. Nothing to decide.", the Business questions tab open, and **Sign off**.
- **Other situations** are drawn under the mockup, not on the page: (A) a question that waits on a left-out field, (B) the Genie Agent box while creating, after, and when the questions changed.
- Run details folded at the bottom.

**Business questions and the Genie Agent** (built in 5fcb446; moved into step 3's layout):

- The Business questions tab: one sentence (what people read the reports to answer, run as SQL on this Metric View; answerable means the SQL runs and returns rows; they run again after every Repair and recheck), then the questions **grouped by workbook** (not by sheet: most questions cover several sheets, so grouping by the first sheet gives one heading per question). The first workbook is open; the others are one line each, "SuperStore Financial Insights · Exec Overview, products · 4 questions · ✓ 4 answerable". A question shows its text, its dashboard, a status (✓ Answerable, ! Waiting), **Drop**, and one fold "SQL and 2 other wordings". Waiting questions sort first.
- **Try it in Genie** box at the top of the tab: **Create Genie Agent** makes "[dev] <group>" on this Metric View with N benchmark questions (each answerable question people kept, in all its wordings). It is available any time: it does not wait for sign-off (a development Agent; a later CI/CD step moves the Metric View and Agent to production). While its Job runs the button reads "Creating · View Job run"; once done the box shows the title, benchmark count, and who updated it when, with **Open Genie Agent**, and the card head gets an "Open Genie Agent" link. When the questions changed since (a question dropped, kept, or newly answerable), the box says "updating gives 39" and shows **Update Genie Agent**.
- **Questions link to left-out fields.** A question that waits on a left-out field ("Needs Metrics_Employee, left out above") is listed under that field's row in the left-out batch as "1 business question needs it", with **Build it** suggested; Repair and recheck builds the field and writes the question's SQL. When no question needs any left-out field, the batch says so ("None of the 14 business questions needs one").

**Seen in the sample report** (Superstore Table List Test, built Dec 7), and drawn that way: 16 items, not 19; 20 left-out fields in 10 answers; a datasource filter question ("Tableau keeps only some rows of the Financial Insights datasource. Should the Metric View too?") that the first mockup missed; no "rounded differently" items (5 measures within tolerance count as matches); "shown differently" (Returned, State Alias) replaces "close, not exact"; the 2 measures that couldn't be compared are empty in both Tableau and the Metric View and get one answer for both.

**Decisions that stay** (only what automation could not settle, as choice cards with a suggested answer):

- *Numbers differ: which one is right?* Tableau and Metric View values side by side. **Tableau is right: fix the Metric View** (Genie Code tries again with this answer) · **The Metric View is right: keep it** · **Remove it**.
- *A column problem* ("Discount reads discount_amount; the values look like another column"): **Let Genie Code find the right column** (suggested) · **I know the column**: one dropdown of that table's columns, with Genie Code's choice preselected, saved as an exact column pair in the group's mapping · **Keep it as it is**.
- *Could not be built:* **Build it with Genie Code** · **Leave it out**.
- *Could not be compared:* **Accept it unchecked** (one answer for all when they share the reason).
- *Tableau keeps only some rows* (a datasource filter the workflow couldn't read): **Yes: write the filter** (a box for the filter; Repair and recheck adds it) · **No: the tables hold only those rows**.
- *Wrong table* (a query reads a table or column that does not exist, or the numbers show the chosen table is an older copy): **Pick another table…** opens the step 2 table picker for that table. Saving changes the group's table mapping only (`mapping.yaml`, logged in `mapping-changes.json`); the action bar then shows **Rebuild this group** (built today; the `semantic_group` Job), which builds the Metric View again from the new tables, then runs the release gate, the number check, and the business questions (a Job run of several minutes). Saved answers stay; those that changed the Metric View are applied again by the next Repair and recheck, and sign-off opens again. This is the only way to change a table after the build: built groups are locked in step 2.
- *Databricks setup problems* ("the SQL warehouse could not run the queries") stay in their own card, for whoever manages the workspace.

**Sign off** stays a click, recorded with who and when, even when everything matches. It completes the release gate's Certify stage (today always "Not run"), so a signed-off Metric View shows "✓ Signed off" and Certify passes. It is enabled once no stage says Fix (decide later, section 14). A rebuild reopens Certify (section 15). The UI is to be reviewed before it is final.

**Measures** (the Measures tab, read-only): every Tableau measure in the group (Superstore: 207), with a search box and filter chips by result. The measures come in four groups, problems first, each with a header that folds it and says what is in it: **Missing from the Metric View · 1** (needs your answer) and **Couldn't be compared · 2** start open; **Numbers match Tableau · 156** ("nothing to do; open to see each") and **Left out of the Metric View · 48** ("11 need your answer, 37 on purpose") start folded, so the tab opens short. An open group shows 5 rows, then "Show 151 more". A row per measure:

- **Measure:** its name, and how it totals in plain words ("Adds up", "Ratio: recomputed", "Distinct count: recomputed", "Average: recomputed"). Recomputed means the Metric View works it out again for each breakdown, so its subtotals don't add up to the total. This replaces the Contract details table; a measure whose way of totalling isn't recognized says "! Confirm how it totals", the reason Contract says Review.
- **Tableau formula,** written with the names people see (`SUM([Profit])/SUM([Sales])`, `IF [CY] THEN [Sales] END`), and the datasource it comes from when the group has several. A plain field shows its default aggregation (`SUM([Sales])`, "A field, summed").
- **Metric View SQL** (`try_divide(SUM(profit), SUM(sales))`), or why there is none ("Built as a dimension, not a measure", "—" when left out).
- A formula or SQL longer than two lines shows two lines and **Show all** (then **Show less**), so long CASE expressions don't stretch the table.
- **Number check:** ✓ Match, ! Empty in both, ✕ Missing, – Left out, – On purpose, with "Needs your answer" linking to its item in Needs you.

Opening a row shows the evidence: the numbers on the Tableau extract, Tableau and Metric View side by side, in total and by the check's dimensions (Profit Ratio: total 0.1247 and 0.1247; by Category and by Segment); the SQL the check ran for Tableau's formula (`SUM(`profit`) / NULLIF(SUM(`sales`), 0)`); and an **example query** on the Metric View with **Copy** (`SELECT `Category`, MEASURE(`Profit Ratio`) AS profit_ratio FROM … GROUP BY ALL`), built by the App from the Metric View name, the measure, and the first dimension the check used.

Everything except the Tableau formula is in today's report: measure lists and Metric View SQL (`measure_breakdown`), how each totals (the Contract stage's `measures`), and the check's values and SQL (`parity.outcomes`). **One workflow change** adds the Tableau formula: the report building (`reporting.py`, used by the build and the report refresh Job) reads each datasource's metric IR (`metric_ir_path` in the group manifest; the finalize step already loads them) and writes each measure's formula, from the Tableau measure the evaluation paired with it (not by name: Superstore has Profit CY in two datasources), with internal IDs rewritten to names (`[Calculation_708754009080229890]` → `[CY]`, `[Parameters].[Parameter 3]` → `[Metric]`), as the report digest already does for KPI questions. Report version 6 → 7: older reports show **Rebuild report**, which runs the report refresh Job (no SQL, no Genie Code); their metric IR is already in the run folder, so no Metric View is rebuilt. No new Job, prompt, or query; the cost is unchanged.

**Tables this Metric View reads** (the Tables tab, read-only): one line on what the tables share (schema; versioned, so the Metric View reads only current rows), then a row per table: name (the main table tagged), row count, what one row is with its key ("one customer, per version · key: customer_id", or "Not worked out: no column is unique in its 5 rows"), the column it is joined on, and how many Tableau fields it gives; that count opens the column → Tableau field pairs (`display_name` → Customer Name). Nothing here is a question. Tables are counted once per Metric View: today the Contract stage counts them once per datasource ("Grain known for 11 of 12 tables" for 5 tables read by 3 datasources), and the joins and current-row filter shown come from the Metric View itself.

**Removed from step 3:**

- The Table mapping editor (`MappingEditor`) and each group's Table mapping section, with its target table, grain, business key, and column fields. Its Unity Catalog table picker is kept and reused by step 2 and by **Pick another table…**.
- The grain item ("What is one row of this table?") and the Contract stage warning to add a grain.
- The "Pick it in Table mapping" answers: table questions now use **Pick another table…**; column questions use the column answers above.
- The "Show measures" fold on each stage and the "Contract details" fold: the Measures and Tables tabs list the same things once.

The mapping change log (`mapping-changes.json`), **Rebuild this group**, and the "changed since the last build" lines on items stay.

## 10. Table mapping reader fixes (do first, small)

These fix the failed run and are needed by everything above.

1. **Find mapping rows in any list.** Use any top-level list whose items have a source and a target (`table_mappings`, `mappings`, `tables`, `dataset_mappings`, or another name), including per-row `columns` and `relationship`. This reads the dashboard workflow's layout too.
2. **Never read metadata as table pairs.** A value counts as a Databricks table only if it is a name that exists in Unity Catalog (section 3), so lines like `domain: superstore` or `mapping_version: 1.0.0` are ignored and listed as ignored.
3. **Skip and report.** A file or row that cannot be read is left out, with its file, line, and reason, in the grouping review and the App. The Job fails only when nothing usable is left.
4. **Check early.** Read the table list and any mappings in `inventory_inputs`, the first task, so input that cannot be used fails within a minute instead of after the datasources are analyzed.

## 11. App changes

- **Upload files:** the file picker takes the table list with the Tableau files, as it takes mapping files today. Next to it, a short example of the file:

  > **Add a file that lists the Databricks tables to use**, for example `databricks-tables.txt`:
  > ```text
  > main.sales
  > Superstore: main.sales.orders, main.sales.customers
  > Returns: main.sales.order_returns
  > ```
  > Schemas or tables, one per line. Add which Tableau datasource or table uses them if you know it; any wording works. [More examples](Mapping guide)

  The readiness check needs Tableau files and a table list (any of the accepted file types).
- **Use existing Volume files:** the mapping field becomes "Table list file or folder", with the same example under it.
- **Mapping guide:** rewritten around the table list; detailed mapping layouts move to a later section.
- **Approve step:** redesigned as "Check and approve" (section 7, mockup), reusing the Unity Catalog table picker and save pattern of `MappingEditor`. It replaces today's layout (folder and run picker on top, a long rationale paragraph and full table names per group).
- **Run browser:** a proposal with open questions says so in its status, so people know step 2 needs them.
- **Step 3:** redesigned as "Check results and sign off" (section 9, mockup). The Table mapping editor is removed; its table picker is reused.

## 12. Phases

| Phase | Scope | Proves |
|---|---|---|
| 1 | Reader fixes (section 10); drop rule 2 (section 5) | the failed run's files work; one bad file no longer fails the Job; valid cross-schema groups are accepted |
| 2 | Table list reading (section 3), `match_tables` (section 4), hints and notes for Genie Code, grain and business keys worked out in the build as information (section 4.6), the step 3 grain question removed, tables in the grouping review, Upload page example | a Superstore upload with only `main.superstore` listed finds every datasource's tables, including split tables, and step 3 asks no grain questions |
| 3 | Step 2 table questions (section 7.2), saved decisions, migration applies them | unclear tables are settled before migrating |
| 4 | Grouping from Tableau only, group editing in step 2 (section 7.1), broken proposals reported instead of failing | a wrong group is fixed in step 2 without a new Propose run |
| 5 | **Decide later.** Step 3 "Check results and sign off" (section 9): the release gate, results, and decisions per group, Sign off completing Certify, tabs for Needs you, Business questions (with the Genie Agent), Measures (Tableau formula next to Metric View SQL, with the check's numbers), and read-only Tables with grain and key; **Pick another table…** and the column answers on items; Table mapping editor removed | a person settles every remaining difference and signs off without opening a mapping editor |
| 6 | Adding Tableau files to a migration (section 15): only new and changed files are processed, new datasources are placed in existing groups or new ones, only affected groups are rebuilt | adding one workbook does not rebuild or re-ask anything else |
| 7 | Row counts and simple column profiles of the Tableau extract against each candidate, for unclear cases only; Genie Code suggests a choice with a reason, which settles the case on its own only when the data evidence agrees (for example, the row count equals the extract's), otherwise it is preselected; table names inside custom SQL | fewer questions for people |

## 13. Tests

- Reader: each accepted layout, the dashboard layout, metadata lines ignored, a bad row skipped with its location, a bad file skipped, nothing usable → clear failure.
- Table list: schemas, tables, `*`, backticks, each separator and plain wording, several tables for one Tableau name, names that do not exist ignored and listed, the workflow's own schemas never searched.
- Matching: column name normalization; a split table found as a set; a lookup table sharing only an `id` left out; `Extract` tables matched on columns only; a copy in another schema → needs a choice; a table whose columns were renamed (as in the dashboard-style Superstore mapping) still found by being clearly ahead; each outcome's thresholds.
- Grain and keys: a declared key used; a unique identifier column found; a versioned table's key found with its version column and current-row filter; a mapping's stated grain kept; no unique key → "No column is unique" shown and passed to Genie Code, no question; no grain item in step 3.
- Grouping: members reading different schemas accepted; a datasource without tables can be a main member; a proposal with one bad group keeps the valid groups and lists the bad one.
- End to end on the Superstore fixtures: only `main.superstore` listed → all found; the same tables copied to a second schema → needs a choice; a table removed → lower coverage or not found; a versioned table → hint passed to Genie Code.
- Busy screens: items with the same question become one table with per-row and for-all answers; folded lines carry the right counts; filters and "Show N more" keep lists short; the step 3 side list shows each Metric View's status.
- Step 3: each Metric View shows its release gate with all six stages, and the side list shows each gate's status; Sign off makes Certify pass and a rebuild reopens it; the Contract stage counts the grain worked out in the build; a group with nothing to decide shows its gate, its result, and Sign off; each decision kind's answers act (Genie Code fix, keep, remove, exact column pair, change the table then rebuild); the tables panel is read-only apart from Change; no Table mapping editor.
- App: readiness with a table list and no detailed mapping; the example shown on both input methods; moving a datasource between groups and leaving one out; the step 2 dropdowns open on the listed schema and sort by column coverage; Approve disabled until every datasource has tables or is left out; saved decisions reach the migration Job.

## 15. Adding Tableau files to a migration (incremental)

People add Tableau files to the same migration folder later. Propose then works only on what changed, and the existing groups, Metric Views, decisions, and sign-offs stay as they are.

1. **Find what changed, by content.** Discovery already records each file's sha256 (`asset_id`). Propose compares it with the last approved run of the same input: **new** (hash not seen), **changed** (same file name, new hash), **removed** (seen before, gone now), **unchanged**. Only new and changed datasources are analyzed and matched to tables, using the same table list.
2. **Place new datasources.** Genie Code gets the approved groups as fixed context and proposes, for each new datasource, an existing group or a new one. Existing groups are never regrouped unless a person moves a datasource in step 2.
3. **Step 2 shows only the changes:** "3 new datasources" with **Add to Sales** (suggested) · **New group** · **Leave it out**, their table questions, and "2 removed: remove from Wholesale?" Unchanged groups are one line each.
4. **Approve builds only what is affected:** groups that gained, changed, or lost a datasource are rebuilt (the existing group Job); new groups are built; other Metric Views are untouched. A rebuilt group keeps its decisions (carried forward as today) and loses its sign-off until a person signs again.

**Why not Auto Loader.** Auto Loader is for streaming data files into Delta tables with a checkpoint of seen files. Here the files are few, are parsed as XML or zip in Python, and the state that matters is which files are in approved groups, not which were seen: a changed file must be processed again, and a removed one must be noticed. The content hashes already in the inventory answer that with one listing. If people want Propose to start on its own when files arrive, a Jobs file arrival trigger on the Volume folder can do it; by default a person starts it, so compute is spent only when asked.

Phase: after phase 5, which is decide later (it needs step 2 group editing and the step 3 redesign).

## 16. Readable run names (built)

People know a run by its migration and when it started; a Databricks run ID such as `123456789012345` means nothing to them. Decided 2026-12-05: a run is named by its migration name and start time.

- **In the App:** the run picker and the run's title show the migration name and start time, "upload-test · Dec 5, 23:10", and its semantic groups are listed by name under it. The run ID and run folder are in the run's details. The migration name is the one given on the Upload page; runs made before this get the name of their input folder (the folder above `datasources/` or `inputs/`), so older runs read well too.
- **In the output Volume:** new run folders are `<migration>--<UTC start>`, such as `upload-test--2026-12-05T23-10Z`; a second run of the same migration in the same minute gets `-2`. The run ID stays in the run's `manifest.json` (`workflow_run_id`, next to `migration_name`), and the migration Job (`proposal_run_id`) and the App find a run by either. Existing folders are not renamed (a Volume rename is a recursive copy) and keep working.
- **How:** the Propose Job has a `migration_name` parameter, which the App passes.

## 14. Decided and to confirm

Decided (2026-12-05):

- A table list is required, and it is all that is needed; it is a file in any wording (no text box), with a short example on the Upload page.
- No Genie Code step reads the list; its text is passed to Genie Code as notes.
- Step 2 settles tables only; columns stay with Genie Code and step 3.
- Grouping uses Tableau only; rule 2 (shared schema) is dropped; step 2 can fix groups.
- Grain, business keys, and versioning are worked out in the group build when the mapping does not state them. They are information only, never a question: step 2 shows what table metadata says, step 3 shows the full information.

Recommended, to confirm:

1. **Genie Code and close calls (phase 7):** its pick settles a needs-a-choice case on its own only when the data evidence agrees; otherwise it is preselected and a person decides.
2. **Thresholds:** relative rather than fixed (section 4.4), tuned on the first real migrations.
3. **Picking another table:** the step 2 dropdowns open on the listed schema and list the best-covering tables first, with column counts (section 7.2).

Decide later (step 3, section 9; until then step 3 stays as it is today):

- Step 3 smaller: the release gate for each Metric View (all six stages, as today), results, decisions automation could not settle, sign-off, and read-only tables; the Table mapping editor removed.
- Sign off as a click that completes the release gate's Certify stage, and when it is enabled (the mockup suggests: once no stage says Fix).
