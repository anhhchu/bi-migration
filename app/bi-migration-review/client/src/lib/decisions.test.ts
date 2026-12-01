import { describe, expect, it } from 'vitest';
import {
  decisionFor,
  draftDecision,
  isComplete,
  latestByItem,
  pendingForRepair,
  withSavedDecisions,
  type Decision,
} from './decisions';

const item = { id: 'average-1', kind: 'average', title: 'Days to Ship', names: ['Days to Ship'] };

describe('decisions', () => {
  it('fills the edit with what the person typed', () => {
    const write = {
      id: 'write',
      label: 'Write the expression myself',
      needs: 'expression' as const,
      operation: { op: 'set_measure_expression', measure: 'Days to Ship', before: 'AVG(d)' },
    };
    expect(decisionFor(item, write, ' SUM(d) ', '').operation).toEqual({
      op: 'set_measure_expression',
      measure: 'Days to Ship',
      before: 'AVG(d)',
      after: 'SUM(d)',
    });
    expect(isComplete(write, ' ')).toBe(false);
    const genie = { id: 'genie', label: 'Ask Genie Code', needs: 'note' as const, operation: { op: 'genie_draft' } };
    expect(decisionFor(item, genie, 'use net sales', 'ignored').note).toBe('use net sales');
    const keep = { id: 'keep', label: 'Keep the average' };
    expect(decisionFor(item, keep, '', 'reports average it').operation).toBeNull();
    expect(isComplete(keep, '')).toBe(true);
  });

  it('turns a draft change into an edit, or a new measure', () => {
    expect(draftDecision(item, { measure: 'Days to Ship', before: 'AVG(d)', after: 'SUM(d)' }).operation?.op).toBe(
      'set_measure_expression'
    );
    expect(draftDecision(item, { measure: 'Threshold', before: null, after: 'MAX(s)' }).operation).toEqual({
      op: 'add_measure',
      measure: 'Threshold',
      after: 'MAX(s)',
    });
  });

  it('counts only the latest decision per item for repair', () => {
    const decision = (id: string, status: Decision['status'], operation: Decision['operation']) =>
      ({ id, item_id: 'average-1', status, operation }) as Decision;
    const document = {
      schema_version: '1.0',
      decisions: [decision('a', 'DECIDED', { op: 'remove_field' }), decision('b', 'DECIDED', null)],
    };
    expect(latestByItem(document).get('average-1')?.id).toBe('b');
    expect(pendingForRepair(document)).toEqual([]);
  });

  it('moves an item settled by a saved decision to decided and recounts', () => {
    const groups = {
      groups: [
        {
          blocking: false,
          items: [
            { ...item, blocking: false, detail: 'Averaged' },
            { id: 'filter-1', kind: 'filter', title: 'Region', blocking: false, detail: 'Filter' },
          ],
        },
      ],
      decided: [],
      blocking_count: 0,
      review_count: 2,
    };
    const keep = {
      id: 'k',
      item_id: 'average-1',
      status: 'DECIDED',
      operation: null,
      label: 'Keep',
    } as unknown as Decision;
    const edit = {
      id: 'e',
      item_id: 'filter-1',
      status: 'DECIDED',
      operation: { op: 'set_filter' },
    } as unknown as Decision;
    const result = withSavedDecisions(groups, { schema_version: '1.0', decisions: [keep, edit] });
    expect(result.review_count).toBe(1);
    expect(result.decided?.map((entry) => entry.title)).toEqual(['Days to Ship']);
    // An edit waits for Repair and recheck, so its item stays.
    expect(result.groups[0].items.map((entry) => entry.title)).toEqual(['Region']);
  });

  it('keeps an item open while its work is done outside the workflow', () => {
    const outside = { id: 'map', label: 'I will map a table for it, then propose again', outside: true };
    expect(decisionFor(item, outside, '', '').outside).toBe(true);
    const waiting = { id: 'w', item_id: 'average-1', status: 'DECIDED', operation: null, outside: true } as Decision;
    const groups = {
      groups: [{ blocking: false, items: [{ ...item, blocking: false, detail: 'x' }] }],
      blocking_count: 0,
      review_count: 1,
    };
    expect(withSavedDecisions(groups, { schema_version: '1.0', decisions: [waiting] }).review_count).toBe(1);
  });
});
