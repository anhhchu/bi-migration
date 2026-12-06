import { z } from 'zod';

/**
 * A semantic group's table mapping (groups/<group>/mapping.yaml) and the App's changes to it.
 *
 * Each entry maps one BI table (its datasource and table name) to one Databricks table, with the grain, business
 * keys, and optional column mappings (BI field: Databricks column). The App changes an entry, or adds one for a BI
 * table the mapping does not have yet, as the signed-in user; every change is recorded with who, when, why, and
 * the entry before and after in groups/<group>/mapping-changes.json. "Rebuild this group" then builds the
 * group's Metric View again from the changed mapping.
 */
export const MAPPING_FILE_NAME = 'mapping.yaml';
export const MAPPING_CHANGES_FILE = 'mapping-changes.json';

export type TableMapping = {
  source: { system?: string; database?: string; schema?: string; datasource?: string; table?: string } & Record<
    string,
    unknown
  >;
  target: { table?: string; grain?: string; business_keys?: string[] } & Record<string, unknown>;
  columns?: Record<string, string>;
} & Record<string, unknown>;
export type GroupMapping = { table_mappings?: TableMapping[] } & Record<string, unknown>;

const identifier = z.string().trim().min(1).max(300);

export const mappingEditSchema = z.object({
  // Which BI table the entry is for. Entries written by hand may not name their datasource.
  datasource: z.string().trim().max(300).default(''),
  table: identifier,
  // Which entry to change, when the mapping has it: its position and its Databricks table when the form opened.
  // The same BI table can have several entries (Orders as order lines and as customers).
  entry_index: z.number().int().min(0).optional(),
  original_target: z.string().trim().max(500).optional(),
  // The Databricks table, as catalog.schema.table.
  target_table: z
    .string()
    .trim()
    .regex(/^[^.\s`]+\.[^.\s`]+\.[^.\s`]+$/, 'Enter the Databricks table as catalog.schema.table.'),
  grain: z.string().trim().max(500).optional(),
  business_keys: z.array(identifier).max(20).optional(),
  // BI field -> Databricks column; replaces the entry's column mappings.
  columns: z.record(identifier, identifier).optional(),
  note: z.string().trim().max(2000).default(''),
  // The review item the change answers, so the item shows it until a rebuild applies it.
  item_id: z.string().trim().max(200).optional(),
});
export type MappingEdit = z.infer<typeof mappingEditSchema>;

export type MappingChange = {
  id: string;
  datasource: string;
  table: string;
  before: TableMapping | null;
  after: TableMapping;
  note: string;
  changed_by: string;
  changed_at: string;
  item_id?: string;
};

const same = (left: string | undefined, right: string | undefined) =>
  (left ?? '').trim().toLowerCase() === (right ?? '').trim().toLowerCase();

/** The mapping changed after the form opened, or the edit does not say which of several entries it is for. */
export class MappingConflictError extends Error {}

const sameTable = (entry: TableMapping, edit: MappingEdit) =>
  same(entry.source?.table, edit.table) &&
  (!edit.datasource || !entry.source?.datasource || same(entry.source.datasource, edit.datasource));

/** Which entry the edit changes: -1 for a BI table the mapping does not have yet. */
function entryIndex(entries: TableMapping[], edit: MappingEdit): number {
  if (edit.entry_index !== undefined) {
    const entry = entries[edit.entry_index];
    if (
      !entry ||
      !sameTable(entry, edit) ||
      (edit.original_target !== undefined && !same(entry.target?.table, edit.original_target))
    ) {
      throw new MappingConflictError(
        'The mapping changed after you opened it. Reload the page and make the change again.'
      );
    }
    return edit.entry_index;
  }
  const matches = entries.flatMap((entry, index) => (sameTable(entry, edit) ? [index] : []));
  if (matches.length > 1) {
    throw new MappingConflictError(
      `The mapping has ${matches.length} entries for ${edit.table}; say which one to change.`
    );
  }
  return matches[0] ?? -1;
}

/** The mapping with the edit applied, and the entry before and after; an edit for a new BI table adds an entry. */
export function applyMappingEdit(
  mapping: GroupMapping,
  edit: MappingEdit
): { mapping: GroupMapping; before: TableMapping | null; after: TableMapping } {
  const entries = [...(mapping.table_mappings ?? [])];
  const index = entryIndex(entries, edit);
  const before = index >= 0 ? structuredClone(entries[index]) : null;
  // A new entry takes the source system details of another table of the same datasource.
  const sibling = edit.datasource
    ? entries.find((entry) => same(entry.source?.datasource, edit.datasource))
    : undefined;
  const base: TableMapping = before ?? {
    source: {
      ...(sibling
        ? { system: sibling.source.system, database: sibling.source.database, schema: sibling.source.schema }
        : {}),
      ...(edit.datasource ? { datasource: edit.datasource } : {}),
      table: edit.table,
    },
    target: { temporal_model: 'none' },
  };
  const after: TableMapping = structuredClone(base);
  after.target = { ...after.target, table: edit.target_table };
  // The build works out a grain and keys the mapping does not state (grain_source: data) and refreshes them on each
  // build. Once a person changes them here, they are the person's and the build keeps them.
  const keysChanged =
    edit.business_keys !== undefined &&
    JSON.stringify(edit.business_keys) !== JSON.stringify(base.target.business_keys);
  if ((edit.grain !== undefined && edit.grain !== base.target.grain) || keysChanged) {
    delete after.target.grain_source;
    delete after.target.grain_note;
  }
  if (edit.grain !== undefined) {
    after.target.grain = edit.grain;
    after.source = { ...after.source, grain: edit.grain };
  }
  if (edit.business_keys !== undefined) {
    after.target.business_keys = edit.business_keys;
  }
  if (edit.columns !== undefined) {
    if (Object.keys(edit.columns).length) after.columns = edit.columns;
    else delete after.columns;
  }
  if (index >= 0) entries[index] = after;
  else entries.push(after);
  return { mapping: { ...mapping, table_mappings: entries }, before, after };
}

/** Columns the edit names that the Databricks table does not have (business keys and mapped columns). */
export function missingColumns(edit: MappingEdit, tableColumns: string[]): string[] {
  const available = new Set(tableColumns.map((name) => name.toLowerCase()));
  const named = [...(edit.business_keys ?? []), ...Object.values(edit.columns ?? {})];
  return [...new Set(named.filter((name) => !available.has(name.toLowerCase())))];
}

export function parseMappingChanges(contents: string | null): { schema_version: string; changes: MappingChange[] } {
  if (!contents) return { schema_version: '1.0', changes: [] };
  const document = JSON.parse(contents) as { schema_version?: string; changes?: MappingChange[] };
  return { schema_version: document.schema_version ?? '1.0', changes: document.changes ?? [] };
}
