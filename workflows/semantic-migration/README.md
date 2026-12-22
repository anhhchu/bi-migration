# Datasource Semantic Migration

Standalone Lakeflow Jobs that migrate Tableau datasource definitions (`.tds` and `.tdsx`, or the datasources inside `.twb` and `.twbx` workbooks) into governed candidate Unity Catalog Metric Views.

The workflow separates proposal from execution:

1. Inventory and propose readable semantic groups.
2. Let a user review those groups.
3. Migrate approved groups in parallel.
4. Evaluate and automatically repair each candidate Metric View.

It does **not** create dashboards or prove numerical parity with Tableau. A `PASS_SEMANTIC_ONLY` result means the definition is structurally present and executable under the implemented checks—not that its values match Tableau.

## Architecture

Deployment creates four Jobs:

| Job | Purpose |
|---|---|
| `datasource_semantic_orchestrator` | Inventory datasource files and propose semantic groups. |
| `datasource_semantic_migration` | Approve one proposal and migrate every group. |
| `datasource_semantic_group` | Build and evaluate one candidate Metric View. Invoked by the migration Job. |
| `datasource_semantic_repair` | Apply bounded deterministic or Genie-assisted repairs. |
| `datasource_genie_agent` | Create or update one group's development Genie Agent: its Metric View, with the business questions as benchmark questions. The App runs it for **Create Genie Agent**. |
| `datasource_semantic_number_check` | Compare one migrated group's Metric View with its Tableau extract, without repairing. Run it after editing `metric-view.yaml` or adding column mappings. |

Deterministic Python owns file validation, parsing, grouping validation, mapping enforcement, target profiling, evaluation, retry control, rollback, and reports. Genie Code is limited to:

- proposing semantic groups;
- running `/importBI` to create a Metric View without creating a dashboard, then writing the business questions the reports answer (below);
- producing a structured semantic repair patch when deterministic code cannot safely translate a supported measure.

## Prerequisites

- `uv` for the local Python environment and wheel build.
- Serverless Lakeflow Jobs and Genie Code task support.
- Permission to deploy Jobs and create Genie Code automations.
- `READ_VOLUME` and `WRITE_VOLUME` on workflow Volumes.
- `USE CATALOG`, `USE SCHEMA`, object-creation privileges in the candidate schema, and `SELECT` on mapped target tables.

The target workspace must already contain:

- a Unity Catalog Volume for workflow inputs, artifacts, and reports;
- candidate and staging schemas;
- a running SQL warehouse;
- the physical Databricks tables referenced by uploaded mappings.

## Install the Databricks CLI

Install the modern Databricks CLI binary, version `1.0.0` or newer. Do not install the legacy `databricks-cli` Python package from PyPI.

On macOS or Linux with Homebrew:

```bash
brew tap databricks/tap
brew install databricks
databricks -v
```

On macOS or Linux without Homebrew:

```bash
curl -fsSL https://raw.githubusercontent.com/databricks/setup-cli/main/install.sh | sh
databricks -v
```

On Windows PowerShell:

```powershell
winget install Databricks.DatabricksCLI
databricks -v
```

Upgrade an existing Homebrew or WinGet installation with `brew upgrade databricks` or `winget upgrade Databricks.DatabricksCLI`.

## Configure an OAuth Profile

Create a descriptive profile for each workspace rather than relying on implicit defaults:

```bash
databricks auth login \
  --host https://<workspace-host> \
  --profile <profile-name>

databricks auth profiles
databricks current-user me --profile <profile-name>
```

The login command opens a browser for OAuth authentication. Do not use a personal access token or set `DATABRICKS_AUTH_STORAGE=plaintext`. Pass `--profile <profile-name>` to every command in this guide.

## Configure a New Environment

The workflow needs five workspace values: output Volume, candidate catalog and schema, staging schema, and SQL warehouse. They are not stored in `databricks.yml`. Set them in one of two ways:

- **Recommended:** from the repository root, run `python3 scripts/install.py --profile <profile-name> --catalog <catalog>`. It creates missing schemas and Volumes and saves the values for that profile. If they already exist, add `--configure-only` to save the values without deploying.
- **Manual:** add your own target to `databricks.yml`:

```yaml
targets:
  customer-dev:
    mode: development
    variables:
      output_volume_path: /Volumes/<catalog>/<schema>/<volume>
      candidate_catalog: <catalog>
      candidate_schema: bi_migration
      staging_schema: bi_migration_staging
      warehouse_id: <warehouse-id>
```

With the manual option, replace every placeholder with resources from that workspace. The workflow creates run folders and candidate Metric Views; it does not create catalogs, schemas, Volumes, warehouses, or mapped source tables (`install.py` creates the schemas and Volumes for you).

The default repair limit is three attempts. Acceptance thresholds are defined in `src/datasource_semantic_migration/metric_repair.py`; relationship policy is documented in `config/default-policy.yaml`.

## Install and Deploy

> **Simplest path:** to install this workflow together with the review App, run `python3 scripts/install.py --profile <profile> --catalog <catalog>` from the repository root. It creates the schemas and Volumes, sets these variables, and deploys everything. The steps below are for deploying the workflow on its own.

From this directory (use your own target name instead of `dev` if you added one):

```bash
uv sync
uv run pytest
databricks bundle validate \
  --target dev \
  --profile <profile-name>

uv run python deploy.py \
  --profile <profile-name> \
  --target dev
```

`deploy.py` performs these operations:

1. Strict bundle validation.
2. Wheel build and bundle deployment.
3. Creation or reuse of three Genie Code automations. Each deploy compares the stored automation's prompt with its file in `prompts/`; an unchanged prompt is reused, and an edited prompt gets a new automation.
4. Replacement of placeholder notebook tasks with native `genie_task` definitions.
5. Output of all four Job IDs and Genie configuration IDs.

Do not deploy this workflow with `databricks bundle deploy` alone. The bundle intentionally contains inspectable placeholder notebooks; `deploy.py` replaces those placeholders with native Genie Code tasks after deployment.

## Prepare Inputs

Provide one Unity Catalog Volume folder with this contract:

```text
/Volumes/<catalog>/<schema>/<volume>/<project>/
  datasources/
    *.tds | *.tdsx | *.twb | *.twbx
  mappings/
    *.txt | *.csv | *.yaml | *.yml | *.json
```

Files already elsewhere in a Volume can stay in place: pass `datasources_path` (the folder holding the Tableau files; subfolders are searched) and `mappings_path` (one table list file, or a folder of them) instead of `input_volume_path`.

`mappings/` needs one **table list**: any file that names the Databricks schemas or tables that hold the data, in any wording (`main.sales`, or `Superstore uses main.sales.orders and main.sales.customers`). Names are kept only if they exist in Unity Catalog; the rest are listed as left out. The `match_tables` task then finds each datasource's tables by its column names (`_internal/table-matching/matches.json`): the smallest set of listed tables that holds its columns, marked named, found, needs a choice, or not found. The file's text is passed to Genie Code as the user's notes, and each table's grain and key are worked out from its data in the group build. See the App's Mapping guide for examples.

To see what a table list finds before a Propose run, run `uv run python scripts/preview_table_matching.py --profile <profile> --datasources <folder> --mappings <table list> --exclude-schema <catalog>.<candidate schema> --exclude-schema <catalog>.<staging schema>` on your machine: it runs the same reading and matching code against your Unity Catalog metadata (read-only, no compute) and prints each datasource's tables.

A detailed table mapping (YAML, JSON, or CSV) is still read: anything it spells out (tables, column pairs, conversions, grain, keys, relationships) is passed on exactly, and the Tableau tables it maps are not searched again. Key and column names are flexible, and `version` is optional. See `tests/fixtures/superstore/table-mapping.yaml`.

The workflow does not substitute unrelated tables or compatibility views. Missing or ambiguous mapping evidence becomes a blocking finding. A row without `datasource` that matches datasources reading different extracts (every extract built outside Tableau names its table `Extract`) stops the run before grouping; give each datasource its own row.

The grouping review shows where each datasource's data comes from: a Tableau extract of its original source, an extract that is itself the source (built outside Tableau), or a live connection, and whether the upload includes the extract.

### Workbooks, packages, and extracts

- **Workbooks:** each datasource defined in a `.twb` or `.twbx` is migrated as its own datasource, named `<workbook>#<datasource>`. Datasources a workbook only references from Tableau Server (published datasources) are listed in the inventory as `published_datasources`; upload their `.tdsx` to migrate them.
- **Packages:** only the definition is unzipped (`.tds` from a `.tdsx`, `.twb` from a `.twbx`). Extracts and other data files are listed with their size and are not copied, so their size does not limit migration. The extract each datasource uses is recorded in its `extracts`.
- **Custom SQL:** the tables a custom SQL reads count as the datasource's tables, also through temp tables its connection's Initial SQL builds. Databricks SQL names its tables directly; SQL for another database needs the table list to pair its tables with Databricks tables. Stored procedures and table names set by parameters can't be read. Step 2 shows each SQL as it reads in Tableau.
- **Safety limits:** every package member is checked for unsafe paths, symlinks, encryption, and duplicates, with at most 10,000 members. Definitions are parsed whole, so a `.tds` may be up to 128 MB and a `.twb` up to 256 MB. Files that fail these checks stop the run.
- **Uploading:** the App takes files up to 100 MB. Upload larger files in Catalog Explorer (up to 5 GB per file) to `datasources/`.

`scripts/convert_twbx_to_tdsx.py` is a local test utility; the workflow reads workbooks directly.

## Run the Workflow

### 1. Propose semantic groups

```bash
databricks bundle run datasource_semantic_orchestrator \
  --target dev \
  --profile <profile-name> \
  --params input_volume_path=/Volumes/<catalog>/<schema>/<volume>/<project>
```

Or, for files kept elsewhere: `--params datasources_path=/Volumes/.../tableau,mappings_path=/Volumes/.../table-mapping.yaml`.

The proposal Job:

- inventories and deduplicates TDS, TDSX, TWB, and TWBX files, taking each workbook's datasources apart;
- parses Datasource IR and Metric IR in batches;
- asks Genie Code for readable semantic domains, from the Tableau definitions only (a datasource whose Databricks tables were not found stays in its group; step 2 asks for its tables);
- keeps the groups that follow the rules (a readable name used once, one BI tool, a main datasource); a group Genie Code was less sure of stays, and step 2 marks it to check; a datasource in a broken group, placed twice, or not placed is listed for step 2, which asks which group it belongs to. The Job fails only when no group is left;
- writes `reports/semantic-grouping-review.{json,html}` and Propose's grouping as it was (`_internal/semantic-groups-proposed.json`);
- stops with `GROUPING_REVIEW_REQUIRED` before creating Metric Views.

### 2. Review and migrate

Open `reports/semantic-grouping-review.html` for the proposal run. Its **Approve this proposal** panel shows the exact `proposal_run_id`, the run folder, Jobs UI steps, and a ready-to-copy CLI command. Start the migration Job for that run:

```bash
databricks bundle run datasource_semantic_migration \
  --target dev \
  --profile <profile-name> \
  --params proposal_run_id=<proposal-run-id>
```

`proposal_run_id` accepts the numeric run ID or the full run folder name, such as `upload-test--2026-12-05T23-10Z`. In the Jobs UI, use **Run now with different parameters** and set `proposal_run_id`. The App passes it automatically.

How the Job chooses a proposal:

| Situation | Result |
|---|---|
| `proposal_run_id` is set | Migrates exactly that proposal. |
| Empty, and one proposal awaits approval | Migrates it automatically and logs which run it chose. |
| Empty, and you re-ran a proposal for the same input folder | The newest proposal for that input supersedes older ones, so it is still chosen automatically. |
| Empty, and proposals for different input folders await approval | Stops within seconds and lists every pending run with its input, groups, and copy-paste command. Nothing is migrated. |
| The proposal was already sent to migration | Rejected. Set `force_rerun=true` to migrate it again deliberately. |

The approver is recorded as `approved_by` when provided (the App sends the signed-in user); otherwise the Job records the user who started the run.

The migration Job records the approver, applies the step 2 answers in `decisions/grouping-and-tables.json` (datasources moved to another group or a new one and groups renamed, then each datasource's tables or leaving it out), launches one child Job per readable semantic group, and refreshes the run-level report. A changed group gets its folder, mapping, and Metric View name written again from its name; a datasource still without tables stops the run with its name.

After the first approval, groups not built (left out, brought back, or made in step 2 since) are built with `build_groups=<group key>,…`: the App passes their keys. Groups built already never change; they wait as `NOT_BUILT` when not chosen.

### 3. Rerun repair only

Repair an existing candidate without rebuilding it:

```bash
databricks bundle run datasource_semantic_repair \
  --target dev \
  --profile <profile-name> \
  --params group_path=/Volumes/<catalog>/<schema>/<volume>/runs/<migration>--<UTC-start-time>/groups/<group-slug>
```

### 4. Decide action items, then repair and recheck

Each action item lists its options. A person picks one in the App (**Decide**); the App appends the decision to `groups/<group-slug>/decisions.json` as the signed-in user, who therefore needs write access to the output Volume. A decision records the item (its kind and names, so it is found again in later runs), the option, the exact Metric View edit when the option makes one, a note, who, and when.

- Options that accept an item as it is (accept as not migrated, keep the average, structure-checked only) settle it: the report lists it under **Decided** and no longer counts it. The App counts it at once; each save also starts the **Datasource report refresh** Job, which rebuilds the group's reports and the run index from saved files (no SQL, no Genie), so the HTML reports and release gate match.
- Options that edit the Metric View (set an expression, add, remove, or rename a measure, set the filter) wait for **Repair and recheck**. It runs the repair Job with `mode=decisions`: the edits are applied exactly as written, then the Metric View is deployed and its numbers checked again. Nothing is repaired automatically and nothing is retried. If a measure whose numbers matched before stops matching, the previous Metric View is restored and the decisions are marked `ROLLED_BACK`; removing or renaming a measure on purpose is not a regression. An edit that no longer fits the Metric View (it changed since, or a new name is taken) is left out and marked `STALE` with the reason.
- **Ask Genie Code to draft a fix** sends only the named measures and the person's note to Genie Code. Its draft is saved under `_internal/drafts/` and never deployed: the App shows each measure change with **Use this**, which becomes an ordinary edit decision. A draft's other changes (source, joins, filter, dimensions) affect every measure, so they are shown but not offered.

### 5. Change the table mapping, then rebuild the group

The App's **Table mapping** panel shows each BI table of the group mapped to a Databricks table, with its grain, business keys, and column mappings (BI field: Databricks column, only where names differ). **Change** edits an entry and **Map …** adds one for a BI table the mapping does not have yet. Before saving, the App checks as the signed-in user that the Databricks table exists and has the key and mapped columns. The change is written to `groups/<group-slug>/mapping.yaml` and recorded, with who, when, why, and the entry before and after, in `mapping-changes.json`.

**Rebuild this group** runs the Datasource semantic group Job for that group alone: the import (one Genie Code call), evaluation, repair, and number check, so it takes several minutes and replaces the candidate Metric View. The group's allowed tables follow the changed mapping. Decisions are kept: accepted ones stay settled, and edits applied before wait for Repair and recheck again, because the rebuilt Metric View does not have them. Mapping changes apply to this run; to keep them for later proposals, also change the uploaded table mapping.

### Business questions from the reports

Before the import, code reads each workbook in the group and writes a digest of every sheet that shows numbers from the group's datasources: its fields, aggregations, date parts, filters, top-N, sorts, parameters, and dashboards (`_internal/business-questions/report-digest.json`). In the same session that builds the Metric View, Genie Code writes at most 15 questions people read those reports for, covering every dashboard before a second question from any one, each with two other phrasings and one SQL query on the Metric View (`from-import.json`). A question that needs a field the import left out waits; the repair session that builds the field writes its SQL.

After every build and every Repair and recheck, code runs each question's SQL read-only against the deployed Metric View (at most 20 rows, several at a time). A question is answerable when its SQL runs and returns rows; the numbers are not compared with Tableau, because the Databricks tables do not hold the same data. Results are in `_internal/business-questions/questions.json`, and the App lists them by sheet. A person can drop a question nobody asks: it stays listed, is not counted, and is kept in `groups/<group-slug>/business-questions-dropped.json`. A datasource uploaded as a `.tds`/`.tdsx` without its reports has no sheets: the digest lists its KPIs instead (its measures, calculated ones with their formulas, and the dimensions, dates, and hierarchies to break them down by), and Genie Code writes the questions a business person would ask about them. Those questions are plausible rather than observed (no report author chose their breakdowns or filters), so they test that a Genie Agent understands the KPIs more than they show what the old reports covered.

### Development Genie Agent

**Create Genie Agent** on a group's Business questions card runs the Datasource Genie Agent Job (`datasource_genie_agent`). It creates a Genie Agent titled "[dev] <group>" whose only data is the group's candidate Metric View, with the answerable questions people kept as benchmark questions: each question and each of its phrasings is one benchmark, answered by the question's SQL. The Agent is created in `/Users/<Job user>/bi-migration-workbench/genie-agents` on the workflow's SQL warehouse, and the person who asked gets Can manage. Its ID and link are kept in `groups/<group-slug>/genie-agent.json`; clicking **Update Genie Agent** later updates the same Agent with the current questions. It can be created at any time during review; moving the Metric View and the Agent to production is a separate release step.

## How Metric Views Are Evaluated

Evaluation compares Tableau Metric IR with the candidate Metric View YAML and target profile. It currently evaluates definitions and execution, not Tableau-displayed values.

### Per-measure checks

Each source business measure receives a scorecard containing its source name, matched target measure, status, query evidence, failure codes, dependencies, and repair route.

The evaluator checks:

1. **Translation presence** — a target measure matches the normalized Tableau display name. When two datasources in a group define a measure with the same name differently, the second is flagged `DUPLICATE_MEASURE_NAME` for a person to decide; identical definitions are merged.
2. **Supported disposition** — missing external mappings, unsupported metric shapes, and measures the import left out with a reason (`EXCLUDED_BY_IMPORT`) are explicitly classified.
3. **Aggregation** — row-level calculations must contain an aggregate. A base field must use the same aggregate family as its Tableau default (SUM, AVG, COUNT, COUNTD, MIN, MAX); Tableau's automatic per-table count fields are row counts, satisfied by `COUNT(1)`, `COUNT(*)`, `COUNT_IF`, or `COUNT(DISTINCT key)`. A single aggregate of one column with the wrong function is rewritten automatically (for example `SUM(price)` → `AVG(price)`); other mismatches go to Genie. Calculations are not checked this way, because legitimate rewrites (LOD values taken with `MAX`, ratios built with `MEASURE()`) cannot be told apart from mistakes; neither are totals written with higher-order functions such as `AGGREGATE(... COLLECT_SET ...)`, window measures, or expressions using an aggregate the check does not recognize (for example `try_sum`, `ANY_VALUE`, `MAX_BY`, `APPROX_COUNT_DISTINCT`): those are skipped, never flagged or rewritten. `SUM(DISTINCT x)` is not accepted as a SUM.
4. **Approved tables** — the Metric View's `source` and every `joins[].source`, at any depth, must be tables in the approved mapping. This is checked after the import and after every repair.
5. **Relationship safety** — target-profile relationships marked `BLOCKED` prevent readiness.
6. **Queryability** — every translated measure runs through:

   ```sql
   SELECT MEASURE(`<measure>`) FROM `<catalog>`.`<schema>`.`<metric-view>`
   ```

   A measure without a recorded query result is `QUERY_NOT_RUN`, not a pass.
7. **Regression safety** — a repair cannot turn a previously passing measure query into a failing query.
8. **Numbers** — when the upload includes the extract (TDSX or TWBX), the group Job loads it into the staging schema (`load_extracts`, cached by content), and every repair attempt compares each measure with the extract before and after its patch. The comparison uses a shadow Metric View: the candidate with its `source` replaced by a query over the extract, so measures, dimensions, and filters are tested on Tableau's own data. Reference values come from the Tableau definition through a deterministic formula translation, in total and by up to two low-cardinality dimensions. Matching numbers (`PASS_EXACT`, `PASS_WITH_TOLERANCE`) outrank every structural check; a mismatch is `VALUE_MISMATCH`. INCLUDE and EXCLUDE LOD expressions, table calculations, and columns the extract lacks are reported as not compared, with the reason; FIXED and whole-table LODs are compared. The candidate's own source query (remodeling, joins over Databricks tables) is not tested, because it reads different data.

What these checks do not prove: a passing query shows the measure compiles and runs, not that its numbers match Tableau. A query without dimensions may not exercise joins, and filters and grain are not compared. Same aggregate family does not prove the same arguments, and calculations are not aggregation-checked (for example `SUM(a)/SUM(b)` translated as `SUM(a)` passes). Numeric parity with Tableau is the separate Parity stage.

### Coverage formulas

| Gate | Formula | Default |
|---|---|---:|
| Translation coverage | translated target measures / source business measures | 95% |
| Governed disposition coverage | passed, approved-excluded, or not-comparable measures / source measures | 100% |
| Evidence coverage | measures with retained semantic-pass evidence / source measures not left out on purpose | 100% |
| Measure queryability | successful measure queries / translated measures | 100% |
| Unsafe relationships | target-profile relationships with `BLOCKED` status | 0 |
| Blocking findings | unresolved mapping, semantic, or query failures | 0 |

Reports include the numerator, denominator, threshold, gap, and pass/fail result for each gate.

Each group review also shows **semantic coverage**: translated dimensions and measures ÷ (translated dimensions and measures + fields left out that need a person). Fields left out are counted one by one, even when the import lists several in one entry. Technical exclusions (hidden relationship keys, generated UI fields) and items handled automatically (dashboard behaviour, row numbering, visual helpers) are not counted. When the import result was rebuilt from the catalog, which fields were left out is unknown, so coverage shows as "—".

### Status meanings

- `PASS_SEMANTIC_ONLY` — the target definition is present and no implemented semantic/query failure was recorded. Numerical parity is not proven.
- `FAILED_SEMANTICS` — the target definition is missing or structurally invalid.
- `FAILED_VALUE` — the generated Metric View measure query failed. This identifies execution failure, not a Tableau value mismatch.
- `BLOCKED_UNRESOLVED_MAPPING` — required source logic has no approved target mapping.
- `EXCLUDED_UNSUPPORTED` — the source metric cannot safely become a Metric View measure and requires exclusion, a base view, or a governed function.

## Automatic Repair

Repair is deterministic first:

- A bare field with an unambiguous missing aggregate can be patched to `SUM(field)`. Other expressions missing an aggregate go to Genie.
- Missing supported measures or failed measure expressions may request a structured Genie patch.
- A `VALUE_MISMATCH` is fixed by the code only with a rewrite the numbers verified: for a single aggregate, the alternatives (SUM, AVG, MIN, MAX, COUNT, COUNT DISTINCT) are tried in a second shadow view, and one is applied only if it reproduces the reference everywhere. Otherwise it goes to Genie, with both numbers, only when its reference comes from a simple formula; a reference built from nested calculations, parameters, or dates may itself be wrong, so those mismatches go to a person with both SQL expressions. A patch that makes a matching measure stop matching is rolled back (`NUMBER_REGRESSION`).
- Measures the import left out on purpose (`items_not_translated`, with a reason) are scored `EXCLUDED_BY_IMPORT`. They wait for a person's decision; repair never sends them to Genie.
- External mappings, unsafe relationships, and unsupported metric shapes are not invented. When one of these blocks the evaluation, Genie is not called, because the attempt would stop anyway.

Current limitation: a failed measure query is routed to Genie without first separating expression errors from permissions, compute, missing-source, or evaluator failures.

Every attempt snapshots the candidate, deploys changes at the same candidate FQN, reruns measure queries, and evaluates progress. The candidate is rolled back when:

- a previously passing query regresses; or
- translated, governed, evidenced, or query-passing counts do not improve and no blocker is removed.

Another attempt starts only when it could do something new: there was measurable improvement, the set of failures changed, and at least one remaining failure is new to automatic repair (a deterministic fix, or a finding Genie has not yet seen in this attempt). Otherwise the workflow stops with a specific result such as `NO_PROGRESS`, `BLOCKED_EVIDENCE`, `UNRESOLVABLE_AUTOMATICALLY` (with the reason in `summary.json` → `stop_reason`), `REGRESSION_REJECTED`, or `EXHAUSTED`. The attempt limit is the repair Job's `max_attempts` parameter (default 3).

Without an extract in the upload, numbers are not compared and the Parity stage says so.

## Outputs

```text
<output-volume>/runs/<migration>--<UTC-start-time>/
  manifest.json
  groups/<group-slug>/
    mapping.yaml
    metric-view.yaml
    metric-view.sql
    business-questions-dropped.json
    genie-agent.json
    _internal/
      group-manifest.json
      evaluation.json
      business-questions/
      repair/
  reports/
    semantic-grouping-review.json
    semantic-grouping-review.html
    grouping-approval.json
    index.json
    index.html
    groups/<group-slug>/
      migration-review.json
      migration-review.html
      repair-review.json
      repair-review.html
  _internal/
```

New run folders use the migration's name and the Databricks Job start time in UTC, such as `upload-test--2026-12-05T23-10Z`; a second run of the same migration in the same minute gets `-2`. The migration name is the one given on the App's Upload page (Job parameter `migration_name`), or the input folder's name. The immutable Databricks run ID is kept in the run's `manifest.json` (`workflow_run_id`), and the Job and the App find a run by either. Older folders that begin with the run ID, such as `128805802411871--2026-11-23T18-42Z`, and numeric-only folders remain supported.

Start with the HTML files under `reports/`. Detailed IR, SQL, patches, failure classifications, query results, and retry evidence remain under `_internal/` for troubleshooting.

## Local Development

```bash
uv sync
uv run pytest
```

Code layout:

- `src/datasource_semantic_migration/sources/<source>/` — one folder per BI tool (today `tableau/`). It finds the input files and turns them into the Datasource IR and Metric IR (`schemas/v1/`), recording `source_system`.
- `src/datasource_semantic_migration/` (everything else) — shared by every source: grouping, table mapping, evaluation, repair, gates, and reports. Report wording names the source from the group's `source_system`.
- `prompts/<source>/` holds source-specific Genie Code prompts; `prompts/shared/` holds prompts that only see Metric View YAML.

Key references:

- `DECISIONS.md` — design decisions in force, with their reasons.
- `resources/jobs.yml` — deployed Job DAGs.
- `src/datasource_semantic_migration/metric_repair.py` — implemented scorecards, gates, routing, and progress rules.
