import { z } from 'zod';

/**
 * The parameters the App starts the migration Job with. Keys not listed here are dropped before the Job starts, so
 * every parameter the App sends must be here: `build_groups` (step 2 group keys, comma-separated) builds groups
 * after the first approval.
 */
export const migrationJobParams = z.object({
  job_parameters: z.object({
    proposal_run_id: z.string().min(1),
    approved_by: z.string().min(1),
    build_groups: z
      .string()
      .regex(/^[a-z0-9]+(?:-[a-z0-9]+)*(?:,[a-z0-9]+(?:-[a-z0-9]+)*)*$/)
      .optional(),
  }),
});

/**
 * The migration runs of one proposal, from its `reports/grouping-approval.json`: the first approval, then each
 * "Approve and build" after it (`later_approvals`, written by the migration Job's approve step), oldest first.
 */

type LaterApproval = {
  approved_by?: string;
  approved_at?: string;
  migration_run_id?: string | number | null;
  // Group names; approvals recorded by the App before the migration Job wrote them hold { group }.
  groups?: Array<string | { group?: string }>;
};

export type GroupingApproval = {
  approved_by?: string;
  approved_at?: string;
  migration_run_id?: string | number | null;
  // Every group approved so far: the first approval's, then the later ones'.
  approved_groups?: string[];
  later_approvals?: LaterApproval[];
};

export type ApprovalRun = {
  approvedBy: string | null;
  approvedAt: string | null;
  groups: string[];
  migrationRunId: string | null;
  migrationRunUrl: string | null;
};

const groupName = (item: string | { group?: string }) => (typeof item === 'string' ? item : (item.group ?? ''));

export function approvalRuns(
  approval: GroupingApproval | null,
  runUrl: (runId: number) => string | null
): ApprovalRun[] {
  if (!approval) return [];
  const run = (entry: GroupingApproval | LaterApproval, groups: string[]): ApprovalRun => {
    const runId = entry.migration_run_id ? String(entry.migration_run_id) : null;
    return {
      approvedBy: entry.approved_by ?? null,
      approvedAt: entry.approved_at ?? null,
      groups,
      migrationRunId: runId,
      migrationRunUrl: runId && /^\d+$/.test(runId) ? runUrl(Number(runId)) : null,
    };
  };
  const later = (approval.later_approvals ?? []).map((entry) =>
    run(entry, (entry.groups ?? []).map(groupName).filter(Boolean))
  );
  // The first approval's groups: those approved before any later run added its own.
  const addedLater = new Set(later.flatMap((entry) => entry.groups));
  const first = run(
    approval,
    (approval.approved_groups ?? []).filter((name) => !addedLater.has(name))
  );
  return [first, ...later];
}
