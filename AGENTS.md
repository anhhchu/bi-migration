# Repository Guidelines

## Project Structure & Module Organization

- `workflows/semantic-migration/` is the active semantic-model workflow (its own bundle, `deploy.py`, and tests). Code shared by every BI tool sits in `src/datasource_semantic_migration/`; each BI tool's parsing sits in `sources/<source>/` (today `tableau/`). Prompts sit in `prompts/<source>/` or `prompts/shared/`.
- Dashboard migration was removed, to be redesigned (GitHub issue #3). `scripts/deploy.py` deletes each user's Jobs from earlier versions.
- `app/bi-migration-review/` is the Databricks AppKit application. Backend routes are in `server/server.ts`; React UI code is in `client/src/`.
- Treat `build/` and generated app `dist/` directories as disposable artifacts.

## Build, Test, and Development Commands

From `workflows/semantic-migration/`:

- `uv run pytest` runs the workflow tests.
- `uv run python deploy.py --profile DEFAULT --target dev` deploys the workflow.

From the repository root:

- `databricks bundle validate -t dev --profile DEFAULT` validates the App bundle.

From `app/bi-migration-review/`:

- `npm run dev` starts the local AppKit development server.
- `npm run typecheck` checks server and client TypeScript.
- `npm test` runs Vitest tests.
- `npm run lint` and `npm run format` check ESLint and Prettier compliance.
- `npm run build` creates production server and client artifacts.

## Coding Style & Naming Conventions

Use four-space indentation and snake_case for Python functions, modules, and variables. Use two-space indentation, camelCase variables, PascalCase React components, and single quotes in TypeScript. Keep functions focused and preserve existing AppKit component patterns. Use readable kebab-case slugs for user-facing Volume directories; retain stable internal IDs only in metadata and inventory control paths.

## Testing Guidelines

Name Python tests `test_<behavior>.py` and test functions `test_<expected_result>`. Add focused tests beside the affected pipeline module. For UI changes, run `npm run typecheck`, `npm test`, and `npm run build`. Do not repair unrelated failures.

## Keep Docs Current

Update docs in the same commit as the code. Describe what the code does now: no history, no intentions.

| You change | Update |
|---|---|
| Anything users notice | `app/bi-migration-review/docs/RELEASE_NOTES.md`, under `## Unreleased` |
| Propose, grouping, step 2 edits (`semantic_groups.py`, `group_decisions.py`, `prompts/tableau/group_semantic_datasources.md`) | `HomePage.tsx`: How it works; How datasources are grouped |
| Release gate, statuses, action items (`gate.py`, `action_items.py`) | `HomePage.tsx`: How Metric Views are evaluated |
| Number check (`number_check.py`, `parity.py`, `sources/tableau/formula_sql.py`) | `HomePage.tsx`: How the number check works |
| Table list or mapping (`table_list.py`, `table_mapping.py`, `table_matching.py`) | `docs/MAPPING_GUIDE.md`, the Upload page example |
| Install or deploy options | `docs/INSTALLATION_GUIDE.md`, root `README.md` Install |
| Job tasks, parameters, inputs, outputs | `workflows/semantic-migration/README.md` |
| What Genie Code is told or sent | `prompts/<source>/`, `prompts/shared/` |
| Report shape | `REPORT_VERSION` in `reporting.py` and `client/src/lib/report-version.ts` |
| Artifact shape | `schemas/v1/`, `schemas/registry.json` |
| Step 3 report look | `client/public/metric-view-report-example.png`, redacted |
| A limit found or removed | root `README.md`, "Current limits" |
| A decision made or reversed | `workflows/semantic-migration/DECISIONS.md` |

**Plans.** Work with several phases or sessions gets a `PLAN.md` at the repository root of its branch: goal, design, phases (`[x]` with the commit), decisions, open items, test plan. Delete it in the merge, after moving its decisions to `DECISIONS.md` and settling each open item: fix it, add it to "Current limits", or drop it.

**Issues.** Open GitHub issues only for large features not built yet, such as a new BI tool or dashboard migration, and for bugs (label `bug`) that can't be fixed right away or that someone else reports; never for small items or the steps of a feature.

**Keep it short.**

- Release note: 1-2 sentences on what users can do or see now; add "Before, …" only when behavior changed.
- Decision: one line, with its reason.
- Plan: at most 2 pages; status as checkboxes, no run logs or narrative.
- Say each thing in one place and link to it elsewhere.
- Never name a customer, workspace, person, email, or run ID: the repository is public.

## Releases

One version number covers the App and the semantic-migration workflow: `major.minor.patch`. The paused dashboard workflow keeps its own version.

- **Patch:** fixes only.
- **Minor:** new features or changed behavior; existing inputs and runs still work.
- **Major:** a change that breaks existing inputs or runs, such as the table list or mapping format, the Volume layout, or reports an older App cannot read.

The report version (`report_version`, read by `client/src/lib/report-version.ts`) is separate: it counts report shapes, not releases.

To release from `main`:

1. Set the version in `app/bi-migration-review/` with `npm version X.Y.Z --no-git-tag-version`. Also set `version` in `workflows/semantic-migration/pyproject.toml` and `__version__` in `src/datasource_semantic_migration/__init__.py`, then run `uv lock` in that folder.
2. Rename `## Unreleased` in `app/bi-migration-review/docs/RELEASE_NOTES.md` to `## X.Y.Z (YYYY-MM-DD)`, or add that heading at the top. Write what users can now do or will see differently, in plain words and without internal names. The App opens this file from the header.
3. Run both test suites and `npm run build`. The tests check that the three versions agree and that the release notes start with this version.
4. Commit `Release vX.Y.Z` and tag that commit: `git tag -a vX.Y.Z -m "Release vX.Y.Z"`. Push the commit and the tag only when the user asks: `git push origin main vX.Y.Z`.
5. Deploy that commit (`scripts/install.py`, or the workflow `deploy.py` and then `scripts/deploy.py --component app`). Tag only commits that were tested and deployed.

## Bug Fixes

1. **Restore first.** When the App or a Job is broken for everyone, redeploy the last release tag (`git checkout vX.Y.Z`, then the deploy scripts); fix after.
2. **Branch** `fix/<short-name>` off `main`, or off the last release tag when `main` holds unreleased features; merge the fix back into `main` after its release.
3. **Test first:** a test that reproduces the bug fails before the fix and passes after. Rebuild a customer file's shape in the test; never copy the file.
4. **Docs:** one release note line (what was wrong, what users see now); the Home page or a guide only if it describes the wrong behavior. No `PLAN.md`.
5. **Check:** both test suites and `npm run build`; one live run only when the bug is in Job behavior. Fix past reports with the report refresh, not by rerunning Jobs.
6. **Release** a patch version (`major.minor.patch+1`) as in Releases, and deploy only what changed.

## Commit & Pull Request Guidelines

History is minimal, so use short imperative commit subjects such as `Fix approved mapping path`. Keep commits scoped. Pull requests should explain the user journey affected, list validation commands, reference relevant issues, and include screenshots for UI changes. Never commit credentials, local `.env` files, downloaded Tableau workbooks, or generated Volume artifacts.

## Databricks Safety

Always pass `--profile DEFAULT` for workspace CLI commands. Store production workflow inputs and outputs in configured Unity Catalog Volumes; do not embed local filesystem paths in generated manifests or prompts.

Never copy, move, or delete input files or other Volume data without the user's approval, also into a test folder of your own: say what, how much, and where first. Run Jobs against the data where it is; when inputs sit in several folders, run Propose once per folder instead of combining them.

Never set `DATABRICKS_AUTH_STORAGE=plaintext` when invoking the Databricks CLI. Use the profile's standard OAuth credential storage and refresh it with `databricks auth login --profile DEFAULT` when required.

Before any expensive Databricks maintenance operation, explain the implementation and expected cost, then wait for user confirmation. This includes UC Volume "renames" that require recursive copy, artifact path rewriting, verification, and deletion because the CLI has no atomic move command. Report the estimated file count and data size before proceeding.

## Databricks Job Runs

Do not rerun a Databricks Job merely to verify a deployment or repeatedly poll an active run. When execution is required, trigger the Job once with `--no-wait`, report the Databricks run URL immediately, and let the user monitor or repair the run in the workspace. Inspect completed output only when the user explicitly asks for analysis or troubleshooting.
