import { describe, expect, it } from 'vitest';
import {
  decisionFor,
  isComplete,
  latestByItem,
  listedOnReview,
  pendingForRepair,
  settles,
  supersededEdit,
  undoDecision,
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

  it('waits for repair on a Genie Code request, not on one Genie Code tried, and undoes what it changed', () => {
    const request = (id: string, status: Decision['status'], extra: Partial<Decision> = {}) =>
      ({ id, item_id: `item-${id}`, status, operation: { op: 'genie_draft' }, ...extra }) as Decision;
    const built = request('built', 'APPLIED', { genie_edits: [{ name: 'Threshold' }] });
    const undo = { ...undoDecision(item, built), id: 'u', item_id: 'item-built', status: 'DECIDED' } as Decision;
    const document = {
      schema_version: '1.0',
      // A suggestion an earlier version left waits again; one Genie Code tried does not.
      decisions: [
        request('waiting', 'DECIDED'),
        request('old', 'DRAFT_READY'),
        request('tried', 'UNCHANGED'),
        built,
        undo,
      ],
    };
    expect(pendingForRepair(document).map((decision) => decision.id)).toEqual(['waiting', 'old', 'u']);
    expect(supersededEdit(document, undo)?.id).toBe('built');
    expect(settles(request('tried', 'UNCHANGED'))).toBe(false);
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

  it('keeps an item settled by a saved decision under its group, marked settled, and recounts', () => {
    const groups = {
      groups: [
        {
          category: 'decide',
          label: 'Confirm differences from Tableau',
          owner: 'Metric owner',
          why_human: 'Business meaning',
          blocking: false,
          items: [
            { ...item, blocking: false, detail: 'Averaged' },
            { id: 'filter-1', kind: 'filter', title: 'Region', blocking: false, detail: 'Filter' },
          ],
        },
      ],
      categories: [
        { category: 'table_mapping', label: 'Change the table mapping', owner: 'Data owner', why_human: 'Data' },
        {
          category: 'decide',
          label: 'Confirm differences from Tableau',
          owner: 'Metric owner',
          why_human: 'Business meaning',
        },
      ],
      // Settled when the report was built: back under its group (an older report's datasource group is Decide now).
      decided: [
        {
          id: 'empty-1',
          category: 'source_datasource',
          kind: 'not_compared',
          title: 'Budget - actual',
          detail: 'Empty',
          blocking: false,
          decision: {
            id: 'n',
            item_id: 'empty-1',
            status: 'DECIDED',
            operation: null,
            label: 'Nothing to fix',
          } as Decision,
        },
        // Its item is gone: an applied edit.
        {
          id: 'gone-1',
          category: null,
          title: 'Max Volume',
          detail: 'Applied',
          decision: {
            id: 'g',
            item_id: 'gone-1',
            status: 'APPLIED',
            operation: { op: 'set_measure_expression' },
          } as Decision,
        },
      ],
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
    // Only Region is open: an edit waits for Repair and recheck.
    expect(result.review_count).toBe(1);
    const decide = result.groups.find((group) => group.category === 'decide');
    expect(decide?.items.map((entry) => [entry.title, entry.settled])).toEqual([
      ['Days to Ship', true],
      ['Region', false],
      ['Budget - actual', true],
    ]);
    expect(decide?.items[1].decision?.id).toBe('e');
    expect(result.decided.map((entry) => entry.title)).toEqual(['Max Volume']);
  });

  it('opens an item again when its decision is undone, and an undone applied edit waits for repair', () => {
    const applied = {
      id: 'a',
      item_id: 'average-1',
      status: 'APPLIED',
      operation: { op: 'set_measure_expression' },
      label: 'Use MAX',
    } as unknown as Decision;
    const undo = { ...undoDecision(item, applied), id: 'u', status: 'DECIDED' } as Decision;
    expect(undo).toMatchObject({ option_id: 'undo', label: 'Undo: Use MAX', operation: null });
    const document = { schema_version: '1.0', decisions: [applied, undo] };
    expect(supersededEdit(document, undo)?.id).toBe('a');
    expect(pendingForRepair(document).map((decision) => decision.id)).toEqual(['u']);
    const groups = {
      groups: [{ category: 'decide', label: 'Decide', owner: 'o', why_human: 'w', blocking: false, items: [] }],
      decided: [
        { id: 'average-1', category: 'decide', title: 'Days to Ship', detail: 'x', blocking: false, decision: applied },
      ],
      blocking_count: 0,
      review_count: 0,
    };
    const result = withSavedDecisions(groups, document);
    expect(result.groups[0].items[0]).toMatchObject({ title: 'Days to Ship', settled: false });
    expect(result.review_count).toBe(1);
    // Once Repair and recheck reverted it, nothing waits.
    const reverted = {
      ...document,
      decisions: [{ ...applied, status: 'REVERTED' } as Decision, { ...undo, status: 'APPLIED' } as Decision],
    };
    expect(pendingForRepair(reverted)).toEqual([]);
  });

  it('counts for repair only decisions whose item the report lists', () => {
    const waiting = (id: string, itemId: string) =>
      ({ id, item_id: itemId, status: 'DECIDED', operation: { op: 'genie_draft' } }) as unknown as Decision;
    const applied = { id: 'a', item_id: 'removed-1', status: 'APPLIED', operation: { op: 'remove_field' } };
    const listed = listedOnReview({
      groups: [
        {
          items: [
            { id: 'average-1' },
            // Shown on this item by name, though saved with the id of an earlier run's item.
            { id: 'value-2', decision: waiting('renamed', 'value-old') },
          ],
        },
      ],
      // An applied edit whose item is gone: listed, so undoing it waits for repair.
      decided: [{ id: 'removed-1', decision: applied as unknown as Decision }],
    });
    const undo = { ...undoDecision(item, applied as unknown as Decision), id: 'u', item_id: 'removed-1' } as Decision;
    const document = {
      schema_version: '1.0',
      decisions: [
        waiting('open', 'average-1'),
        waiting('renamed', 'value-old'),
        applied as unknown as Decision,
        { ...undo, status: 'DECIDED' } as Decision,
        // Its item was replaced by a rebuild: the report lists it nowhere.
        waiting('gone', 'not-migrated-old'),
      ],
    };
    expect(pendingForRepair(document, listed).map((decision) => decision.id)).toEqual(['open', 'renamed', 'u']);
    expect(pendingForRepair(document)).toHaveLength(4);
  });

  it('keeps an item open while its work is done outside the workflow', () => {
    const outside = { id: 'map', label: 'I will map a table for it, then propose again', outside: true };
    expect(decisionFor(item, outside, '', '').outside).toBe(true);
    const waiting = { id: 'w', item_id: 'average-1', status: 'DECIDED', operation: null, outside: true } as Decision;
    const groups = {
      groups: [
        {
          category: 'decide',
          label: 'Decide',
          owner: 'o',
          why_human: 'w',
          blocking: false,
          items: [{ ...item, blocking: false, detail: 'x' }],
        },
      ],
      blocking_count: 0,
      review_count: 1,
    };
    expect(withSavedDecisions(groups, { schema_version: '1.0', decisions: [waiting] }).review_count).toBe(1);
  });

  it("sends the column a person picked to Genie Code in the note, with the answer's request", () => {
    const option = {
      id: 'i-know-the-column',
      label: 'I know the column',
      needs: 'column' as const,
      action: 'draft' as const,
      operation: {
        op: 'genie_draft',
        measures: ['Profit'],
        request: 'Rewrite it to read the column the person chose.',
      },
    };
    const item = { id: 'missing-1', kind: 'missing_table_or_column', title: 'Profit', options: [option] };
    expect(isComplete(option, '')).toBe(false);
    const decision = decisionFor(item, option, 'main.sales.orders.profit_usd', 'Use the net figure.');
    expect(decision.note).toBe('Read it from main.sales.orders.profit_usd. Use the net figure.');
    expect(decision.operation).toEqual(option.operation);
  });
});
