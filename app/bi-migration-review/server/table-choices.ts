/**
 * Step 2 "Check and approve": the groups, each datasource's Databricks tables, what still needs a person, and their
 * answers.
 *
 * The Propose run groups the datasources from their Tableau definitions and finds each one's tables (the groups
 * index's `table_matches`). A person moves a datasource to another group or its own, renames a group, places a
 * datasource the proposal could not place, confirms a close call, changes a datasource's tables, or leaves it out.
 * Answers are saved in the run folder as `decisions/grouping-and-tables.json`, and the migration Job applies them
 * before it builds anything (group_decisions.py, table_decisions.py): the groups here are worked out from Propose's
 * grouping and the answers the same way there. Approve is allowed once every datasource is in a group with tables,
 * or left out.
 */
import { z } from 'zod';

export const TABLE_DECISIONS_FILE = 'decisions/grouping-and-tables.json';
// Groups not built after the first approval: left out, or waiting for a later Approve and build.
export const NOT_BUILT_STATUSES = new Set(['LEFT_OUT', 'NOT_BUILT']);

export type MatchOutcome = 'given' | 'found' | 'needs_choice' | 'not_found';
export type TableEvidence = {
  table: string;
  how?: string;
  columns?: number;
  // The datasource's Tableau columns found by name in this table.
  found_columns?: string[];
  // Of those, the renamed columns the table list pairs: Tableau column -> Databricks column.
  paired_columns?: Record<string, string>;
  tableau_table?: string;
  // A table custom SQL reads: which relation reads it (tableau_table is the name the SQL uses), case A (Databricks
  // SQL, named in the SQL) or B, and whether it is read through a temp table the Initial SQL builds.
  custom_sql?: { relation?: string | null; case?: string | null; through_temp_table?: boolean | null };
  table_type?: string | null;
  versioned?: { current_rows?: string } | null;
  key?: string[];
};
/** How a custom SQL's rows differ from its tables' rows (custom_sql.row_shape in the workflow). */
export type RowShape = { groups_by?: string[]; filters?: string[]; distinct?: boolean; limit?: boolean };
/**
 * A custom SQL relation as Tableau's Custom SQL dialog shows it; reason: why its tables could not be read; rows: how
 * its rows differ from its tables' rows; query_id: copies of one query share it.
 */
export type CustomSql = {
  relation?: string | null;
  dialect?: string | null;
  sql: string;
  reason?: string;
  query_id?: string;
  rows?: RowShape;
};
export type TableMatch = {
  datasource_id: string;
  datasource_name: string;
  outcome: MatchOutcome;
  column_count?: number;
  covered_count?: number;
  // Every Tableau column of the datasource (runs proposed before it was recorded have none).
  column_names?: string[];
  // The name people gave a column in Tableau, by column name, where it differs (newer runs only).
  column_captions?: Record<string, string>;
  tables?: TableEvidence[];
  alternatives?: string[];
  candidates?: TableEvidence[];
  detailed_mapping_tables?: string[];
  reason?: string;
  custom_sql?: CustomSql[];
  // The Initial SQL that builds the temp tables its custom SQL reads, each once.
  initial_sql?: string[];
  // Databricks SQL that read its tables in another workspace: those workspaces' hosts.
  other_workspace?: string[];
  // The source tables it reads: its Tableau tables, and the tables its custom SQL reads.
  source_tables?: string[];
};
export type TableDecision = { tables?: string[]; left_out?: boolean; decided_by?: string; decided_at?: string };
// A datasource placed in another group (a group key: its Propose folder name, or new-… for a group made here).
export type Placement = { group: string; decided_by?: string; decided_at?: string };
// A group renamed, or made in step 2 (new).
export type GroupAnswer = { display_name: string; new?: boolean; decided_by?: string; decided_at?: string };
export type TableDecisions = {
  schema_version: string;
  datasources: Record<string, TableDecision>;
  placements?: Record<string, Placement>;
  groups?: Record<string, GroupAnswer>;
};
export type GroupMember = { datasource_id: string; datasource_name: string; source_path?: string };
/** A group as Propose made it: `groupId` is its key, which answers use. */
export type ProposedGroup = {
  groupId: string;
  displayName: string;
  datasources: GroupMember[];
  supporting: GroupMember[];
  // How sure Genie Code was of the group (0 to 1) and why it put the datasources together; none for older runs.
  confidence?: number | null;
  rationale?: string | null;
};
/** Step 2 marks a group to check when Genie Code was less sure of it than this. */
export const CHECK_BELOW_CONFIDENCE = 0.65;
/** A datasource the proposal could not place: step 2 asks which group it belongs to. */
export type UnplacedMember = GroupMember & { reason?: string; suggested_group?: string };

/**
 * ready: has tables; confirm: a close call to confirm; missing: no tables; left_out: not migrated; unplaced: not in
 * a group yet.
 */
export type ChoiceState = 'ready' | 'confirm' | 'missing' | 'left_out' | 'unplaced';
export type DatasourceChoice = {
  datasourceId: string;
  name: string;
  file: string;
  outcome: MatchOutcome;
  reason: string;
  columnCount: number;
  coveredCount: number;
  columnNames: string[];
  columnCaptions: Record<string, string>;
  // The tables the Propose run found, and other listed tables with the datasource's columns, most first.
  proposed: TableEvidence[];
  candidates: TableEvidence[];
  // Its tables come from a detailed table mapping (named Tableau tables), not from table matching.
  fromMapping: boolean;
  decision: TableDecision | null;
  // The tables the migration builds from: the person's answer, or what the Propose run found.
  tables: string[];
  state: ChoiceState;
  // Placed here by a person; the group Propose gave it (null: none).
  moved: boolean;
  proposedGroup: string | null;
  // Not in a group yet: why, and the group Genie Code meant, when there is one.
  placeReason?: string;
  suggestedGroup?: string;
  // Built on custom SQL: each relation's SQL, the Initial SQL behind its temp tables, and other workspaces read.
  customSql: CustomSql[];
  initialSql: string[];
  otherWorkspace: string[];
  // The source tables it reads (Tableau tables, and the tables its custom SQL reads), by their names there.
  sourceTables: string[];
};
export type GroupChoices = {
  groupId: string;
  displayName: string;
  // The name Propose gave it (null: made in step 2).
  proposedName: string | null;
  isNew: boolean;
  datasources: DatasourceChoice[];
  helperCount: number;
  open: number;
  tableCount: number;
  // How many of its datasources are left out; all of them: the group is not built.
  leftOut: number;
  // Approved and built already: its answers cannot change (step 3 changes a built group).
  built: boolean;
  // How sure Genie Code was of the group (0 to 1) and its reason; none for a group made in step 2.
  confidence: number | null;
  rationale: string | null;
  // Genie Code was less sure of it than CHECK_BELOW_CONFIDENCE: a person checks its datasources.
  toCheck: boolean;
  // Why one Metric View can't serve the group as it is (rowsCheck), or null.
  rowsCheck: string | null;
};
export type TableChoicesView = {
  groups: GroupChoices[];
  // Datasources the proposal could not place, until placed (left out ones stay, with Undo).
  unplaced: DatasourceChoice[];
  notMigrated: DatasourceChoice[];
  summary: { ready: number; confirm: number; missing: number; leftOut: number; unplaced: number; toCheck: number };
  // The whole run after an approval: groups built, the datasources in them, datasources left out (built groups,
  // groups not built, and ones never placed), and groups still to build (not built, a datasource not left out).
  done: { builtGroups: number; builtDatasources: number; leftOut: number; toBuild: number };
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

const groupName = z
  .string()
  .trim()
  .min(3, 'A group name needs at least 3 characters.')
  .max(60, 'A group name can have at most 60 characters.')
  .refine((value) => /[a-z0-9]/i.test(value), 'A group name needs a letter or a digit.');

/**
 * One answer: a datasource's tables, leaving it (or a whole group) out, or undoing that; moving a datasource to
 * another group or a new one, or undoing the move; renaming a group.
 */
export const tableChoiceSchema = z
  .object({
    datasourceId: z.string().min(1).max(200).optional(),
    groupId: z.string().min(1).max(200).optional(),
    tables: z.array(fullTableName).min(1).max(20).optional(),
    leftOut: z.literal(true).optional(),
    reset: z.literal(true).optional(),
    moveTo: z.string().min(1).max(200).optional(),
    newGroup: groupName.optional(),
    resetPlacement: z.literal(true).optional(),
    rename: groupName.optional(),
  })
  .refine(
    (value) =>
      [
        value.tables,
        value.leftOut,
        value.reset,
        value.moveTo,
        value.newGroup,
        value.resetPlacement,
        value.rename,
      ].filter((item) => item !== undefined).length === 1,
    { message: 'Give one answer at a time.' }
  )
  .refine((value) => Boolean(value.datasourceId) !== Boolean(value.groupId), {
    message: 'Answer for one datasource or one group.',
  })
  .refine((value) => !value.groupId || value.leftOut || value.reset || value.rename !== undefined, {
    message: 'A whole group can only be left out, brought back, or renamed.',
  })
  .refine((value) => !value.datasourceId || value.rename === undefined, {
    message: 'Rename a group, not a datasource.',
  });
export type TableChoiceInput = z.infer<typeof tableChoiceSchema>;

export function parseTableDecisions(contents: string | null): TableDecisions {
  if (!contents) return { schema_version: '1.0', datasources: {} };
  const parsed = JSON.parse(contents) as Partial<TableDecisions>;
  return {
    schema_version: parsed.schema_version ?? '1.0',
    datasources: parsed.datasources ?? {},
    ...(parsed.placements ? { placements: parsed.placements } : {}),
    ...(parsed.groups ? { groups: parsed.groups } : {}),
  };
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
  return { ...document, schema_version: document.schema_version || '1.0', datasources };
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
  return { ...document, schema_version: document.schema_version || '1.0', datasources };
}

/** New groups that no datasource is placed in any more are dropped from the answers. */
function withoutEmptyNewGroups(document: TableDecisions): TableDecisions {
  const used = new Set(Object.values(document.placements ?? {}).map((placement) => placement.group));
  const groups = Object.fromEntries(
    Object.entries(document.groups ?? {}).filter(([key, answer]) => !answer.new || used.has(key))
  );
  return { ...document, groups };
}

/** A datasource placed in another group (a group key), with who and when. */
export function withPlacement(
  document: TableDecisions,
  datasourceId: string,
  group: string,
  decidedBy: string,
  decidedAt: string
): TableDecisions {
  const placements = { ...document.placements };
  delete placements[datasourceId];
  placements[datasourceId] = { group, decided_by: decidedBy, decided_at: decidedAt };
  return withoutEmptyNewGroups({ ...document, placements });
}

/** "Make it its own group": a new group with this name, and the datasource placed in it. */
export function withNewGroup(
  document: TableDecisions,
  datasourceId: string,
  name: string,
  key: string,
  decidedBy: string,
  decidedAt: string
): TableDecisions {
  const groups = {
    ...document.groups,
    [key]: { display_name: name, new: true, decided_by: decidedBy, decided_at: decidedAt },
  };
  return withPlacement({ ...document, groups }, datasourceId, key, decidedBy, decidedAt);
}

/** Undo a move: the datasource goes back to the group Propose gave it (or waits to be placed again). */
export function withoutPlacement(document: TableDecisions, datasourceId: string): TableDecisions {
  const placements = { ...document.placements };
  delete placements[datasourceId];
  return withoutEmptyNewGroups({ ...document, placements });
}

/** A group's new name; its Propose name again removes the answer. */
export function withRename(
  document: TableDecisions,
  groupKey: string,
  name: string,
  proposedName: string | null,
  decidedBy: string,
  decidedAt: string
): TableDecisions {
  const groups = { ...document.groups };
  const current = groups[groupKey];
  if (current?.new) groups[groupKey] = { ...current, display_name: name, decided_by: decidedBy, decided_at: decidedAt };
  else if (name === proposedName) delete groups[groupKey];
  else groups[groupKey] = { display_name: name, decided_by: decidedBy, decided_at: decidedAt };
  return { ...document, groups };
}

export type EffectiveGroup = ProposedGroup & { proposedName: string | null; isNew: boolean };

/**
 * The groups people see: Propose's groups with the moves and names, in Propose's order, then the groups made in
 * step 2. A placed datasource leaves its Propose group and joins the other as a main member; a group whose main
 * datasources all moved away is dropped. The same rules as group_decisions.effective_groups.
 */
export function effectiveGroups(
  groups: ProposedGroup[],
  unplaced: UnplacedMember[],
  decisions: TableDecisions,
  others: GroupMember[] = []
): { groups: EffectiveGroup[]; unplaced: UnplacedMember[] } {
  const placements = decisions.placements ?? {};
  const answers = decisions.groups ?? {};
  const byKey = new Map<string, EffectiveGroup>();
  for (const group of groups)
    byKey.set(group.groupId, {
      groupId: group.groupId,
      displayName: answers[group.groupId]?.display_name || group.displayName,
      proposedName: group.displayName,
      isNew: false,
      datasources: [],
      supporting: [],
      confidence: group.confidence ?? null,
      rationale: group.rationale ?? null,
    });
  for (const [key, answer] of Object.entries(answers))
    if (answer.new && !byKey.has(key) && answer.display_name)
      byKey.set(key, {
        groupId: key,
        displayName: answer.display_name,
        proposedName: null,
        isNew: true,
        datasources: [],
        supporting: [],
      });
  const placed = (datasourceId: string) => {
    const target = placements[datasourceId]?.group;
    return target && byKey.has(target) ? target : null;
  };
  const known = new Map<string, GroupMember>();
  for (const member of [
    ...others,
    ...unplaced,
    ...groups.flatMap((group) => [...group.datasources, ...group.supporting]),
  ])
    known.set(member.datasource_id, member);
  for (const group of groups) {
    const target = byKey.get(group.groupId)!;
    target.datasources.push(...group.datasources.filter((member) => !placed(member.datasource_id)));
    target.supporting.push(...group.supporting.filter((member) => !placed(member.datasource_id)));
  }
  for (const datasourceId of Object.keys(placements)) {
    const key = placed(datasourceId);
    const member = known.get(datasourceId);
    const target = key ? byKey.get(key) : undefined;
    if (target && member && !target.datasources.some((item) => item.datasource_id === datasourceId))
      target.datasources.push(member);
  }
  return {
    groups: Array.from(byKey.values()).filter((group) => group.datasources.length),
    unplaced: unplaced.filter((member) => !placed(member.datasource_id)),
  };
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

function datasourceChoice(
  match: TableMatch,
  member: GroupMember | null,
  decisions: TableDecisions,
  proposedGroup: string | null = null
): DatasourceChoice {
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
    columnCaptions: match.column_captions ?? {},
    proposed,
    candidates: match.candidates ?? [],
    fromMapping: Boolean(match.detailed_mapping_tables?.length),
    decision,
    tables: decision?.left_out ? [] : (decision?.tables ?? proposed.map((table) => table.table)),
    state: choiceState(match, decision),
    moved: Boolean(decisions.placements?.[match.datasource_id]),
    proposedGroup,
    customSql: match.custom_sql ?? [],
    sourceTables: match.source_tables ?? [],
    initialSql: match.initial_sql ?? [],
    otherWorkspace: match.other_workspace ?? [],
  };
}

const OPEN: ChoiceState[] = ['confirm', 'missing'];

const listed = (names: string[]) =>
  names.length < 2 ? (names[0] ?? '') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;

/** What a custom SQL does to its tables' rows, in words: "adds up its rows by day, sku_name". */
function rowsText(shape: RowShape): string {
  const parts: string[] = [];
  if (shape.groups_by)
    parts.push(shape.groups_by.length ? `adds up its rows by ${shape.groups_by.join(', ')}` : 'adds up all its rows');
  if (shape.filters?.length)
    parts.push(
      `keeps only the rows where ${shape.filters.slice(0, 2).join(' and ')}${shape.filters.length > 2 ? ', and more' : ''}`
    );
  if (shape.distinct) parts.push('removes duplicate rows');
  if (shape.limit) parts.push('keeps only its first rows');
  // ", and" between parts, so "by day, sku_name, and keeps only" never reads as one list of columns.
  return parts.length < 2 ? (parts[0] ?? '') : `${parts.slice(0, -1).join(', ')}, and ${parts[parts.length - 1]}`;
}

/**
 * Whether one Metric View can serve a group: a group becomes one Metric View with one source, and a datasource whose
 * custom SQL aggregates or filters returns other rows than a datasource reading the same tables as they are (or
 * through another query). Copies of one query (the same query_id) are fine. The reason names them, or null.
 */
export function rowsCheck(datasources: DatasourceChoice[]): string | null {
  const active = datasources.filter((item) => item.state !== 'left_out');
  for (const item of active) {
    const shaped = item.customSql.find((sql) => sql.rows && Object.keys(sql.rows).length);
    if (!shaped?.rows) continue;
    const tables = tableIdentities(item);
    const queries = new Set(item.customSql.map((sql) => sql.query_id).filter(Boolean));
    const others = active.filter(
      (other) =>
        other !== item &&
        [...tableIdentities(other).keys()].some((key) => tables.has(key)) &&
        !other.customSql.some((sql) => sql.query_id && queries.has(sql.query_id))
    );
    if (!others.length) continue;
    const shared = [...tableIdentities(others[0]).entries()].find(([key]) => tables.has(key))?.[1] ?? '';
    const how = others.every((other) => !other.customSql.length) ? 'as it is' : 'in another way';
    const reads = others.length === 1 ? 'reads' : 'read';
    return (
      `${item.name}'s custom SQL ${rowsText(shaped.rows)}, while ${listed(others.map((other) => other.name))} ` +
      `${reads} ${shared} ${how}. One Metric View can't serve both: move them into separate groups.`
    );
  }
  return null;
}

/**
 * The tables a datasource reads, by identity -> name to show: its Databricks tables, and the source tables it reads
 * by schema.table (a Tableau table [dbo].[Orders] and a custom SQL's SalesDW.dbo.Orders are one table), so the check
 * also works before any Databricks table is found.
 */
function tableIdentities(item: DatasourceChoice): Map<string, string> {
  const identities = new Map<string, string>();
  for (const table of item.tables) {
    identities.set(`databricks:${table.toLowerCase()}`, table.split('.').slice(1).join('.') || table);
  }
  for (const table of item.sourceTables) {
    const parts = table
      .split('.')
      .map((part) => part.replace(/^[[`"]|[\]`"]$/g, ''))
      .filter(Boolean);
    const name = parts.slice(-2).join('.');
    if (name) identities.set(`source:${name.toLowerCase()}`, name);
  }
  return identities;
}

/** The step 2 view: the groups people see, each datasource with its tables and state, open questions first. */
export function buildTableChoices({
  groups,
  unplaced = [],
  matches,
  decisions,
  searchedSchemas = [],
  builtGroupIds = new Set<string>(),
}: {
  // Propose's groups (keys as groupId) and the datasources it could not place; the answers are applied here.
  groups: ProposedGroup[];
  unplaced?: UnplacedMember[];
  matches: TableMatch[];
  decisions: TableDecisions;
  searchedSchemas?: string[];
  // Groups approved and built already (keys); the rest stay open in step 2, also after a first approval.
  builtGroupIds?: Set<string>;
}): TableChoicesView {
  const byId = new Map(matches.map((match) => [match.datasource_id, match]));
  const others = matches.map((match) => ({
    datasource_id: match.datasource_id,
    datasource_name: match.datasource_name,
  }));
  const effective = effectiveGroups(groups, unplaced, decisions, others);
  const proposedGroupOf = new Map<string, string>();
  for (const group of groups)
    for (const member of [...group.datasources, ...group.supporting])
      proposedGroupOf.set(member.datasource_id, group.displayName);
  const grouped = new Set<string>();
  const order: Record<ChoiceState, number> = { unplaced: 0, confirm: 0, missing: 1, left_out: 2, ready: 3 };
  const groupChoices = effective.groups.map((group): GroupChoices => {
    const datasources = group.datasources
      .flatMap((member) => {
        grouped.add(member.datasource_id);
        const match = byId.get(member.datasource_id);
        return match
          ? [datasourceChoice(match, member, decisions, proposedGroupOf.get(member.datasource_id) ?? null)]
          : [];
      })
      .sort((left, right) => order[left.state] - order[right.state] || left.name.localeCompare(right.name));
    group.supporting.forEach((member) => grouped.add(member.datasource_id));
    // Marked to check whatever Genie Code's confidence: one Metric View can't serve these rows.
    const differentRows = rowsCheck(datasources);
    return {
      groupId: group.groupId,
      displayName: group.displayName,
      proposedName: group.proposedName,
      isNew: group.isNew,
      datasources,
      helperCount: group.supporting.length,
      open: datasources.filter((item) => OPEN.includes(item.state)).length,
      tableCount: new Set(datasources.flatMap((item) => item.tables)).size,
      leftOut: datasources.filter((item) => item.state === 'left_out').length,
      built: builtGroupIds.has(group.groupId),
      confidence: typeof group.confidence === 'number' ? group.confidence : null,
      rationale: group.rationale?.trim() || null,
      toCheck:
        (typeof group.confidence === 'number' && group.confidence < CHECK_BELOW_CONFIDENCE) || differentRows !== null,
      rowsCheck: differentRows,
    };
  });
  const waiting = effective.unplaced.flatMap((member): DatasourceChoice[] => {
    grouped.add(member.datasource_id);
    const match = byId.get(member.datasource_id) ?? {
      datasource_id: member.datasource_id,
      datasource_name: member.datasource_name,
      outcome: 'not_found' as const,
    };
    const choice = datasourceChoice(match, member, decisions);
    return [
      {
        ...choice,
        state: choice.state === 'left_out' ? 'left_out' : 'unplaced',
        placeReason: member.reason,
        suggestedGroup: member.suggested_group,
      },
    ];
  });
  // What is left to do: the groups not built yet, and the datasources not in a group yet.
  const openGroups = groupChoices.filter((group) => !group.built);
  const all = openGroups.flatMap((group) => group.datasources);
  const count = (state: ChoiceState) => all.filter((item) => item.state === state).length;
  const toPlace = waiting.filter((item) => item.state === 'unplaced').length;
  const open = count('confirm') + count('missing') + toPlace;
  return {
    // Groups with questions first, then the other groups to build, then the ones built, in the proposal's order.
    groups: [...groupChoices].sort(
      (left, right) => Number(left.built) - Number(right.built) || Number(right.open > 0) - Number(left.open > 0)
    ),
    unplaced: waiting,
    notMigrated: matches
      .filter((match) => !grouped.has(match.datasource_id))
      .map((match) => datasourceChoice(match, null, decisions, proposedGroupOf.get(match.datasource_id) ?? null)),
    summary: {
      ready: count('ready'),
      confirm: count('confirm'),
      missing: count('missing'),
      leftOut: count('left_out'),
      unplaced: toPlace,
      // Groups not built yet that Genie Code was less sure of; they do not stop approval.
      toCheck: openGroups.filter((group) => group.toCheck && group.leftOut < group.datasources.length).length,
    },
    done: {
      builtGroups: groupChoices.filter((group) => group.built).length,
      builtDatasources: groupChoices
        .filter((group) => group.built)
        .reduce((total, group) => total + group.datasources.length - group.leftOut, 0),
      leftOut:
        groupChoices.reduce((total, group) => total + group.leftOut, 0) +
        waiting.filter((item) => item.state === 'left_out').length,
      toBuild: openGroups.filter((group) => group.leftOut < group.datasources.length).length,
    },
    open,
    settled: open === 0 && all.some((item) => item.state === 'ready'),
    buildable: openGroups.filter((group) => group.datasources.some((item) => item.state === 'ready')).length,
    searchedSchemas,
  };
}

/** Propose's grouping as it saved it (`_internal/semantic-groups-proposed.json`, never changed). */
export type ProposedGrouping = {
  groups?: Array<{
    key: string;
    display_name: string;
    members?: string[];
    helpers?: string[];
    confidence?: number | null;
    rationale?: string | null;
  }>;
  unplaced?: Array<{ datasource_id: string; reason?: string; suggested_group?: string }>;
  datasources?: Record<string, { datasource_name?: string; source_path?: string }>;
};

/** Propose's groups and the datasources it could not place, with names and files, as step 2 reads them. */
export function proposedGroups(
  grouping: ProposedGrouping,
  names: Map<string, string>
): { groups: ProposedGroup[]; unplaced: UnplacedMember[] } {
  const member = (datasourceId: string): GroupMember => ({
    datasource_id: datasourceId,
    datasource_name: grouping.datasources?.[datasourceId]?.datasource_name ?? names.get(datasourceId) ?? datasourceId,
    source_path: grouping.datasources?.[datasourceId]?.source_path,
  });
  return {
    groups: (grouping.groups ?? []).map((group) => ({
      groupId: group.key,
      displayName: group.display_name,
      datasources: (group.members ?? []).map(member),
      supporting: (group.helpers ?? []).map(member),
      confidence: group.confidence ?? null,
      rationale: group.rationale ?? null,
    })),
    unplaced: (grouping.unplaced ?? []).map((item) => ({
      ...member(item.datasource_id),
      reason: item.reason,
      suggested_group: item.suggested_group,
    })),
  };
}

/** The full evidence of table matching (table-matching/matches.json), as far as step 2 reads it. */
export type MatchEvidence = {
  datasources?: Array<{
    datasource_id: string;
    column_names?: string[];
    column_captions?: Record<string, string>;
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
      column_captions: match.column_captions ?? full.column_captions,
      tables: (match.tables ?? []).map((table) =>
        table.found_columns ? table : { ...table, found_columns: found.get(table.table) ?? [] }
      ),
    };
  });
}
