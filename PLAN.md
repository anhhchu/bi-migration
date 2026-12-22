# Custom SQL in Tableau datasources

Branch `custom-sql`. Delete this file in the merge (see AGENTS.md, "Keep Docs Current").

## Goal

Many Tableau datasources read custom SQL, often through temp tables that the connection's Initial SQL builds (SQL Server, Azure Synapse). Before this work, every such relation was named "Custom SQL Query", so grouping saw them all alike and table matching found nothing. Migrate them like plain tables: group them by the tables they read, find those tables in Databricks, and give Genie Code what it needs to write the Metric View.

## Design

- **Read** each custom SQL with `sqlglot` in its connection's dialect. Follow Initial SQL temp tables back to the tables they read, and trace each output column to its source columns. Saved as `custom_sql_read` in the Datasource IR.
- **Group** by the tables read; certain Databricks tables stand in for source names.
- **Match** case A (Databricks SQL) by the names in the SQL, without asking. Case B (another database) is matched by the columns it reads, with table list lines pairing its tables.
- **One Metric View per group:** SQL that adds up or filters its rows (`custom_sql.row_shape`) is grouped apart from datasources reading the same tables as they are. If such datasources still share a group, step 2 marks it orange.
- **Genie Code** gets each relation's SQL, dialect, temp tables, the chosen Databricks table for each table it reads, and the column trace.
- **Can't be read:** stored procedures, dynamic SQL, and table names set by parameters.

## Phases

- [x] 1. Read SQL, Initial SQL, temp tables (`3c325e5`)
- [x] 2. Tables read as grouping evidence (`3c325e5`)
- [x] 3. First Propose run on real files (2026-12-10)
- [x] 4. Matching for case A and case B, renamed columns (`8df3100`)
- [x] 5. Genie Code hand-off, step 2 SQL view and other-workspace note (`08acffd`)
- [x] 6. Live check of a migration (2026-12-18)
- [x] 8. One Metric View per group, rule scoped to shared tables (`7e0933c`, `e769007`)
- [x] Captions kept as Metric View names; each Tableau field read once (`41c4921`)
- [x] Propose goes on without tables; PyPI mirror at install (`811840b`, `1a0687e`)
- [ ] 7. Grouping score fixes, only after they're measured (see Open)
- [ ] 9. One Metric View at the finest grain (see Open)
- [ ] Case B live test on real files against empty stand-in tables

## Decisions

Moved to `workflows/semantic-migration/DECISIONS.md` (custom SQL lines). Not yet there:
- Rounding the SQL does per group can only happen once at query time, so phase 9 measures may differ by cents; they are listed as approximations.

## Open

- **Phase 7 score fixes.** A: drop the connection-types list, so the source system becomes part of each table's identity. B: leave out lists empty in both datasources. C: set the 0.10 cutoff again. On the public samples, A takes every pair from different subjects below the cutoff (27 to 8 pairs; 19 to 0 across subjects) and B changes nothing. Ship only after labelled real files and Genie Code's groups agree (`scripts/check_grouping_scores.py`).
- **Phase 9.** Genie Code builds the source at the finest grain and moves the SQL's grouping and filters into measures (`SUM(...) FILTER (WHERE ...)`). The number check queries the Metric View grouped like the SQL and compares row by row with the extract.
- **Live connections with no extract:** how the number check should say "Not checked" (a reason for each case, recommended).
- **Relationship-model fields** whose relation is `CustomSQL_<id>` aren't yet recognized as custom SQL output.
- **Step 2** could show captions as labels.
- Connection class names for Fabric and other connectors not seen yet.

## Test plan

- Unit tests beside each module (`test_custom_sql.py`, `test_table_matching.py`, `test_semantic_groups.py`, `server/table-choices.test.ts`).
- `scripts/check_custom_sql.py` on real files, locally; their counts are never committed.
- Live runs (one Propose, one build) from a separate deployment of the Jobs, started once with `--no-wait`.
