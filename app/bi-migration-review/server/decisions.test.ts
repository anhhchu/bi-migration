import { describe, expect, it } from 'vitest';
import { appendDecision, decisionInputSchema, hasWorkForRepair, latestDecisions, parseDecisions } from './decisions';

const keepIt = {
  item_id: 'approximation-1',
  kind: 'approximation',
  names: ['Returned'],
  option_id: 'keep-it',
  label: 'Keep it',
  operation: null,
};
const who = (id: string) => ({ id, decidedBy: 'someone@example.com', now: new Date('2026-12-01T00:00:00.000Z') });

describe('decisions', () => {
  it('records who decided and keeps earlier decisions as history', () => {
    let document = parseDecisions(null);
    document = appendDecision(document, decisionInputSchema.parse(keepIt), who('a'));
    const sum = decisionInputSchema.parse({
      ...keepIt,
      option_id: 'sum',
      label: 'Total it with SUM',
      operation: { op: 'set_measure_expression', measure: 'Returned', before: 'AVG(x)', after: 'SUM(x)' },
    });
    document = appendDecision(document, sum, who('b'));
    expect(document.decisions).toHaveLength(2);
    expect(document.decisions[1]).toMatchObject({
      decided_by: 'someone@example.com',
      decided_at: '2026-12-01T00:00:00+00:00',
      status: 'DECIDED',
    });
    expect(latestDecisions(document).get('approximation-1')?.id).toBe('b');
    expect(hasWorkForRepair(document)).toBe(true);
  });

  it('has nothing for repair when every decision only accepts its item', () => {
    const document = appendDecision(parseDecisions(null), decisionInputSchema.parse(keepIt), who('a'));
    expect(hasWorkForRepair(document)).toBe(false);
  });

  it('refuses an edit without an expression and a Genie Code draft without a note', () => {
    const noExpression = {
      ...keepIt,
      operation: { op: 'set_measure_expression', measure: 'Sales', before: 'SUM(x)', after: ' ' },
    };
    expect(decisionInputSchema.safeParse(noExpression).success).toBe(false);
    const noNote = { ...keepIt, operation: { op: 'genie_draft', measures: ['Sales'] }, note: ' ' };
    expect(decisionInputSchema.safeParse(noNote).success).toBe(false);
    expect(decisionInputSchema.safeParse({ ...keepIt, operation: { op: 'drop_table' } }).success).toBe(false);
  });
});
