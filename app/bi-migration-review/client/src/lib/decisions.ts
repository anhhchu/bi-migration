/** People's decisions on action items: the shapes the report and decisions.json use, and how options become edits. */

export type DecisionOperation = { op: string; [field: string]: unknown };

export type DecisionOption = {
  id: string;
  label: string;
  /** The Metric View edit the option makes; none means the item is accepted as it is. */
  operation?: DecisionOperation;
  /** What the person types to complete the option. */
  needs?: 'expression' | 'name' | 'filter' | 'note';
  /** Work the person does outside the workflow: the item stays open, waiting on them, until a run no longer has it. */
  outside?: boolean;
  /** What the answer does: edit the Metric View, ask Genie Code for a draft, open Table mapping, or accept. */
  action?: 'edit' | 'draft' | 'map' | 'accept';
  /** One line saying what happens after this answer (newer reports). */
  effect?: string;
};

export type Decision = {
  id: string;
  item_id: string;
  kind: string;
  names: string[];
  option_id: string;
  label: string;
  operation: DecisionOperation | null;
  note: string;
  decided_by: string;
  decided_at: string;
  status: 'DECIDED' | 'APPLIED' | 'ROLLED_BACK' | 'STALE' | 'DRAFT_READY' | 'REVERTED';
  draft?: {
    status?: string;
    notes?: string;
    /** Field changes a person can use one by one; section "dimensions" is a new dimension. */
    measures?: Array<{ measure: string; before: string | null; after: string; section?: string }>;
    other_changes?: string[];
  };
  applied_by_run?: { rollback_reason?: string | null };
  /** Why an edit was not applied (STALE), for example a new name that is already used. */
  not_applied_reason?: string;
  outside?: boolean;
  /** The earlier run of the same inputs this decision was made in. */
  carried_from?: string;
};

export type DecisionsDocument = { schema_version: string; decisions: Decision[] };

export type DecidableItem = {
  id?: string;
  kind?: string;
  title: string;
  names?: string[];
  options?: DecisionOption[];
  /** What the person answers (newer reports). */
  question?: string;
};

/** The option of a decision that withdraws the item's previous one: the item opens again. */
export const UNDO = 'undo';

export const isUndo = (decision: Decision | undefined | null) => decision?.option_id === UNDO;

/** The decision that undoes an item's latest one. An applied edit is reverted by the next Repair and recheck. */
export function undoDecision(item: DecidableItem, latest: Decision): DecisionInput {
  return {
    item_id: item.id ?? latest.item_id,
    kind: item.kind ?? latest.kind,
    names: item.names?.length ? item.names : latest.names,
    option_id: UNDO,
    label: `Undo: ${latest.label}`,
    operation: null,
    note: '',
    outside: false,
  };
}

export type DecisionInput = Pick<
  Decision,
  'item_id' | 'kind' | 'names' | 'option_id' | 'label' | 'operation' | 'note' | 'outside'
>;

/** The field of an operation that the person's input fills, by what the option needs. */
const INPUT_FIELD: Record<string, string> = { expression: 'after', name: 'after_name', filter: 'after' };

/** The decision to save for an option and what the person typed. */
export function decisionFor(item: DecidableItem, option: DecisionOption, input: string, note: string): DecisionInput {
  const field = option.needs ? INPUT_FIELD[option.needs] : undefined;
  const operation = option.operation ? { ...option.operation, ...(field ? { [field]: input.trim() } : {}) } : null;
  return {
    item_id: item.id ?? item.title,
    kind: item.kind ?? 'item',
    names: item.names?.length ? item.names : [item.title],
    option_id: option.id,
    label: option.label,
    operation,
    note: (option.needs === 'note' ? input : note).trim(),
    outside: option.outside ?? false,
  };
}

/** Whether the option can be saved with this input. */
export function isComplete(option: DecisionOption | undefined, input: string): boolean {
  return Boolean(option) && (!option?.needs || input.trim().length > 0);
}

/** The decision to save when a person uses one measure change from a Genie Code draft. */
export function draftDecision(
  item: DecidableItem,
  change: { measure: string; before: string | null; after: string; section?: string }
): DecisionInput {
  return {
    item_id: item.id ?? item.title,
    kind: item.kind ?? 'item',
    names: item.names?.length ? item.names : [item.title],
    option_id: 'use-genie-draft',
    label: `Use Genie Code's suggested fix for ${change.measure}`,
    operation:
      change.section === 'dimensions'
        ? { op: 'add_dimension', name: change.measure, after: change.after }
        : change.before === null
          ? { op: 'add_measure', measure: change.measure, after: change.after }
          : { op: 'set_measure_expression', measure: change.measure, before: change.before, after: change.after },
    note: '',
  };
}

/** Latest decision per item id (later decisions replace earlier ones). */
export function latestByItem(document: DecisionsDocument | null | undefined): Map<string, Decision> {
  const latest = new Map<string, Decision>();
  for (const decision of document?.decisions ?? []) latest.set(decision.item_id, decision);
  return latest;
}

const EDIT_OPS = new Set([
  'set_measure_expression',
  'add_measure',
  'add_dimension',
  'remove_field',
  'rename_measure',
  'set_filter',
]);

/** The applied edit a later decision on the same item replaces (a changed or undone decision): Repair and recheck
 * reverts it first. As decisions.superseded_edit in the workflow. */
export function supersededEdit(document: DecisionsDocument | null | undefined, decision: Decision): Decision | null {
  const decisions = document?.decisions ?? [];
  const earlier = decisions.slice(0, decisions.indexOf(decision)).filter((entry) => entry.item_id === decision.item_id);
  for (const entry of earlier.reverse()) {
    if (entry.status === 'REVERTED') return null;
    if (entry.status === 'APPLIED' && entry.operation && EDIT_OPS.has(entry.operation.op)) return entry;
  }
  return null;
}

/** What a report lists: its items (open or decided) and the decisions it shows on them. */
export type Listed = { items: Set<string>; decisions: Set<string> };

/** The items and decisions a report's action groups list. */
export function listedOnReview(actionGroups: {
  groups: Array<{ items: Array<{ id?: string; decision?: Decision | null }> }>;
  decided?: Array<{ id: string; decision: Decision }>;
}): Listed {
  const entries = [...actionGroups.groups.flatMap((group) => group.items), ...(actionGroups.decided ?? [])];
  return {
    items: new Set(entries.flatMap((entry) => (entry.id ? [entry.id] : []))),
    decisions: new Set(entries.flatMap((entry) => (entry.decision?.id ? [entry.decision.id] : []))),
  };
}

/** Decisions that "Repair and recheck" would act on: edits not applied yet, Genie Code draft requests, and changed or
 * undone decisions whose applied edit it reverts. With `listed`, only those whose item the report lists: Repair and
 * recheck sets aside one whose item a rebuild replaced, as decisions.set_aside_unlisted in the workflow. */
export function pendingForRepair(document: DecisionsDocument | null | undefined, listed?: Listed): Decision[] {
  return [...latestByItem(document).values()].filter(
    (decision) =>
      decision.status === 'DECIDED' &&
      (decision.operation !== null || supersededEdit(document, decision) !== null) &&
      (!listed || listed.items.has(decision.item_id) || listed.decisions.has(decision.id))
  );
}

export const DECISION_STATUS_TEXT: Record<Decision['status'], string> = {
  DECIDED: 'saved',
  APPLIED: 'applied by Repair and recheck',
  ROLLED_BACK: 'not kept: it broke a measure whose numbers matched before',
  STALE: 'not applied: it does not fit the Metric View as it is; decide again',
  DRAFT_READY: 'Genie Code suggested a fix; review it below',
  REVERTED: 'replaced by a later decision; Repair and recheck put the Metric View back',
};

/** Whether a decision settles its item: accepted as it is, or an edit that was applied (as the workflow decides). */
export function settles(decision: Decision): boolean {
  if (isUndo(decision)) return false;
  return (
    decision.status === 'APPLIED' || (decision.status === 'DECIDED' && decision.operation === null && !decision.outside)
  );
}

type GroupInfo = { category: string; label: string; owner: string; why_human: string };

type GroupsShape<Item> = {
  groups: Array<GroupInfo & { blocking: boolean; items: Item[] }>;
  categories?: GroupInfo[];
  decided?: Array<
    Partial<Item> & {
      id: string;
      title: string;
      names?: string[];
      detail: string;
      category?: string | null;
      decision: Decision;
    }
  >;
  blocking_count: number;
  review_count: number;
};

/** The group an item from an older report belongs to now: the datasource group was folded into Decide. */
const currentCategory = (category: string) => (category === 'source_datasource' ? 'decide' : category);

/**
 * The report's action items with decisions saved since it was built. A settled item stays under its group, marked
 * settled with its decision (to change or undo it), and the counts follow at once, as the next report rebuild will
 * count them. Items the report already lists as decided go back under their group the same way; `decided` keeps
 * only decisions whose item the latest run no longer reports (an applied edit, work done outside).
 */
export function withSavedDecisions<
  Item extends DecidableItem & { blocking: boolean; detail: string; settled?: boolean; decision?: Decision | null },
  Groups extends GroupsShape<Item>,
>(
  actionGroups: Groups,
  document: DecisionsDocument | null | undefined
): Omit<Groups, 'decided' | 'groups'> & {
  groups: Array<GroupInfo & { blocking: boolean; items: Item[] }>;
  decided: NonNullable<GroupsShape<Item>['decided']>;
} {
  const latest = latestByItem(document);
  const info = new Map<string, GroupInfo>();
  for (const group of [...(actionGroups.categories ?? []), ...actionGroups.groups]) {
    if (!info.has(currentCategory(group.category))) info.set(currentCategory(group.category), group);
  }
  const byCategory = new Map<string, Item[]>();
  const add = (category: string, item: Item) =>
    byCategory.set(currentCategory(category), [...(byCategory.get(currentCategory(category)) ?? []), item]);
  for (const group of actionGroups.groups) for (const item of group.items) add(group.category, item);
  const gone: NonNullable<GroupsShape<Item>['decided']> = [];
  for (const entry of actionGroups.decided ?? []) {
    if (entry.category && entry.title) add(entry.category, { ...(entry as unknown as Item), decision: entry.decision });
    else gone.push(entry);
  }
  const order = [...info.keys()];
  const groups = [...byCategory.entries()]
    .sort(([left], [right]) => order.indexOf(left) - order.indexOf(right))
    .map(([category, items]) => {
      const marked = items.map((item) => {
        const saved = (item.id ? latest.get(item.id) : undefined) ?? item.decision ?? undefined;
        // A decision saved before its option was known as work outside the workflow is that work too.
        const outside = item.options?.some((option) => option.outside && option.id === saved?.option_id);
        const decision = saved && outside ? { ...saved, outside: true } : saved;
        return { ...item, decision: decision ?? null, settled: Boolean(decision && settles(decision)) };
      });
      const groupInfo = info.get(category) ?? { category, label: category, owner: '', why_human: '' };
      return {
        ...groupInfo,
        category,
        items: marked,
        blocking: marked.some((item) => item.blocking && !item.settled),
      };
    });
  const open = groups.flatMap((group) => group.items).filter((item) => !item.settled);
  return {
    ...actionGroups,
    groups,
    decided: gone.filter((entry) => !isUndo(latest.get(entry.id))),
    blocking_count: open.filter((item) => item.blocking).length,
    review_count: open.filter((item) => !item.blocking).length,
  };
}
