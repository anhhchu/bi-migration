# One Metric View at the finest grain

Branch `finest-grain-metric-view`, off `main` (v0.2.0). Delete this file in the merge (see AGENTS.md, "Keep Docs Current").

## Goal

A group becomes one Metric View with one source. Custom SQL that adds up or filters its rows (`custom_sql.row_shape`: `groups_by`, `filters`, `distinct`, `limit`) returns other rows than a datasource that reads the same tables as they are. So today such datasources go in separate groups, and step 2 marks a group that still mixes them (`rowsCheck` in `server/table-choices.ts`). That gives several Metric Views over the same tables. Let a person choose one Metric View instead, built at the finest grain, that answers both.

## Design

- **Step 2 choice** on a group the rows check flags: **Build them as separate Metric Views** (today's way: move the datasources apart) or **Build one Metric View at the finest grain**.
- **Build:** Genie Code builds the source at row level, from the tables the SQL reads, and moves the SQL's grouping and filters into the measures (`SUM(...) FILTER (WHERE ...)`). The SQL's grouping columns become dimensions. The build's target profile gets each relation's row shape; today only the grouping request carries it (`custom_sql[].rows`).
- **Number check mode:** query the Metric View grouped and filtered like the SQL, and compare it row by row with the SQL's rows in the extract. The extract is a snapshot and the Metric View reads live data, so a difference may come from data that changed since the extract; the report says so.
- **Rounding:** rounding the SQL does per group can only happen once at query time, so such measures may differ by cents; they are listed as approximations.
- **Not in scope:** `distinct` and `limit` shapes, which no measure filter can express; those datasources stay in separate groups.

## Phases

- [ ] 1. Step 2 choice for a flagged group, saved with the group's decisions; approval builds it.
- [ ] 2. Row shape in the build's target profile; build prompt for a finest-grain source, filtered measures, and grouping columns as dimensions.
- [ ] 3. Number check mode that groups and filters like the SQL, with the snapshot note.
- [ ] 4. Approximations for per-group rounding; Home page and release notes.
- [ ] 5. Live check on a workbook with aggregating custom SQL (a public or made-up sample).

## Decisions

- Rounding per group can only happen at query time: such measures are approximations, not failures.

## Open

- SQL with `HAVING` (a filter on an aggregate, not on rows): `row_shape` doesn't read it yet; decide whether such datasources stay separate.
- Whether the choice defaults to separate Metric Views (today's behavior) when nobody answers.

## Test plan

- Unit tests beside `custom_sql.py` (row shapes to measure filters), the number check mode, and `server/table-choices.test.ts` (the step 2 choice).
- One live Propose and build on a sample with aggregating custom SQL, started once with `--no-wait`.
