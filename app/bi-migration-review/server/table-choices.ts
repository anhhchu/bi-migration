/**
 * Step 2 "Check and approve": each datasource's Databricks tables, what still needs a person, and their answers.
 *
 * The Propose run finds each datasource's tables (the groups index's `table_matches`). A person confirms a close
 * call, changes a datasource's tables, or leaves it out; answers are saved in the run folder as
 * `decisions/grouping-and-tables.json`, and the migration Job applies them before it builds anything
 * (table_decisions.py). Approve is allowed once every datasource of a group has tables or is left out.
 */
import { z } from 'zod';

export const TABLE_DECISIONS_FILE = 'decisions/grouping-and-tables.json';

export type MatchOutcome = 'given' | 'found' | 'needs_choice' | 'not_found';
export type TableEvidence = {
  table: string;
  how?: string;
  columns?: number;
  // The datasource's Tableau columns found by name in this table.
  found_columns?: string[];
  tableau_table?: string;
  table_type?: string | null;
  versioned?: { current_rows?: string } | null;
  key?: string[];
};
export type TableMatch = {
  datasource_id: string;
  datasource_name: string;
  outcome: MatchOutcome;
  column_count?: number;
  covered_count?: number;
  // Every Tableau column of the datasource (runs proposed before it was recorded have none).
  column_names?: string[];
  tables?: TableEvidence[];
  alternatives?: string[];
  candidates?: TableEvidence[];
  detailed_mapping_tables?: string[];
  reason?: string;
};
export type TableDecision = { tables?: string[]; left_out?: boolean; decided_by?: string; decided_at?: string };
export type TableDecisions = { schema_version: string; datasources: Record<string, TableDecision> };
export type GroupMember = { datasource_id: string; datasource_name: string; source_path?: string };
export type ProposedGroup = {
  groupId: string;
  displayName: string;
  datasources: GroupMember[];
  supporting: GroupMember[];
};

/** ready: has tables; confirm: a close call to confirm; missing: no tables; left_out: not migrated. */
export type ChoiceState = 'ready' | 'confirm' | 'missing' | 'left_out';
export type DatasourceChoice = {
  datasourceId: string;
  name: string;
  file: string;
  outcome: MatchOutcome;
  reason: string;
  columnCount: number;
  coveredCount: number;
  columnNames: string[];
  // The tables the Propose run found, and other listed tables with the datasource's columns, most first.
  proposed: TableEvidence[];
  candidates: TableEvidence[];
  // Its tables come from a detailed table mapping (named Tableau tables), not from table matching.
  fromMapping: boolean;
  decision: TableDecision | null;
  // The tables the migration builds from: the person's answer, or what the Propose run found.
  tables: string[];
  state: ChoiceState;
};
export type GroupChoices = {
  groupId: string;
  displayName: string;
  datasources: DatasourceChoice[];
  helperCount: number;
  open: number;
  tableCount: number;
  // How many of its datasources are left out; all of them: the group is not built.
  leftOut: number;
  // Approved and built already: its answers cannot change (step 3 changes a built group).
  built: boolean;
};
export type TableChoicesView = {
  groups: GroupChoices[];
  notMigrated: DatasourceChoice[];
  summary: { ready: number; confirm: number; missing: number; leftOut: number };
  open: number;
  settled: boolean;
  // Groups the next approval builds: not built yet, with a datasource that has tables.
  buildable: number;
  searchedSchemas: string[];
};

const fullTableName = z
  .string()
  .trim()
  .regex(/^[^.\s]+\.[^.\s]+\.[^.\s]+$/, 'Enter a full table name, catalog.schema.table.');

/** One answer: a datasource's tables, leaving it (or a whole group) out, or undoing that. */
export const tableChoiceSchema = z
  .object({
    datasourceId: z.string().min(1).max(200).optional(),
    groupId: z.string().min(1).max(200).optional(),
    tables: z.array(fullTableName).min(1).max(20).optional(),
    leftOut: z.literal(true).optional(),
    reset: z.literal(true).optional(),
  })
  .refine((value) => [value.tables, value.leftOut, value.reset].filter((item) => item !== undefined).length === 1, {
    message: 'Choose tables, leave the datasource out, or undo the answer.',
  })
  .refine((value) => Boolean(value.datasourceId) !== Boolean(value.groupId), {
    message: 'Answer for one datasource or one group.',
  })
  .refine((value) => !value.groupId || !value.tables, {
    message: 'A whole group can only be left out or brought back.',
  });
export type TableChoiceInput = z.infer<typeof tableChoiceSchema>;

export function parseTableDecisions(contents: string | null): TableDecisions {
  if (!contents) return { schema_version: '1.0', datasources: {} };
  const parsed = JSON.parse(contents) as Partial<TableDecisions>;
  return { schema_version: parsed.schema_version ?? '1.0', datasources: parsed.datasources ?? {} };
}

/** The decisions document with one answer recorded (or removed, for undo), with who and when. */
export function withTableChoice(
  document: TableDecisions,
  input: TableChoiceInput,
  decidedBy: string,
  decidedAt: string
): TableDecisions {
  const datasources = { ...document.datasources };
  const datasourceId = input.datasourceId;
  if (!datasourceId) return document;
  if (input.reset) delete datasources[datasourceId];
  else
    datasources[datasourceId] = {
      ...(input.leftOut ? { left_out: true } : { tables: Array.from(new Set(input.tables ?? [])) }),
      decided_by: decidedBy,
      decided_at: decidedAt,
    };
  return { schema_version: document.schema_version || '1.0', datasources };
}

/**
 * A whole group's answer: "Leave this group out" leaves out each datasource not left out yet; "Bring this group
 * back" undoes the leave-out of each datasource left out, and keeps other answers (chosen tables).
 */
export function withGroupChoice(
  document: TableDecisions,
  datasourceIds: string[],
  input: Pick<TableChoiceInput, 'leftOut' | 'reset'>,
  decidedBy: string,
  decidedAt: string
): TableDecisions {
  const datasources = { ...document.datasources };
  for (const datasourceId of datasourceIds) {
    if (input.leftOut && !datasources[datasourceId]?.left_out)
      datasources[datasourceId] = { left_out: true, decided_by: decidedBy, decided_at: decidedAt };
    if (input.reset && datasources[datasourceId]?.left_out) delete datasources[datasourceId];
  }
  return { schema_version: document.schema_version || '1.0', datasources };
}

export function choiceState(
  match: Pick<TableMatch, 'outcome' | 'tables' | 'detailed_mapping_tables'>,
  decision: TableDecision | null
): ChoiceState {
  if (decision?.left_out) return 'left_out';
  if (decision?.tables?.length) return 'ready';
  if (match.outcome === 'needs_choice') return 'confirm';
  if (match.tables?.length || match.detailed_mapping_tables?.length) return 'ready';
  return 'missing';
}

const fileName = (path: string | undefined) => (path ?? '').split('/').pop() ?? '';

function datasourceChoice(match: TableMatch, member: GroupMember | null, decisions: TableDecisions): DatasourceChoice {
  const decision = decisions.datasources[match.datasource_id] ?? null;
  const proposed = match.tables ?? [];
  return {
    datasourceId: match.datasource_id,
    name: match.datasource_name,
    file: fileName(member?.source_path),
    outcome: match.outcome,
    reason: match.reason ?? '',
    columnCount: match.column_count ?? 0,
    coveredCount: match.covered_count ?? 0,
    columnNames: match.column_names ?? [],
    proposed,
    candidates: match.candidates ?? [],
    fromMapping: Boolean(match.detailed_mapping_tables?.length),
    decision,
    tables: decision?.left_out ? [] : (decision?.tables ?? proposed.map((table) => table.table)),
    state: choiceState(match, decision),
  };
}

const OPEN: ChoiceState[] = ['confirm', 'missing'];

/** The step 2 view: each group's datasources with their tables and state, open questions first. */
export function buildTableChoices({
  groups,
  matches,
  decisions,
  searchedSchemas = [],
  builtGroupIds = new Set<string>(),
}: {
  groups: ProposedGroup[];
  matches: TableMatch[];
  decisions: TableDecisions;
  searchedSchemas?: string[];
  // Groups approved and built already; the rest stay open in step 2, also after a first approval.
  builtGroupIds?: Set<string>;
}): TableChoicesView {
  const byId = new Map(matches.map((match) => [match.datasource_id, match]));
  const grouped = new Set<string>();
  const order: Record<ChoiceState, number> = { confirm: 0, missing: 1, left_out: 2, ready: 3 };
  const groupChoices = groups.map((group): GroupChoices => {
    const datasources = group.datasources
      .flatMap((member) => {
        grouped.add(member.datasource_id);
        const match = byId.get(member.datasource_id);
        return match ? [datasourceChoice(match, member, decisions)] : [];
      })
      .sort((left, right) => order[left.state] - order[right.state] || left.name.localeCompare(right.name));
    group.supporting.forEach((member) => grouped.add(member.datasource_id));
    return {
      groupId: group.groupId,
      displayName: group.displayName,
      datasources,
      helperCount: group.supporting.length,
      open: datasources.filter((item) => OPEN.includes(item.state)).length,
      tableCount: new Set(datasources.flatMap((item) => item.tables)).size,
      leftOut: datasources.filter((item) => item.state === 'left_out').length,
      built: builtGroupIds.has(group.groupId),
    };
  });
  // What is left to do: the groups not built yet.
  const openGroups = groupChoices.filter((group) => !group.built);
  const all = openGroups.flatMap((group) => group.datasources);
  const count = (state: ChoiceState) => all.filter((item) => item.state === state).length;
  const open = count('confirm') + count('missing');
  return {
    // Groups with questions first, then the other groups to build, then the ones built, in the proposal's order.
    groups: [...groupChoices].sort(
      (left, right) => Number(left.built) - Number(right.built) || Number(right.open > 0) - Number(left.open > 0)
    ),
    notMigrated: matches
      .filter((match) => !grouped.has(match.datasource_id))
      .map((match) => datasourceChoice(match, null, decisions)),
    summary: {
      ready: count('ready'),
      confirm: count('confirm'),
      missing: count('missing'),
      leftOut: count('left_out'),
    },
    open,
    settled: open === 0 && all.some((item) => item.state === 'ready'),
    buildable: openGroups.filter((group) => group.datasources.some((item) => item.state === 'ready')).length,
    searchedSchemas,
  };
}

/** The full evidence of table matching (table-matching/matches.json), as far as step 2 reads it. */
export type MatchEvidence = {
  datasources?: Array<{
    datasource_id: string;
    column_names?: string[];
    tables?: Array<{ table: string; columns?: string[] }>;
  }>;
};

/**
 * Column detail from the full evidence for summaries written before step 2 showed columns: each proposed table's
 * found columns, and the datasource's columns where the evidence has them.
 */
export function withColumnDetail(matches: TableMatch[], evidence: MatchEvidence | null): TableMatch[] {
  const byId = new Map((evidence?.datasources ?? []).map((item) => [item.datasource_id, item]));
  return matches.map((match) => {
    const full = byId.get(match.datasource_id);
    if (!full) return match;
    const found = new Map((full.tables ?? []).map((table) => [table.table, table.columns ?? []]));
    return {
      ...match,
      column_names: match.column_names?.length ? match.column_names : (full.column_names ?? []),
      tables: (match.tables ?? []).map((table) =>
        table.found_columns ? table : { ...table, found_columns: found.get(table.table) ?? [] }
      ),
    };
  });
}
