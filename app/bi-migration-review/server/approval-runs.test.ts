import { describe, expect, it } from 'vitest';
import { approvalRuns, migrationJobParams } from './approval-runs';

const url = (runId: number) => `https://w.example/jobs/1/runs/${runId}`;

describe('approval runs', () => {
  it('lists the first approval, then each later build with its own run, oldest first', () => {
    const runs = approvalRuns(
      {
        approved_by: 'analyst@example.com',
        approved_at: '2026-12-07T00:11:40Z',
        migration_run_id: '613',
        approved_groups: ['Card Payment Transactions', 'Superstore', 'Hospital ER Operations'],
        later_approvals: [
          {
            approved_by: 'owner@example.com',
            approved_at: '2026-12-07T01:30:00Z',
            migration_run_id: '714',
            groups: ['Hospital ER Operations'],
          },
        ],
      },
      url
    );

    expect(runs).toEqual([
      {
        approvedBy: 'analyst@example.com',
        approvedAt: '2026-12-07T00:11:40Z',
        groups: ['Card Payment Transactions', 'Superstore'],
        migrationRunId: '613',
        migrationRunUrl: 'https://w.example/jobs/1/runs/613',
      },
      {
        approvedBy: 'owner@example.com',
        approvedAt: '2026-12-07T01:30:00Z',
        groups: ['Hospital ER Operations'],
        migrationRunId: '714',
        migrationRunUrl: 'https://w.example/jobs/1/runs/714',
      },
    ]);
  });

  it('reads later approvals the App recorded before the migration Job wrote them', () => {
    const runs = approvalRuns(
      { approved_groups: ['Sales'], later_approvals: [{ groups: [{ group: 'Returns' }] }] },
      url
    );

    expect(runs.map((item) => [item.groups, item.migrationRunUrl])).toEqual([
      [['Sales'], null],
      [['Returns'], null],
    ]);
    expect(approvalRuns(null, url)).toEqual([]);
  });
});

describe('migration Job parameters', () => {
  it('keeps the groups to build after the first approval, so the Job builds only them', () => {
    const parsed = migrationJobParams.parse({
      job_parameters: {
        proposal_run_id: 'table-list-test--2026-12-06T21-38Z',
        approved_by: 'analyst@example.com',
        build_groups: 'hospital-er-operations,new-1a2b3c4d',
      },
    });

    expect(parsed.job_parameters.build_groups).toBe('hospital-er-operations,new-1a2b3c4d');
    expect(
      migrationJobParams.safeParse({
        job_parameters: { proposal_run_id: 'x', approved_by: 'a', build_groups: 'bad key' },
      }).success
    ).toBe(false);
  });
});
