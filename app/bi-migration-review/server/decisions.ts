import { z } from 'zod';

/**
 * People's decisions on a semantic group's action items: groups/<group>/decisions.json.
 *
 * The App appends one decision per answer (the latest one for an item wins) as the signed-in user; the semantic
 * repair Job, in decisions mode, applies their Metric View edits exactly as written and records each outcome.
 * The format is shared with workflows/semantic-migration/src/datasource_semantic_migration/decisions.py.
 */
export const DECISIONS_FILE = 'decisions.json';

const name = z.string().trim().min(1).max(300);
const expression = z.string().trim().min(1).max(20000);

/** The Metric View edits a decision can make, plus a request for a Genie Code draft (never deployed as is). */
export const operationSchema = z.discriminatedUnion('op', [
  z.object({
    op: z.literal('set_measure_expression'),
    measure: name,
    before: z.string().max(20000),
    after: expression,
  }),
  z.object({ op: z.literal('add_measure'), measure: name, after: expression }),
  z.object({ op: z.literal('add_dimension'), name, after: expression }),
  z.object({ op: z.literal('remove_field'), name, before: z.string().max(20000).optional() }),
  z.object({ op: z.literal('rename_measure'), measure: name, after_name: name }),
  z.object({ op: z.literal('set_filter'), before: z.string().max(20000), after: z.string().trim().max(20000) }),
  // "Yes, use this table": a table the Metric View reads that nobody approved in step 2; Repair and recheck adds it.
  z.object({ op: z.literal('approve_table'), table: z.string().trim().min(3).max(500) }),
  z.object({
    op: z.literal('genie_draft'),
    measures: z.array(z.string().max(300)).max(50),
    // What the answer asks Genie Code to draft (Build State Alias for the values ... holds).
    request: z.string().max(4000).optional(),
  }),
]);

export const decisionInputSchema = z
  .object({
    item_id: z.string().min(1).max(200),
    kind: z.string().min(1).max(100),
    names: z.array(name).min(1).max(500),
    option_id: z.string().min(1).max(100),
    label: z.string().min(1).max(500),
    operation: operationSchema.nullable(),
    note: z.string().trim().max(4000).default(''),
    // Work the person does outside the workflow: the item stays open until a later run no longer reports it.
    outside: z.boolean().default(false),
  })
  // A draft says what to do: the answer's own request (Build State Alias for ...), or the person's note.
  .refine(
    (decision) =>
      decision.operation?.op !== 'genie_draft' || decision.note.length > 0 || Boolean(decision.operation.request),
    { message: 'Say what Genie Code should fix in the note.', path: ['note'] }
  );

export type DecisionInput = z.infer<typeof decisionInputSchema>;

/** The decisions a save request carries: one (`decision`, older Apps) or several at once (`decisions`, one answer
 * for a table of items), each checked like one decision. */
export function parseDecisionInputs(body: { decision?: unknown; decisions?: unknown }) {
  return z
    .array(decisionInputSchema)
    .min(1)
    .max(500)
    .safeParse(body.decisions ?? (body.decision === undefined ? undefined : [body.decision]));
}
export type Decision = DecisionInput & {
  id: string;
  decided_by: string;
  decided_at: string;
  status: 'DECIDED' | 'APPLIED' | 'UNCHANGED' | 'ROLLED_BACK' | 'STALE' | 'DRAFT_READY' | 'REVERTED';
  /** What Genie Code changed for this request; Undo puts those fields back as they were. */
  genie_edits?: unknown[];
};
export type DecisionsDocument = { schema_version: string; decisions: Decision[] };

export function parseDecisions(contents: string | null): DecisionsDocument {
  if (!contents) return { schema_version: '1.0', decisions: [] };
  const document = JSON.parse(contents) as Partial<DecisionsDocument>;
  return { schema_version: document.schema_version ?? '1.0', decisions: document.decisions ?? [] };
}

/** The document with one more decision; earlier decisions stay as history, and the latest one for an item wins. */
export function appendDecision(
  document: DecisionsDocument,
  input: DecisionInput,
  who: { id: string; decidedBy: string; now: Date }
): DecisionsDocument {
  const decision: Decision = {
    ...input,
    id: who.id,
    decided_by: who.decidedBy,
    decided_at: who.now.toISOString().replace(/\.\d{3}Z$/, '+00:00'),
    status: 'DECIDED',
  };
  return { ...document, decisions: [...document.decisions, decision] };
}

/** Latest decision per item id. */
export function latestDecisions(document: DecisionsDocument): Map<string, Decision> {
  const latest = new Map<string, Decision>();
  for (const decision of document.decisions) latest.set(decision.item_id, decision);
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

/** The applied edit a later decision on the same item replaces (a changed or undone decision), which Repair and
 * recheck reverts first; as decisions.superseded_edit in the workflow. */
export function supersededEdit(document: DecisionsDocument, decision: Decision): Decision | null {
  const earlier = document.decisions
    .slice(0, document.decisions.indexOf(decision))
    .filter((entry) => entry.item_id === decision.item_id);
  for (const entry of earlier.reverse()) {
    if (entry.status === 'REVERTED') return null;
    if (
      entry.status === 'APPLIED' &&
      ((entry.operation && EDIT_OPS.has(entry.operation.op)) || entry.genie_edits?.length)
    )
      return entry;
  }
  return null;
}

/** Whether "Repair and recheck" has anything to do: an edit to apply, a request for Genie Code (also a suggestion
 * an earlier version left), or an applied edit to revert because its decision was changed or undone. */
export function hasWorkForRepair(document: DecisionsDocument): boolean {
  return [...latestDecisions(document).values()].some(
    (decision) =>
      (decision.status === 'DECIDED' ||
        (decision.status === 'DRAFT_READY' && decision.operation?.op === 'genie_draft')) &&
      (decision.operation !== null || supersededEdit(document, decision) !== null)
  );
}

/** A group's repair history (_internal/repair/history.json): one entry per run of the repair Job, newest last. */
export type RepairHistory = { schema_version: string; runs: Array<Record<string, unknown>> };
export const REPAIR_HISTORY_FILE = '_internal/repair/history.json';

/** The history with a Repair and recheck the App just started. The run's last step replaces this entry with its
 * outcome; a run that stops before then stays listed as started, with its link. As repair_history in the workflow. */
export function withStartedRun(
  contents: string | null,
  run: { groupPath: string; runId: string; runUrl: string | null; requestedBy: string; now: Date }
): RepairHistory {
  const history = contents ? (JSON.parse(contents) as Partial<RepairHistory>) : {};
  return {
    schema_version: history.schema_version ?? '1.0',
    runs: [
      ...(history.runs ?? []),
      {
        attempt_dir: `${run.groupPath}/_internal/repair/runs/${run.runId}/attempt-01`,
        job_run_id: run.runId,
        job_url: run.runUrl,
        started_at: run.now.toISOString().replace(/\.\d{3}Z$/, '+00:00'),
        mode: 'decisions',
        requested_by: run.requestedBy,
        status: 'STARTED',
      },
    ],
  };
}

type RepairRun = Record<string, unknown> & {
  attempt_dir?: string;
  job_run_id?: string;
  job_url?: string | null;
  finished_at?: string;
  started_at?: string;
  status?: string;
};

/** The repair runs to show for a group, newest first: those its report lists and those history.json holds now (a
 * run the App just started), once each, with a link to the Job run. */
export function repairRunsToShow(
  reported: unknown,
  historyText: string | null,
  urlFor: (runId: string) => string | null
): RepairRun[] {
  let live: RepairRun[] = [];
  try {
    live = historyText ? ((JSON.parse(historyText) as { runs?: RepairRun[] }).runs ?? []) : [];
  } catch {
    live = [];
  }
  const byAttempt = new Map<string, RepairRun>();
  for (const run of [...(Array.isArray(reported) ? (reported as RepairRun[]) : []), ...live]) {
    byAttempt.set(String(run.attempt_dir ?? run.job_run_id), run);
  }
  const runs = [...byAttempt.values()];
  // A run the App started that has finished since is listed once, with its outcome.
  const finished = new Set(runs.filter((run) => run.status !== 'STARTED').map((run) => run.job_run_id));
  const when = (run: RepairRun) => String(run.finished_at ?? run.started_at ?? '');
  return runs
    .filter((run) => run.status !== 'STARTED' || !finished.has(run.job_run_id))
    .map((run) => ({ ...run, job_url: run.job_url ?? (run.job_run_id ? urlFor(String(run.job_run_id)) : null) }))
    .sort((left, right) => when(right).localeCompare(when(left)));
}
