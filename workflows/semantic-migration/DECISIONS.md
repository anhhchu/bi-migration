# Decisions

Decisions still in force, with the reason where one was given. Change a line when its decision changes; git keeps the old ones.

## Inputs

- **A table list file is required, in any wording** (txt, csv, yaml, json), with a short example on the Upload page and no text box in the App.
- **A table list pair is about the source table's column**, so it holds for every datasource that reads that table (same server and database); a name in front of the column only says which table is meant.
- **Code reads the table list, not Genie Code**, so the result is repeatable: names are checked in Unity Catalog and in the uploaded files. The raw text still goes to Genie Code as notes.
- **Each folder of inputs gets its own Propose run.** Volume files are never copied or combined to make one run.

## Grouping (Propose, step 2)

- **Grouping uses the Tableau definitions**, plus the Databricks tables where they are certain (named in the table list or mapping, or found with no question). A shared schema alone is not evidence.
- **Custom SQL is grouped by the tables its SQL reads**, also through Initial SQL temp tables, never by the relation's name: "Custom SQL Query" is shared by unrelated queries.
- **A group becomes one Metric View with one source**, so custom SQL that adds up or filters its rows goes in a group apart from datasources that read the same tables as they are.
- **Genie Code's confidence never stops a group.** Below 0.65, step 2 marks it for a person to check.

## Tables (step 2)

- **Step 2 settles tables only.** Columns, joins, and grain are left to Genie Code in the build; column fixes happen in step 3.
- **Grain, business keys, and versioning are information, never a question.**
- **Tables that custom SQL on Databricks names are used without asking**, also in another workspace (with a warning): the SQL names them exactly.

## Building the Metric View

- **Genie Code writes the Metric View**, including translating Tableau formulas and custom SQL, and keeps the SQL's column names.
- **A field renamed in Tableau keeps that name in the Metric View.**

## Review and repair (step 3)

- **Numbers outrank structural checks**: a measure that matches the extract passes.
- **Repair applies Genie Code's fix, and the regression check decides whether it stays.** There is no "Use this" step: it asked a person to judge without information to judge by.
- **Every answer option changes something, and nobody types numbers in.**
- **Items come from one general catalog**, the same for every report, never built from the groups at hand.

## Business questions and Genie Agent

- **A business question counts as answered when its SQL runs and returns rows**; its numbers are not compared with Tableau, because the Databricks tables don't hold the same data as the extract.
- **The development Genie Agent can be created at any time, with no sign-off gate.** It is for development; moving a Metric View and its Agent to production is a separate step.

## Operations

- **Serverless Jobs stay on environment version 4**: version 5 turns off Py4J and narrows `dbutils`, which the notebooks use.
- **A workspace without public PyPI gives its own mirror at install** (`--package-index`), saved with its install settings, never in the repository.
