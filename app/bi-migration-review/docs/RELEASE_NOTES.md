# Release notes

The newest release comes first. Each release has a version number (`major.minor.patch`) and the date it was released.

## Unreleased

- The Previous runs tab and its Home page card are gone: step 3, Review Metric Views, lists every run. Older links to the previous runs page open step 3.
- A renamed column your table list pairs for one datasource is paired for every datasource that reads the same table. Before, a datasource-scoped line (`Billing Export / Usage Day: …`) left the same column unpaired in another datasource on that table.
- Step 2 shows the name people gave each column in Tableau beside its column name, for Propose runs from this version on.
- In Tableau's relationship model, a field from custom SQL is now matched with that SQL, also when Tableau files the field under the SQL's internal ID. Before, its column looked like it came from another table, so a renamed column there wasn't paired.
- For a datasource on a live connection, step 3 says its numbers can't be compared with Tableau and that sign-off accepts them unchecked. Before, it asked for a `.tdsx` or `.twbx` extract that doesn't exist.
- Dashboard migration is removed and will come back redesigned. Deploying this version deletes your dashboard migration Jobs from earlier versions; `scripts/deploy.py --dry-run` lists the ones it deletes through the Jobs API.
- After an approval, the top of step 2 shows the whole run: how many Metric Views were built, how many datasources are in them, and how many you left out. The counts of datasources ready, tables to confirm, and datasources without a table show only while a group is still to build. Before, a run with every group built or left out showed 0 in every count.
- The Home page shows the current Step 3 review: release gate, number check summary, and the Measures tab.
- The table list guide and the example on the Upload page show a table list in three labelled parts: where to search, the tables a datasource reads, and renamed columns. A line starting with `#` is a heading or a comment and is not read for names. In YAML or JSON, each entry of a section (`renamed_columns:` with `Sales: …` and `Profit: …` under it) is read on its own; before, a section was read as one line, so its renamed columns paired nothing and its datasources shared all its tables.
- Propose goes on when none of the datasources' tables are found: it groups them from their Tableau files, and step 2 asks for each one's tables. Before, the run stopped. A table list that names nothing in Unity Catalog still stops the run within a minute.
- A workspace whose serverless Jobs cannot reach public PyPI can give its own mirror at install: `scripts/install.py --package-index <mirror URL>`. Every Job then installs its Python packages from it; the URL is saved with the workspace's install settings, never in the repository, and never printed.
- A field renamed in Tableau keeps that name in the Metric View, as the name of its dimension or measure, while its source column still finds the Databricks table. Before, the Metric View used the column's name.
- Each Tableau field is read once. Before, a field also described in the Tableau extract was read twice, so a measure the import renamed (`usage_usd` as `Usage USD`) was not paired with Tableau and showed as built differently.
- Repair and recheck keeps a fix that renames a measure without changing its formula. Before, the measure counted as missing under its old name and the fix was undone.
- Datasources built on custom SQL that adds up or filters its rows are grouped apart from datasources that read the same tables as they are, because one Metric View can't serve both. When a group still mixes them, step 2 marks it orange to check and says which datasources to move, whatever Genie Code's confidence; the mark clears once they are in separate groups.
- When a Metric View reads a table nobody approved in step 2, step 3 asks "Should this Metric View read …?" with the columns it reads from it. **Yes, use this table** adds it to the group's tables, and Repair and recheck checks again; **No, change the tables…** opens Table mapping. Before, Repair and recheck stopped with an error instead.
- A Metric View that reads a struct field in its SQL (`p.pricing.default`) is no longer taken to read a table of that name, which stopped Repair and recheck and listed the field as a table nobody approved.
- In step 2, column names stand out from the text around them, and the columns no Databricks table has by name come with an example of the table list line that pairs one yourself. The reason Genie Code gives for a group lines up with the rows under it.
- A table list uploaded as a `.txt` file opens on the Upload page. Before, opening it said "Only uploaded mapping evidence can be previewed."
- Datasources built on custom SQL are grouped by the tables their SQL reads, also when the SQL reads temp tables that the connection's Initial SQL builds (common on SQL Server and Azure Synapse). Before, every custom SQL named "Custom SQL Query" looked alike to grouping.
- Databricks tables named in your mapping or table list, or found with no question, now count as grouping evidence, so datasources on different source systems that read one Databricks table look alike.
- Azure Synapse and Azure SQL Database connections are named as such in reports.
- The table list can pair a renamed column with its Databricks column, on any line: `Sales: main.sales.orders.net_amount_usd`. The line names the source column: the remote field name, the original column name coming from the underlying database or data source (for custom SQL, the column of the table the SQL reads, not the name after `AS`). The column's table is searched, the column counts as found there, and Genie Code and the number check read exactly that column. Step 2 shows each pair next to its table.
- Step 2 no longer shows a note about runs proposed before it listed the columns not found by name.
- Datasources built on custom SQL find their Databricks tables by the tables and columns their SQL reads, not the SQL's output names. Tables named in Databricks SQL are used as named; tables named in SQL for another database can be paired on a table list line by their full name, `schema.table`, or bare name.
- A detailed mapping row that names a schema or database (`SALES.PUBLIC.ORDERS`) pairs only with a table of that schema and database.
- The App installs every package from the public npm registry. Before, two came from a Databricks-internal mirror, which can refuse them, and the App then failed to start.
- A datasource file with no name of its own in Tableau is named after the file you uploaded, not after its database server.
- For a datasource built on custom SQL, step 2 shows which table of the SQL each Databricks table stands for, and a Show the custom SQL toggle shows the SQL as it reads in Tableau, with the Initial SQL when the SQL reads temp tables it builds. When Databricks SQL read its tables in another workspace, step 2 says so.
- A datasource built on custom SQL with an extract is no longer matched on the SQL's output names, which Tableau's extract repeats; only the columns the SQL reads from its tables count.
- Genie Code builds a Metric View from custom SQL: it gets the SQL, the Initial SQL and its temp tables, and the Databricks tables chosen for each table the SQL reads, and writes the Metric View's source to return the SQL's columns under the SQL's names, translated to Databricks SQL when the SQL was written for another database.
- In step 2, every group shows how sure Genie Code was of it and why it put the datasources together. A group Genie Code was less than 65% sure of is marked orange to check, instead of being split into datasources waiting for a group; move any datasource that belongs elsewhere.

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
