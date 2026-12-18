# Installation guide

Install the semantic migration workflow and this App in four steps.

## Workspace requirements

| Needs                 | Why                                                                                       |
| --------------------- | ----------------------------------------------------------------------------------------- |
| Unity Catalog         | Metric Views, Volumes, and the mapped tables live there; you need a catalog to install in |
| Metric Views          | Each group's candidate is a `CREATE VIEW ... WITH METRICS` view                           |
| Serverless Jobs       | Every workflow task runs on serverless compute                                            |
| A SQL warehouse       | Metric View DDL and queries; the installer picks one                                      |
| Genie Code            | Jobs run Genie Code tasks to propose groups, import Metric Views, and repair them         |
| Databricks Apps       | The App that drives the workflow                                                          |
| PyPI access           | Serverless Jobs install `lark`, `PyYAML`, `sqlglot`, and `tableauhyperapi` when they start |

If serverless compute can't reach PyPI, every Job fails with "Library installation failed" before its code runs. A workspace admin can point serverless at an internal PyPI mirror under **Settings → Compute → Default Package Repositories**; Jobs use it from their next run. The mirror needs `lark` 1.3.1, `PyYAML` 6.0.3, `sqlglot` 30.38.0, and `tableauhyperapi` 0.0.26479 (only the task that loads Tableau extracts for number checks uses the last one).

If you cannot change that setting, give the mirror to the install instead: `python3 scripts/install.py --profile <profile> --catalog <catalog> --package-index <mirror URL>`. Every Job of the workflow then installs its Python packages from that mirror. The URL is saved with this workspace's install settings in `.databricks/` (never committed) and used again by later installs and deploys; `--package-index ''` removes it. The install never prints it, since a mirror URL can hold a token.

There is one installation per workspace: the App is always named `bi-migration-review`. If another user already installed it, ask them for access instead of installing again.

## 1. Install the tools

- [Databricks CLI](https://docs.databricks.com/dev-tools/cli/install.html) 1.0 or newer (not the legacy `databricks-cli` Python package)
- Python 3.11+ and [uv](https://docs.astral.sh/uv/) (`brew install uv`, or `pip install uv`)

```bash
brew tap databricks/tap && brew install databricks   # macOS/Linux; Windows: winget install Databricks.DatabricksCLI
databricks -v
```

Get the code:

```bash
git clone https://github.com/anhhchu/bi-migration.git
cd bi-migration
```

## 2. Sign in

```bash
databricks auth login --host https://<workspace-host> --profile my-ws
```

## 3. Preview

From the repository root:

```bash
python3 scripts/install.py --profile my-ws --catalog <existing-catalog> --dry-run
```

This only reads the workspace and prints the plan: warehouse, schemas, Volumes, and what will be created.

## 4. Install

```bash
python3 scripts/install.py --profile my-ws --catalog <existing-catalog>
```

The script checks your access, picks a SQL warehouse, shows a plan, and asks before creating anything. It then:

1. Creates, if missing, schema `bi_migration` (candidate Metric Views) and its Volumes `semantic_workflows` (run artifacts) and `migration_inputs` (uploads), plus schema `bi_migration_staging` for number checks (copies of Tableau extracts, kept apart from the Metric Views). Point to existing ones instead with the options below.
2. Deploys the workflow Jobs and their Genie Code tasks.
3. Deploys the App, connected to those Jobs and Volumes, and prints its URL.

| Option                                 | Use it to                                   |
| -------------------------------------- | ------------------------------------------- |
| `--schema <name>`                      | Use another or an existing schema           |
| `--staging-schema <name>`              | Use another or an existing staging schema   |
| `--output-volume <catalog.schema.vol>` | Reuse an existing Volume for run artifacts  |
| `--warehouse-id <id>`                  | Choose the SQL warehouse                    |
| `--upload-volume <catalog.schema.vol>` | Reuse an existing upload Volume             |
| `--dry-run`                            | See the plan without changing the workspace |
| `--yes`                                | Skip the confirmation                       |
| `--configure-only`                     | Record settings for an existing install     |

Your choices are saved per CLI profile (one profile per workspace) in `.databricks/bi-migration/<profile>.json`, which is gitignored. Later deploys read them, so each workspace keeps its own catalog, Volumes, and warehouse. Run the same command again to change them or update the installation.

No permission to create schemas or Volumes? Ask an admin for an existing schema and two Volumes, then pass the schema as the staging schema too (or a second existing schema):

```bash
python3 scripts/install.py --profile my-ws --catalog <catalog> --schema <schema> --staging-schema <schema> \
  --output-volume <catalog>.<schema>.<volume> --upload-volume <catalog>.<schema>.<volume>
```

## Permissions

| You have                                         | Do this                                                                                   |
| ------------------------------------------------ | ----------------------------------------------------------------------------------------- |
| `CREATE SCHEMA` on the catalog                   | Nothing extra; the installer creates both schemas and the Volumes                         |
| An existing schema with `CREATE VOLUME`          | `--schema <existing> --staging-schema <existing>`; the installer creates the two Volumes  |
| An existing schema and Volumes, no create rights | Also pass `--output-volume <c.s.v> --upload-volume <c.s.v>`; nothing is created           |

Good to know:

- The installer does not check `CREATE TABLE`; a missing grant shows up when the first migration creates a Metric View.
- Jobs are per user. Running the installer again in the same workspace reuses and repoints your Jobs and App; it does not create a second copy.

Always needed: `USE CATALOG` and `USE SCHEMA`, `CREATE TABLE` on both schemas (Metric Views in the schema; extract tables and temporary views in the staging schema), `READ VOLUME` and `WRITE VOLUME` on both Volumes, `SELECT` on the Databricks tables your mapping points to, and permission to create Jobs and Apps. Give App users `READ VOLUME` on the run-artifacts Volume.
