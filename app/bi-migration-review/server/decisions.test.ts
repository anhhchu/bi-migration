import { describe, expect, it } from 'vitest';
import {
  appendDecision,
  decisionInputSchema,
  hasWorkForRepair,
  latestDecisions,
  parseDecisionInputs,
  parseDecisions,
  repairRunsToShow,
  withStartedRun,
} from './decisions';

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

  it('takes "Yes, use this table" as work for repair, and refuses it without a table', () => {
    const approve = {
      item_id: 'lineage-1',
      kind: 'lineage',
      names: ['main.gold.customers'],
      option_id: 'yes-use-this-table',
      label: 'Yes, use this table',
      operation: { op: 'approve_table', table: 'main.gold.customers' },
    };
    const document = appendDecision(parseDecisions(null), decisionInputSchema.parse(approve), who('a'));

    expect(hasWorkForRepair(document)).toBe(true);
    expect(decisionInputSchema.safeParse({ ...approve, operation: { op: 'approve_table' } }).success).toBe(false);
  });

  it('has work for repair when a decision changes or undoes an edit that was applied', () => {
    const applied = appendDecision(parseDecisions(null), decisionInputSchema.parse(keepIt), who('a'));
    const document = {
      ...applied,
      decisions: [
        {
          ...applied.decisions[0],
          status: 'APPLIED' as const,
          operation: { op: 'set_filter', before: '', after: 'x' } as never,
        },
      ],
    };
    expect(hasWorkForRepair(document)).toBe(false);
    const undo = decisionInputSchema.parse({ ...keepIt, option_id: 'undo', label: 'Undo: Keep it' });
    const undone = appendDecision(document, undo, who('u'));
    expect(hasWorkForRepair(undone)).toBe(true);
    const reverted = {
      ...undone,
      decisions: [{ ...undone.decisions[0], status: 'REVERTED' as const }, undone.decisions[1]],
    };
    expect(hasWorkForRepair(reverted)).toBe(false);
  });

  it('accepts a decision that adds a dimension, and Repair and recheck applies it', () => {
    const useColumn = decisionInputSchema.parse({
      item_id: 'not-migrated-1',
      kind: 'not_migrated',
      names: ['State Alias'],
      option_id: 'make-state-alias-read-state-code-the-column-alr',
      label: 'Make State Alias read state_code: the column already holds its values',
      operation: { op: 'add_dimension', name: 'State Alias', after: 'customer.state_code' },
    });
    const document = appendDecision(parseDecisions(null), useColumn, who('a'));
    expect(hasWorkForRepair(document)).toBe(true);
  });

  it('keeps what a Genie Code draft is asked to do', () => {
    const build = decisionInputSchema.parse({
      item_id: 'not-migrated-2',
      kind: 'not_migrated',
      names: ['Order Diff'],
      option_id: 'yes-build-it',
      label: 'Yes, build it',
      operation: { op: 'genie_draft', measures: ['Order Diff'], request: 'Build Order Diff in the Metric View.' },
    });
    expect(build.operation).toEqual({
      op: 'genie_draft',
      measures: ['Order Diff'],
      request: 'Build Order Diff in the Metric View.',
    });
  });

  it('lists a Repair and recheck in the group history when it starts', () => {
    const run = {
      groupPath: '/Volumes/c/s/v/runs/1/groups/orders',
      runId: '42',
      runUrl: 'https://workspace/jobs/7/runs/42',
      requestedBy: 'someone@example.com',
      now: new Date('2026-12-02T20:00:00.123Z'),
    };
    const earlier = JSON.stringify({ schema_version: '1.0', runs: [{ job_run_id: '41' }] });
    const history = withStartedRun(earlier, run);
    expect(history.runs.map((entry) => entry.job_run_id)).toEqual(['41', '42']);
    expect(history.runs[1]).toMatchObject({
      attempt_dir: '/Volumes/c/s/v/runs/1/groups/orders/_internal/repair/runs/42/attempt-01',
      started_at: '2026-12-02T20:00:00+00:00',
      status: 'STARTED',
      requested_by: 'someone@example.com',
    });
    expect(withStartedRun(null, run).runs).toHaveLength(1);
  });

  it('shows each repair run once, newest first, with its Job run link', () => {
    const reported = [
      { attempt_dir: '/g/runs/2/attempt-01', job_run_id: '2', finished_at: '2026-12-02T07:00:00+00:00' },
      { attempt_dir: '/g/runs/1/attempt-01', job_run_id: '1', finished_at: '2026-12-01T07:00:00+00:00' },
    ];
    const started = {
      attempt_dir: '/g/runs/3/attempt-01',
      job_run_id: '3',
      status: 'STARTED',
      started_at: '2026-12-03',
    };
    const urlFor = (runId: string) => `https://workspace/jobs/7/runs/${runId}`;
    const shown = repairRunsToShow(reported, JSON.stringify({ runs: [started] }), urlFor);
    expect(shown.map((run) => [run.job_run_id, run.job_url])).toEqual([
      ['3', urlFor('3')],
      ['2', urlFor('2')],
      ['1', urlFor('1')],
    ]);
    // Once it finished, the started entry gives way to the outcome.
    const done = { ...started, status: 'DECISIONS_APPLIED', finished_at: '2026-12-03T01:00:00+00:00' };
    const later = repairRunsToShow([done, ...reported], JSON.stringify({ runs: [started] }), urlFor);
    expect(later.filter((run) => run.job_run_id === '3')).toHaveLength(1);
    expect(repairRunsToShow(undefined, 'not json', urlFor)).toEqual([]);
  });

  it('reads one decision or several at once from a save request', () => {
    const one = parseDecisionInputs({ decision: keepIt });
    expect(one.success && one.data.map((decision) => decision.item_id)).toEqual(['approximation-1']);
    const several = parseDecisionInputs({ decisions: [keepIt, { ...keepIt, item_id: 'approximation-2' }] });
    expect(several.success && several.data.map((decision) => decision.item_id)).toEqual([
      'approximation-1',
      'approximation-2',
    ]);
    expect(parseDecisionInputs({}).success).toBe(false);
    expect(parseDecisionInputs({ decisions: [] }).success).toBe(false);
    expect(parseDecisionInputs({ decisions: [{ ...keepIt, option_id: '' }] }).success).toBe(false);
  });
});
