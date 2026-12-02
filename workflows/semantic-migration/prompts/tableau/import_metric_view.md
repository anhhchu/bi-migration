# Import Tableau Datasource Metric View — Genie Code Prompt

You are running unattended in a Lakeflow Job. Use `/importBI` in semantic-only mode.

- Group manifest: `{{group_manifest_path}}`
- Approved mapping: `{{mapping_path}}`
- Deterministic target profile: `{{target_profile_path}}`
- Metric View to create or replace: `{{metric_view_fqn}}`
- Required result artifact: `{{importbi_result_path}}`
- SQL warehouse: `{{warehouse_id}}`

Read the group manifest, mapping, target profile, Datasource IR, and Metric IR paths declared in the manifest. Create or replace exactly the requested Unity Catalog Metric View. Do not create or modify dashboards or Genie Agents. Use only physical target tables declared in the approved mapping; never substitute compatibility views or unrelated tables.

A mapping entry's `columns` map columns of its Tableau table to columns of its Databricks table, and a person approved them: read each listed Tableau column from exactly that Databricks column, never another. A mapping entry's `unit_conversions` give the expression that computes a field from its table. Pair the remaining columns yourself.

Preserve supported datasource calculations, relationships, filters, aggregations, LOD semantics, parameters, units, formats, comments, display names, and synonyms. Never approximate business logic: if a translation could change any number or which rows are counted, leave the item out and list it in `items_not_translated` with the reason. A translation may differ from the source only in form (for example a boolean shown as Yes/No, a display format, or a rounding display); list each such difference in `approximations`.

Write JSON to `{{importbi_result_path}}` matching `schemas/v1/importbi-result.schema.json`:

- `metric_view_fqn` — the Metric View created or replaced, or `null` if none was saved.
- `status` — `SUCCESS`, `PARTIAL`, or `FAILED`.
- `dimensions_created`, `measures_created` — lists of field names, not counts.
- `items_not_translated` — list of objects with `name` and `reason` for every Tableau field left out.
- `source_tables_used` — list of physical tables the Metric View reads.
- `notes` — list of strings.
- Optional: `parameters_created` (list of names) and `approximations` (objects with `name`, `kind`, `detail`, `difference`, and `when_different`) for translated items that differ from the source only in form, never in results. Set `kind` to `name` when only the name differs (a parameter name must be an identifier, a caption collides with a column); to `display` when only how the value is shown differs (number or date format, arrows or other symbols, colors) and the values are identical; to `value` when the values themselves look different (for example text built with STR(), or Yes/No instead of true/false). `detail` is the technical note. `difference` says what differs in one plain sentence a business reader understands, without code (for example "Returned shows Yes instead of true."). `when_different` says when results differ from the source, in plain words (for example "a dashboard filter removes every row of a year"), or "never: only how it is shown".
- Optional: `renamed` (objects with `source_name`, `datasource`, and `metric_view_name`) for every measure or dimension whose Metric View name differs from its Tableau caption, for example when two datasources define the same name differently and one gets a suffix.

If no Metric View is saved, write `FAILED` and fail the task.
