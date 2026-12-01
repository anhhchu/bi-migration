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
  status: 'DECIDED' | 'APPLIED' | 'ROLLED_BACK' | 'STALE' | 'DRAFT_READY';
  draft?: {
    status?: string;
    notes?: string;
    measures?: Array<{ measure: string; before: string | null; after: string }>;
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

export type DecidableItem = { id?: string; kind?: string; title: string; names?: string[]; options?: DecisionOption[] };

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
  change: { measure: string; before: string | null; after: string }
): DecisionInput {
  return {
    item_id: item.id ?? item.title,
    kind: item.kind ?? 'item',
    names: item.names?.length ? item.names : [item.title],
    option_id: 'use-genie-draft',
    label: `Use Genie Code's draft for ${change.measure}`,
    operation:
      change.before === null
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

/** Decisions that "Repair and recheck" would act on: edits not applied yet, and Genie Code draft requests. */
export function pendingForRepair(document: DecisionsDocument | null | undefined): Decision[] {
  return [...latestByItem(document).values()].filter(
    (decision) => decision.status === 'DECIDED' && decision.operation !== null
  );
}

export const DECISION_STATUS_TEXT: Record<Decision['status'], string> = {
  DECIDED: 'saved',
  APPLIED: 'applied by Repair and recheck',
  ROLLED_BACK: 'not kept: it broke a measure whose numbers matched before',
  STALE: 'not applied: it does not fit the Metric View as it is; decide again',
  DRAFT_READY: 'Genie Code drafted a fix; review it below',
};

/** Whether a decision settles its item: accepted as it is, or an edit that was applied (as the workflow decides). */
export function settles(decision: Decision): boolean {
  return (
    decision.status === 'APPLIED' || (decision.status === 'DECIDED' && decision.operation === null && !decision.outside)
  );
}

type GroupsShape<Item> = {
  groups: Array<{ blocking: boolean; items: Item[] }>;
  decided?: Array<{ id: string; title: string; names?: string[]; detail: string; decision: Decision }>;
  blocking_count: number;
  review_count: number;
};

/**
 * The report's action items with decisions saved since it was built: settled items move to `decided` and the counts
 * follow at once, as the next report rebuild will count them.
 */
export function withSavedDecisions<
  Item extends DecidableItem & { blocking: boolean; detail: string },
  Groups extends GroupsShape<Item>,
>(
  actionGroups: Groups,
  document: DecisionsDocument | null | undefined
): Omit<Groups, 'decided'> & { decided: NonNullable<GroupsShape<Item>['decided']> } {
  const latest = latestByItem(document);
  const decided = [...(actionGroups.decided ?? [])];
  const groups = actionGroups.groups
    .map((group) => {
      const items = group.items.filter((item) => {
        const saved = item.id ? latest.get(item.id) : undefined;
        // A decision saved before its option was known as work outside the workflow is that work too.
        const outside = item.options?.some((option) => option.outside && option.id === saved?.option_id);
        const decision = saved && outside ? { ...saved, outside: true } : saved;
        if (!decision || !settles(decision)) return true;
        decided.push({
          id: item.id ?? item.title,
          title: item.title,
          names: item.names,
          detail: item.detail,
          decision,
        });
        return false;
      });
      return { ...group, items, blocking: items.some((item) => item.blocking) };
    })
    .filter((group) => group.items.length > 0);
  const items = groups.flatMap((group) => group.items);
  return {
    ...actionGroups,
    groups,
    decided,
    blocking_count: items.filter((item) => item.blocking).length,
    review_count: items.filter((item) => !item.blocking).length,
  };
}
