# Release notes

The newest release comes first. Each release has a version number (`major.minor.patch`) and the date it was released.

## 0.2.0 (2026-12-23)

Datasources built on custom SQL now migrate like plain tables, and dashboard migration is removed until it is redesigned.

**Custom SQL**

- Datasources built on custom SQL are grouped and matched by the tables their SQL reads, also through the temp tables a connection's Initial SQL builds (common on SQL Server and Azure Synapse). Before, every "Custom SQL Query" looked alike.
- Genie Code gets the SQL, its Initial SQL, and the Databricks tables chosen for it, and builds the Metric View from them, translated to Databricks SQL when needed.
- Custom SQL that adds up or filters its rows goes in a group of its own, because one Metric View can't also serve datasources that read the same tables as they are. Step 2 marks a group that still mixes them.
- Step 2 shows the SQL as it reads in Tableau, which table of the SQL each Databricks table stands for, and a note when the tables are in another workspace.

**Table list**

- The table list can pair a renamed column with its Databricks column: `Sales: main.sales.orders.net_amount_usd`. A pair for one datasource also holds for every datasource that reads the same table.
- The guide and the Upload page show a table list in three labelled parts. `#` lines are headings or comments, YAML and JSON sections are read entry by entry, and a `.txt` list opens on the Upload page.
- Propose goes on when none of the datasources' tables are found; step 2 then asks for them.

**Step 2**

- Every group shows how sure Genie Code was and why; a group it was less sure of is marked orange to check.
- Columns show their Tableau name beside the column name, and columns no table has by name come with an example line to pair them.
- After approval, the counts at the top show the whole run: Metric Views built, the datasources in them, and those left out.

**Step 3 and repair**

- A field renamed in Tableau keeps that name in the Metric View.
- When a Metric View reads a table nobody approved, step 3 asks whether it should, instead of Repair and recheck stopping with an error.
- For a datasource on a live connection, step 3 says its numbers can't be compared with Tableau and that sign-off accepts them unchecked.
- The Previous runs tab is gone: step 3 lists every run.

**Install**

- A workspace without access to public PyPI can give its own package mirror at install: `scripts/install.py --package-index <mirror URL>`.

**Removed**

- Dashboard migration, hidden since 0.1.0, is removed and will come back redesigned. Deploying this version deletes your dashboard migration Jobs from earlier versions.

**Fixes**

- Each Tableau field is read once, so a renamed measure is no longer shown as built differently.
- A field from custom SQL in Tableau's relationship model is matched with its SQL.
- Azure Synapse and Azure SQL Database connections are named as such in reports.
- The Home page shows the current step 3 review.
- Repair and recheck keeps a fix that only renames a measure.
- A struct field in a Metric View's SQL is no longer taken for a table.
- A detailed mapping row naming a schema or database pairs only with a table there.
- A datasource with no name of its own is named after its file, not its database server.
- The App installs its packages from the public npm registry, so its start no longer fails on a refused package.

## 0.1.0 (2026-12-09)

The first numbered release of BI Migration Workbench.

**What you can do**

- Upload Tableau datasources or workbooks (`.tds`, `.tdsx`, `.twb`, `.twbx`) with a table list naming the Databricks schemas or tables to use, in any wording.
- **Propose:** datasources are grouped by business subject, and the Databricks tables of each datasource are found from the table list.
- **Step 2:** check the groups and tables before approving. Move a datasource, start or rename a group, change a table, or leave a group out and build it later.
- **Approve:** Genie Code builds one Metric View for each group. Each one is checked against the release gate and repaired automatically where possible.
- **Number check:** the Metric View's numbers are compared with Tableau's on the data saved in the Tableau extract.
- **Step 3:** review each Metric View's measures, with their Tableau formulas, its tables, and its business questions. Answer the few questions left, then repair and recheck.
- Write business questions from the reports, check them against the Metric View, and create a development Genie Agent from them.
- Use the App in a light or dark theme.

**New in this release**

- The Home page explains how datasources are grouped: the similarity score and its weights, the checks, and the limits.
- Release notes, opened from the header.
