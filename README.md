# BI Migration Workbench

Migrate Tableau semantic models to governed Unity Catalog **Metric Views**. Point the workflow at Tableau datasources or workbooks (`.tds`, `.tdsx`, `.twb`, `.twbx`) and a short list of the Databricks schemas or tables that hold the data; it groups them into semantic domains, finds each datasource's tables, builds one candidate Metric View per group, evaluates it, repairs what it can automatically, and leaves people only the decisions that need them. A Databricks App drives the whole flow.

> **Supported today:** datasource semantic migration. Dashboard migration (`.twb`/`.twbx` → AI/BI dashboards) is paused while it is being fixed; its code is still in the repository but hidden in the App.

## How it works

| Step       | What happens                                                                                                       |
| ---------- | ------------------------------------------------------------------------------------------------------------------ |
| 1. Propose | Inventory the datasources, parse fields and calculations, and propose readable semantic groups (Genie Code)        |
| 2. Approve | Review each group's datasources and Databricks target tables in the App, then approve                              |
| 3. Review  | Each group gets a candidate Metric View, a release gate (Translation → Certify), and action items grouped by what to change (table mapping, Databricks, Metric View, Tableau datasource, or a decision) |

Evaluation checks translation, contract (grain and additivity), design (structure and query execution), and numbers: when a `.tdsx` or `.twbx` includes its extract, each candidate measure and its Tableau formula are both computed on that extract and compared. Performance and certification are reported as "not run" until those steps exist. Details: [workflow README](workflows/semantic-migration/README.md).

## Install

The workspace needs:

- Unity Catalog, with a catalog you can use (`USE CATALOG`), and Metric Views (`CREATE VIEW ... WITH METRICS`).
- Serverless compute for Jobs: every workflow task runs on serverless.
- A SQL warehouse; the installer picks a running, serverless, or starter one.
- Genie Code, which the Jobs run as tasks to propose groups, import Metric Views, and repair them.
- Databricks Apps.
- PyPI access from serverless compute, or an internal PyPI mirror set as the workspace's default package repository: the Jobs install `lark`, `PyYAML`, and `tableauhyperapi` when they start. See [Workspace requirements](app/bi-migration-review/docs/INSTALLATION_GUIDE.md#workspace-requirements).

One installation per workspace: the App is always named `bi-migration-review`.

Prerequisites: [Databricks CLI](https://docs.databricks.com/dev-tools/cli/install.html) 1.0+, Python 3.11+, and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/anhhchu/bi-migration.git && cd bi-migration
databricks auth login --host https://<workspace-host> --profile my-ws
python3 scripts/install.py --profile my-ws --catalog <existing-catalog> --dry-run   # preview only
python3 scripts/install.py --profile my-ws --catalog <existing-catalog>
```

`install.py` checks access, picks a SQL warehouse, shows a plan, and asks before creating the schemas and Volumes it needs. It deploys the workflow Jobs (with their Genie Code tasks) and the App, wired together, and prints the App URL. It also deploys the paused dashboard Jobs, which the App still references. Options and permissions: [Installation guide](app/bi-migration-review/docs/INSTALLATION_GUIDE.md).

By default the installer also creates `<schema>_staging`, where number checks keep copies of Tableau extracts apart from the Metric Views.

No permission to create schemas or Volumes? Ask an admin for an existing schema (with `CREATE TABLE`) and two Volumes (read and write), then point the installer at them:

```bash
python3 scripts/install.py --profile my-ws --catalog <catalog> --schema <schema> --staging-schema <schema> \
  --output-volume <catalog>.<schema>.<volume> --upload-volume <catalog>.<schema>.<volume>
```

Other options: `--staging-schema` (a separate staging schema), `--warehouse-id`, `--yes`, and `--configure-only` (record settings for an existing install). All options and permissions: [Installation guide](app/bi-migration-review/docs/INSTALLATION_GUIDE.md).

Workspace choices (catalog, schemas, Volumes, warehouse) are saved per CLI profile in `.databricks/bi-migration/<profile>.json` (gitignored), not in `databricks.yml`. To redeploy after code changes:

```bash
(cd workflows/semantic-migration && uv run python deploy.py --profile my-ws --target dev)  # workflow
python3 scripts/deploy.py --profile my-ws --target dev --component app                    # App
```

Use these scripts rather than plain `databricks bundle deploy`: they set the Genie Code tasks and the App's Job and Volume bindings.

## Use

1. Put your inputs in a Volume folder, or upload them in the App:

   ```text
   <input-folder>/
     datasources/   *.tds, *.tdsx, *.twb, *.twbx
     mappings/      a table list: a .txt, .csv, .yaml, or .json file naming the Databricks schemas or tables (see the Mapping guide)
   ```

2. Open the App → **Migrate semantic models** → propose, approve, and review.

Results are written to the output Volume:

```text
<output-volume>/runs/<migration>--<UTC start>/
  groups/<group>/metric-view.yaml   # candidate definition
  reports/                          # HTML and JSON reviews per group
  _internal/                        # IR, query results, repair evidence
```

Each group's candidate Metric View is `<catalog>.<schema>.<group>_candidate`, one stable name per group: a rerun replaces it, and earlier runs stay in the output Volume. Number checks keep extract tables (`extract_<key>`) and temporary shadow views in the staging schema.

## Repository layout

- `workflows/semantic-migration/` — the semantic migration workflow: Jobs, evaluator, repair, reports, and tests. Source-specific parsing lives in `src/datasource_semantic_migration/sources/<source>/` (today `tableau/`; Power BI is planned).
- `workflows/dashboard-migration/` — dashboard migration (paused): inventory, `/importBI` dashboard prompts, and its Job notebooks. The root bundle still deploys its Jobs.
- `app/bi-migration-review/` — the Databricks App (AppKit, React).
- `scripts/install.py`, `scripts/deploy.py` — install and deploy everything.

## Development

```bash
(cd workflows/semantic-migration && uv run pytest)          # workflow tests
(cd workflows/dashboard-migration && uv run pytest)         # paused dashboard migration tests
(cd app/bi-migration-review && npm install && npm test)     # App tests
(cd app/bi-migration-review && npm run dev)                 # local App, see its README
```

## Current limits

- Number checks need the extract (`.tdsx`/`.twbx`); `.tds` and `.twb` files hold no data. INCLUDE and EXCLUDE LOD expressions, table calculations, and fields from other datasources are reported as not comparable (FIXED and whole-table LODs are compared). Performance and certification are not automated.
- Repair can stop early when deliberately excluded items count against its completeness gate.
- Tableau datasource filter values and some date-shift calculations are not parsed yet; they appear as action items.
- Joins can't be edited in Table mapping yet: a join that step 3 flags can only be kept.

## License

MIT. See [LICENSE](LICENSE).
