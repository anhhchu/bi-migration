# Release notes

The newest release comes first. Each release has a version number (`major.minor.patch`) and the date it was released.

## Unreleased

- The Home page shows the current Step 3 review: release gate, number check summary, and the Measures tab.
- Datasources built on custom SQL are grouped by the tables their SQL reads, also when the SQL reads temp tables that the connection's Initial SQL builds (common on SQL Server and Azure Synapse). Before, every custom SQL named "Custom SQL Query" looked alike to grouping.
- Databricks tables named in your mapping or table list, or found with no question, now count as grouping evidence, so datasources on different source systems that read one Databricks table look alike.
- Azure Synapse and Azure SQL Database connections are named as such in reports.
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
