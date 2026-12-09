import type { DecisionOption } from './decisions';

/** What a review item needs to share a table with others that ask the same question. */
export type BatchableItem = {
  id?: string;
  kind?: string;
  question?: string;
  options?: DecisionOption[];
  // Items with their own edit to read (a suggested expression) stay on their own.
  suggested_edit?: unknown;
};

/** Items ask the same question when they are the same kind, ask it in the same words, and offer the same answers
 * (each item keeps its own answer's operation). Items without an id or answers are never grouped. */
export function batchKey(item: BatchableItem): string | null {
  if (!item.id || !item.options?.length || !item.question || item.suggested_edit) return null;
  return [item.kind ?? '', item.question, ...item.options.map((option) => `${option.id}=${option.label}`)].join(
    '\u0000'
  );
}

/** The items in order, with those that ask the same question gathered into one list where the first of them was.
 * A question asked once stays a single item. */
export function batchItems<T extends BatchableItem>(items: T[]): Array<T | T[]> {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const key = batchKey(item);
    if (key) groups.set(key, [...(groups.get(key) ?? []), item]);
  }
  const placed = new Set<string>();
  const result: Array<T | T[]> = [];
  for (const item of items) {
    const key = batchKey(item);
    const group = key ? groups.get(key) : undefined;
    if (!key || !group || group.length < 2) {
      result.push(item);
    } else if (!placed.has(key)) {
      placed.add(key);
      result.push(group);
    }
  }
  return result;
}

/** An answer one click can give: nothing to type and nothing to open. */
export const isOneClick = (option: DecisionOption) => !option.needs && option.action !== 'map';

/** An answer's words before its colon ("Yes, build it: tell Genie Code how" → "Yes, build it"). */
export const shortLabel = (label: string) => label.split(':')[0].trim();
