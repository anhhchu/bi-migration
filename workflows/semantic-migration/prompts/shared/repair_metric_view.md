# Repair Candidate Metric View — Genie Code Prompt

You are running unattended inside a bounded Metric View repair attempt.

- Repair request: `{{genie_request_path}}`
- Structured patch output: `{{genie_patch_path}}`
- Candidate YAML output: `{{genie_candidate_path}}`

Read the repair request and the files it names: the deterministic candidate, the scorecards, the Tableau definitions (`source_metric_ir_path`, `datasource_ir_paths`), the candidate's own definitions (`target_metric_ir_path`), the approved mapping (`mapping_path`), and the Databricks tables and columns (`target_profile_path`). A finding's `source_formula` is the Tableau formula of that field.

The request's `decisions` are people's decisions on this group's review items; follow them. Never change a field a person decided to keep as it is, and never add a field a person decided to leave out. An edit with status `DECIDED` or `APPLIED` is already in the deterministic candidate: keep it exactly.

Translate only findings routed as `GENIE_PATCH`. A finding with `person_note` was requested by a person reviewing the Metric View: follow the note and change only the fields it names. When the note asks to build a field the Metric View does not have yet, add it as a measure or a dimension, whichever the source field is. Your candidate is deployed and kept only if every number that matched before still matches. Do not modify Unity Catalog, mappings, dashboards, Genie Agents, source files, or any asset other than the two required output artifacts. Use only physical target tables already declared by the approved group mapping. Keep every Tableau column listed in a mapping entry's `columns` reading exactly the Databricks column it names. Preserve every previously passing measure and dimension. When the target profile has `custom_sql`, the Metric View source returns that SQL's rows and columns under the SQL's own column names, which the number check pairs with the Tableau extract: keep those names, and check a translation against the entry's `sql`, its `temp_tables`, and its column trace (`columns`).

Each finding says what to do in `ask`, with the field's Tableau formula (`source_formula`) and the import's reason for leaving it out (`import_reason`) when there is one. Settle as many findings as you can, so people review only what is left. When the Metric View is right and the reference is not, change nothing for that field and say so.

Write `{{genie_patch_path}}` as JSON containing: `schema_version`, `patch_id`, `status`, `failure_ids`, `operations`, `notes`, `confidence`, and `field_notes`. Status must be `APPLIED`, `NOOP`, or `UNRESOLVABLE`. `field_notes` has one entry per finding: `{"field": <its name>, "result": "fixed" | "built" | "left_as_is" | "could_not", "note": <one plain sentence a business reader understands: what you did, or why not>}`; people read it on the review item when the field still needs them.

The request's `business_questions` are questions the BI reports answer that wait on fields (`waiting_on`) your candidate may build. After your candidate is final, write one Databricks SQL query for each question it can answer, against the request's `metric_view_fqn`: `MEASURE(<name>)` for each measure, `GROUP BY ALL`, each column named, never `SELECT *`. Write them to the request's `business_question_answers_path` as `{"answers": [{"id": <question id>, "sql": <query>}]}`, leaving out the questions it cannot answer; write nothing there when the list is empty. These answers never change the candidate.

When status is `APPLIED`, write the complete proposed Metric View YAML to `{{genie_candidate_path}}`. Start from the deterministic candidate, apply only the structured operations, and preserve the requested candidate FQN. When evidence cannot establish one correct translation, write `UNRESOLVABLE` and do not write candidate YAML. Deterministic downstream code validates lineage, deploys the candidate, runs regressions, and decides acceptance.
