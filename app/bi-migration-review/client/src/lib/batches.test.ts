import { describe, expect, it } from 'vitest';
import { batchItems, batchKey, isOneClick, shortLabel } from './batches';

const answers = [
  { id: 'yes-build-it', label: 'Yes, build it: tell Genie Code how', needs: 'note' as const, action: 'draft' as const },
  { id: 'no-leave-it-out', label: 'No, leave it out', action: 'accept' as const },
];
const leftOut = (id: string) => ({ id, kind: 'not_migrated', question: 'Do your reports need it?', options: answers });

describe('batches', () => {
  it('gathers items that ask the same question with the same answers where the first one was', () => {
    const items = [
      { id: 'page', kind: 'formula_mismatch', question: 'Fix it, keep it, or remove it?', options: answers },
      leftOut('a'),
      { id: 'filter', kind: 'filter', question: 'Should the Metric View keep only some rows?', options: answers },
      leftOut('b'),
      leftOut('c'),
    ];
    const grouped = batchItems(items);
    expect(grouped.map((entry) => (Array.isArray(entry) ? entry.map((item) => item.id) : entry.id))).toEqual([
      'page',
      ['a', 'b', 'c'],
      'filter',
    ]);
  });

  it('keeps a question asked once, items without answers, and items with their own edit on their own', () => {
    expect(batchItems([leftOut('a')])).toEqual([leftOut('a')]);
    expect(batchKey({ id: 'x', question: 'q' })).toBeNull();
    expect(batchKey({ ...leftOut('x'), suggested_edit: { current: 'a', suggested: 'b' } })).toBeNull();
    expect(batchKey({ ...leftOut('x'), options: [answers[1]] })).not.toBe(batchKey(leftOut('y')));
  });

  it('tells one-click answers from ones that need words, and shortens labels', () => {
    expect(answers.map(isOneClick)).toEqual([false, true]);
    expect(isOneClick({ id: 'map', label: 'Pick it in Table mapping', action: 'map' })).toBe(false);
    expect(shortLabel('Yes, build it: tell Genie Code how')).toBe('Yes, build it');
    expect(shortLabel('Accept it unchecked')).toBe('Accept it unchecked');
  });
});
