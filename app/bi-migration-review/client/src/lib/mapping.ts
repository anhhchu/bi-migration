/**
 * The mapping form's logic: which Databricks column each BI column reads, and the edit to save.
 *
 * People pick the Databricks table and its columns from lists; nobody types a column name. The form starts from
 * what Genie Code chose when it built the Metric View (the workflow reads it back from the Metric View: the
 * review's column_reads), then the same name (Business Unit, business_unit). Saving records every pairing shown
 * that is not the same name as a column mapping, which the next build follows, so a rebuild reads the same columns.
 */

/** Comparable form of a column name, as the workflow compares them (parity.column_key). */
export const columnKey = (name: string | null | undefined) =>
  (name ?? '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '');

const sameText = (left: string | null | undefined, right: string | null | undefined) =>
  (left ?? '').toLowerCase() === (right ?? '').toLowerCase();

export type DatabricksColumn = { name: string; type: string };
export type SourceColumn = { name: string; datatype: string };
export type UnitConversion = { source_field?: string; target_expression?: string };

/** What the Metric View reads for one BI column (the group review's column_reads). */
export type ColumnRead = {
  datasource?: string | null;
  table: string;
  column: string;
  field?: string;
  reads: Array<{ table: string; column: string }>;
  expression?: string | null;
};

/** An action item about the column a BI column reads (State read from state_code): where to change it. */
export type MappingFix = {
  datasource?: string | null;
  table: string;
  column: string;
  target_table: string;
  target_column: string;
};

type MappingEntry = {
  source: { datasource?: string; table?: string };
  target: { table?: string };
  columns?: Record<string, string>;
};

/** The entry of the mapping a fix is about: its BI table read from its Databricks table, else any entry for it. */
export function entryForFix(entries: MappingEntry[], fix: MappingFix): number {
  const forTable = (entry: MappingEntry) =>
    sameText(entry.source.table, fix.table) &&
    (!fix.datasource || !entry.source.datasource || sameText(entry.source.datasource, fix.datasource));
  const exact = entries.findIndex((entry) => forTable(entry) && sameText(entry.target.table, fix.target_table));
  return exact >= 0 ? exact : entries.findIndex(forTable);
}

/** The column a person chose for the fix's BI column in the mapping, when it is not the one the Metric View reads
 * yet: the change waits for a rebuild. */
export function mappingChangeFor(mapping: { table_mappings?: MappingEntry[] } | null, fix: MappingFix): string | null {
  const entries = mapping?.table_mappings ?? [];
  const entry = entries[entryForFix(entries, fix)];
  const chosen = Object.entries(entry?.columns ?? {}).find(([field]) => columnKey(field) === columnKey(fix.column));
  return chosen && columnKey(chosen[1]) !== columnKey(fix.target_column) ? chosen[1] : null;
}

/** Genie Code's choice for a BI column, against the table in the form. */
export type Proposal = { column?: string; readFrom?: string; expression?: string };

export type ColumnRow = {
  field: string;
  datatype: string;
  /** The Databricks column with the same name, if the table has one. */
  sameName: string | null;
  /** The column the BI column reads: the person's choice, Genie Code's, or the same-name column; '' when none. */
  column: string;
  /** Computed: converted in the mapping file, or computed by Genie Code. The form does not change these. */
  expression?: string;
  /** Another Databricks table of the same BI table that the column is read from. */
  readFrom?: string;
  status: 'same-name' | 'mapped' | 'proposed' | 'converted' | 'computed' | 'elsewhere' | 'unmatched';
};

/**
 * Genie Code's choice for each column of a BI table (by column key), against the Databricks table in the form. A
 * column read from the entry's table before a person changed it keeps its column name (city_name) when the new
 * table has it.
 */
export function proposalsFor(
  columnReads: ColumnRead[],
  source: { datasource: string; table: string },
  targetTable: string,
  originalTarget?: string
): Record<string, Proposal> {
  const proposals: Record<string, Proposal> = {};
  const shortName = (table: string) => table.split('.').pop() ?? table;
  for (const read of columnReads) {
    if (!sameText(read.table, source.table)) continue;
    if (source.datasource && read.datasource && !sameText(read.datasource, source.datasource)) continue;
    const key = columnKey(read.column);
    if (key in proposals || !read.reads.length) continue;
    const here = read.reads.filter(
      (item) => sameText(item.table, targetTable) || (originalTarget && sameText(item.table, originalTarget))
    );
    if (!here.length) proposals[key] = { readFrom: shortName(read.reads[0].table) };
    else if (read.expression) proposals[key] = { expression: read.expression };
    else if (here.length === 1) proposals[key] = { column: here[0].column };
  }
  return proposals;
}

/**
 * One row per BI column of the table, and per column mapping already saved for a field the table does not list.
 * `choices` holds BI column -> Databricks column (the saved mapping, then the person's picks); a choice for a
 * column the table does not have is ignored, so changing the table never keeps a column it lacks. Then, in order:
 * Genie Code's choice (`proposals`), the same name, and `elsewhere` (comparable BI column name -> table): columns
 * another entry of the same BI table reads, for a BI table split over several Databricks tables (Orders as order
 * lines, customers, products).
 */
export function columnRows(
  sourceColumns: SourceColumn[],
  choices: Record<string, string>,
  tableColumns: DatabricksColumn[],
  options: {
    unitConversions?: UnitConversion[];
    proposals?: Record<string, Proposal>;
    elsewhere?: Record<string, string>;
  } = {}
): ColumnRow[] {
  const { unitConversions = [], proposals = {}, elsewhere = {} } = options;
  const byKey = new Map(tableColumns.map((column) => [columnKey(column.name), column.name]));
  const converted = new Map(
    unitConversions.flatMap((conversion) =>
      conversion.source_field ? [[columnKey(conversion.source_field), conversion.target_expression ?? '']] : []
    )
  );
  const listed = new Set(sourceColumns.map((column) => columnKey(column.name)));
  const fields = [
    ...sourceColumns,
    ...Object.keys(choices)
      .filter((field) => !listed.has(columnKey(field)))
      .map((field) => ({ name: field, datatype: '' })),
  ];
  return fields.map(({ name, datatype }): ColumnRow => {
    const key = columnKey(name);
    const sameName = byKey.get(key) ?? null;
    const row = { field: name, datatype, sameName };
    if (converted.has(key)) return { ...row, column: '', expression: converted.get(key), status: 'converted' };
    const chosen = choices[name] ? byKey.get(columnKey(choices[name])) : undefined;
    if (chosen) return { ...row, column: chosen, status: chosen === sameName ? 'same-name' : 'mapped' };
    const proposal = proposals[key];
    const proposed = proposal?.column ? byKey.get(columnKey(proposal.column)) : undefined;
    if (proposed) return { ...row, column: proposed, status: proposed === sameName ? 'same-name' : 'proposed' };
    if (proposal?.expression) return { ...row, column: '', expression: proposal.expression, status: 'computed' };
    if (proposal?.readFrom) return { ...row, column: '', readFrom: proposal.readFrom, status: 'elsewhere' };
    if (sameName) return { ...row, column: sameName, status: 'same-name' };
    if (elsewhere[key]) return { ...row, column: '', readFrom: elsewhere[key], status: 'elsewhere' };
    return { ...row, column: '', status: 'unmatched' };
  });
}

/** The BI columns an entry reads (paired by name, mapped, or converted), as comparable names. */
export function readColumns(
  sourceColumns: SourceColumn[],
  entry: { columns?: Record<string, string>; unit_conversions?: UnitConversion[] },
  tableColumns: DatabricksColumn[] | null
): string[] {
  // A table the form could not list (another schema): its saved mappings and conversions still count.
  if (!tableColumns) {
    return [
      ...Object.keys(entry.columns ?? {}),
      ...(entry.unit_conversions ?? []).flatMap((conversion) => conversion.source_field ?? []),
    ].map(columnKey);
  }
  return columnRows(sourceColumns, entry.columns ?? {}, tableColumns, { unitConversions: entry.unit_conversions })
    .filter((row) => row.status !== 'unmatched')
    .map((row) => columnKey(row.field));
}

/** The column mappings to save: every BI column that reads a differently named column, the person's choices and
 * Genie Code's they kept. A same-name column needs none: the workflow pairs those by itself. */
export function columnMappings(rows: ColumnRow[]): Record<string, string> {
  return Object.fromEntries(
    rows.filter((row) => row.status === 'mapped' || row.status === 'proposed').map((row) => [row.field, row.column])
  );
}

/** Business keys that are columns of the table (in the table's spelling), and those it does not have. */
export function matchKeys(keys: string[], tableColumns: DatabricksColumn[]): { kept: string[]; missing: string[] } {
  const byKey = new Map(tableColumns.map((column) => [columnKey(column.name), column.name]));
  const kept: string[] = [];
  const missing: string[] = [];
  for (const key of keys) {
    const column = byKey.get(columnKey(key));
    if (column) {
      if (!kept.includes(column)) kept.push(column);
    } else missing.push(key);
  }
  return { kept, missing };
}

/** The catalog, schema, and table of a catalog.schema.table name ('' parts when it is not one). */
export function splitTableName(fullName: string | undefined): { catalog: string; schema: string; table: string } {
  const parts = (fullName ?? '').split('.');
  return parts.length === 3
    ? { catalog: parts[0], schema: parts[1], table: parts[2] }
    : { catalog: '', schema: '', table: '' };
}

type MappingSnapshot = {
  source?: { table?: string };
  target?: { table?: string; grain?: string; business_keys?: string[] };
  columns?: Record<string, string>;
};

/** What a recorded mapping change changed, one short line each; empty when it changed nothing. */
export function mappingDiff(before: MappingSnapshot | null, after: MappingSnapshot): string[] {
  const short = (table?: string) => (table ?? '').split('.').pop() || '(none)';
  const lines: string[] = [];
  if (!before) return [`Added: ${after.source?.table ?? 'BI table'} reads ${short(after.target?.table)}`];
  if (!sameText(before.target?.table, after.target?.table)) {
    lines.push(`Table: ${short(before.target?.table)} → ${short(after.target?.table)}`);
  }
  const fields = [...new Set([...Object.keys(before.columns ?? {}), ...Object.keys(after.columns ?? {})])];
  for (const field of fields) {
    const was = before.columns?.[field];
    const now = after.columns?.[field];
    if (was && now && !sameText(was, now)) lines.push(`${field} reads ${now} (was ${was})`);
    else if (!was && now) lines.push(`${field} reads ${now}`);
    else if (was && !now) lines.push(`${field}: column mapping removed (was ${was})`);
  }
  if ((before.target?.grain ?? '') !== (after.target?.grain ?? '')) {
    lines.push(`Grain: ${after.target?.grain || '(none)'}`);
  }
  const keys = (snapshot: MappingSnapshot) => (snapshot.target?.business_keys ?? []).join(', ');
  if (keys(before) !== keys(after)) lines.push(`Keys: ${keys(after) || '(none)'}`);
  return lines;
}

/** What the mapping changes saved for a review item say, since its report was built (older changes are in it). */
export function changesForItem(
  changes: Array<{ item_id?: string; changed_at: string; before: MappingSnapshot | null; after: MappingSnapshot }>,
  itemId: string | undefined,
  reportBuiltAt: string | undefined
): string[] {
  if (!itemId) return [];
  return changes
    .filter((change) => change.item_id === itemId && (!reportBuiltAt || change.changed_at > reportBuiltAt))
    .flatMap((change) => mappingDiff(change.before, change.after));
}

/** A table mapping file or row the Propose run left out (the workflow's table-mapping check). */
export type SkippedMappingRow = { file?: string; where?: string; reason?: string };

/** One left-out file or row as a sentence: "superstore.yaml, line 9: main.sales.peple was not found …". */
export function skippedMappingText(row: SkippedMappingRow): string {
  const place = [row.file, row.where].filter(Boolean).join(', ');
  const reason = row.reason ?? 'could not be read.';
  return place ? `${place}: ${reason}` : reason;
}
